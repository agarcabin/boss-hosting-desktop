import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { createRecordPoll, recordReadFailure } from './recordPolling';

export function useRecordPage<T extends { ok: boolean }>(
  read: () => Promise<T>,
  active: boolean,
  runId?: string | null,
) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof createRecordPoll<T>> | null>(null);
  const refresh = useCallback(() => pollRef.current?.refresh(), []);

  useLayoutEffect(() => {
    setData(null);
    setError(null);
    setLoading(false);
    const poll = createRecordPoll(
      async () => {
        const result = await read();
        if (!result.ok) throw new Error('records_read_failed');
        return result;
      },
      () => { setError(null); setLoading(true); },
      (result) => { setData(result); setLoading(false); },
      (reason) => { setData(null); setError(recordReadFailure(reason)); setLoading(false); },
      active ? 5000 : null,
    );
    pollRef.current = poll;
    if (active) void poll.refresh();
    return () => {
      pollRef.current = null;
      poll.stop();
    };
  }, [active, read, runId]);

  return { data, error, loading, refresh };
}
