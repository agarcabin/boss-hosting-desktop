import type { RunStatusResult } from '../types/ipc';

export function greetingEstimate(run: RunStatusResult) {
  if (run.hosting_mode === 'reply_only' && run.phase === 'running') {
    const replying = !!run.reply_processing;
    return { label: replying ? '正在回复' : '等待消息', duration: '', percent: 100,
      left: 0, completed: 0, target: 0, sweeping: false, replyState: replying ? 'busy' : 'waiting' };
  }
  if (!['running', 'paused'].includes(run.phase) || run.hosting_mode === 'reply_only'
      || !run.run_id || !(run.target_count > 0)) return null;
  const target = run.target_count;
  const left = Math.max(0, Math.min(target, target - run.completed_count));
  const seconds = run.greeting_eta_seconds;
  const estimate = seconds != null && seconds > 0 && Number.isFinite(seconds) ? seconds : null;
  const completed = target - left;
  // Keep a visible starting cap without counting it as a greeting.
  const percent = left === 0 ? 100 : Math.min(99.5, 6 + 94 * completed / target);
  const sweeping = run.phase === 'running' && left > 0;
  const minutes = estimate ? Math.ceil(estimate / 60) : 0;
  const duration = !estimate ? '' : estimate < 60 ? Math.ceil(estimate) + ' 秒'
    : minutes < 60 ? minutes + ' 分钟'
    : Math.floor(minutes / 60) + ' 小时' + (minutes % 60 ? ' ' + minutes % 60 + ' 分钟' : '');
  const label = !left ? '招呼已完成' : duration ? '预计剩余 ' + duration : '正在估算招呼用时';
  return { label, duration, percent, completed, sweeping, left, target };
}
