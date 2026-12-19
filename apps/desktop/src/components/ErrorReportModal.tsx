import React, { useEffect, useState } from 'react';
import { MessageSquareWarning, Send, ShieldCheck, X } from 'lucide-react';
import type {
  AlertSeverity,
  ErrorReportSubmitResult,
  ErrorReportType,
  ErrorTriggerStage,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { formatFriendlyError } from '../lib/friendlyError';
import { FocusSafeInput } from './FocusSafeField';

export interface ErrorReportPrefill {
  title?: string;
  message?: string;
  trigger_stage?: ErrorTriggerStage;
  error_type?: ErrorReportType;
  severity?: AlertSeverity;
  context_json?: Record<string, unknown>;
}

const RAW_TECHNICAL_CODE_RE =
  /\b(?:greeting_receipt_(?:pending|unconfirmed|identity_unconfirmed)|window_lost|boss_app_error|human_verification_required|anomaly_still_active(?::[a-z0-9_]+)?|quota_account_unavailable|no_active_run|job_quota_reached|greeting_attempt_in_progress|records_platform_unavailable|records_identity_changed|hosting_run_active|boss_window_not_found|no_secondary_display)\b/gi;

export function sanitizeErrorReportPrefillMessage(rawMessage?: string): {
  visibleMessage: string;
  silentDetail?: string;
} {
  const trimmed = String(rawMessage ?? '').trim();
  if (!trimmed) {
    return { visibleMessage: '' };
  }
  const hasChinese = /[\u4e00-\u9fa5]/.test(trimmed);
  if (!hasChinese) {
    return { visibleMessage: '', silentDetail: trimmed };
  }
  if (RAW_TECHNICAL_CODE_RE.test(trimmed)) {
    const stripped = trimmed
      .replace(RAW_TECHNICAL_CODE_RE, '')
      .replace(/[()（）:：\s]+/g, ' ')
      .trim();
    return {
      visibleMessage: /[\u4e00-\u9fa5]/.test(stripped) ? stripped : '',
      silentDetail: trimmed,
    };
  }
  return { visibleMessage: trimmed };
}

export function buildErrorReportPrefillFromToast(toast: {
  text: string;
  rawDetail?: string;
}): ErrorReportPrefill {
  const rawDetail = String(toast.rawDetail ?? '').trim();
  const cleanTitle = /[\u4e00-\u9fa5]/.test(toast.text)
    ? toast.text.slice(0, 120)
    : formatFriendlyError(toast.text).slice(0, 120);
  return {
    title: cleanTitle,
    message: '',
    trigger_stage: 'manual_feedback',
    error_type: 'manual_report',
    severity: 'error',
    ...(rawDetail ? { context_json: { raw_error: rawDetail } } : {}),
  };
}

interface ErrorReportModalProps {
  open: boolean;
  appVersion: string;
  releaseChannel: 'stable' | 'beta';
  prefill?: ErrorReportPrefill | null;
  onClose: () => void;
  onSubmitted?: (result: ErrorReportSubmitResult) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

const ERROR_TYPE_OPTIONS: { value: ErrorReportType; label: string }[] = [
  { value: 'manual_report', label: '使用问题 / 手动反馈' },
  { value: 'boss_ui_error', label: 'BOSS 岗位抓取 / 页面交互异常' },
  { value: 'display_error', label: '虚拟副屏安装 / 切屏异常' },
  { value: 'captcha_freeze', label: '人机验证 / 频控冻结告警' },
  { value: 'network_error', label: '云端同步 / 网络连接异常' },
  { value: 'update_error', label: '自动更新下载 / 校验异常' },
  { value: 'rpc_error', label: '程序内部通信异常' },
  { value: 'crash', label: '程序崩溃 / 卡顿无响应' },
];

const STAGE_OPTIONS: { value: ErrorTriggerStage; label: string }[] = [
  { value: 'manual_feedback', label: '手动反馈' },
  { value: 'login', label: '登录 / 账号鉴权' },
  { value: 'self_check', label: '一键自检' },
  { value: 'boss_fetch_jobs', label: 'BOSS 岗位拉取与映射' },
  { value: 'display_switch', label: '副屏安装与切换' },
  { value: 'auto_greet', label: '自动打招呼托管' },
  { value: 'auto_reply', label: '自动回复与接管' },
  { value: 'cloud_sync', label: '云端词库与数据同步' },
  { value: 'auto_update', label: '自动更新' },
  { value: 'startup', label: '启动阶段' },
];

export function ErrorReportModal({
  open,
  appVersion,
  releaseChannel,
  prefill,
  onClose,
  onSubmitted,
  onNotify,
}: ErrorReportModalProps): React.JSX.Element | null {
  const initialSanitized = sanitizeErrorReportPrefillMessage(prefill?.message);
  const [errorType, setErrorType] = useState<ErrorReportType>(prefill?.error_type ?? 'manual_report');
  const [triggerStage, setTriggerStage] = useState<ErrorTriggerStage>(
    prefill?.trigger_stage ?? 'manual_feedback',
  );
  const [title, setTitle] = useState<string>(prefill?.title ?? '');
  const [message, setMessage] = useState<string>(initialSanitized.visibleMessage);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [validationErr, setValidationErr] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const sanitized = sanitizeErrorReportPrefillMessage(prefill?.message);
    setErrorType(prefill?.error_type ?? 'manual_report');
    setTriggerStage(prefill?.trigger_stage ?? 'manual_feedback');
    setTitle(prefill?.title ?? '');
    setMessage(sanitized.visibleMessage);
    setValidationErr(null);
  }, [open, prefill]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, submitting, onClose]);

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanTitle = title.trim();
    if (!cleanTitle) {
      setValidationErr('请填写简短的问题标题，方便工程师快速定位');
      return;
    }
    setValidationErr(null);
    setSubmitting(true);
    try {
      const sanitized = sanitizeErrorReportPrefillMessage(prefill?.message);
      const mergedContext =
        prefill?.context_json || sanitized.silentDetail
          ? {
              ...(prefill?.context_json ?? {}),
              ...(sanitized.silentDetail ? { technical_detail: sanitized.silentDetail } : {}),
            }
          : undefined;
      const res = await ipc.errorReportSubmit({
        title: cleanTitle,
        trigger_stage: triggerStage,
        error_type: errorType,
        severity: prefill?.severity ?? (errorType === 'crash' || errorType === 'captcha_freeze' ? 'critical' : 'error'),
        message: message.trim(),
        context_json: mergedContext,
        manual: true,
        include_recent_logs: true,
      });
      onSubmitted?.(res);
      onNotify(res.message, res.uploaded ? 'info' : 'warn');
      onClose();
    } catch (err) {
      const errText = err instanceof Error ? err.message : String(err);
      setValidationErr(`提交失败：${errText}`);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <section
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="error-report-modal-title"
      >
        <header className="modal-card__head">
          <div className="modal-card__title-wrap">
            <MessageSquareWarning size={15} className="text-brand" />
            <h2 id="error-report-modal-title" className="modal-card__title">
              问题反馈
            </h2>
            <span className="ver-pill">
              v{appVersion} · {releaseChannel === 'beta' ? '测试版' : '正式版'}
            </span>
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label="关闭窗口"
            disabled={submitting}
            onClick={onClose}
          >
            <X size={14} />
          </button>
        </header>

        <form className="modal-card__body" onSubmit={(e) => void handleSubmit(e)}>
          <div className="field-row">
            <div className="field-group flex-1">
              <label className="field-label" htmlFor="err-report-type">
                问题类型
              </label>
              <select
                id="err-report-type"
                className="select-input"
                value={errorType}
                disabled={submitting}
                onChange={(e) => setErrorType(e.target.value as ErrorReportType)}
              >
                {ERROR_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group flex-1">
              <label className="field-label" htmlFor="err-report-stage">
                发生阶段
              </label>
              <select
                id="err-report-stage"
                className="select-input"
                value={triggerStage}
                disabled={submitting}
                onChange={(e) => setTriggerStage(e.target.value as ErrorTriggerStage)}
              >
                {STAGE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="err-report-title">
              <span className="field-label__text">
                问题简述
                <span className="field-req">*</span>
              </span>
            </label>
            <FocusSafeInput
              id="err-report-title"
              type="text"
              className="text-input"
              maxLength={200}
              placeholder="例如：一键自检切副屏后未返回主屏"
              value={title}
              disabled={submitting}
              onChange={(e) => {
                setTitle(e.target.value);
                if (validationErr) setValidationErr(null);
              }}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="err-report-message">
              补充说明（可选）
            </label>
            <textarea
              id="err-report-message"
              className="textarea-input"
              rows={3}
              maxLength={2000}
              placeholder="可补充触发步骤、现象或报错提示（请勿粘贴密码或候选人隐私信息）"
              value={message}
              disabled={submitting}
              onFocus={() => void ipc.setInputFocusMode(true)}
              onBlur={() => void ipc.setInputFocusMode(false)}
              onChange={(e) => setMessage(e.target.value)}
            />
          </div>

          <div className="privacy-assurance-note">
            <ShieldCheck size={13} />
            <span>
              自动附带经严格脱敏的近期运行日志（已自动过滤密码、密钥、手机号与简历正文）；离线时将暂存本地队列并于联网登录后自动补传。
            </span>
          </div>

          {validationErr && (
            <div className="modal-card__error" role="alert">
              {validationErr}
            </div>
          )}

          <div className="modal-card__actions">
            <button
              type="button"
              className="btn btn-secondary"
              disabled={submitting}
              onClick={onClose}
            >
              取消
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
            >
              <Send size={13} />
              {submitting ? '正在脱敏上传...' : '一键上传报告'}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
