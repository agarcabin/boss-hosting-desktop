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
      return '后台运行切换响应较慢，请确认副屏状态后稍候重试';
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

  if (text.includes('quota_job_mapping_unavailable') && !text.includes('岗位「')) {
    return '招呼次数无法匹配到唯一岗位，请刷新本地岗位并确认云端映射后再启动。';
  }

  const startErrors: Record<string, string> = {
    boss_job_list_changed: '当前在招岗位已变化，请刷新本地岗位，再核对勾选项。',
    boss_account_changed: '岗位记录与当前登录账号不一致，请重新自检后再启动。',
    ambiguous_boss_job_title: '有同名岗位，无法确定托管对象，请核对 BOSS 岗位原名和映射。',
    job_mapping_check_failed: '岗位映射反查失败，请核对本机岗位与云端绑定。',
    cloud_job_binding_required: '勾选的岗位尚未绑定云端岗位，请先完成映射。',
    invalid_greet_target: '请把每个岗位的招呼次数设为 0 到 500 的整数。',
    greeting_target_changed: '本次设置与剩余招呼次数不一致，请刷新本地岗位并重新确认次数。',
    job_quota_reached: '当前岗位的招呼次数已用完，请确认剩余次数。',
    quota_account_unavailable: '无法读取当前账号的招呼次数，请重新登录平台。',
    no_hosting_action_selected: '请勾选回复，或勾选招呼并填写大于 0 的招呼次数。',
    run_already_active: '托管已经启动，请查看运行看板。',
    run_stopping: '上次托管正在终止，结束后可重新启动。',
    cloud_check_required: '请先完成云端岗位同步，再启动托管。',
  };
  if (Object.hasOwn(startErrors, text)) return startErrors[text];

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
    return '打招呼回执未确认，已记录，可稍后核对';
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
