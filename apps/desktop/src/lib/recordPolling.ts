/** Only these fixed RPC messages can reach the record view. */
export function recordReadFailure(error: unknown): string {
  const code = error instanceof Error ? error.message : error;
  switch (code) {
    case 'records_boss_login_required':
      return 'BOSS 客户端显示登录页。完成登录后，请刷新记录。';
    case 'records_platform_unavailable':
      return '无法确认平台账号，请检查桌面端登录状态后刷新。';
    case 'records_identity_unavailable':
      return '无法确认 BOSS 账号，请检查客户端工作台后刷新。';
    case 'records_identity_changed':
      return '读取期间账号已变化，请刷新以读取当前账号的记录。';
    case 'greeting_records_read_failed':
    case 'reply_records_read_failed':
      return '本地记录读取失败，请刷新重试。';
    case 'RPC `run.greeting_records` timed out after 12s':
    case 'RPC `reply.records.list` timed out after 12s':
      return '等待记录响应超时，请刷新重试。';
    case 'Python 托管内核未连接，请稍候或检查自检状态':
    case 'sidecar transport channel closed':
    case 'sidecar disconnected':
      return '与托管内核的连接已断开，连接恢复后请刷新。';
    default:
      return '读取记录失败，请刷新重试。';
  }
}

export function createRecordPoll<T>(
  read: () => Promise<T>,
  onStart: () => void,
  onResult: (result: T) => void,
  onError: (error: unknown) => void,
  intervalMs: number | null,
) {
  let stopped = false;
  let pending = false;
  let timer: ReturnType<typeof setTimeout> | undefined;

  async function refresh() {
    if (stopped || pending) return;
    clearTimeout(timer);
    pending = true;
    onStart();
    try {
      const result = await read();
      if (stopped) return;
      onResult(result);
      if (intervalMs !== null) timer = setTimeout(() => void refresh(), intervalMs);
    } catch (error) {
      if (!stopped) onError(error);
    } finally {
      pending = false;
    }
  }

  return {
    refresh,
    stop() {
      stopped = true;
      clearTimeout(timer);
    },
  };
}
