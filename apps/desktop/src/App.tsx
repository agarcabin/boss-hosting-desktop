import { mergeKnowledgeStatus } from './lib/knowledgeStatus';
import { StartupSession, type LoginStart, type StartupData } from './lib/startupCheck';
import { resetTour } from './components/HostingTour';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ChevronLeft,
  Hand,
  MessageSquareText,
  Pin,
  PinOff,
  Settings,
} from 'lucide-react';
import type {
  ActiveAlert,
  AppConfigResult,
  BossPublishedJob,
  BossPublishedJobsResult,
  BossWindowEvent,
  ClearManualReminderScope,
  DailyMappingResult,
  DockMode,
  HealthLevel,
  HostInfo,
  JobSummary,
  PlatformStatusResult,
  ReplyQueueEvent,
  RunStatusResult,
  SelectorCatalogResult,
  UpdateCheckResult,
} from './types/ipc';
import {
  DEFAULT_PLATFORM_BASE_URL,
  ipc,
  isTauriRuntime,
  normalizeHealthAlert,
  normalizeRunStatus,
} from './lib/ipc';
import { resolveAlertAfterClearEvent } from './lib/alertProtocol';
import {
  isDockPinnedState,
  normalizeBossWindowEvent,
  shouldAutoCollapseOnPointerLeave,
  syncDockPinnedStorage,
} from './lib/dockSync';
import { EdgeStrip } from './components/EdgeStrip';
import { AnomalyAlertBanner, type AlertBusyAction } from './components/AnomalyAlertBanner';
import { OnboardingBanner } from './components/OnboardingBanner';
import { PlatformAuthGate } from './components/PlatformAuthGate';
import { waitForBossWindow } from './components/waitForBossWindow';
import { HostingTab } from './components/HostingTab';
import { GreetingTab, type GreetingView } from './components/GreetingTab';
import { ReplyTab } from './components/ReplyTab';
import { SettingsTab } from './components/SettingsTab';
import { createLogFeed } from './lib/logFeed';
import {
  ErrorReportModal,
  buildErrorReportPrefillFromToast,
  type ErrorReportPrefill,
} from './components/ErrorReportModal';
import { formatFriendlyError } from './lib/friendlyError';
import { WindowLostNotificationTracker } from './lib/windowLostNotify';

type TabKey = 'hosting' | 'greeting' | 'reply' | 'settings';

interface ToastMessage {
  id: number;
  level: 'info' | 'warn' | 'error';
  text: string;
  rawDetail: string;
}

const DEFAULT_BOSS_WINDOW: BossWindowEvent = {
  attached: false,
  hwnd: 0,
  pid: 0,
  title: '',
  mode: 'docked_drawer',
  folded_inward: false,
  is_zoomed: false,
  is_foreground: false,
  dpi_scale: 1,
  boss_running: false,
  boss_visible: false,
  focus_input_mode: false,
  is_pinned: false,
  is_fullscreen_embedded: false,
  dock_side: 'right_external',
};

const AUTO_COLLAPSE_LEAVE_DELAY_MS = 350;

const DEFAULT_RUN_STATUS: RunStatusResult = {
  phase: 'idle',
  active_job_id: null,
  active_job_title: null,
  target_count: 25,
  completed_count: 0,
  current_step: '待机中',
  on_secondary_display: false,
  stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
};

const DEFAULT_CONFIG: AppConfigResult = {
  configured: false,
  llm: {
    provider_preset: 'deepseek',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-flash',
    api_key_masked: '',
    api_key_set: false,
  },
  rag: {
    base_url: '',
    username: '',
    api_key_masked: '',
    api_key_set: false,
  },
  behavior: {
    human_mouse_trajectory: true,
    user_input_avoidance: true,
    boss_window_lost_check_enabled: true,
    auto_start_tray: false,
    check_beta_updates: false,
  },
};

const DEFAULT_REPLY_QUEUE: ReplyQueueEvent = {
  pending_count: 0,
  silence_remaining_sec: 0,
  silence_total_sec: 30,
  active_candidate_label: null,
};

const DEFAULT_PLATFORM_STATUS: PlatformStatusResult = {
  authenticated: false,
  is_guest: false,
  offline_mode: false,
  base_url: DEFAULT_PLATFORM_BASE_URL,
  default_base_url: DEFAULT_PLATFORM_BASE_URL,
  using_default_base_url: true,
  base_url_masked: '',
  token_masked: '',
  user: null,
  ai_profile: null,
  cloud_ai_ready: false,
  rag_profile: null,
  cloud_rag_ready: false,
  active_mapping: null,
  active_wordbook: null,
  pending_queue_size: 0,
};

export function App(): React.JSX.Element {
  const [mappingRequest, setMappingRequest] = useState<{ account: string; title: string; serial: number } | null>(null);
  const [issueRevision, setIssueRevision] = useState(0);
  const refreshIssues = useCallback(() => setIssueRevision(n => n + 1), []);
  const [activeTab, setActiveTab] = useState<TabKey>('hosting');
  const [greetingView, setGreetingView] = useState<{ account: string; view: GreetingView } | null>(null);
  const [hudVisible, setHudVisible] = useState<boolean>(false);
  const [bossWindow, setBossWindow] = useState<BossWindowEvent>(DEFAULT_BOSS_WINDOW);
  const [hostInfo, setHostInfo] = useState<HostInfo | null>(null);
  const [config, setConfig] = useState<AppConfigResult>(DEFAULT_CONFIG);
  const [platformStatus, setPlatformStatus] = useState<PlatformStatusResult>(
    DEFAULT_PLATFORM_STATUS,
  );
  const [platformHydrated, setPlatformHydrated] = useState<boolean>(false);
  const [platformStatusReady, setPlatformStatusReady] = useState<boolean>(false);
  const [showAuthGateOverride, setShowAuthGateOverride] = useState<boolean>(false);
  const [selectorCatalog, setSelectorCatalog] = useState<SelectorCatalogResult | null>(null);
  const [publishedJobs, setPublishedJobs] = useState<BossPublishedJob[]>([]);
  const [publishedJobsMeta, setPublishedJobsMeta] = useState<Omit<
    BossPublishedJobsResult,
    'jobs'
  > | null>(null);
  const [runStatus, setRunStatus] = useState<RunStatusResult>(DEFAULT_RUN_STATUS);
  const runRevision = useRef(0);
  const applyRunStatus = useCallback((next: RunStatusResult) => {
    runRevision.current++;
    setRunStatus(prev => normalizeRunStatus({ ...next }, prev));
  }, []);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string>('');
  const [replyQueue, setReplyQueue] = useState<ReplyQueueEvent>(DEFAULT_REPLY_QUEUE);
  const [recordAccess, setRecordAccess] = useState<{ platform: string; account: string; takeoverCount: number }>();
  const [logFeed] = useState(createLogFeed);
  const [activeAlert, setActiveAlert] = useState<ActiveAlert | null>(null);
  const [alertBusyAction, setAlertBusyAction] = useState<AlertBusyAction>(null);
  const [resumeRejectedMessage, setResumeRejectedMessage] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const [updateState, setUpdateState] = useState<UpdateCheckResult | null>(null);
  const [errorReportsPending, setErrorReportsPending] = useState<number>(0);
  const [errorModalOpen, setErrorModalOpen] = useState<boolean>(false);
  const [errorModalPrefill, setErrorModalPrefill] = useState<ErrorReportPrefill | null>(null);
  const leaveCollapseTimerRef = useRef<number | null>(null);
  const lastStandaloneSyncRef = useRef<boolean | null>(null);
  const lastGlobalErrTsRef = useRef<number>(0);
  const activeAlertCodeRef = useRef<string | null>(null);
  const windowLostCheckEnabledRef = useRef<boolean>(true);
  const lastNotifiedUpdateVersionRef = useRef<string>('');
  const windowLostTrackerRef = useRef<WindowLostNotificationTracker>(
    new WindowLostNotificationTracker(),
  );

  useEffect(() => {
    windowLostCheckEnabledRef.current = config.behavior.boss_window_lost_check_enabled ?? true;
  }, [config.behavior.boss_window_lost_check_enabled]);

  const handleConfigUpdated = useCallback((next: AppConfigResult) => {
    setConfig(next);
    const enabled = next.behavior.boss_window_lost_check_enabled ?? true;
    windowLostCheckEnabledRef.current = enabled;
    if (!enabled) {
      setActiveAlert((prev) => {
        if (prev?.code === 'window_lost') {
          setResumeRejectedMessage(null);
          return null;
        }
        return prev;
      });
      void ipc.clearSystemAlertState('window_lost').catch(() => {});
    }
  }, []);

  useEffect(() => {
    activeAlertCodeRef.current = activeAlert?.code ?? null;
    const { notify: winLostPayload, cleared } = windowLostTrackerRef.current.observe(activeAlert);
    if (winLostPayload) {
      void ipc.notifySystemAlert(winLostPayload).catch(() => {});
    } else if (cleared) {
      void ipc.clearSystemAlertState('window_lost').catch(() => {});
    }
  }, [activeAlert]);

  const clearLeaveCollapseTimer = useCallback(() => {
    if (leaveCollapseTimerRef.current !== null) {
      window.clearTimeout(leaveCollapseTimerRef.current);
      leaveCollapseTimerRef.current = null;
    }
  }, []);

  useEffect(() => clearLeaveCollapseTimer, [clearLeaveCollapseTimer]);

  const applyBossWindowEvent = useCallback(
    (rawEv: BossWindowEvent) => {
      const normalized = normalizeBossWindowEvent(rawEv);
      if (isDockPinnedState(normalized) || normalized.mode !== 'docked_drawer') {
        clearLeaveCollapseTimer();
      }
      if (typeof window !== 'undefined') {
        syncDockPinnedStorage(window.localStorage, normalized);
      }
      setBossWindow(normalized);
    },
    [clearLeaveCollapseTimer],
  );

  const notify = useCallback((rawText: string, level: 'info' | 'warn' | 'error' = 'info') => {
    const id = Date.now();
    const displayText = level === 'info' ? rawText : formatFriendlyError(rawText);
    setToast({ id, level, text: displayText, rawDetail: rawText });
    window.setTimeout(() => {
      setToast((prev) => (prev && prev.id === id ? null : prev));
    }, level === 'error' ? 6000 : 4200);
  }, []);

  // Session scope survives a remount when the native BOSS account changes.
  const startupSelfCheckStarted = useRef(false);
  const [startupSession] = useState(() => new StartupSession());
  const startupUpdateStarted = useRef(false);
  useEffect(() => {
    if (!isTauriRuntime() || !hostInfo?.sidecar_connected || startupUpdateStarted.current) return;
    startupUpdateStarted.current = true;
    void ipc.updaterCheck({ check_beta_updates: false, auto_download: false }).then(async (info) => {
      if (!info.ok || !info.has_update || info.target_channel !== 'stable') return;
      setUpdateState(info);
      if (lastNotifiedUpdateVersionRef.current !== info.latest_version) {
        lastNotifiedUpdateVersionRef.current = info.latest_version;
        await ipc.showUpdateWindow();
      }
    }).catch(() => notify('更新服务暂不可用，可在设置中重试', 'warn'));
  }, [hostInfo?.sidecar_connected, notify]);

  const openErrorReport = useCallback((prefill?: ErrorReportPrefill) => {
    setErrorModalPrefill(prefill ?? null);
    setErrorModalOpen(true);
  }, []);

  // Global uncaught error & unhandled rejection capture -> sanitized automatic error report.
  useEffect(() => {
    const reportWindowError = (title: string, message: string, stack: string) => {
      const now = Date.now();
      if (now - lastGlobalErrTsRef.current < 15000) return;
      lastGlobalErrTsRef.current = now;
      void ipc
        .errorReportSubmit({
          trigger_stage: 'startup',
          error_type: 'crash',
          severity: 'error',
          title: title.slice(0, 200),
          message,
          stack_trace: stack,
          manual: false,
        })
        .then((res) => setErrorReportsPending(res.pending_count))
        .catch(() => {
          // Avoid recursive error loops if sidecar is disconnected.
        });
    };

    const onError = (event: ErrorEvent) => {
      const msg = event.message || String(event.error || 'Window error');
      const stack = event.error instanceof Error ? event.error.stack || '' : '';
      reportWindowError(`前端未捕获异常：${msg}`, msg, stack);
    };
    const onRejection = (event: PromiseRejectionEvent) => {
      const reason = event.reason;
      const msg = reason instanceof Error ? reason.message : String(reason || 'Unhandled rejection');
      const stack = reason instanceof Error ? reason.stack || '' : '';
      reportWindowError(`前端未处理 Promise 异常：${msg}`, msg, stack);
    };
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);
    return () => {
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    };
  }, []);

  // Hydrate initial state from Tauri host + Python sidecar RPC.
  useEffect(() => {
    let active = true;
    const bootstrap = async () => {
      const [dockRes, infoRes, hudRes] = await Promise.allSettled([
        ipc.getDockStatus(),
        ipc.getHostInfo(),
        ipc.getHudBarVisible(),
      ]);
      if (!active) return;
      if (dockRes.status === 'fulfilled') {
        applyBossWindowEvent(dockRes.value);
      }
      if (hudRes.status === 'fulfilled') {
        setHudVisible(Boolean(hudRes.value));
      }
      if (infoRes.status === 'fulfilled') {
        setHostInfo(infoRes.value);
        if (infoRes.value.legacy_conflicts.length > 0) {
          setActiveAlert((prev) =>
            prev && (prev.severity === 'critical' || prev.requires_manual_resume)
              ? prev
              : normalizeHealthAlert({
                  level: 'warning',
                  code: 'legacy_instance_conflict',
                  title: '检测到旧版托管进程冲突',
                  message: `检测到旧版托管进程（${infoRes.value.legacy_conflicts.join(', ')}），请先退出旧版后再托管`,
                  requires_manual_resume: false,
                }),
          );
        }
      }

      // The host starts Python asynchronously. Its named pipe may still be
      // authenticating when the webview mounts on a cold launch.
      if (infoRes.status === 'fulfilled' && !infoRes.value.sidecar_connected) {
        const deadline = Date.now() + 30000;
        while (active && Date.now() < deadline) {
          await new Promise((resolve) => window.setTimeout(resolve, 250));
          if (!active) return;
          const host = await ipc.getHostInfo().catch(() => null);
          if (host?.sidecar_connected) {
            setHostInfo(host);
            break;
          }
        }
      }
      if (!active) return;
      const platPromise = ipc.platformStatus().catch(() => null);
      const statusRevision = runRevision.current;
      const otherPromises = Promise.allSettled([
        ipc.jobsList(),
        ipc.runStatus(),
        ipc.getAnomalyStatus(),
        ipc.logsRecent(60),
        ipc.errorReportStatus(),
        ipc.updaterStatus(),
      ]);

      let resolvedPlat = await platPromise;
      if (!active) return;
      if (!resolvedPlat) {
        // Show the login window even if the sidecar exceeds the startup wait.
        setPlatformHydrated(true);
        void ipc.showMainWindow().catch(() => {});
        while (active && !resolvedPlat) {
          await new Promise((resolve) => window.setTimeout(resolve, 1000));
          if (!active) return;
          resolvedPlat = await ipc.platformStatus().catch(() => null);
        }
      }
      if (!active || !resolvedPlat) return;
      setPlatformStatus(resolvedPlat);
      setPlatformStatusReady(true);
      setPlatformHydrated(true);

      const [
        jobsRes,
        statusRes,
        anomalyRes,
        logRes,
        errStatRes,
        updStatRes,
      ] = await otherPromises;
      if (!active) return;
      if (errStatRes.status === 'fulfilled') {
        setErrorReportsPending(errStatRes.value.pending_count || 0);
      }
      if (updStatRes.status === 'fulfilled') {
        const prepared = updStatRes.value.prepared_update ?? updStatRes.value.last_check;
        if (prepared) setUpdateState(prepared);
      }
      if (jobsRes.status === 'fulfilled') {
        setJobs(jobsRes.value);
        if (jobsRes.value.length > 0) {
          setSelectedJobId((prev) => prev || jobsRes.value[0].id);
        }
      }
      let hydratedAlert: ActiveAlert | null = null;
      if (statusRes.status === 'fulfilled' && statusRevision === runRevision.current) {
        const normalized = normalizeRunStatus(
          statusRes.value as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          DEFAULT_RUN_STATUS,
        );
        setRunStatus(prev => normalizeRunStatus({ ...normalized }, prev));
        if (normalized.active_alert) {
          hydratedAlert = normalized.active_alert;
        }
      }
      if (anomalyRes.status === 'fulfilled' && anomalyRes.value.active_alert) {
        hydratedAlert = normalizeHealthAlert(anomalyRes.value.active_alert);
      }
      if (hydratedAlert && (!hydratedAlert.acknowledged || hydratedAlert.requires_manual_resume)) {
        setActiveAlert(hydratedAlert);
      }
      if (logRes.status === 'fulfilled') logFeed.seed(logRes.value);
    };

    void bootstrap();

    let unlisten: (() => void) | undefined;
    void ipc
      .subscribeEvents({
        onBossWindow: (ev) => {
          if (
            active &&
            ev &&
            typeof ev === 'object' &&
            typeof ev.attached === 'boolean' &&
            typeof ev.mode === 'string'
          ) {
            applyBossWindowEvent(ev);
            if (ev.attached && ev.boss_visible && activeAlertCodeRef.current === 'window_lost') {
              void ipc
                .getAnomalyStatus({ inspect: true, clear_if_resolved: true })
                .then((st) => {
                  if (!active) return;
                  if (!st.active_alert) {
                    setActiveAlert(null);
                    setResumeRejectedMessage(null);
                  }
                })
                .catch(() => {
                  // Ignore transient check errors.
                });
            }
          }
        },
        onRunState: (st) => {
          if (!active) return;
          if (st.phase || st.state) runRevision.current++;
          setRunStatus((prev) => {
            const normalized = normalizeRunStatus(
              st as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              prev,
            );
            if (normalized.active_alert) {
              setActiveAlert(normalized.active_alert);
            } else if (normalized.active_alert === null && normalized.phase === 'running') {
              setActiveAlert(null);
              setResumeRejectedMessage(null);
            }
            return normalized;
          });
        },
        onReplyQueue: (q) => {
          if (!active) return;
          setReplyQueue(q);
          setRunStatus(prev => prev.hosting_mode === 'reply_only'
            ? { ...prev, reply_processing: !!q.active_candidate_label } : prev);
        },
        onLog: (entry) => {
          if (active) {
            logFeed.append(entry);
            if (/简历关闭重试未成功|沟通简历或当前候选人未确认/.test(entry.message)) {
              notify(entry.message.split(' skip_issue=')[0], 'warn');
            }
            if (entry.stage === 'platform' && entry.message.includes('session_invalid')) {
              void ipc.platformStatus().then((status) => {
                if (!active || status.authenticated) return;
                startupSession.reset();
                setSelectorCatalog(null);
                setPlatformStatus(status);
              }).catch(() => {});
            }
          }
        },
        onHealthAlert: (rawAlert) => {
          if (!active) return;
          const rawObj = rawAlert as unknown as Record<string, unknown>;
          if (rawObj && rawObj.cleared === true) {
            setActiveAlert((prev) => {
              const { nextAlert, didClear } = resolveAlertAfterClearEvent(prev, rawObj);
              if (didClear) {
                setResumeRejectedMessage(null);
              }
              return nextAlert;
            });
            return;
          }
          const normalized = normalizeHealthAlert(rawAlert);
          if (normalized.code === 'window_lost' && !windowLostCheckEnabledRef.current) {
            return;
          }
          setActiveAlert(normalized);
          if (normalized.reminder) {
            setResumeRejectedMessage(
              normalized.code === 'human_verification_required'
                ? '页面仍存在人机验证，请完成验证后再试'
                : '页面异常仍未解除，请人工处理后再试',
            );
          } else {
            setResumeRejectedMessage(null);
          }
        },
        onUpdateStatus: (upd) => {
          if (!active) return;
          if (upd.ready_to_restart || upd.latest_version) setUpdateState(upd);
          else if (upd.progress) {
            const progress = upd.progress;
            setUpdateState(prev => {
              if (!prev || prev.latest_version !== progress.version || prev.ready_to_restart) return prev;
              if (progress.stage === 'error') return { ...prev, status: 'update_available', progress: undefined,
                message: '下载或校验失败，请重试。' };
              if (!['downloading', 'verifying'].includes(progress.stage)) return prev;
              return { ...prev, status: progress.stage, progress };
            });
          }
          const version = upd.latest_version || upd.version;
          if (version && (upd.ready_to_restart || upd.has_update) &&
              lastNotifiedUpdateVersionRef.current !== version) {
            lastNotifiedUpdateVersionRef.current = version;
            void ipc.showUpdateWindow().catch(() => notify('有新版本，可在设置中查看', 'info'));
          }
        },
        onHudState: (st) => {
          if (active) setHudVisible(Boolean(st?.visible));
        },
      })
      .then((fn) => {
        if (active) unlisten = fn;
        else fn();
      });

    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const switchDockMode = useCallback(
    async (mode: DockMode) => {
      clearLeaveCollapseTimer();
      try {
        const next = await ipc.setDockMode(mode);
        applyBossWindowEvent(next);
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), 'error');
      }
    },
    [applyBossWindowEvent, clearLeaveCollapseTimer, notify],
  );

  const toggleDockPinned = useCallback(
    async (nextPinned: boolean) => {
      clearLeaveCollapseTimer();
      try {
        const next = await ipc.setDockPinned(nextPinned);
        applyBossWindowEvent(next);
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), 'error');
      }
    },
    [applyBossWindowEvent, clearLeaveCollapseTimer, notify],
  );

  const handleStripExpand = useCallback(async () => {
    clearLeaveCollapseTimer();
    try {
      const next = await ipc.dockPointerEnter();
      if (next) {
        applyBossWindowEvent(next);
      } else {
        const fallback = await ipc.setDockMode('docked_drawer');
        applyBossWindowEvent(fallback);
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), 'error');
    }
  }, [applyBossWindowEvent, clearLeaveCollapseTimer, notify]);

  const scheduleDrawerLeaveCollapse = useCallback(() => {
    clearLeaveCollapseTimer();
    if (!shouldAutoCollapseOnPointerLeave(bossWindow)) {
      return;
    }
    leaveCollapseTimerRef.current = window.setTimeout(() => {
      leaveCollapseTimerRef.current = null;
      void ipc
        .dockPointerLeave()
        .then((next) => {
          if (next) {
            applyBossWindowEvent(next);
          }
        })
        .catch(() => {
          // Ignore transient host errors on hover leave.
        });
    }, AUTO_COLLAPSE_LEAVE_DELAY_MS);
  }, [
    applyBossWindowEvent,
    bossWindow,
    clearLeaveCollapseTimer,
  ]);

  const handleRecallBoss = useCallback(async () => {
    setAlertBusyAction('recall');
    try {
      const res = await ipc.recallBoss();
      if (res.ok) {
        setRunStatus((prev) => ({
          ...prev,
          on_secondary_display: false,
          display_target: 'primary',
          display: 'primary',
        }));
        if (
          res.cleared_window_lost ||
          res.active_alert === null ||
          activeAlert?.code === 'window_lost'
        ) {
          setActiveAlert(null);
          setResumeRejectedMessage(null);
          notify('已将 BOSS 窗口召回至主屏前台，窗口失联状态已解除', 'info');
        } else {
          setActiveAlert((prev) =>
            prev ? { ...prev, boss_on_secondary_display: false } : prev,
          );
          notify('已将 BOSS 窗口召回至主屏前台，请人工完成验证后再恢复', 'info');
        }
      } else {
        notify(`召回 BOSS 失败（${res.reason ?? '未找到窗口'}）`, 'error');
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setAlertBusyAction(null);
    }
  }, [activeAlert?.code, notify]);

  const handleResumeHosting = useCallback(async () => {
    const reviewMessage = (reason: string) => {
      const messages: Record<string, string> = {
        human_verification_required: '页面仍存在人机验证，请完成验证后再试',
        window_lost: '仍未检测到可见的 BOSS 窗口，请先唤起或打开 BOSS 客户端后再试',
        login_expired: '请先登录 BOSS，进入工作台后再试',
        message_disconnected: '消息连接尚未恢复，请在 BOSS 顶部刷新后再试',
        boss_app_error: 'BOSS 客户端仍有异常弹窗，请处理后再试',

        workbench_unconfirmed: '还没读到完整的 BOSS 工作台，请等推荐或聊天页加载完成后再试',
      };
      return messages[reason] ?? '尚未确认 BOSS 工作台已恢复，请检查页面后重试';
    };
    setAlertBusyAction('resume');
    setResumeRejectedMessage(null);
    try {
      const nextRaw = await ipc.runResume();
      runRevision.current++;
      setRunStatus((prev) =>
        normalizeRunStatus(
          nextRaw as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          prev,
        ),
      );
      setActiveAlert(null);
      setResumeRejectedMessage(null);
      notify('页面复查通过，已恢复托管运行', 'info');
    } catch (err) {
      const rawMsg = err instanceof Error ? err.message : String(err);
      if (
        rawMsg.includes('anomaly_still_active') ||
        rawMsg.includes('-32021') ||
        rawMsg.includes('human_verification_required')
      ) {
        // A completed challenge can lead to a login page or another alert.
        // Describe this inspection, never the banner that preceded the click.
        const reason = rawMsg.match(/anomaly_still_active:([a-z_]+)/)?.[1] ??
          (rawMsg.includes('human_verification_required') ? 'human_verification_required' : '');
        setResumeRejectedMessage(reviewMessage(reason));
      } else if (rawMsg.includes('no_active_run')) {
        try {
          const check = await ipc.getAnomalyStatus({
            inspect: true,
            clear_if_resolved: true,
          });
          if (check.active_alert) {
            setActiveAlert(normalizeHealthAlert(check.active_alert));
            setResumeRejectedMessage(reviewMessage(check.review_code ?? check.active_alert.code));
          } else {
            setActiveAlert(null);
            setResumeRejectedMessage(null);
            notify('页面异常已解除，当前无运行中的托管任务，可重新启动托管', 'info');
          }
        } catch (inspectErr) {
          setResumeRejectedMessage(
            inspectErr instanceof Error ? inspectErr.message : String(inspectErr),
          );
        }
      } else {
        setResumeRejectedMessage(rawMsg);
      }
    } finally {
      setAlertBusyAction(null);
    }
  }, [notify]);

  const handleAcknowledgeAlert = useCallback(async () => {
    const code = activeAlert?.code;
    setAlertBusyAction('ack');
    try {
      await ipc.acknowledgeAnomaly(code);
    } catch {
      // Allow dismissing client-side host warnings even if sidecar is not connected.
    } finally {
      setActiveAlert(null);
      setResumeRejectedMessage(null);
      setAlertBusyAction(null);
    }
  }, [activeAlert]);

  // Poll only readiness. Never fetch BOSS jobs or replace the user's mapping/configuration drafts.
  useEffect(() => {
    if (!selectorCatalog || !platformStatus.authenticated || platformStatus.offline_mode ||
        platformStatus.is_guest || platformStatus.user?.role === 'guest') return;
    let stopped = false;
    let busy = false;
    let last = 0;
    const refresh = async () => {
      if (stopped || busy || document.hidden || Date.now() - last < 5000) return;
      busy = true;
      last = Date.now();
      try {
        const { items } = await ipc.platformKnowledgeStatus();
        if (!stopped && Array.isArray(items)) {
          setSelectorCatalog(current => current === selectorCatalog ? mergeKnowledgeStatus(current, items) : current);
        }
      } catch {
        // Keep the last known state on transient network errors and retry next tick.
      } finally {
        busy = false;
      }
    };
    const timer = window.setInterval(refresh, 30000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [selectorCatalog, platformStatus.authenticated, platformStatus.offline_mode, platformStatus.is_guest,
      platformStatus.user?.id, platformStatus.user?.role]);

  const refreshSelectorCatalog = useCallback(async () => {
    const read = startupSession.beginRead(false);
    const cat = await ipc.platformSelectorCatalog();
    const accepted = read.accept({ selector_catalog: cat });
    if (accepted.selector_catalog) setSelectorCatalog(accepted.selector_catalog);
  }, [startupSession]);

  const applyStartupData = useCallback(({ selector_catalog, daily_mappings }: StartupData) => {
    if (selector_catalog) setSelectorCatalog(selector_catalog);
    if (daily_mappings?.items.length) {
      setPlatformStatus(prev => ({
        ...prev,
        daily_mappings: daily_mappings.items,
        active_mapping: daily_mappings.active_mapping ?? prev.active_mapping,
      }));
    }
  }, []);

  const refreshConfigSnapshot = useCallback(() => {
    void ipc
      .configGet()
      .then((nextCfg) => setConfig(nextCfg))
      .catch(() => {
        // Keep current config snapshot if refresh fails transiently.
      });
  }, []);

  const handlePlatformAuthenticated = useCallback(
    async (next: PlatformStatusResult, options?: { autoLaunchBoss: boolean; login?: LoginStart }) => {
      const authenticated = performance.now();
      const guestFlag = Boolean(next.is_guest || next.user?.role === 'guest');
      if (next.authenticated && !guestFlag) {
        const shouldLaunchBoss =
          options?.autoLaunchBoss ?? next.login_prefs?.auto_launch_boss ?? true;
        const dock = await waitForBossWindow(ipc, shouldLaunchBoss ? 'startup' : false);
        startupSelfCheckStarted.current = false;
        startupSession.reset({ login: options?.login, authenticated, dockReady: performance.now() });
        setSelectorCatalog(null);
        setPublishedJobs([]);
        setPublishedJobsMeta(null);
        applyBossWindowEvent(dock);
      } else {
        startupSession.reset();
      }
      setPlatformStatus(next);
      setShowAuthGateOverride(false);
    },
    [startupSession, applyBossWindowEvent],
  );

  const handlePlatformOffline = useCallback(
    (next: PlatformStatusResult) => {
      startupSession.reset();
      setSelectorCatalog(null);
      setPlatformStatus(next);
      setShowAuthGateOverride(false);
    },
    [startupSession],
  );

  const handlePlatformStatusUpdated = useCallback(
    (next: PlatformStatusResult) => {
      setPlatformStatus(next);
      refreshConfigSnapshot();
    },
    [refreshConfigSnapshot],
  );

  const handlePlatformLogout = useCallback(async () => {
    try {
      const next = await ipc.platformLogout();
      startupSession.reset();
      setPlatformStatus(next);
      setSelectorCatalog(null);
      setShowAuthGateOverride(false);
      refreshConfigSnapshot();
      notify('已退出云端平台登录', 'info');
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), 'error');
    }
  }, [notify, refreshConfigSnapshot, startupSession]);

  const handleMappingConfirmed = useCallback((mapping: DailyMappingResult) => {
    startupSession.mappingChanged();
    setPlatformStatus((prev) => {
      const nextDaily = Array.isArray(mapping.daily_mappings)
        ? mapping.daily_mappings
        : [
            ...(prev.daily_mappings ?? []).filter(
              (m) => m.boss_published_title !== mapping.boss_published_title,
            ),
            mapping,
          ];
      return {
        ...prev,
        active_mapping: mapping,
        daily_mappings: nextDaily,
        active_wordbook: mapping.effective_wordbook ?? prev.active_wordbook ?? null,
      };
    });
  }, [startupSession]);

  const handleRefreshEffectiveWordbook = useCallback(async () => {
    const wb = await ipc.platformEffectiveWordbook();
    setPlatformStatus((prev) => ({
      ...prev,
      active_wordbook: wb,
    }));
  }, []);

  const handleClearManualReminders = useCallback(
    async (scope: ClearManualReminderScope = 'all') => {
      try {
        const res = await ipc.remindersClearManual(
          scope,
          recordAccess?.account || undefined,
        );
        if (res.run_status) {
          setRunStatus((prev) =>
            normalizeRunStatus(
              res.run_status as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              prev,
            ),
          );
        } else {
          setRunStatus((prev) => {
            const nextStats = { ...prev.stats };
            if (scope === 'all' || scope === 'greeting') {
              nextStats.review = 0;
              nextStats.review_unread = 0;
              nextStats.takeover = 0;
            }
            if (scope === 'all' || scope === 'reply') {
              nextStats.pending_takeover_unread = 0;
            }
            return { ...prev, stats: nextStats };
          });
        }
        if (scope === 'all' || scope === 'reply') {
          setRecordAccess((prev) => (prev ? { ...prev, takeoverCount: res.remaining_reply_takeovers ?? 0 } : prev));
        }
        const label =
          scope === 'greeting'
            ? '已清空招呼转人工提醒'
            : scope === 'reply'
              ? '已清空提醒，未解决的岗位和回执仍在待人工'
              : '已清空提醒，未解决的岗位和回执仍可在待接管查看';
        notify(label, 'info');
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), 'error');
      }
    },
    [notify, recordAccess?.account],
  );

  const handleRefreshPlatformPermissions = useCallback(async () => {
    const next = await ipc.platformStatus({ refresh: true });
    const stillGuest = Boolean(next.is_guest || next.user?.role === 'guest');
    if (stillGuest || !next.authenticated) {
      setPlatformStatus(next);
      refreshConfigSnapshot();
    }
    return next;
  }, [refreshConfigSnapshot]);

  const isGuestOnline = Boolean(
    platformStatus.authenticated &&
      !platformStatus.offline_mode &&
      (platformStatus.is_guest || platformStatus.user?.role === 'guest'),
  );
  const effectiveConfigured =
    config.configured ||
    platformStatus.cloud_ai_ready ||
    Boolean(platformStatus.cloud_rag_ready);
  const shouldShowAuthGate =
    platformHydrated &&
    ((!platformStatus.authenticated && !platformStatus.offline_mode) ||
      isGuestOnline ||
      showAuthGateOverride);

  // Promptly reveal the centered loading splash if cold-start hydration takes >450ms
  // so startup never appears to vanish into only a system tray icon.
  useEffect(() => {
    if (platformHydrated) return;
    const timer = window.setTimeout(() => {
      void ipc.ensureMainWindowVisible().catch(() => {
        // Ignore in pure browser preview mode.
      });
    }, 450);
    return () => window.clearTimeout(timer);
  }, [platformHydrated]);

  // Sync Tauri window geometry between centered standalone login window and docked BOSS sidebar.
  useEffect(() => {
    if (!platformHydrated) return;
    if (lastStandaloneSyncRef.current === shouldShowAuthGate) return;
    lastStandaloneSyncRef.current = shouldShowAuthGate;
    void ipc
      .setStandaloneAuthMode(shouldShowAuthGate)
      .then((ev) => applyBossWindowEvent(ev))
      .catch(() => {
        // Ignore transient host errors in browser preview.
      });
  }, [applyBossWindowEvent, platformHydrated, shouldShowAuthGate]);

  const handleToggleHudBar = useCallback(
    async (visible: boolean, hosting?: boolean) => {
      try {
        const next = await ipc.setHudBarVisible(visible, hosting);
        setHudVisible(Boolean(next));
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), 'error');
      }
    },
    [notify],
  );

  const handleOpenGreetingRecords = useCallback(() => {
    setGreetingView(prev => prev && { ...prev, view: { ...prev.view, subTab: 'records' } });
    setActiveTab('greeting');
  }, []);

  const handleOpenReplyRecords = useCallback(() => {
    setActiveTab('reply');
  }, []);

  const handlePublishedJobsChange = useCallback(
    (
      nextJobs: BossPublishedJob[],
      nextMeta: Omit<BossPublishedJobsResult, 'jobs'> | null,
    ) => {
      setPublishedJobs(nextJobs);
      setPublishedJobsMeta(nextMeta);
    },
    [],
  );

  const healthLevel: HealthLevel = useMemo(() => {
    if (
      activeAlert?.severity === 'critical' ||
      activeAlert?.code === 'human_verification_required' ||
      (activeAlert?.code === 'window_lost' && activeAlert?.requires_manual_resume)
    ) {
      return 'critical';
    }
    if (activeAlert?.severity === 'error' || runStatus.phase === 'error') return 'error';
    if (
      activeAlert?.severity === 'warning' ||
      !effectiveConfigured ||
      runStatus.phase === 'paused' ||
      !bossWindow.attached
    ) {
      return 'warning';
    }
    return 'ok';
  }, [activeAlert, effectiveConfigured, runStatus.phase, bossWindow.attached]);

  const isStrip = !shouldShowAuthGate && bossWindow.mode === 'docked_strip';
  const isPinned = isDockPinnedState(bossWindow);
  const appVersion = hostInfo?.app_version ?? '1.6.145';
  const recordsPlatform = JSON.stringify([
    platformStatus.base_url,
    platformStatus.authenticated,
    platformStatus.offline_mode,
    platformStatus.user?.id,
    platformStatus.user?.username,
    platformStatus.user?.role,
  ]);
  const recordsNative = recordAccess?.platform === recordsPlatform ? recordAccess.account : '';
  const takeoverCount = recordAccess?.platform === recordsPlatform ? recordAccess.takeoverCount : 0;
  const recordsAccount = JSON.stringify([recordsPlatform, recordsNative]);
  const rememberGreetingView = useCallback((view: GreetingView) => {
    setGreetingView({ account: recordsAccount, view });
  }, [recordsAccount]);
  const [hostingAccountEpoch, setHostingAccountEpoch] = useState(0);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let previous: string | undefined;
    let lastKnownAccount = '';
    let nextCountRefresh = 0;
    async function refreshRecordAccess() {
      const account = await ipc.recordsAccount().catch(() => '');
      if (stopped) return;
      if (account && lastKnownAccount && account !== lastKnownAccount) {
        setHostingAccountEpoch(value => value + 1);
      }
      if (account) lastKnownAccount = account;
      const changed = account !== previous;
      if (changed) {
        previous = account;
        setRecordAccess(prev => prev?.account === account && prev.platform === recordsPlatform
          ? prev : { platform: recordsPlatform, account, takeoverCount: 0 });
      }
      if (account && (changed || Date.now() >= nextCountRefresh)) {
        const statusRevision = runRevision.current;
        const [status, rows] = await Promise.all([
          changed ? ipc.runStatus().catch(() => null) : null,
          ipc.replyTakeoversList(account).catch(() => null),
        ]);
        const confirmed = await ipc.recordsAccount().catch(() => '');
        if (stopped) return;
        if (confirmed === account) {
          if (rows) setRecordAccess({ platform: recordsPlatform, account, takeoverCount: rows.length });
          nextCountRefresh = Date.now() + 5000;
          if (status?.records_account === account && statusRevision === runRevision.current) {
            setRunStatus((current) => normalizeRunStatus({ ...status }, current));
          }
        } else {
          previous = undefined;
          setRecordAccess({ platform: recordsPlatform, account: '', takeoverCount: 0 });
        }
      }
      timer = setTimeout(() => { void refreshRecordAccess(); }, 1000);
    }
    void refreshRecordAccess();
    return () => { stopped = true; clearTimeout(timer); };
  }, [recordsPlatform, issueRevision]);
  const releaseChannel: 'stable' | 'beta' =
    hostInfo?.release_channel === 'beta' || appVersion.includes('-beta') ? 'beta' : 'stable';

  if (!platformHydrated) {
    return (
      <div className="shell-root shell-root--auth">
        <div className="auth-splash" role="status" aria-live="polite">
          <div className="auth-splash__spinner" />
          <div className="auth-splash__title">正在读取登录设置...</div>
          <div className="auth-splash__sub">正在核对登录状态并同步云端服务</div>
        </div>
      </div>
    );
  }

  // Requirement 6: Unauthenticated startup displays a centered standalone login window
  // (no BOSS side-docking and no 4-tab main workspace bar until logged in).
  if (shouldShowAuthGate) {
    return (
      <div className="shell-root shell-root--auth">
        <PlatformAuthGate
          key={platformStatusReady ? 'ready' : 'connecting'}
          standalone
          status={platformStatus}
          connectionPending={!platformStatusReady}
          appVersion={appVersion}
          releaseChannel={releaseChannel}
          onAuthenticated={handlePlatformAuthenticated}
          onEnterOffline={handlePlatformOffline}
          onRefreshPermissions={handleRefreshPlatformPermissions}
          onLogout={() => void handlePlatformLogout()}
          onNotify={notify}
        />
        {toast && (
          <div className={`toast toast--${toast.level}`} role="status" aria-live="polite">
            {toast.text}
          </div>
        )}
      </div>
    );
  }

  // A compact chat layout changes visibility only. Unmounting the drawer here
  // would discard the pending force reply, its result and the selected subtab.
  return (
    <>
    {isStrip && (
      <div className="shell-root shell-root--strip">
        <EdgeStrip
          health={healthLevel}
          activeAlert={activeAlert}
          replyQueue={replyQueue}
          onExpand={() => void handleStripExpand()}
        />
      </div>
    )}
    <div
      className="shell-root shell-root--drawer"
      style={isStrip ? { display: 'none' } : undefined}
      data-external-pinned={isPinned && !bossWindow.is_fullscreen_embedded}
      onMouseEnter={clearLeaveCollapseTimer}
      onMouseLeave={scheduleDrawerLeaveCollapse}
    >
      {/* Top Bar */}
      <header className="drawer-header">
        <div className="brand-block">
          <span
            className={`brand-dot brand-dot--${healthLevel}`}
            data-testid="drawer-header-status-dot"
            aria-label={
              healthLevel === 'critical' || healthLevel === 'error'
                ? '状态异常'
                : healthLevel === 'warning'
                  ? '待机或暂停'
                  : '运行正常'
            }
          />
          <h1 className="brand-title">招呼托管</h1>
          <span
            className={`ver-pill ${releaseChannel === 'beta' ? 'ver-pill--beta' : 'ver-pill--stable'}`}
            title={`当前版本 v${appVersion}（${releaseChannel === 'beta' ? '测试版' : '正式版'}）`}
          >
            {releaseChannel === 'beta' && !appVersion.includes('-beta')
              ? `v${appVersion}-beta`
              : `v${appVersion}`}
          </span>
        </div>

        <div className="header-actions">
          <button
            type="button"
            className={`icon-btn ${isPinned ? 'is-pinned' : ''}`}
            aria-pressed={isPinned}
            data-dock-pinned={isPinned ? 'true' : 'false'}
            title={
              bossWindow.is_fullscreen_embedded
                ? isPinned
                  ? '已固定在 BOSS 右侧（点击取消固定后移开鼠标可自动收起）'
                  : '固定显示在 BOSS 右侧'
                : isPinned
                  ? '取消固定（移开鼠标后自动收起）'
                  : '固定展开（贴在 BOSS 窗口旁，不自动收起）'
            }
            aria-label={isPinned ? '取消固定' : '固定展开'}
            onClick={() => void toggleDockPinned(!isPinned)}
          >
            {isPinned ? <PinOff size={14} /> : <Pin size={14} />}
          </button>
          <button
            type="button"
            className="icon-btn"
            title="收起侧边栏"
            aria-label="收起侧边栏"
            onClick={() => void switchDockMode('docked_strip')}
          >
            <ChevronLeft size={15} />
          </button>
        </div>
      </header>

      {/* Global Anomaly / Human-Verification Alert Banner (pinned across all 4 tabs) */}
      {activeAlert && (
        <AnomalyAlertBanner
          alert={activeAlert}
          busyAction={alertBusyAction}
          resumeRejectedMessage={resumeRejectedMessage}
          onRecallBoss={() => void handleRecallBoss()}
          onResumeHosting={() => void handleResumeHosting()}
          onAcknowledge={() => void handleAcknowledgeAlert()}
          onReportIssue={(al) =>
            openErrorReport({
              title: al.title,
              message: al.detail,
              trigger_stage:
                al.code === 'human_verification_required' ? 'auto_greet' : 'self_check',
              error_type:
                al.code === 'human_verification_required' ? 'captcha_freeze' : 'boss_ui_error',
              severity: al.severity,
              context_json: { alert_code: al.code },
            })
          }
        />
      )}

      {/* 4 Primary Navigation Tabs (strict order: 托管 / 招呼 / 回复 / 设置) */}
      <nav className="tab-bar" aria-label="主功能导航">
        <button
          type="button"
          className={`tab-btn ${activeTab === 'hosting' ? 'is-active' : ''}`}
          aria-pressed={activeTab === 'hosting'}
          onClick={() => setActiveTab('hosting')}
        >
          <Activity size={13} />
          <span>托管</span>
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'greeting' ? 'is-active' : ''}`}
          aria-pressed={activeTab === 'greeting'}
          onClick={() => setActiveTab('greeting')}
        >
          <Hand size={13} />
          <span>招呼</span>
          {(runStatus.stats.review_unread ?? runStatus.stats.review ?? runStatus.stats.takeover) > 0 && (
            <span className="tab-badge" data-testid="greeting-tab-badge">
              {runStatus.stats.review_unread ?? runStatus.stats.review ?? runStatus.stats.takeover}
            </span>
          )}
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'reply' ? 'is-active' : ''}`}
          aria-pressed={activeTab === 'reply'}
          onClick={() => setActiveTab('reply')}
        >
          <MessageSquareText size={13} />
          <span>回复</span>
          {(replyQueue.pending_count > 0 || takeoverCount > 0) && (
            <span className="tab-badge" data-testid="reply-tab-badge">
              {replyQueue.pending_count + takeoverCount}
            </span>
          )}
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'settings' ? 'is-active' : ''}`}
          aria-pressed={activeTab === 'settings'}
          onClick={() => setActiveTab('settings')}
        >
          <Settings size={13} />
          <span>设置</span>
          {!effectiveConfigured && <span className="tab-dot" />}
        </button>
      </nav>

      {/* Main Scrollable Content */}
      <main className="drawer-body" data-active-tab={activeTab}>
        {!effectiveConfigured && activeTab !== 'settings' && (
          <OnboardingBanner onGoToSettings={() => setActiveTab('settings')} />
        )}

        {/* Keep the self-check result and subscription alive while viewing other tabs. */}
        <div style={{ display: activeTab === 'hosting' ? 'contents' : 'none' }}>
          <HostingTab
            updateProgress={updateState?.progress}
            startupSelfCheckStarted={startupSelfCheckStarted}
            startupSession={startupSession}
            onStartupData={applyStartupData}
            onConfigLoaded={setConfig}
            key={recordsPlatform + ':' + hostingAccountEpoch}
            enableTour={!isStrip && activeTab === 'hosting' && isTauriRuntime() && !activeAlert}
            recordsAccount={recordsNative}
            bossWindow={bossWindow}
            runStatus={runStatus}
            jobs={jobs}
            selectedJobId={selectedJobId}
            platformStatus={platformStatus}
            selectorCatalog={selectorCatalog}
            publishedJobs={publishedJobs}
            publishedJobsMeta={publishedJobsMeta}
            hudVisible={hudVisible}
            takeoverCount={takeoverCount}
            mappingRequest={mappingRequest?.account === recordsAccount ? mappingRequest : undefined}
            onIssueChange={refreshIssues}
            onClearManualReminders={handleClearManualReminders}
            onToggleHudBar={handleToggleHudBar}
            onOpenGreetingRecords={handleOpenGreetingRecords}
            onOpenReplyRecords={handleOpenReplyRecords}
            onPublishedJobsChange={handlePublishedJobsChange}
            onSavedJobLists={lists => setPlatformStatus(prev =>
              prev.authenticated && prev.base_url === platformStatus.base_url &&
              prev.user?.id === platformStatus.user?.id && prev.user?.username === platformStatus.user?.username
                ? { ...prev, saved_job_lists: lists } : prev)}
            onSelectJobId={setSelectedJobId}
            onRunStatusChange={applyRunStatus}
            onRefreshSelectorCatalog={refreshSelectorCatalog}
            onRefreshEffectiveWordbook={handleRefreshEffectiveWordbook}
            onMappingConfirmed={handleMappingConfirmed}
            onOpenAuthGate={() => setShowAuthGateOverride(true)}
            onClearStaleAlert={() => setActiveAlert(null)}
            onNotify={notify}
          />
        </div>

        {activeTab === 'greeting' && (
          <GreetingTab
            key={recordsAccount}
            recordsAccount={recordsNative}
            savedView={greetingView?.account === recordsAccount ? greetingView.view : undefined}
            onViewChange={rememberGreetingView}
            runStatus={runStatus}
            jobs={jobs}
            selectedJobId={selectedJobId}
            platformStatus={platformStatus}
            selectorCatalog={selectorCatalog}
            onSelectJobId={setSelectedJobId}
            onJobUpdated={(updated) =>
              setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)))
            }
            onRefreshSelectorCatalog={refreshSelectorCatalog}
            onRefreshEffectiveWordbook={handleRefreshEffectiveWordbook}
            onMappingConfirmed={handleMappingConfirmed}
            onOpenAuthGate={() => setShowAuthGateOverride(true)}
            onClearManualReminders={handleClearManualReminders}
            onNotify={notify}
          />
        )}

        {activeTab === 'reply' && (
          <ReplyTab
            key={recordsAccount}
            onConfigureMapping={title => {
              setMappingRequest({ account: recordsAccount, title, serial: Date.now() });
              setActiveTab('hosting');
            }}
            onIssueChange={refreshIssues}
            recordsAccount={recordsNative}
            replyQueue={replyQueue}
            isGuestOnline={Boolean(
              platformStatus.authenticated &&
                !platformStatus.offline_mode &&
                (platformStatus.is_guest || platformStatus.user?.role === 'guest'),
            )}
            onClearStaleAlert={() => setActiveAlert(null)}
            onClearManualReminders={handleClearManualReminders}
            onNotify={notify}
          />
        )}

        {activeTab === 'settings' && (
          <SettingsTab
            onResetTour={platformStatus.user?.id && !isGuestOnline && !platformStatus.offline_mode ? () => {
              const id = platformStatus.user?.id;
              if (!id) return;
              resetTour(id);
              if (runStatus.phase !== 'idle' || activeAlert) {
                notify('已重置，托管结束且异常解除后，回到托管页即可查看教程', 'info');
              } else {
                setActiveTab('hosting');
              }
            } : undefined}
            config={config}
            logFeed={logFeed}
            platformStatus={platformStatus}
            hostInfo={hostInfo}
            updateState={updateState}
            errorReportsPending={errorReportsPending}
            onConfigUpdated={handleConfigUpdated}
            onPlatformStatusUpdated={handlePlatformStatusUpdated}
            onUpdateStateChange={setUpdateState}
            onErrorPendingChange={setErrorReportsPending}
            onOpenAuthGate={() => setShowAuthGateOverride(true)}
            onOpenErrorReport={() => openErrorReport()}
            onRefreshPermissions={handleRefreshPlatformPermissions}
            onLogout={() => void handlePlatformLogout()}
            onNotify={notify}
          />
        )}
      </main>

      {/* Pure-browser preview alert trigger bar (hidden in Tauri production runtime) */}
      {!isTauriRuntime() && (
        <footer className="preview-mock-bar" aria-label="纯浏览器 Mock 告警演示">
          <span className="preview-mock-label">预览演示</span>
          <button
            type="button"
            className="btn btn-danger btn-xs"
            onClick={() => ipc.triggerPreviewHealthAlert('human_verification_required')}
          >
            模拟人机验证
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => ipc.triggerPreviewHealthAlert('warning')}
          >
            模拟一般告警
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => void switchDockMode('docked_strip')}
          >
            10px 条
          </button>
        </footer>
      )}

      {/* Error Report Modal */}
      <ErrorReportModal
        open={errorModalOpen}
        appVersion={appVersion}
        releaseChannel={releaseChannel}
        prefill={errorModalPrefill}
        onClose={() => setErrorModalOpen(false)}
        onSubmitted={(res) => setErrorReportsPending(res.pending_count)}
        onNotify={notify}
      />

      {/* Toast Notification */}
      {toast && (
        <div className={`toast toast--${toast.level}`} role="status">
          <span className="toast__text">{toast.text}</span>
          {toast.level === 'error' && (
            <button
              type="button"
              className="toast__report-btn"
              onClick={() => openErrorReport(buildErrorReportPrefillFromToast(toast))}
            >
              反馈
            </button>
          )}
        </div>
      )}
    </div>
    </>
  );
}
