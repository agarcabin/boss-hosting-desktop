import { useElapsedLabel } from './useElapsedLabel';
import { GreetingProgress } from './GreetingProgress';
import { greetingEstimate, replyGreetingBalance } from '../lib/greetingEstimate';
import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  BellOff,
  Monitor,
  Pause,
  Play,
  RotateCcw,
} from 'lucide-react';
import type { ActiveAlert, HostingScheduleStatus, RunStatusResult } from '../types/ipc';
import { ipc, normalizeHealthAlert, normalizeRunStatus } from '../lib/ipc';
import { resolveAlertAfterClearEvent } from '../lib/alertProtocol';
import { describeInterruption, formatPhaseStep } from '../lib/phaseLabel';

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

export type HudStatusTone = 'running' | 'paused' | 'alert' | 'scheduled';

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

export function describeHud(run: RunStatusResult, alert: ActiveAlert | null, schedule?: HostingScheduleStatus | null, noticeSkipped = false) {
  const base = resolveHudStatus(run, alert);
  const title = run.active_job_title?.trim() || '';
  // A cached step can outlive a pause/resume. It is never a source of run state.
  const step = formatPhaseStep(run.current_step);
  const plan = schedule?.enabled ? schedule : null;
  const upcoming = (slot: HostingScheduleStatus['next_slot'], verb: string) =>
    slot ? (slot.is_tomorrow ? '明日 ' : '今日 ') + slot.start_time + ' ' + verb : '';
  const next = upcoming(plan?.next_slot ?? null, '开始');
  const nextGreet = upcoming(plan?.next_greet ?? null, '打招呼');
  const interruption = describeInterruption(run);
  if (base.isCriticalAlert) return { ...base, detail: interruption?.reason || title || '需处理', ticker: alert?.title || '请召回主屏处理异常' };
  if (run.phase === 'paused') {
    const reason = interruption?.reason;
    return { ...base, detail: reason || title || '等待恢复', ticker: reason ? title : '' };
  }
  if (run.phase === 'stopping') return { ...base, detail: title || '正在收尾', ticker: '' };
  if (run.phase === 'running') {
    if (run.hosting_mode === 'reply_only') {
      const followup = run.current_step?.includes('跟进');
      const allDay = plan?.reply_scope === 'all_day' && plan.active;
      return { ...base, label: followup ? '回复跟进中' : allDay ? '全天回复中' : '仅回复中',
        detail: plan?.notice || (run.reply_processing ? '正在回复' : noticeSkipped && !followup ? '会话末尾有系统提示，已跳过'
          : nextGreet || (plan?.active && plan.in_window ? plan.window_label : '等待新消息')),
        ticker: followup ? title : '' };
    }
    const label = run.hosting_mode === 'combined' ? '招呼 + 回复'
      : ['greeting_only', 'greeting'].includes(run.hosting_mode ?? '') ? '打招呼中' : base.label;
    return { ...base, label, detail: title || '正在准备岗位',
      ticker: step.includes('暂停') || step === '待机中' ? '' : step };
  }
  if (plan) {
    const waiting = { ...base, tone: 'scheduled' as const, ticker: '' };
    if (plan.manual_stopped_current) return { ...waiting, label: '已手动停止', detail: next || '等待下个时段' };
    if (plan.blocked_by_anomaly) return { ...waiting, tone: 'alert' as const, label: '定时暂停', detail: '请处理异常' };
    if (plan.notice) return { ...waiting, label: '定时待机', detail: plan.notice };
    if (plan.active) return { ...waiting, label: '准备启动', detail: plan.mode_label || '等待托管' };
    return { ...waiting, label: '定时待机', detail: next || '请添加时段', ticker: plan.next_slot?.mode_label || '' };
  }
  if (interruption?.kind === 'stopped') return { ...base, label: '已终止', detail: interruption.reason, ticker: '' };
  return { ...base, detail: title || '等待开始托管', ticker: '' };
}

export interface HudBarAppProps {
  initialScheduleStatus?: HostingScheduleStatus | null;
  initialExpanded?: boolean;
  initialRunStatus?: RunStatusResult;
  initialAlert?: ActiveAlert | null;
  initialViewportHeight?: number;
  initialBossVisible?: boolean;
}

export function HudBarApp({
  initialScheduleStatus = null,
  initialExpanded = false,
  initialRunStatus,
  initialAlert = null,
  initialViewportHeight,
  initialBossVisible,
}: HudBarAppProps = {}): React.JSX.Element {
  const [runStatus, setRunStatus] = useState<RunStatusResult>(initialRunStatus ?? INITIAL_HUD_RUN);
  const [activeAlert, setActiveAlert] = useState<ActiveAlert | null>(
    initialAlert ?? initialRunStatus?.active_alert ?? null,
  );
  const [schedule, setSchedule] = useState(initialScheduleStatus);
  const [bossVisible, setBossVisible] = useState<boolean | null>(initialBossVisible ?? null);
  const [health, setHealth] = useState(initialRunStatus?.health);
  const [expanded, setExpanded] = useState<boolean>(initialExpanded);
  const [noticeSkipped, setNoticeSkipped] = useState(false);
  useEffect(() => {
    if (!noticeSkipped) return;
    if (runStatus.phase !== 'running' || runStatus.hosting_mode !== 'reply_only') {
      setNoticeSkipped(false);
      return;
    }
    const timer = window.setTimeout(() => setNoticeSkipped(false), 20000);
    return () => window.clearTimeout(timer);
  }, [noticeSkipped, runStatus.phase, runStatus.hosting_mode]);
  const [viewportHeight, setViewportHeight] = useState<number>(() => {
    if (typeof initialViewportHeight === 'number') return initialViewportHeight;
    if (typeof window !== 'undefined' && typeof window.innerHeight === 'number' && window.innerHeight > 0) {
      return window.innerHeight;
    }
    return initialExpanded ? 44 : 7;
  });
  const [busy, setBusy] = useState<string | null>(null);
  const lastPeekedAlertKeyRef = useRef<string | null>(null);
  // Ignore reads started before a newer run event or a completed control action.
  const runRevision = useRef(0);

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

    let windowRevision = 0;
    const refreshWindow = () => {
      const rev = ++windowRevision;
      void ipc.getDockStatus().then(win => {
        if (active && rev === windowRevision) setBossVisible(win.boss_visible);
      }).catch(() => {});
    };
    refreshWindow();
    let readSequence = 0;
    let lastRead = 0;
    const hydrate = async () => {
      const revision = runRevision.current;
      const [runRes, anomalyRes, hudStateRes] = await Promise.allSettled([
        ipc.hudRunStatus(),
        ipc.getAnomalyStatus(),
        ipc.getHudBarState(),
      ]);
      if (!active) return;
      if (runRes.status === 'fulfilled' && lastRead === 0) {
        setHealth(runRes.value.health);
        const norm = normalizeRunStatus(
          runRes.value as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          INITIAL_HUD_RUN,
        );
        if (revision === runRevision.current) {
          setRunStatus(norm);
          if (norm.active_alert) setActiveAlert(norm.active_alert);
        }
      }
      if (revision === runRevision.current && lastRead === 0 && anomalyRes.status === 'fulfilled' && anomalyRes.value.active_alert) {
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
        onBossWindow: (win) => {
          if (active && typeof win.boss_visible === 'boolean') {
            windowRevision++;
            setBossVisible(win.boss_visible);
          }
        },
        onReplyQueue: (q) => {
          if (!active) return;
          if (q.active_candidate_label || q.notice_skipped) setNoticeSkipped(!!q.notice_skipped);
          setRunStatus(prev => prev.hosting_mode === 'reply_only'
            ? { ...prev, reply_processing: !!q.active_candidate_label } : prev);
        },
        onRunState: (st) => {
          if (!active) return;
          runRevision.current++;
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
      const revision = runRevision.current;
      refreshWindow();
      const read = ++readSequence;
      void ipc
        .hudRunStatus()
        .then((st) => {
          if (!active || read <= lastRead) return;
          lastRead = read;
          setHealth(st.health);
          if (revision !== runRevision.current) return;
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

  useEffect(() => {
    let active = true;
    let pending = false;
    const sync = async () => {
      if (pending) return;
      pending = true;
      try {
        const result = await ipc.scheduleConfigGet();
        if (active) setSchedule(result?.status ?? null);
      } catch {
        if (active) setSchedule(null);
      } finally {
        pending = false;
      }
    };
    void sync();
    const timer = window.setInterval(sync, expanded ? 5000 : 15000);
    return () => { active = false; window.clearInterval(timer); };
  }, [expanded, runStatus.phase]);

  const resolved = describeHud(runStatus, activeAlert, schedule, noticeSkipped);
  const { tone: statusTone, label: statusText, detail: jobLabel, isCriticalAlert } = resolved;
  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';
  const progress = isCriticalAlert ? null : isPaused && runStatus.hosting_mode === 'reply_only'
    ? { ...replyGreetingBalance(runStatus), label: '回复已暂停', replyState: 'paused', sweeping: false, duration: '' }
    : greetingEstimate(runStatus);
  const showRemainingOnly = isPaused && progress && progress.left > 0 && !progress.duration;
  const estimate = showRemainingOnly
    ? { ...progress, label: '剩余 ' + progress.left + ' 人' } : progress;
  const phaseText = isRunning && !isCriticalAlert ? '运行中' : statusText;
  const timeHint = !estimate || estimate.replyState === 'paused' ? ''
    : estimate.replyState || showRemainingOnly ? ' · ' + estimate.label
    : ' · 剩余 ' + estimate.left + ' 人 · ' + estimate.label;
  const elapsed = useElapsedLabel(runStatus);
  const showElapsed = isRunning || isPaused;
  const elapsedHint = showElapsed ? ' · 已运行 ' + elapsed : '';
  const progressHint = phaseText + timeHint + elapsedHint;
  const stripHint = [phaseText, statusText !== phaseText ? statusText : '', jobLabel].filter(Boolean).join(' · ') + timeHint + elapsedHint;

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
      runRevision.current++;
      const next = isPaused ? await ipc.runResume() : await ipc.runPause();
      runRevision.current++;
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

  const sendToBackground = !isCriticalAlert && bossVisible === true &&
    !runStatus.background_hidden && !runStatus.on_secondary_display && runStatus.display_target !== 'secondary';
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
      const result = sendToBackground ? await ipc.runSwitchDisplay('background') : await ipc.restoreFromHud();
      if (result.ok === false) void ipc.hudBarAlertPeek(3500).catch(() => {});
      runRevision.current++;
      setRunStatus(prev => normalizeRunStatus({
        display_revision: result.display_revision,
        display_target: result.display_target,
        on_secondary_display: result.on_secondary_display,
        background_hidden: result.background_hidden,
      }, prev));
      if (result.ok !== false && !sendToBackground && runStatus.phase === 'idle' && !schedule?.armed) {
        await ipc.setHudBarVisible(false);
      }
    } catch {
      // Keep the recovery control accessible if the host is reconnecting.
      void ipc.hudBarAlertPeek(3500).catch(() => {});
    } finally {
      setBusy(null);
    }
  };

  const handleClearHudReminders = async () => {
    setBusy('clear_reminders');
    try {
      const revision = runRevision.current;
      const res = await ipc.remindersClearManual('all');
      if (revision !== runRevision.current) return;
      if (res.run_status) {
        runRevision.current++;
        setRunStatus((prev) =>
          normalizeRunStatus(
            res.run_status as unknown as Partial<RunStatusResult> & Record<string, unknown>,
            prev,
          ),
        );
      } else {
        setRunStatus((prev) => ({
          ...prev,
          stats: { ...prev.stats, review: 0, review_unread: 0, takeover: 0, pending_takeover_unread: 0 },
        }));
      }
    } catch {
      // Errors surface via main sidebar
    } finally {
      setBusy(null);
    }
  };

  const reviewUnreadCount = runStatus.stats.review_unread ?? runStatus.stats.review ?? runStatus.stats.takeover;
  const totalManualReminders = reviewUnreadCount + (runStatus.stats.pending_takeover_unread ?? runStatus.stats.pending_takeover ?? 0);
  const rawTickerText = resolved.ticker;
  const normalizedStatusLabel = statusText.trim();
  const normalizedTicker = rawTickerText.trim();
  const showTicker = Boolean(
    normalizedTicker &&
      normalizedTicker !== normalizedStatusLabel &&
      (isCriticalAlert || normalizedTicker !== '待机中'),
  );
  // Native size can arrive before the HUD event and before IPC hydration.
  // The strip must never stretch to fill an already expanded window.
  const isCollapsedRender = viewportHeight > 0 ? viewportHeight <= 24 : !expanded;

  if (isCollapsedRender) {
    return (
      <div
        className={`hud-strip hud-strip--${statusTone}`}
        data-hud-mode="collapsed"
        data-hud-tone={statusTone}
        role="status"
        aria-live="polite"
        aria-label={`${stripHint}（鼠标移入展开悬浮看板）`}
        title={`${stripHint}（移入展开）`}
        onMouseEnter={handlePointerEnter}
        onMouseLeave={handlePointerLeave}
      >
        <span
          className={`hud-strip__status hud-strip__status--${statusTone}`}
          data-testid="hud-strip-status-indicator"
          data-reply={estimate?.replyState}
          data-sweeping={estimate?.sweeping}
          style={estimate ? { width: estimate.percent + '%', minWidth: 0 } : undefined}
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
      <div className="hud-health" title="简历取本轮最近 20 份，回复按本次客户端运行期间的发送请求统计，异常包含未确认和中断">
        {showElapsed && (
          <span className="hud-elapsed" role="timer" aria-live="off" title="本轮托管累计运行时长，不含暂停时间">
            已运行 <b>{elapsed}</b>
          </span>
        )}
        <span>简历均耗 <b>{health?.average == null ? '—' : health.average + ' 秒'}</b></span>
        <span title="本轮相邻两次成功招呼的平均间隔，包含回复、筛选和暂停时间。成功招呼两人后显示。">招呼均耗 <b>{health?.greeting_average == null ? '—' : health.greeting_average + ' 秒'}</b></span>
        <span>回复成功率 <b>{health?.rate == null ? '—' : health.rate + '%'}</b></span>
        <span>待回复 <b>{health?.pending ?? '—'}</b></span>
        <span>异常 <b>{health?.errors ?? '—'}</b></span>
        {health?.stage && runStatus.phase !== 'paused' && !isCriticalAlert && (
          <span className="hud-health-step" data-slow={health.seconds >= 30}>
            {health.seconds >= 30 ? '耗时较长 · ' : ''}{health.stage} {health.seconds} 秒
          </span>
        )}
      </div>
      <div className="hud-capsule__left" title={estimate ? progressHint : undefined}>
        <span
          className={`hud-led hud-led--${statusTone}`} data-reply={estimate?.replyState}
          data-testid="hud-expanded-status-indicator"
        />
        <span className="hud-status-label">{statusText}</span>
        <span className="hud-sep" aria-hidden="true">·</span>
        <span className="hud-job-title" title={isRunning || isPaused ? phaseText + ' · ' + jobLabel : jobLabel}>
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
        <span className="hud-metric hud-metric--contact" title="本次已交换微信或电话的人数（同一人只计一次）"
          aria-label={`本次已交换微信或电话 ${runStatus.stats.contact_exchanged ?? 0} 人`}>
          <span className="hud-metric__k">微</span>
          <strong>{runStatus.stats.contact_exchanged ?? 0}</strong>
        </span>
      </div>

      {estimate && (
        <div className="hud-estimate" title={progressHint}>
          <span>{estimate.label}</span>
          <GreetingProgress estimate={estimate} />
        </div>
      )}
      {!estimate && showTicker && (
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
          title={isCriticalAlert ? '将 BOSS 召回主屏处理异常' : sendToBackground ? '将 BOSS 转入后台运行' : '切回主屏并恢复 BOSS 窗口和侧栏'}
        >
          {isCriticalAlert ? <RotateCcw size={11} /> : <Monitor size={11} />}
          <span>{isCriticalAlert ? '召回主屏处理' : sendToBackground ? '后台运行' : '切回前台'}</span>
        </button>
      </div>
    </div>
  );
}
