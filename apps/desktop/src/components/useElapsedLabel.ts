import { useEffect, useState } from 'react';
import type { RunStatusResult } from '../types/ipc';

// The engine counts active time. Advance between samples without counting paused time.
export function useElapsedLabel(run: RunStatusResult): string {
  const { phase, run_id, active_seconds } = run;
  const seconds = Math.max(0, Math.floor(active_seconds ?? 0));
  const [tick, setTick] = useState({ run_id, seconds, extra: 0 });
  useEffect(() => {
    if (phase !== 'running') return;
    const receivedAt = performance.now();
    setTick({ run_id, seconds, extra: 0 });
    const timer = window.setInterval(() => {
      const extra = Math.floor((performance.now() - receivedAt) / 1000);
      setTick({ run_id, seconds, extra });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [phase, run_id, seconds]);

  const extra = phase === 'running' && tick.run_id === run_id && tick.seconds === seconds ? tick.extra : 0;
  const total = phase === 'running' || phase === 'paused' ? seconds + extra : 0;
  const hours = Math.floor(total / 3600);
  const mm = String(Math.floor(total / 60) % 60).padStart(2, '0');
  const ss = String(total % 60).padStart(2, '0');
  return (hours ? hours + ':' : '') + mm + ':' + ss;
}
