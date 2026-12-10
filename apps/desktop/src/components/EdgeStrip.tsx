import React, { useEffect, useRef } from 'react';
import type { HealthLevel, ReplyQueueEvent } from '../types/ipc';

interface EdgeStripProps {
  health: HealthLevel;
  replyQueue: ReplyQueueEvent;
  onExpand: () => void;
}

const HOVER_EXPAND_DELAY_MS = 150;

/**
 * 10px ultra-slim docked companion edge strip:
 * Displays green/amber/red health LED + vertical silence/queue micro-bar.
 * Expands smoothly into the 360px drawer after a 150ms hover debounce or instant click.
 */
export function EdgeStrip({
  health,
  replyQueue,
  onExpand,
}: EdgeStripProps): React.JSX.Element {
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const progressRatio =
    replyQueue.silence_total_sec > 0
      ? Math.max(
          0,
          Math.min(1, replyQueue.silence_remaining_sec / replyQueue.silence_total_sec),
        )
      : replyQueue.pending_count > 0
        ? 0.65
        : 0;

  return (
    <aside
      className="edge-strip"
      role="button"
      tabIndex={0}
      aria-label="展开招呼托管侧边栏"
      title="悬停或点击展开招呼托管侧边栏"
      onMouseEnter={() => {
        if (timerRef.current !== null) {
          window.clearTimeout(timerRef.current);
        }
        timerRef.current = window.setTimeout(() => {
          onExpand();
        }, HOVER_EXPAND_DELAY_MS);
      }}
      onMouseLeave={() => {
        if (timerRef.current !== null) {
          window.clearTimeout(timerRef.current);
          timerRef.current = null;
        }
      }}
      onClick={() => {
        if (timerRef.current !== null) {
          window.clearTimeout(timerRef.current);
          timerRef.current = null;
        }
        onExpand();
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          onExpand();
        }
      }}
    >
      <span className={`strip-led strip-led--${health}`} />
      <div className="strip-meter-track" aria-hidden="true">
        <div
          className="strip-meter-fill"
          style={{ height: `${Math.round(progressRatio * 100)}%` }}
        />
      </div>
      <span className="strip-grip" aria-hidden="true" />
    </aside>
  );
}
