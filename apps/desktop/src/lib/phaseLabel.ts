import type { HostingInterruption, RunStatusResult } from '../types/ipc';

const PAUSE_REASON_LABELS: Record<string, string> = {
  human_verification_required: '人机验证暂停（等待人工完成）',
  captcha_required: '已暂停 · 需完成人机验证',
  boss_app_error: 'BOSS 异常弹窗暂停（等待人工处理）',
  window_lost: '已暂停 · 窗口失联',
  login_expired: '已暂停 · 登录失效',
  message_disconnected: '已暂停 · BOSS 消息连接已断开，请在 BOSS 顶部刷新',
  rate_limited: '已暂停 · 触发频控上限',
  greeting_cap_dialog_stuck: '已暂停 · 请手动关闭 BOSS 充值弹窗',
  renderer_unavailable: '已暂停 · 请露出 BOSS 窗口后继续托管',
  capture_black_frame: '已暂停 · 页面画面异常',
  selector_mismatch: '已暂停 · 页面结构变化',
  overlay_stuck_same_candidate: '已暂停 · 上一张简历未关闭',
  recommendations_exhausted: '已暂停 · 招呼目标未满，暂无可用推荐，请刷新后继续',
  recommend_job_mapping_mismatch: '已暂停 · 推荐页切岗未匹配',
  foreground_input_deferred: '已暂停 · 前台操作避让',
  user_input_avoidance: '已暂停 · 键鼠操作避让',
  manual: '已手动暂停',
  manual_pause: '已手动暂停',
  user_pause: '已手动暂停',
  greeting_receipt_pending: '已暂停 · 打招呼结果待确认',
  greeting_receipt_unconfirmed: '已暂停 · 打招呼结果待确认',
  greeting_receipt_identity_unconfirmed: '已暂停 · 打招呼结果待确认',
  llm_auth_circuit_open: '已暂停 · 智能分析服务异常',
  resume_rejection_prompt: '已暂停 · 请核对不合适原因弹窗',
};

const EMBEDDED_CODE_LABELS: Record<string, string> = {
  window_lost: '窗口失联',
  human_verification_required: '需完成人机验证',
  captcha_required: '需完成人机验证',
  boss_app_error: 'BOSS 异常弹窗',
  login_expired: '登录失效',
  message_disconnected: '消息连接已断开',
  rate_limited: '触发频控上限',
  renderer_unavailable: 'BOSS 后台工作台不可用',
  capture_black_frame: '页面画面异常',
  selector_mismatch: '页面结构变化',
  overlay_stuck_same_candidate: '上一张简历未关闭',
  recommendations_exhausted: '招呼目标未满，暂无可用推荐',
  recommend_job_mapping_mismatch: '推荐页切岗未匹配',
  foreground_input_deferred: '前台操作避让',
  user_input_avoidance: '键鼠操作避让',
  manual: '手动暂停',
  manual_pause: '手动暂停',
  user_pause: '手动暂停',
  greeting_receipt_pending: '打招呼结果待确认',
  greeting_receipt_unconfirmed: '打招呼结果待确认',
  greeting_receipt_identity_unconfirmed: '打招呼结果待确认',
  llm_auth_circuit_open: '智能分析服务异常',
  resume_rejection_prompt: '请核对不合适原因弹窗',
};

const SNAKE_CODE_RE = /^[a-z][a-z0-9_]*$/;

export function formatPauseReason(reason?: string | null): string {
  const clean = String(reason || '').trim();
  if (!clean) return '已暂停';
  const mapped = PAUSE_REASON_LABELS[clean.toLowerCase()];
  if (mapped) return mapped;
  if (/\p{Script=Han}/u.test(clean)) {
    return clean.startsWith('已暂停') ? clean : `已暂停 · ${clean}`;
  }
  return '已暂停';
}

export function formatAlertCodeLabel(code?: string | null): string {
  const clean = String(code || '').trim().toLowerCase();
  if (!clean) return '';
  return EMBEDDED_CODE_LABELS[clean] || '';
}

/** Prefer the reason recorded when the transition occurred, even after an alert is cleared. */
export function describeInterruption(run: RunStatusResult): HostingInterruption | null {
  const event = run.hosting_interruption;
  if (event?.reason?.trim() && (run.phase === 'error'
    || (run.phase === 'paused' && event.kind === 'paused')
    || (run.phase === 'idle' && event.kind === 'stopped'))) return event;

  const alert = run.active_alert;
  const alertReason = alert && (!alert.run_id || !run.run_id || alert.run_id === run.run_id)
    ? alert.detail?.trim() || alert.title?.trim() || formatAlertCodeLabel(alert.code) : '';
  if (run.phase === 'paused') {
    const step = formatPhaseStep(run.current_step);
    const legacy = formatPauseReason(run.pause_reason).replace(/^已暂停\s*·?\s*/, '');
    const detail = step.includes('暂停') ? step.replace(/^已暂停\s*·?\s*/, '') : '';
    const reason = legacy || alertReason || detail || '暂未收到具体原因，请查看运行日志';
    return { kind: 'paused', reason, manual: reason === '已手动暂停', at: '' };
  }
  if (run.phase !== 'idle' && run.phase !== 'error') return null;
  const code = run.stop_reason?.trim() || '';
  if (code === 'manual_stop' || code === 'user_stop') {
    return { kind: 'stopped', reason: '手动终止托管', manual: true, at: '' };
  }
  if (!code || run.code === 'termination_failed') return null;
  const reason = formatAlertCodeLabel(code) || (/\p{Script=Han}/u.test(code) ? code : '')
    || alertReason || (run.phase === 'error' ? '托管运行异常，请查看运行日志' : '');
  return reason ? { kind: 'stopped', reason, manual: false, at: '' } : null;
}

/**
 * Format a user-facing phase/step string so raw snake_case English status or pause
 * codes (such as `已暂停 (window_lost)`) are always converted into natural Chinese.
 */
export function formatPhaseStep(
  rawStep?: string | null,
  pauseReason?: string | null,
): string {
  const trimmed = String(rawStep || '').trim();
  if (!trimmed) {
    return pauseReason ? formatPauseReason(pauseReason) : '待机中';
  }

  const direct = PAUSE_REASON_LABELS[trimmed.toLowerCase()];
  if (direct) return direct;

  // Match patterns like "已暂停 (window_lost)" or "已暂停（overlay_stuck_same_candidate）"
  const pausedParenMatch = trimmed.match(/^已暂停\s*[（(]\s*([a-z][a-z0-9_]*)\s*[）)]$/i);
  if (pausedParenMatch) {
    return formatPauseReason(pausedParenMatch[1]);
  }

  // Replace any parenthesized snake_case code inside Chinese text.
  const replaced = trimmed.replace(
    /\s*[（(]\s*([a-z][a-z0-9_]*)\s*[）)]/gi,
    (_full, code: string) => {
      const label = EMBEDDED_CODE_LABELS[code.toLowerCase()];
      if (label) return ` · ${label}`;
      return code.includes('_') ? '' : _full;
    },
  );

  if (SNAKE_CODE_RE.test(replaced.trim())) {
    return pauseReason ? formatPauseReason(pauseReason) : '已暂停';
  }

  return replaced.trim() || '待机中';
}
