export function createRecordPoll<T>(
  read: () => Promise<T>,
  onStart: () => void,
  onResult: (result: T) => void,
  onError: () => void,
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
    } catch {
      if (!stopped) onError();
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
