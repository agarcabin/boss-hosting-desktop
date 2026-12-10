import React, { useEffect, useRef } from 'react';
import type { ActiveAlert, HealthLevel, ReplyQueueEvent } from '../types/ipc';

interface EdgeStripProps {
  health: HealthLevel;
  activeAlert: ActiveAlert | null;
  replyQueue: ReplyQueueEvent;
  onExpand: () => void;
}

const HOVER_EXPAND_DELAY_MS = 150;

/**
 * 10px ultra-slim docked companion edge strip:
 * Displays green/amber/red health LED + vertical silence/queue micro-bar.
 * Enters high-visibility red breathing flash mode with alert badge whenever an
 * unresolved critical alert (e.g. human verification) is active.
 */
export function EdgeStrip({
  health,
  activeAlert,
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

  const hasCriticalAlert =
    activeAlert !== null &&
    (activeAlert.severity === 'critical' ||
      activeAlert.code === 'human_verification_required');

  const tooltip = hasCriticalAlert
    ? `${activeAlert.title}（点击展开处理）`
    : '悬停或点击展开招呼托管侧边栏';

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
      className={`edge-strip ${hasCriticalAlert ? 'edge-strip--critical' : ''}`}
      role="button"
      tabIndex={0}
      aria-label={tooltip}
      title={tooltip}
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
      <span
        className={`strip-led strip-led--${hasCriticalAlert ? 'critical' : health}`}
      />
      {hasCriticalAlert && (
        <span className="strip-alert-badge" aria-hidden="true">
          !
        </span>
      )}
      <div
        className={`strip-meter-track ${hasCriticalAlert ? 'strip-meter-track--critical' : ''}`}
        aria-hidden="true"
      >
        <div
          className={`strip-meter-fill ${hasCriticalAlert ? 'strip-meter-fill--critical' : ''}`}
          style={{
            height: `${hasCriticalAlert ? 100 : Math.round(progressRatio * 100)}%`,
          }}
        />
      </div>
      <span className="strip-grip" aria-hidden="true" />
    </aside>
  );
}
