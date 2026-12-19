import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  BellOff,
  Monitor,
  Pause,
  Play,
  RotateCcw,
} from 'lucide-react';
import type { ActiveAlert, RunStatusResult } from '../types/ipc';
import { ipc, normalizeHealthAlert, normalizeRunStatus } from '../lib/ipc';
import { resolveAlertAfterClearEvent } from '../lib/alertProtocol';
import { formatPhaseStep } from '../lib/phaseLabel';

const INITIAL_HUD_RUN: RunStatusResult = {
  phase: 'idle',
  active_job_id: null,
  active_job_title: null,
  target_count: 25,
  completed_count: 0,
  current_step: '待机中',
  on_secondary_display: false,
  stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0, skipped: 0, review: 0 },
};

export type HudStatusTone = 'running' | 'paused' | 'alert';

export interface HudResolvedStatus {
  tone: HudStatusTone;
  label: string;
  isCriticalAlert: boolean;
}

const ALERT_CODES = new Set([
  'human_verification_required',
  'login_expired',
  'rate_limited',
  'boss_app_error',
  'window_lost',
  'captcha',
  'frozen',
]);

/**
 * Resolve the unified 3-color status tone for both the collapsed top-edge thin strip
 * and the expanded HUD capsule:
 * - green (`running`): active hosting run
 * - yellow (`paused`): paused or idle/waiting
 * - red (`alert`): critical/error/frozen/captcha alert or error phase
 */
export function resolveHudStatus(
  runStatus: Pick<RunStatusResult, 'phase'>,
  activeAlert: ActiveAlert | null,
): HudResolvedStatus {
  const phase = String(runStatus.phase || 'idle').toLowerCase();
  const hasSevereAlert = Boolean(
    activeAlert &&
      (activeAlert.severity === 'critical' ||
        activeAlert.severity === 'error' ||
        activeAlert.requires_manual_resume ||
        ALERT_CODES.has(String(activeAlert.code || '').toLowerCase())),
  );
  const isPhaseAlert = phase === 'error' || phase === 'frozen' || phase === 'captcha';

  if (hasSevereAlert || isPhaseAlert) {
    return {
      tone: 'alert',
      label: hasSevereAlert ? '异常告警' : '运行异常',
      isCriticalAlert: true,
    };
  }
  if (phase === 'running') {
    return {
      tone: 'running',
      label: '托管中',
      isCriticalAlert: false,
    };
  }
  if (phase === 'paused') {
    return {
      tone: 'paused',
      label: '已暂停',
      isCriticalAlert: false,
    };
  }
  return {
    tone: 'paused',
    label: phase === 'stopping' ? '停止中' : '待机中',
    isCriticalAlert: false,
  };
}

export interface HudBarAppProps {
  initialExpanded?: boolean;
  initialRunStatus?: RunStatusResult;
  initialAlert?: ActiveAlert | null;
  initialViewportHeight?: number;
}

export function HudBarApp({
  initialExpanded = false,
  initialRunStatus,
  initialAlert = null,
  initialViewportHeight,
}: HudBarAppProps = {}): React.JSX.Element {
  const [runStatus, setRunStatus] = useState<RunStatusResult>(initialRunStatus ?? INITIAL_HUD_RUN);
  const [activeAlert, setActiveAlert] = useState<ActiveAlert | null>(
    initialAlert ?? initialRunStatus?.active_alert ?? null,
  );
  const [expanded, setExpanded] = useState<boolean>(initialExpanded);
  const [viewportHeight, setViewportHeight] = useState<number>(() => {
    if (typeof initialViewportHeight === 'number') return initialViewportHeight;
    if (typeof window !== 'undefined' && typeof window.innerHeight === 'number' && window.innerHeight > 0) {
      return window.innerHeight;
    }
    return initialExpanded ? 44 : 7;
  });
  const [busy, setBusy] = useState<string | null>(null);
  const lastPeekedAlertKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const syncViewport = () => {
      if (typeof window.innerHeight === 'number' && window.innerHeight > 0) {
        setViewportHeight(window.innerHeight);
      }
    };
    syncViewport();
    window.addEventListener('resize', syncViewport);
    return () => {
      window.removeEventListener('resize', syncViewport);
    };
  }, []);

  useEffect(() => {
    let active = true;

    const hydrate = async () => {
      const [runRes, anomalyRes, hudStateRes] = await Promise.allSettled([
        ipc.runStatus(),
        ipc.getAnomalyStatus(),
        ipc.getHudBarState(),
      ]);
      if (!active) return;
      if (runRes.status === 'fulfilled') {
        const norm = normalizeRunStatus(
          runRes.value as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          INITIAL_HUD_RUN,
        );
        setRunStatus(norm);
        if (norm.active_alert) setActiveAlert(norm.active_alert);
      }
      if (anomalyRes.status === 'fulfilled' && anomalyRes.value.active_alert) {
        setActiveAlert(normalizeHealthAlert(anomalyRes.value.active_alert));
      }
      if (hudStateRes.status === 'fulfilled' && typeof hudStateRes.value?.expanded === 'boolean') {
        setExpanded(hudStateRes.value.expanded);
      }
    };

    void hydrate();

    let unlisten: (() => void) | undefined;
    void ipc
      .subscribeEvents({
        onRunState: (st) => {
          if (!active) return;
          setRunStatus((prev) => {
            const norm = normalizeRunStatus(
              st as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              prev,
            );
            if (norm.active_alert) {
              setActiveAlert(norm.active_alert);
            } else if (norm.active_alert === null && norm.phase === 'running') {
              setActiveAlert(null);
            }
            return norm;
          });
        },
        onHealthAlert: (raw) => {
          if (!active) return;
          const obj = raw as unknown as Record<string, unknown>;
          if (obj && obj.cleared === true) {
            setActiveAlert((prev) => resolveAlertAfterClearEvent(prev, obj).nextAlert);
            return;
          }
          setActiveAlert(normalizeHealthAlert(raw));
        },
        onHudState: (payload) => {
          if (!active || !payload) return;
          if (typeof payload.expanded === 'boolean') {
            setExpanded(payload.expanded);
          } else if (!payload.visible) {
            setExpanded(false);
          }
        },
      })
      .then((fn) => {
        unlisten = fn;
      });

    // Periodic lightweight sync in case HUD opened mid-run
    const timer = window.setInterval(() => {
      void ipc
        .runStatus()
        .then((st) => {
          if (!active) return;
          setRunStatus((prev) => {
            const norm = normalizeRunStatus(
              st as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              prev,
            );
            if (norm.active_alert) {
              setActiveAlert(norm.active_alert);
            } else if (norm.active_alert === null && norm.phase === 'running') {
              setActiveAlert(null);
            }
            return norm;
          });
        })
        .catch(() => {});
    }, 3500);

    return () => {
      active = false;
      window.clearInterval(timer);
      unlisten?.();
    };
  }, []);

  const resolved = resolveHudStatus(runStatus, activeAlert);
  const { tone: statusTone, label: statusText, isCriticalAlert } = resolved;
  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';

  // Trigger a brief non-blocking peek expansion once per distinct critical red alert,
  // after which Rust automatically re-collapses to the top-edge hairline strip.
  useEffect(() => {
    if (!isCriticalAlert) {
      lastPeekedAlertKeyRef.current = null;
      return;
    }
    const alertKey = activeAlert
      ? `${activeAlert.code}:${activeAlert.detected_at || activeAlert.title || ''}`
      : `phase:${runStatus.phase}`;
    if (lastPeekedAlertKeyRef.current === alertKey) return;
    lastPeekedAlertKeyRef.current = alertKey;
    void ipc.hudBarAlertPeek().catch(() => {});
  }, [isCriticalAlert, activeAlert, runStatus.phase]);

  const handlePointerEnter = () => {
    void ipc
      .hudBarPointerEnter()
      .then((st) => {
        if (typeof st?.expanded === 'boolean') {
          setExpanded(st.expanded);
        }
      })
      .catch(() => {
        setExpanded(true);
      });
  };

  const handlePointerLeave = () => {
    void ipc.hudBarPointerLeave().catch(() => {});
  };

  const handleTogglePause = async () => {
    setBusy('pause');
    try {
      const next = isPaused ? await ipc.runResume() : await ipc.runPause();
      setRunStatus((prev) =>
        normalizeRunStatus(
          next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          prev,
        ),
      );
    } catch {
      // Errors surface via health_alert / main sidebar
    } finally {
      setBusy(null);
    }
  };

  const handleRestorePrimary = async () => {
    setBusy('restore');
    try {
      if (isCriticalAlert) {
        try {
          await ipc.recallBoss();
        } catch {
          // Fall through to restoreFromHud
        }
      }
      await ipc.restoreFromHud();
    } catch {
      await ipc.setHudBarVisible(false);
    } finally {
      setBusy(null);
    }
  };

  const handleClearHudReminders = async () => {
    setBusy('clear_reminders');
    try {
      const res = await ipc.remindersClearManual('all');
      if (res.run_status) {
        setRunStatus((prev) =>
          normalizeRunStatus(
            res.run_status as unknown as Partial<RunStatusResult> & Record<string, unknown>,
            prev,
          ),
        );
      } else {
        setRunStatus((prev) => ({
          ...prev,
          stats: { ...prev.stats, review: 0, review_unread: 0, takeover: 0, pending_takeover: 0 },
        }));
      }
    } catch {
      // Errors surface via main sidebar
    } finally {
      setBusy(null);
    }
  };

  const reviewUnreadCount = runStatus.stats.review_unread ?? runStatus.stats.review ?? runStatus.stats.takeover;
  const totalManualReminders = reviewUnreadCount + (runStatus.stats.pending_takeover ?? 0);
  const jobLabel = (runStatus.active_job_title || '').trim() || '未选定岗位';
  const rawTickerText = isCriticalAlert
    ? activeAlert?.title || '请召回主屏处理异常'
    : formatPhaseStep(runStatus.current_step, runStatus.pause_reason);
  const normalizedStatusLabel = statusText.trim();
  const normalizedTicker = rawTickerText.trim();
  const showTicker = Boolean(
    normalizedTicker &&
      normalizedTicker !== normalizedStatusLabel &&
      (isCriticalAlert || normalizedTicker !== '待机中'),
  );
  const isCollapsedRender = !expanded || (viewportHeight > 0 && viewportHeight <= 24);

  if (isCollapsedRender) {
    return (
      <div
        className={`hud-strip hud-strip--${statusTone}`}
        data-hud-mode="collapsed"
        data-hud-tone={statusTone}
        role="status"
        aria-live="polite"
        aria-label={`${statusText} · ${jobLabel}（鼠标移入展开悬浮看板）`}
        title={`${statusText} · ${jobLabel}（移入展开）`}
        onMouseEnter={handlePointerEnter}
        onMouseLeave={handlePointerLeave}
      >
        <span
          className={`hud-strip__status hud-strip__status--${statusTone}`}
          data-testid="hud-strip-status-indicator"
          aria-hidden="true"
        />
        <span className="hud-strip__body" aria-hidden="true">
          <span className="hud-strip__notch" />
        </span>
      </div>
    );
  }

  return (
    <div
      className={`hud-capsule ${isCriticalAlert ? 'hud-capsule--alert' : ''}`}
      data-hud-mode="expanded"
      data-hud-tone={statusTone}
      role="status"
      aria-live="polite"
      onMouseEnter={handlePointerEnter}
      onMouseLeave={handlePointerLeave}
    >
      <div className="hud-capsule__left">
        <span
          className={`hud-led hud-led--${statusTone}`}
          data-testid="hud-expanded-status-indicator"
        />
        <span className="hud-status-label">{statusText}</span>
        <span className="hud-sep" aria-hidden="true">·</span>
        <span className="hud-job-title" title={jobLabel}>
          {jobLabel}
        </span>
      </div>

      <div className="hud-capsule__metrics" aria-label="托管实时统计">
        <span className="hud-metric" title="消耗查看次数" aria-label={`消耗查看次数 ${runStatus.stats.viewed} 次`}>
          <span className="hud-metric__k">查</span>
          <strong>{runStatus.stats.viewed}</strong>
        </span>
        <span className="hud-metric hud-metric--greet">
          <span className="hud-metric__k">招</span>
          <strong>{runStatus.stats.greeted}</strong>
        </span>
        <span className="hud-metric">
          <span className="hud-metric__k">回</span>
          <strong>{runStatus.stats.replied}</strong>
        </span>
        <span className="hud-metric hud-metric--review">
          <span className="hud-metric__k">人</span>
          <strong>{reviewUnreadCount}</strong>
        </span>
      </div>

      {showTicker && (
        <div className="hud-capsule__stage" title={normalizedTicker}>
          {isCriticalAlert && <AlertTriangle size={12} />}
          <span>{normalizedTicker}</span>
        </div>
      )}

      <div className="hud-capsule__actions">
        {totalManualReminders > 0 && !isCriticalAlert && (
          <button
            type="button"
            className="hud-btn hud-btn--ghost"
            data-testid="hud-clear-reminders-btn"
            disabled={busy !== null}
            onClick={() => void handleClearHudReminders()}
            title="清空全部转人工与待接管提醒"
          >
            <BellOff size={11} />
            <span>清空提醒</span>
          </button>
        )}
        {(isRunning || isPaused) && !isCriticalAlert && (
          <button
            type="button"
            className="hud-btn hud-btn--ghost"
            disabled={busy !== null}
            onClick={() => void handleTogglePause()}
            title={isPaused ? '继续托管' : '暂停托管'}
          >
            {isPaused ? <Play size={11} /> : <Pause size={11} />}
            <span>{isPaused ? '继续' : '暂停'}</span>
          </button>
        )}
        <button
          type="button"
          className={`hud-btn ${isCriticalAlert ? 'hud-btn--alert' : 'hud-btn--primary'}`}
          disabled={busy !== null}
          onClick={() => void handleRestorePrimary()}
          title={isCriticalAlert ? '将 BOSS 召回主屏处理异常' : '切回主屏并恢复侧栏'}
        >
          {isCriticalAlert ? <RotateCcw size={11} /> : <Monitor size={11} />}
          <span>{isCriticalAlert ? '召回主屏处理' : '切回主屏'}</span>
        </button>
      </div>
    </div>
  );
}
