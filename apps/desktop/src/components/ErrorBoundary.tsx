import React from 'react';
import { AlertTriangle, MessageSquareWarning, RotateCw } from 'lucide-react';
import { ipc } from '../lib/ipc';

interface ErrorBoundaryProps {
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  errorTitle: string;
  errorMessage: string;
  errorStack: string;
  reportNotice: string | null;
  submitting: boolean;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = {
      hasError: false,
      errorTitle: '',
      errorMessage: '',
      errorStack: '',
      reportNotice: null,
      submitting: false,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return {
      hasError: true,
      errorTitle: error?.name ? `界面渲染异常：${error.name}` : '界面渲染异常',
      errorMessage: error?.message || String(error || '未知界面错误'),
      errorStack: error?.stack || '',
    };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    // Guarantee the main window becomes visible if a render crash occurs during cold bootstrap.
    void ipc.showMainWindow().catch(() => {});
    const stack = [error?.stack || '', info?.componentStack || ''].filter(Boolean).join('\n');
    void ipc
      .errorReportSubmit({
        trigger_stage: 'startup',
        error_type: 'crash',
        severity: 'critical',
        title: error?.message ? `前端渲染崩溃：${error.message.slice(0, 120)}` : '前端渲染崩溃',
        message: error?.message || String(error),
        stack_trace: stack,
        manual: false,
      })
      .then((res) => {
        this.setState({ reportNotice: res.message });
      })
      .catch(() => {
        // Sidecar may not be connected yet; user can still click retry.
      });
  }

  private handleManualSubmit = async () => {
    this.setState({ submitting: true });
    try {
      const res = await ipc.errorReportSubmit({
        trigger_stage: 'startup',
        error_type: 'crash',
        severity: 'critical',
        title: this.state.errorTitle || '前端渲染异常',
        message: this.state.errorMessage,
        stack_trace: this.state.errorStack,
        manual: true,
      });
      this.setState({ reportNotice: res.message });
    } catch (err) {
      this.setState({
        reportNotice: `上报暂未送达：${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      this.setState({ submitting: false });
    }
  };

  render(): React.ReactNode {
    if (!this.state.hasError) {
      return this.props.children;
    }
    return (
      <div className="error-boundary-shell" role="alert">
        <div className="error-boundary-card">
          <div className="error-boundary-card__head">
            <AlertTriangle size={18} className="text-err" />
            <h2 className="error-boundary-card__title">界面遇到意外异常</h2>
          </div>
          <p className="error-boundary-card__desc">
            托管服务未受影响，系统已尝试自动脱敏反馈该异常，您可以重新加载界面或手动补充反馈。
          </p>
          {this.state.errorMessage && (
            <div className="error-boundary-card__detail">{this.state.errorMessage}</div>
          )}
          {this.state.reportNotice && (
            <div className="error-boundary-card__notice">{this.state.reportNotice}</div>
          )}
          <div className="btn-split">
            <button
              type="button"
              className="btn btn-secondary"
              disabled={this.state.submitting}
              onClick={() => void this.handleManualSubmit()}
            >
              <MessageSquareWarning size={13} />
              {this.state.submitting ? '正在提交...' : '重新提交反馈'}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => window.location.reload()}
            >
              <RotateCw size={13} />
              重新加载界面
            </button>
          </div>
        </div>
      </div>
    );
  }
}
