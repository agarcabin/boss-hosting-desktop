import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Monitor,
  Pause,
  Play,
  RotateCcw,
} from 'lucide-react';
import type { ActiveAlert, RunStatusResult } from '../types/ipc';
import { ipc, normalizeHealthAlert, normalizeRunStatus } from '../lib/ipc';
import { resolveAlertAfterClearEvent } from '../lib/alertProtocol';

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

export function HudBarApp(): React.JSX.Element {
  const [runStatus, setRunStatus] = useState<RunStatusResult>(INITIAL_HUD_RUN);
  const [activeAlert, setActiveAlert] = useState<ActiveAlert | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    const hydrate = async () => {
      const [runRes, anomalyRes] = await Promise.allSettled([
        ipc.runStatus(),
        ipc.getAnomalyStatus(),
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
          setRunStatus((prev) =>
            normalizeRunStatus(
              st as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              prev,
            ),
          );
        })
        .catch(() => {});
    }, 3500);

    return () => {
      active = false;
      window.clearInterval(timer);
      unlisten?.();
    };
  }, []);

  const isCriticalAlert = Boolean(
    activeAlert &&
      (activeAlert.severity === 'critical' ||
        activeAlert.code === 'human_verification_required' ||
        activeAlert.code === 'login_expired' ||
        activeAlert.code === 'rate_limited'),
  );
  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';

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

  const statusText = isCriticalAlert
    ? '异常告警'
    : isRunning
      ? '托管中'
      : isPaused
        ? '已暂停'
        : '待机中';

  const statusTone = isCriticalAlert
    ? 'alert'
    : isRunning
      ? 'running'
      : isPaused
        ? 'paused'
        : 'idle';

  const jobLabel = runStatus.active_job_title || '未选定岗位';
  const tickerText = isCriticalAlert
    ? activeAlert?.title || '请召回主屏处理验证'
    : runStatus.current_step || '等待托管指令';

  return (
    <div
      className={`hud-capsule ${isCriticalAlert ? 'hud-capsule--alert' : ''}`}
      role="status"
      aria-live="polite"
    >
      <div className="hud-capsule__left">
        <span className={`hud-led hud-led--${statusTone}`} />
        <span className="hud-status-label">{statusText}</span>
        <span className="hud-sep">·</span>
        <span className="hud-job-title" title={jobLabel}>
          {jobLabel}
        </span>
      </div>

      <div className="hud-capsule__metrics" aria-label="托管实时统计">
        <span className="hud-metric">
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
          <strong>{runStatus.stats.review ?? runStatus.stats.takeover}</strong>
        </span>
      </div>

      <div className="hud-capsule__stage" title={tickerText}>
        {isCriticalAlert && <AlertTriangle size={12} />}
        <span>{tickerText}</span>
      </div>

      <div className="hud-capsule__actions">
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
