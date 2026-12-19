/**
 * Translate raw technical / English error strings (RPC timeouts, transport errors,
 * protocol codes) into natural Chinese messages understandable by non-technical HR users.
 *
 * The original technical message is preserved separately for diagnostic logs and
 * support feedback payloads.
 */
export function formatFriendlyError(raw: unknown): string {
  const text = (raw instanceof Error ? raw.message : String(raw ?? '')).trim();
  if (!text) {
    return '操作暂未完成，请稍后重试';
  }

  // RPC timeout messages like: RPC `schedule.config.save` timed out after 30s
  const rpcTimeoutMatch = text.match(/RPC\s+[`'"']?([a-zA-Z0-9_.-]+)[`'"']?\s+timed out/i);
  if (rpcTimeoutMatch) {
    const method = rpcTimeoutMatch[1];
    if (method === 'run.switch_display') {
      return '切换副屏响应较慢，请确认副屏状态后稍候重试';
    }
    if (method.startsWith('schedule.config')) {
      return '定时运行设置保存超时，请稍后重试';
    }
    if (method === 'run.greeting_records' || method === 'reply.records.list') {
      return '读取历史记录超时，请点击刷新重试';
    }
    if (method === 'system.self_check') {
      return '一键自检耗时较长，请确认 BOSS 窗口已打开后重试';
    }
    if (method === 'boss.fetch_published_jobs') {
      return '读取 BOSS 在招岗位超时，请确认 BOSS 已登录后重试';
    }
    if (method.startsWith('display.')) {
      return '副屏环境处理超时，请稍后重试';
    }
    return '当前操作响应超时，请稍后重试';
  }

  if (/timed?\s*out/i.test(text) && !/[\u4e00-\u9fa5]/.test(text)) {
    return '操作响应超时，请稍后重试';
  }

  if (
    /sidecar|transport channel closed|broken pipe|named pipe|IPC/i.test(text) ||
    text.includes('Python 托管内核未连接')
  ) {
    return '服务正在重连中，请稍候几秒后再试';
  }

  if (/invalid JSON|JSON-RPC|invalid UTF-8|serialize RPC/i.test(text)) {
    return '本地服务通信异常，请稍后重试';
  }

  if (/ECONNREFUSED|ENOTFOUND|Failed to fetch|NetworkError|HTTP\s+\d{3}/i.test(text)) {
    return '网络连接异常，请检查网络后重试';
  }

  if (text.includes('no_secondary_display')) {
    return '当前仅检测到 1 块主屏幕，请连接外接副屏或安装虚拟副屏后再切换';
  }

  if (text.includes('boss_window_not_found')) {
    return '未找到 BOSS 客户端窗口，请先打开或唤起 BOSS 后重试';
  }

  if (text.includes('hosting_run_active')) {
    return '托管运行中，请先暂停后再执行此操作';
  }

  if (text.includes('records_identity_changed')) {
    return '当前登录账号已变化，请刷新页面后重试';
  }

  if (
    text.includes('greeting_receipt_pending') ||
    text.includes('greeting_receipt_unconfirmed') ||
    text.includes('greeting_receipt_identity_unconfirmed')
  ) {
    return '已尝试打招呼，请人工确认是否发出后再继续托管';
  }

  if (text.includes('records_platform_unavailable')) {
    return '当前未登录云端账号，请先登录后重试';
  }

  // Strip stray technical buzzwords if mixed into a Chinese sentence
  const cleaned = text
    .replace(/\bRPC\b/gi, '服务')
    .replace(/\bIPC\b/gi, '本地服务')
    .replace(/\bSidecar\b/gi, '后台服务')
    .replace(/虚拟副屏驱动/g, '虚拟副屏')
    .replace(/已吸附/g, '已跟随 BOSS 窗口')
    .replace(/全屏内嵌固定/g, '已固定');

  // If the remaining message still contains zero Chinese characters, show a safe fallback
  if (!/[\u4e00-\u9fa5]/.test(cleaned)) {
    return '操作暂未完成，请稍后重试';
  }

  return cleaned;
}
