import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Info,
  MessageSquareWarning,
  Monitor,
  Play,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import type { ActiveAlert } from '../types/ipc';

export type AlertBusyAction = 'recall' | 'resume' | 'ack' | null;

interface AnomalyAlertBannerProps {
  alert: ActiveAlert;
  busyAction: AlertBusyAction;
  resumeRejectedMessage: string | null;
  onRecallBoss: () => void;
  onResumeHosting: () => void;
  onAcknowledge: () => void;
  onReportIssue?: (alert: ActiveAlert) => void;
}

function formatDetectedTime(raw: string): string {
  if (!raw) return '--:--:--';
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) {
    return raw;
  }
  return parsed.toLocaleTimeString('zh-CN', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function resolveBadgeLabel(alert: ActiveAlert): string {
  switch (alert.code) {
    case 'human_verification_required':
      return '人机验证拦截';
    case 'boss_app_error':
      return 'BOSS 自身异常';
    case 'login_expired':
      return '登录态失效';
    case 'message_disconnected':
      return '消息连接断开';
    case 'rate_limited':
      return '频控上限';
    case 'window_lost':
      return '窗口失联';
    case 'capture_black_frame':
      return '画面异常';
    case 'selector_mismatch':
      return '页面结构变化';
    default:
      return alert.severity === 'critical'
        ? '高危异常暂停'
        : alert.severity === 'error'
          ? '异常暂停'
          : '系统告警';
  }
}

/**
 * Global top-pinned alert banner mounted across all 4 tabs.
 * - Critical / manual-resume alerts cannot be dismissed casually and display clear
 *   zero-bypass compliance guidance, one-click BOSS recall to primary monitor,
 *   and verified manual resume ("我已完成验证，继续托管").
 * - Non-blocking warnings offer a concise "知道了" acknowledge button.
 */
export function AnomalyAlertBanner({
  alert,
  busyAction,
  resumeRejectedMessage,
  onRecallBoss,
  onResumeHosting,
  onAcknowledge,
  onReportIssue,
}: AnomalyAlertBannerProps): React.JSX.Element {
  const isBlocking =
    alert.requires_manual_resume ||
    alert.severity === 'critical' ||
    alert.severity === 'error';
  const isCritical =
    alert.severity === 'critical' || alert.code === 'human_verification_required';
  const detectedClock = formatDetectedTime(alert.detected_at);

  if (!isBlocking) {
    const tone = alert.severity === 'info' ? 'info' : 'warning';
    return (
      <section
        className={`anomaly-banner anomaly-banner--${tone}`}
        role="status"
        aria-live="polite"
      >
        <div className="anomaly-banner__warning-row">
          {tone === 'info' ? (
            <Info size={15} className="anomaly-banner__icon" />
          ) : (
            <AlertTriangle size={15} className="anomaly-banner__icon" />
          )}
          <div className="anomaly-banner__warning-body">
            <div className="anomaly-banner__warning-title-line">
              <span className="anomaly-banner__warning-title">{alert.title}</span>
              <span className="anomaly-banner__time">
                <Clock size={10} />
                {detectedClock}
              </span>
            </div>
            {alert.detail && <div className="anomaly-banner__detail">{alert.detail}</div>}
          </div>
          <div className="btn-inline">
            {onReportIssue && (
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={busyAction !== null}
                onClick={() => onReportIssue(alert)}
              >
                <MessageSquareWarning size={11} />
                反馈
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-xs anomaly-banner__ack-btn"
              disabled={busyAction !== null}
              onClick={onAcknowledge}
            >
              {busyAction === 'ack' ? '处理中...' : '知道了'}
            </button>
          </div>
        </div>
      </section>
    );
  }

  return (
    <section
      className={`anomaly-banner ${isCritical ? 'anomaly-banner--critical' : 'anomaly-banner--error'}`}
      role="alert"
      aria-live="assertive"
    >
      <div className="anomaly-banner__head">
        <div className="anomaly-banner__tag-group">
          <span className="anomaly-banner__beacon" aria-hidden="true" />
          <ShieldAlert size={14} className="anomaly-banner__icon" />
          <span className="anomaly-banner__badge">{resolveBadgeLabel(alert)}</span>
          {alert.boss_on_secondary_display && (
            <span className="anomaly-banner__secondary-tag">BOSS 在副屏</span>
          )}
        </div>
        <span className="anomaly-banner__time" title={`检测时间：${alert.detected_at}`}>
          <Clock size={10} />
          {detectedClock}
        </span>
      </div>

      <div className="anomaly-banner__title">{alert.title}</div>

      {alert.detail && <div className="anomaly-banner__detail">{alert.detail}</div>}

      <div className="anomaly-banner__policy">
        {alert.code === 'message_disconnected'
          ? '请确认消息已经恢复接收，再点击下方按钮复查。'
          : alert.code === 'boss_app_error'
          ? '请手动关闭 BOSS 错误弹窗或重启 BOSS；系统不会自动操作该弹窗'
          : alert.code === 'window_lost'
            ? '已自动暂停托管，请唤起或重新打开 BOSS 客户端窗口后再继续'
            : '系统已冻结所有操作，绝不自动绕过验证，请人工完成后再恢复'}
      </div>

      {resumeRejectedMessage && (
        <div className="anomaly-banner__reject" role="alert">
          <XCircle size={14} className="anomaly-banner__reject-icon" />
          <span>{resumeRejectedMessage}</span>
        </div>
      )}

      <div className="anomaly-banner__actions">
        <button
          type="button"
          className={`btn full-width ${
            alert.boss_on_secondary_display
              ? 'btn-critical-recall'
              : 'btn-critical-recall-subtle'
          }`}
          disabled={busyAction !== null}
          onClick={onRecallBoss}
        >
          <Monitor size={14} />
          {busyAction === 'recall'
            ? '正在召回 BOSS 到主屏...'
            : '一键召回 BOSS 到主屏'}
        </button>

        <button
          type="button"
          className="btn btn-critical-resume full-width"
          disabled={busyAction !== null}
          onClick={onResumeHosting}
        >
          {busyAction === 'resume' ? <Play size={14} /> : <CheckCircle2 size={14} />}
          {busyAction === 'resume'
            ? '正在复查页面状态...'
            : alert.code === 'message_disconnected'
              ? '已刷新，复查连接'
            : alert.code === 'boss_app_error'
              ? '已处理，继续托管'
              : alert.code === 'window_lost'
                ? '继续托管'
                : '我已完成验证，继续托管'}
        </button>

        {onReportIssue && (
          <button
            type="button"
            className="btn btn-critical-recall-subtle full-width"
            disabled={busyAction !== null}
            onClick={() => onReportIssue(alert)}
          >
            <MessageSquareWarning size={13} />
            提交问题反馈
          </button>
        )}
      </div>
    </section>
  );
}
