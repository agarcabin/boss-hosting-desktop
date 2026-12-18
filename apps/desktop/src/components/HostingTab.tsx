import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ArrowUpCircle,
  BarChart3,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock,
  Download,
  ExternalLink,
  FileImage,
  FolderOpen,
  Monitor,
  MonitorUp,
  PanelTop,
  Pause,
  Play,
  RefreshCw,
  Sliders,
  Square,
  UserCheck,
  Zap,
} from 'lucide-react';
import type {
  BossPublishedJob,
  BossPublishedJobsResult,
  BossWindowEvent,
  DailyMappingResult,
  DashboardScope,
  GreetingRecordItem,
  JobConfigItem,
  JobSummary,
  PlatformStatusResult,
  RunStatusResult,
  SelectorCatalogResult,
  SelfCheckItem,
  SelfCheckLightStatus,
  SelfCheckProgressEvent,
  SelfCheckProgressItem,
  SelfCheckResult,
} from '../types/ipc';
import { ipc, normalizeRunStatus } from '../lib/ipc';
import { resolveExactCandidateName } from '../lib/recordMeta';
import { formatRecordReason } from '../lib/recordReasons';
import {
  advanceVisualQueue,
  createActiveVisualQueue,
  createSettledVisualQueue,
  deriveVisualSelfCheckItems,
  SELF_CHECK_ALL_PASSED_DWELL_MS,
  SELF_CHECK_STEP_ANIMATION_MS,
  type SelfCheckVisualQueueState,
} from '../lib/selfCheckQueue';
import { resolveWordbookVersionText } from '../lib/wordbookNotice';
import {
  BossJobMappingPanel,
  isValidFollowupTime,
  type FollowupTriggerSettings,
} from './BossJobMappingPanel';
import { CollapsibleCard } from './CollapsibleCard';
import { FocusSafeInput } from './FocusSafeField';
import { GreetingQuotaField } from './GreetingQuotaField';
import { ResumeScreenshotModal } from './ResumeScreenshotModal';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

const DASHBOARD_SCOPES: ReadonlyArray<{ key: DashboardScope; label: string }> = [
  { key: 'session', label: '本次' },
  { key: 'today', label: '今日' },
  { key: 'total', label: '累计' },
];

export interface HostingTabProps {
  recordsAccount: string;
  bossWindow: BossWindowEvent;
  runStatus: RunStatusResult;
  jobs: JobSummary[];
  selectedJobId: string;
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult | null;
  publishedJobs: BossPublishedJob[];
  publishedJobsMeta: Omit<BossPublishedJobsResult, 'jobs'> | null;
  initialSelfCheckProgress?: SelfCheckProgressEvent | null;
  initialJobConfigs?: JobConfigItem[];
  initialDashboardScope?: DashboardScope;
  hudVisible?: boolean;
  takeoverCount?: number;
  onToggleHudBar?: (visible: boolean) => Promise<void>;
  onOpenGreetingRecords?: () => void;
  onPublishedJobsChange: (
    jobs: BossPublishedJob[],
    meta: Omit<BossPublishedJobsResult, 'jobs'> | null,
  ) => void;
  onSelectJobId: (id: string) => void;
  onRunStatusChange: (next: RunStatusResult) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onRefreshEffectiveWordbook?: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onOpenAuthGate: () => void;
  onClearStaleAlert?: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

function mapLegacyStatusToLight(item: SelfCheckItem): SelfCheckLightStatus {
  if (item.light_status) return item.light_status;
  if (item.status === 'fail') return 'failed';
  return 'passed';
}

function lightStatusLabel(status: SelfCheckLightStatus): string {
  switch (status) {
    case 'running':
      return '检查中';
    case 'passed':
      return '通过';
    case 'failed':
      return '异常';
    default:
      return '待检查';
  }
}

export function isSelfCheckAllPassed(items: SelfCheckProgressItem[]): boolean {
  return items.length > 0 && items.every((item) => item.status === 'passed');
}

export function resolveDashboardMetrics(
  runStatus: RunStatusResult,
  scope: DashboardScope,
  fallbackTakeoverCount: number,
) {
  const scoped = runStatus.metrics_by_scope?.[scope];
  if (scoped) {
    return {
      viewed: scoped.viewed,
      judged: scoped.judged,
      greeted: scoped.greeted,
      skipped: scoped.skipped,
      review: scoped.review,
      replied: scoped.replied,
      pendingTakeover: scoped.pending_takeover,
    };
  }
  if (scope === 'session') {
    return {
      viewed: runStatus.stats.viewed,
      judged: runStatus.stats.judged,
      greeted: runStatus.stats.greeted,
      skipped: runStatus.stats.skipped ?? 0,
      review: runStatus.stats.review ?? runStatus.stats.takeover,
      replied: runStatus.stats.replied,
      pendingTakeover: runStatus.stats.pending_takeover ?? fallbackTakeoverCount,
    };
  }
  return {
    viewed: 0,
    judged: 0,
    greeted: 0,
    skipped: 0,
    review: 0,
    replied: 0,
    pendingTakeover: fallbackTakeoverCount,
  };
}

export function HostingTab({
  recordsAccount,
  bossWindow,
  runStatus,
  jobs,
  selectedJobId,
  platformStatus,
  selectorCatalog,
  publishedJobs,
  publishedJobsMeta,
  initialSelfCheckProgress = null,
  initialJobConfigs,
  initialDashboardScope = 'session',
  hudVisible = false,
  takeoverCount = 0,
  onToggleHudBar,
  onOpenGreetingRecords,
  onPublishedJobsChange,
  onSelectJobId,
  onRunStatusChange,
  onRefreshSelectorCatalog,
  onOpenAuthGate,
  onClearStaleAlert,
  onNotify,
}: HostingTabProps): React.JSX.Element {
  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';
  const isActiveRun = isRunning || isPaused;

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selfCheck, setSelfCheck] = useState<SelfCheckResult | null>(null);
  const [selfCheckProgress, setSelfCheckProgress] = useState<SelfCheckProgressEvent | null>(
    initialSelfCheckProgress,
  );
  const [visualQueue, setVisualQueue] = useState<SelfCheckVisualQueueState>(() =>
    createSettledVisualQueue(initialSelfCheckProgress?.items ?? []),
  );
  const [selectedResumeModal, setSelectedResumeModal] = useState<{
    record: GreetingRecordItem;
    nameOverride: string;
  } | null>(null);
  const [followupTriggers, setFollowupTriggers] = useState<FollowupTriggerSettings>({
    followup_after_greeting: true,
    followup_at_time_enabled: false,
    followup_at_time: '18:00',
  });
  const [jobConfigs, setJobConfigs] = useState<JobConfigItem[]>(
    () => initialJobConfigs ?? runStatus.job_configs ?? [],
  );

  // 3-step collapsible flow states
  const initialAllGreen = Boolean(
    initialSelfCheckProgress &&
      !initialSelfCheckProgress.running &&
      isSelfCheckAllPassed(initialSelfCheckProgress.items),
  );
  const [step1Open, setStep1Open] = useState<boolean>(!isActiveRun && !initialAllGreen);
  const [step2Open, setStep2Open] = useState<boolean>(!isActiveRun && initialAllGreen);
  const [dashboardOpen, setDashboardOpen] = useState<boolean>(true);
  const [controlsOpen, setControlsOpen] = useState<boolean>(true);
  const [outcomesOpen, setOutcomesOpen] = useState<boolean>(true);
  const [offlineFallbackOpen, setOfflineFallbackOpen] = useState<boolean>(false);

  // Requirement 4: Dashboard 3-scope switch (本次 / 今日 / 累计)
  const [dashboardScope, setDashboardScope] = useState<DashboardScope>(initialDashboardScope);
  const [elapsedSec, setElapsedSec] = useState<number>(0);

  const autoTransitionedKeyRef = useRef<string>(
    initialAllGreen
      ? `${initialSelfCheckProgress?.checked_at ?? ''}:${initialSelfCheckProgress?.items.length ?? 0}`
      : '',
  );
  const collapseTimerRef = useRef<number | null>(null);
  const latestBackendSelfCheckRef = useRef<SelfCheckProgressEvent | null>(initialSelfCheckProgress);
  const prevPhaseRef = useRef(runStatus.phase);

  const recentOutcomes =
    recordsAccount && recordsAccount === runStatus.records_account
      ? runStatus.recent_outcomes
      : !recordsAccount && !runStatus.records_account
        ? runStatus.recent_outcomes
        : undefined;
  const outcomeIds = JSON.stringify((recentOutcomes ?? []).slice(0, 3).map((row) => row.id));
  const outcomeAccount = JSON.stringify([
    platformStatus.base_url,
    platformStatus.user,
    platformStatus.authenticated,
    platformStatus.offline_mode,
  ]);
  const [outcomeNames, setOutcomeNames] = useState<{
    scope: string;
    rows: typeof recentOutcomes;
    names: Record<string, string>;
  }>();
  const outcomeScope = JSON.stringify([outcomeAccount, recordsAccount, runStatus.run_id, outcomeIds]);

  useEffect(() => {
    let current = true;
    const ids: string[] = JSON.parse(outcomeIds);
    if (ids.length && recordsAccount) {
      void ipc
        .runRecentOutcomeNames(ids, recordsAccount, runStatus.run_id)
        .then((names) => {
          if (current) setOutcomeNames({ scope: outcomeScope, rows: recentOutcomes, names });
        })
        .catch(() => {
          if (current) setOutcomeNames(undefined);
        });
    }
    return () => {
      current = false;
    };
  }, [outcomeScope, outcomeIds, recentOutcomes, recordsAccount, runStatus.run_id]);

  // Sync live decremented job_configs from runStatus (e.g. during run or after pause)
  useEffect(() => {
    if (Array.isArray(runStatus.job_configs) && runStatus.job_configs.length > 0) {
      setJobConfigs(runStatus.job_configs);
    }
  }, [runStatus.job_configs]);

  // Auto-collapse Step 1 & Step 2 and expand Step 3 when transitioning into running
  useEffect(() => {
    const prev = prevPhaseRef.current;
    prevPhaseRef.current = runStatus.phase;
    if (prev !== 'running' && runStatus.phase === 'running') {
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setControlsOpen(true);
      setOutcomesOpen(true);
    }
  }, [runStatus.phase]);

  const bossNavigationDisabled = isRunning || busyAction !== null;
  const bossNavigationHint = '托管运行中，请先暂停后再执行自检或拉取岗位';

  useEffect(() => {
    if (!isRunning && !isPaused) {
      setElapsedSec(0);
      return;
    }
    const activeSeconds = runStatus.active_seconds ?? 0;
    const receivedAt = performance.now();
    const tick = () =>
      setElapsedSec(
        activeSeconds + (isRunning ? Math.floor((performance.now() - receivedAt) / 1000) : 0),
      );
    tick();
    if (!isRunning) return;
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [runStatus, isRunning, isPaused]);

  const elapsedLabel = useMemo(() => {
    if (elapsedSec <= 0) return '00:00';
    const mm = String(Math.floor(elapsedSec / 60)).padStart(2, '0');
    const ss = String(elapsedSec % 60).padStart(2, '0');
    return `${mm}:${ss}`;
  }, [elapsedSec]);

  const isOfflineMode = Boolean(platformStatus.offline_mode);
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode,
  );
  const isGuestOnline = Boolean(
    isPlatformOnline &&
      (platformStatus.is_guest || platformStatus.user?.role === 'guest'),
  );
  const activeMapping = platformStatus.active_mapping;
  const quotaJobId = isPlatformOnline
    ? activeMapping
      ? `cloud:${activeMapping.job_id}`
      : ''
    : isOfflineMode
      ? selectedJobId || jobs[0]?.id || ''
      : '';
  const quotaJobTitle = isPlatformOnline ? activeMapping?.boss_published_title || '' : '';
  const activeWordbook =
    runStatus.active_wordbook ??
    platformStatus.active_wordbook ??
    activeMapping?.effective_wordbook ??
    null;

  // Hydrate cached open jobs & job configs on mount without triggering any BOSS navigation
  const hydrateCachedJobsAndConfigs = useCallback(
    async (cachedFromEvent?: BossPublishedJob[]) => {
      if (Array.isArray(cachedFromEvent) && cachedFromEvent.length > 0) {
        onPublishedJobsChange(cachedFromEvent, publishedJobsMeta);
      } else if (publishedJobs.length === 0) {
        const cachedRes = await ipc.bossCachedPublishedJobs().catch(() => null);
        if (cachedRes?.ok && Array.isArray(cachedRes.cached_open_jobs) && cachedRes.cached_open_jobs.length > 0) {
          onPublishedJobsChange(cachedRes.cached_open_jobs, {
            ok: true,
            code: 'ok',
            message: `已复用缓存的 ${cachedRes.total_count} 个在招岗位`,
            source: 'cache',
            account_label: cachedRes.account_label || '当前BOSS账号',
            total_count: cachedRes.total_count,
            active_count: cachedRes.total_count,
            closed_count: 0,
            fetched_at: cachedRes.fetched_date || '',
          });
        }
      }
      if (isPlatformOnline && !isGuestOnline) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
          if (
            cfgSnap.followup_after_greeting !== undefined ||
            cfgSnap.followup_at_time_enabled !== undefined ||
            cfgSnap.followup_at_time !== undefined
          ) {
            setFollowupTriggers((prev) => ({
              followup_after_greeting:
                cfgSnap.followup_after_greeting ?? prev.followup_after_greeting,
              followup_at_time_enabled:
                cfgSnap.followup_at_time_enabled ?? prev.followup_at_time_enabled,
              followup_at_time: cfgSnap.followup_at_time ?? prev.followup_at_time,
            }));
          }
        }
      }
    },
    [isPlatformOnline, isGuestOnline, onPublishedJobsChange, publishedJobs.length, publishedJobsMeta],
  );

  useEffect(() => {
    let active = true;
    void ipc
      .followupConfigGet()
      .then((res) => {
        if (!active || !res?.ok) return;
        setFollowupTriggers({
          followup_after_greeting: Boolean(res.followup_after_greeting),
          followup_at_time_enabled: Boolean(res.followup_at_time_enabled),
          followup_at_time: res.followup_at_time || '18:00',
        });
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const handleFollowupTriggersChange = useCallback(
    (next: FollowupTriggerSettings) => {
      setFollowupTriggers(next);
      const patch: Partial<FollowupTriggerSettings> = {
        followup_after_greeting: next.followup_after_greeting,
        followup_at_time_enabled: next.followup_at_time_enabled,
      };
      if (isValidFollowupTime(next.followup_at_time)) {
        patch.followup_at_time = next.followup_at_time.trim();
      }
      void ipc.followupConfigSave(patch).catch(() => {});
    },
    [],
  );

  useEffect(() => {
    if (!isPlatformOnline || isGuestOnline) return;
    void hydrateCachedJobsAndConfigs();
  }, [isPlatformOnline, isGuestOnline]);

  // Listen to real-time `event.self_check_progress` push events from sidecar
  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;

    const applyProgress = (ev: SelfCheckProgressEvent) => {
      if (!active || !ev || !Array.isArray(ev.items)) return;
      latestBackendSelfCheckRef.current = ev;
      setSelfCheckProgress(ev);
      setVisualQueue((prev) => {
        if (prev.animating) {
          return advanceVisualQueue(prev, ev.items, Date.now(), SELF_CHECK_STEP_ANIMATION_MS);
        }
        if (ev.running && prev.backendItems.length === 0) {
          return createActiveVisualQueue(Date.now(), ev.items);
        }
        return prev.settled ? createSettledVisualQueue(ev.items) : prev;
      });
      const cached = ev.cached_open_jobs ?? ev.published_jobs;
      if (!ev.running && Array.isArray(cached) && cached.length > 0) {
        onPublishedJobsChange(cached, publishedJobsMeta);
      }
    };

    void ipc
      .onSelfCheckProgress(applyProgress)
      .then((stop) => {
        if (active) unlisten = stop;
        else stop();
      })
      .catch(() => {});

    return () => {
      active = false;
      unlisten?.();
    };
  }, [onPublishedJobsChange, publishedJobsMeta]);

  // Fallback polling of `system.self_check_status` while self-check is running
  useEffect(() => {
    if (busyAction !== 'check') return;
    let active = true;
    const id = window.setInterval(() => {
      void ipc
        .systemSelfCheckStatus()
        .then((snap) => {
          if (active && snap && Array.isArray(snap.items) && snap.items.length > 0) {
            latestBackendSelfCheckRef.current = snap;
            setSelfCheckProgress(snap);
            setVisualQueue((prev) =>
              prev.animating
                ? advanceVisualQueue(prev, snap.items, Date.now(), SELF_CHECK_STEP_ANIMATION_MS)
                : prev,
            );
          }
        })
        .catch(() => {});
    }, 450);
    return () => {
      active = false;
      window.clearInterval(id);
    };
  }, [busyAction]);

  // Controlled visual pacing ticker (animation-first, reality-gated: ~460ms per passed item)
  useEffect(() => {
    if (!visualQueue.animating) return;
    const id = window.setInterval(() => {
      const latest = latestBackendSelfCheckRef.current;
      setVisualQueue((prev) =>
        advanceVisualQueue(
          prev,
          latest?.items ?? null,
          Date.now(),
          SELF_CHECK_STEP_ANIMATION_MS,
        ),
      );
    }, 80);
    return () => window.clearInterval(id);
  }, [visualQueue.animating]);

  // Dwell 700ms on the green "自检全部通过" banner before auto-collapsing Step 1 & expanding Step 2
  useEffect(() => {
    const latest = latestBackendSelfCheckRef.current ?? selfCheckProgress;
    if (!visualQueue.visualAllPassed || visualQueue.animating) return;
    if (latest?.running) return;
    const key = `${latest?.checked_at ?? ''}:${visualQueue.backendItems.length}`;
    if (!key || autoTransitionedKeyRef.current === key) return;
    autoTransitionedKeyRef.current = key;
    if (collapseTimerRef.current !== null) {
      window.clearTimeout(collapseTimerRef.current);
    }
    const cached = latest?.cached_open_jobs ?? latest?.published_jobs;
    collapseTimerRef.current = window.setTimeout(() => {
      collapseTimerRef.current = null;
      setStep1Open(false);
      if (!isActiveRun) {
        setStep2Open(true);
      }
      void hydrateCachedJobsAndConfigs(cached);
    }, SELF_CHECK_ALL_PASSED_DWELL_MS);
  }, [visualQueue.visualAllPassed, visualQueue.animating, visualQueue.backendItems.length, selfCheckProgress, hydrateCachedJobsAndConfigs, isActiveRun]);

  useEffect(() => {
    return () => {
      if (collapseTimerRef.current !== null) {
        window.clearTimeout(collapseTimerRef.current);
      }
    };
  }, []);

  // Resolve unified ordered self-check light items (driven by visual stepping queue)
  const lightItems: SelfCheckProgressItem[] = useMemo(() => {
    const visual = deriveVisualSelfCheckItems(visualQueue);
    if (visual.length > 0) {
      return visual;
    }
    if (selfCheckProgress && selfCheckProgress.items.length > 0) {
      return selfCheckProgress.items;
    }
    if (selfCheck?.check_items && selfCheck.check_items.length > 0) {
      return selfCheck.check_items;
    }
    if (selfCheck?.items && selfCheck.items.length > 0) {
      return selfCheck.items.map((it) => ({
        id: it.id || it.key,
        key: it.key,
        title: it.title || it.label,
        label: it.label,
        status: mapLegacyStatusToLight(it),
        detail: it.detail,
        will_navigate: it.will_navigate,
      }));
    }
    return [];
  }, [visualQueue, selfCheckProgress, selfCheck]);

  const legacyActionByKey = useMemo(() => {
    const map = new Map<string, SelfCheckItem>();
    for (const it of selfCheck?.items ?? []) {
      map.set(it.key, it);
      if (it.id) map.set(it.id, it);
    }
    return map;
  }, [selfCheck]);

  const allSelfCheckPassed = isSelfCheckAllPassed(lightItems) && !visualQueue.animating;
  const anySelfCheckFailed = lightItems.some((it) => it.status === 'failed');
  const isSelfCheckRunning =
    busyAction === 'check' || Boolean(selfCheckProgress?.running) || visualQueue.animating;

  const step1Summary = isSelfCheckRunning
    ? '检查中'
    : allSelfCheckPassed
      ? '已通过'
      : anySelfCheckFailed
        ? '发现异常'
        : '待自检';
  const step1SummaryTone = isSelfCheckRunning
    ? 'warn'
    : allSelfCheckPassed
      ? 'ok'
      : anySelfCheckFailed
        ? 'err'
        : 'neutral';

  const secondaryCheckItem = selfCheck?.items.find((item) => item.key === 'secondary_display');
  const secondaryDisplayAvailable: boolean | null =
    typeof selfCheck?.secondary_display_available === 'boolean'
      ? selfCheck.secondary_display_available
      : secondaryCheckItem
        ? secondaryCheckItem.status === 'pass' || secondaryCheckItem.status === 'ok'
        : typeof runStatus.secondary_display_available === 'boolean'
          ? runStatus.secondary_display_available
          : null;
  const isOnSecondaryDisplay = Boolean(
    runStatus.on_secondary_display || runStatus.display_target === 'secondary',
  );
  const showVirtualDisplayInstall =
    !isOnSecondaryDisplay && secondaryDisplayAvailable === false && !selfCheck?.vdd_driver_installed;

  const dockSideLabel = bossWindow.is_fullscreen_embedded
    ? '全屏内嵌固定'
    : bossWindow.dock_side === 'left_external'
      ? '外挂左侧'
      : '外挂右侧';

  const offlineJobOptions: SearchableSelectOption[] = useMemo(
    () =>
      jobs.map((job) => ({
        value: job.id,
        label: `${job.company} · ${job.title}`,
        sublabel: job.updated_at,
        keywords: [job.company, job.title],
      })),
    [jobs],
  );

  const handleWakeBoss = async () => {
    setBusyAction('wake');
    try {
      await ipc.wakeBossClient();
      try {
        await ipc.systemWakeBoss();
      } catch {
        // Host launch already triggered; ignore if sidecar is still connecting.
      }
      onNotify('已发送 BOSS 客户端唤起指令', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleFetchPublishedJobs = async () => {
    if (isRunning) return;
    setBusyAction('fetch_jobs');
    try {
      const res = await ipc.bossFetchPublishedJobs({
        allow_navigation: true,
        sync_performance: false,
      });
      if (res.code === 'hosting_run_active') {
        onNotify(res.message || bossNavigationHint, 'warn');
        return;
      }
      const { jobs: list, ...meta } = res;
      onPublishedJobsChange(list || [], meta);
      if (isPlatformOnline && !isGuestOnline) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
        }
      }
      if (res.ok && res.total_count > 0) {
        onNotify(`已拉取 ${res.total_count} 个 BOSS 已发布岗位`, 'info');
      } else {
        onNotify(res.message || '暂未读取到已发布岗位', res.ok ? 'warn' : 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSelfCheck = async () => {
    if (isRunning) return;
    if (collapseTimerRef.current !== null) {
      window.clearTimeout(collapseTimerRef.current);
      collapseTimerRef.current = null;
    }
    autoTransitionedKeyRef.current = '';
    setStep1Open(true);
    setBusyAction('check');
    const startedQueue = createActiveVisualQueue(Date.now());
    setVisualQueue(startedQueue);
    latestBackendSelfCheckRef.current = {
      ok: null,
      running: true,
      checked_at: '',
      items: startedQueue.backendItems,
    };
    try {
      const result = await ipc.systemSelfCheck({
        include_screenshot: true,
        fetch_jobs: true,
        verify_display_switch: false,
        check_updates: true,
        auto_download_update: true,
      });
      const hostingBlock = result.items.find((item) => item.key === 'hosting_run_active');
      if (hostingBlock) {
        onNotify(hostingBlock.detail, 'warn');
        setVisualQueue(createSettledVisualQueue([]));
        return;
      }
      setSelfCheck(result);
      const nextOpenJobs = result.cached_open_jobs ?? result.published_jobs;
      if (Array.isArray(nextOpenJobs)) {
        onPublishedJobsChange(nextOpenJobs, result.published_jobs_meta ?? null);
      }
      const finalItems: SelfCheckProgressItem[] =
        Array.isArray(result.check_items) && result.check_items.length > 0
          ? result.check_items
          : result.items.map((it) => ({
              id: it.id || it.key,
              key: it.key,
              title: it.title || it.label,
              label: it.label,
              status: mapLegacyStatusToLight(it),
              detail: it.detail,
              will_navigate: it.will_navigate,
            }));
      const finalProgress: SelfCheckProgressEvent = {
        ok: result.ok,
        running: false,
        checked_at: result.checked_at,
        items: finalItems,
        cached_open_jobs: nextOpenJobs,
        published_jobs: nextOpenJobs,
      };
      latestBackendSelfCheckRef.current = finalProgress;
      setSelfCheckProgress(finalProgress);
      setVisualQueue((prev) =>
        advanceVisualQueue(prev, finalItems, Date.now(), SELF_CHECK_STEP_ANIMATION_MS),
      );

      const allPassed = isSelfCheckAllPassed(finalItems);
      if (result.update_check?.ready_to_restart) {
        onNotify(
          `发现并已自动校验新版本 v${result.update_check.latest_version}，点击自检明细中的「立即重启并更新」即可升级`,
          'info',
        );
      } else {
        onNotify(
          allPassed
            ? '一键自检全部通过，即将自动展开第二步「岗位映射填写」'
            : '自检发现待处理项，请按下方红色异常提示处理',
          allPassed ? 'info' : 'warn',
        );
      }
    } catch (err) {
      setVisualQueue((prev) => createSettledVisualQueue(prev.backendItems));
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleDownloadUpdate = async () => {
    setBusyAction('update_download');
    try {
      const res = await ipc.updaterDownload(selfCheck?.update_check);
      if (res.ok && res.ready_to_restart) {
        onNotify(res.message || '更新包已下载并通过 SHA-256 校验，请重启应用更新', 'info');
        setSelfCheck((prev) =>
          prev
            ? {
                ...prev,
                update_check: res,
                items: prev.items.map((it) =>
                  it.key === 'desktop_update'
                    ? {
                        ...it,
                        status: 'warn',
                        detail: res.message || `v${res.latest_version} 已校验就绪`,
                        action: 'apply_update',
                      }
                    : it,
                ),
              }
            : prev,
        );
      } else {
        onNotify(res.message || '下载更新包失败', 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleApplyUpdate = async () => {
    setBusyAction('update_apply');
    try {
      const res = await ipc.updaterApply({ launch: true });
      if (res.ok) {
        onNotify(res.message || '正在启动更新程序并重启应用...', 'info');
        if (res.restart_required) {
          window.setTimeout(() => {
            void ipc.safeExit();
          }, 450);
        }
      } else {
        onNotify(res.message || '启动更新失败', 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleInstallVirtualDisplay = async () => {
    setBusyAction('vdd_install');
    onNotify('正在安装 Parsec VDD 虚拟副屏驱动（若弹出 UAC 请允许管理员授权）...', 'info');
    try {
      const installRes = await ipc.displayInstallVirtualDisplay({ verify_after: false });
      if (!installRes.ok) {
        onNotify(installRes.message || '虚拟副屏驱动安装失败', 'error');
      } else {
        onNotify(
          installRes.message || '虚拟副屏驱动已安装，切到副屏时自动启用',
          'info',
        );
      }
      const recheck = await ipc.systemSelfCheck({
        include_screenshot: false,
        fetch_jobs: false,
        verify_display_switch: false,
      });
      setSelfCheck(recheck);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleVerifyDisplaySwitch = async () => {
    setBusyAction('vdd_verify');
    try {
      const verifyRes = await ipc.displayVerifySwitch();
      onNotify(
        verifyRes.message || (verifyRes.verified ? '副屏切换验证通过' : '副屏切换验证未通过'),
        verifyRes.verified ? 'info' : 'warn',
      );
      const recheck = await ipc.systemSelfCheck({
        include_screenshot: false,
        fetch_jobs: false,
        verify_display_switch: true,
      });
      setSelfCheck(recheck);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStartHostingWithConfigs = async (
    configs: JobConfigItem[],
    accountLabel: string,
  ) => {
    if (isGuestOnline) {
      onNotify('当前账号无法启动托管，请在设置中查看账号权限', 'warn');
      return;
    }
    setBusyAction('start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (conflicts.length > 0) {
        onNotify(`检测到旧版进程冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const followupPayload = {
        followup_after_greeting: followupTriggers.followup_after_greeting,
        followup_at_time_enabled: followupTriggers.followup_at_time_enabled,
        ...(isValidFollowupTime(followupTriggers.followup_at_time)
          ? { followup_at_time: followupTriggers.followup_at_time.trim() }
          : {}),
      };
      const savedSnap = await ipc.platformJobConfigsSave({
        boss_account_label: accountLabel,
        items: configs,
        ...followupPayload,
      });
      if (savedSnap?.ok && Array.isArray(savedSnap.items)) {
        setJobConfigs(savedSnap.items);
      }
      const next = await ipc.runStart(undefined, undefined, {
        start_mode: 'normal',
        job_configs: configs,
        boss_account_label: accountLabel,
        ...followupPayload,
      });
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (Array.isArray(normalized.job_configs) && normalized.job_configs.length > 0) {
        setJobConfigs(normalized.job_configs);
      }
      // Auto-collapse Step 1 & Step 2 and expand Step 3 workbench
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setControlsOpen(true);
      setOutcomesOpen(true);

      const isReplyOnly = normalized.hosting_mode === 'reply_only';
      onNotify(
        isReplyOnly
          ? '纯自动回复挂机已启动（仅监听未读消息，不切推荐页打招呼）'
          : '托管任务已启动，已自动切换至操作台视图',
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const resolveOfflineOrActiveJobId = (allowActiveFallback = false): string | null => {
    if (isGuestOnline) {
      onNotify('当前账号无法启动托管，请在设置中查看账号权限', 'warn');
      return null;
    }
    if (isPlatformOnline) {
      const targetCloudJobId =
        activeMapping?.job_id ??
        jobConfigs.find((c) => c.auto_greet && c.cloud_job_id != null)?.cloud_job_id ??
        jobConfigs.find((c) => c.cloud_job_id != null)?.cloud_job_id ??
        null;
      if (targetCloudJobId !== null) {
        return `cloud:${targetCloudJobId}`;
      }
      if (allowActiveFallback && runStatus.active_job_id) {
        return runStatus.active_job_id;
      }
      onNotify('请先在第二步「岗位映射填写」中为在招岗位绑定云端岗位', 'warn');
      setStep2Open(true);
      return null;
    }
    if (isOfflineMode) {
      const jobId =
        selectedJobId ||
        jobs[0]?.id ||
        (allowActiveFallback ? runStatus.active_job_id || '' : '');
      if (!jobId) {
        onNotify(
          '当前为本机离线模式，请先在下方折叠的「本机离线岗位目录」中准备本地岗位，或登录云端平台同步岗位',
          'warn',
        );
        return null;
      }
      return jobId;
    }
    onNotify('请先登录云端平台同步企业、岗位与实时词库后再开始托管', 'warn');
    onOpenAuthGate();
    return null;
  };

  const handleOfflineStart = async () => {
    if (
      followupTriggers.followup_at_time_enabled &&
      !isValidFollowupTime(followupTriggers.followup_at_time)
    ) {
      onNotify('定时跟进时间格式错误，请输入 24 小时制 HH:MM（如 18:00）', 'warn');
      return;
    }
    const jobId = resolveOfflineOrActiveJobId(false);
    if (!jobId) return;
    setBusyAction('start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (conflicts.length > 0) {
        onNotify(`检测到旧版进程冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const next = await ipc.runStart(jobId, undefined, {
        boss_published_title: quotaJobTitle || undefined,
        auto_reply_enabled: true,
        followup_after_greeting: followupTriggers.followup_after_greeting,
        followup_at_time_enabled: followupTriggers.followup_at_time_enabled,
        ...(isValidFollowupTime(followupTriggers.followup_at_time)
          ? { followup_at_time: followupTriggers.followup_at_time.trim() }
          : {}),
      });
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setControlsOpen(true);
      setOutcomesOpen(true);
      onNotify(
        next.phase === 'idle' && next.target_count === 0
          ? '当前岗位或轮转岗位均无剩余招呼额度'
          : '托管任务已启动',
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleForceStartFromCurrentResume = async () => {
    const jobId = resolveOfflineOrActiveJobId(true);
    if (!jobId) return;

    setBusyAction('force_start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (conflicts.length > 0) {
        onNotify(`检测到旧版进程冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const anyAutoReply =
        jobConfigs.length > 0 ? jobConfigs.some((c) => c.auto_reply) : true;
      const next = await ipc.runForceStartFromCurrentResume({
        job_id: jobId,
        boss_published_title: activeMapping?.boss_published_title || undefined,
        allow_auto_align_mapping: true,
        auto_reply_enabled: anyAutoReply,
      });
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (!normalized.active_alert && onClearStaleAlert) {
        onClearStaleAlert();
      }
      const clearedHint =
        Array.isArray(next.cleared_anomalies) && next.cleared_anomalies.length > 0
          ? `（已清理残留异常：${next.cleared_anomalies.join(', ')}）`
          : '';
      const alignedHint = next.aligned_boss_job
        ? `（已自动对齐 BOSS 当前推荐岗位「${next.aligned_boss_job}」词库）`
        : '';
      const quotaEmpty = next.phase === 'idle' && next.target_count === 0;
      onNotify(
        quotaEmpty
          ? '当前岗位或轮转岗位均无剩余招呼额度，未开始强制招呼'
          : `已强制从当前候选人简历开始评估打招呼并顺着往下一位推进${alignedHint}${clearedHint}`,
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handlePauseOrResume = async () => {
    setBusyAction('pause');
    try {
      const next = isPaused ? await ipc.runResume() : await ipc.runPause();
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (Array.isArray(normalized.job_configs) && normalized.job_configs.length > 0) {
        setJobConfigs(normalized.job_configs);
      } else if (isPlatformOnline && !isGuestOnline) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
        }
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStop = async () => {
    setBusyAction('stop');
    try {
      const next = await ipc.runStop();
      onRunStatusChange(
        normalizeRunStatus(
          next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          runStatus,
        ),
      );
      onNotify('已请求安全终止并落盘当前进度', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSwitchDisplay = async () => {
    setBusyAction('display');
    try {
      const desiredTarget: 'primary' | 'secondary' = isOnSecondaryDisplay
        ? 'primary'
        : 'secondary';
      const rawNext = await ipc.runSwitchDisplay(desiredTarget);
      const normalized = normalizeRunStatus(
        rawNext as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (rawNext.ok === false) {
        if (rawNext.code === 'no_secondary_display' && selfCheck) {
          setSelfCheck({ ...selfCheck, secondary_display_available: false });
        }
        onNotify(
          rawNext.message || '切换显示器失败，请确认副屏连接或虚拟副屏驱动安装状态',
          'warn',
        );
      } else {
        if (onToggleHudBar) {
          void onToggleHudBar(Boolean(normalized.on_secondary_display));
        }
        onNotify(
          rawNext.message ||
            (normalized.on_secondary_display
              ? 'BOSS 已切换至副屏，主屏顶部已展开悬浮看板条'
              : 'BOSS 已拉回主屏'),
          'info',
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const renderSelfCheckAction = (item: SelfCheckItem | undefined) => {
    if (!item?.action) return null;
    if (item.action === 'install_virtual_display') {
      return (
        <button
          type="button"
          className="btn btn-primary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleInstallVirtualDisplay()}
        >
          <MonitorUp size={11} className={busyAction === 'vdd_install' ? 'spin' : ''} />
          {busyAction === 'vdd_install' ? '正在安装驱动...' : '安装虚拟副屏驱动'}
        </button>
      );
    }
    if (item.action === 'verify_display_switch') {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleVerifyDisplaySwitch()}
        >
          <Monitor size={11} />
          {busyAction === 'vdd_verify' ? '验证中...' : '验证副屏切换'}
        </button>
      );
    }
    if (item.action === 'wake_boss') {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleWakeBoss()}
        >
          <ExternalLink size={11} />
          唤起 BOSS
        </button>
      );
    }
    if (item.action === 'fetch_published_jobs' || item.action === 'open_boss_jobs') {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={bossNavigationDisabled}
          title={isRunning ? bossNavigationHint : undefined}
          onClick={() => void handleFetchPublishedJobs()}
        >
          <RefreshCw size={11} className={busyAction === 'fetch_jobs' ? 'spin' : ''} />
          重试拉取岗位
        </button>
      );
    }
    if (item.action === 'apply_update') {
      return (
        <button
          type="button"
          className="btn btn-primary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleApplyUpdate()}
        >
          <ArrowUpCircle size={11} />
          {busyAction === 'update_apply' ? '正在启动更新...' : '立即重启并更新'}
        </button>
      );
    }
    if (item.action === 'download_update') {
      return (
        <button
          type="button"
          className="btn btn-primary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleDownloadUpdate()}
        >
          <Download size={11} />
          {busyAction === 'update_download' ? '下载校验中...' : '下载并校验更新'}
        </button>
      );
    }
    if (item.action === 'check_update') {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={bossNavigationDisabled}
          title={isRunning ? bossNavigationHint : undefined}
          onClick={() => void handleSelfCheck()}
        >
          <RefreshCw size={11} />
          重试检测更新
        </button>
      );
    }
    return null;
  };

  const resolveOutcomeCandidateName = (rec: GreetingRecordItem): string => {
    const mappedName =
      outcomeNames?.scope === outcomeScope && outcomeNames.rows === recentOutcomes
        ? outcomeNames.names[rec.id]
        : undefined;
    return (
      resolveExactCandidateName(
        rec.candidate_display_name,
        rec.candidate_name,
        mappedName,
        rec.candidate_alias,
      ) || '姓名未获取'
    );
  };

  const dashMetrics = resolveDashboardMetrics(runStatus, dashboardScope, takeoverCount);

  return (
    <div className="tab-stack hosting-flow-stack">
      {/* Step 1: One-Click Self-Check Card */}
      <CollapsibleCard
        title="一键自检"
        stepBadge="第一步"
        icon={<ClipboardCheck size={15} className="text-brand" />}
        summary={step1Summary}
        summaryTone={step1SummaryTone}
        open={step1Open}
        onToggle={setStep1Open}
        ariaLabel="第一步：一键自检"
        testId="step1-self-check-card"
      >
        <div className="card-row">
          <div className="boss-status-line">
            <span
              className={`dot ${
                bossWindow.attached
                  ? 'dot--ok'
                  : bossWindow.boss_running
                    ? 'dot--warn'
                    : 'dot--off'
              }`}
            />
            <span className="boss-status-text">
              {bossWindow.attached
                ? `已吸附 · ${dockSideLabel}（DPI ${Math.round(bossWindow.dpi_scale * 100)}%）`
                : bossWindow.boss_running
                  ? '后台托盘隐藏中'
                  : '未检测到运行中的客户端'}
            </span>
          </div>
          <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busyAction !== null}
              onClick={() => void handleWakeBoss()}
            >
              <ExternalLink size={12} />
              唤起
            </button>
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={bossNavigationDisabled}
              title={isRunning ? bossNavigationHint : '执行一键环境自检与开放中岗位缓存同步'}
              onClick={() => void handleSelfCheck()}
            >
              <RefreshCw size={12} className={isSelfCheckRunning ? 'spin' : ''} />
              {isSelfCheckRunning ? '自检中...' : '一键自检'}
            </button>
          </div>
        </div>

        {isRunning && (
          <div className="selfcheck-progress-hint" role="status">
            {bossNavigationHint}
          </div>
        )}

        {(busyAction === 'check' ||
          busyAction === 'fetch_jobs' ||
          busyAction === 'vdd_install') && (
          <div className="selfcheck-progress-hint" role="status" aria-live="polite">
            <RefreshCw size={12} className="spin" />
            <span>
              {busyAction === 'check'
                ? '正在逐项自检并缓存 BOSS 在招岗位，完成后将自动展开第二步...'
                : busyAction === 'fetch_jobs'
                  ? '正在拉取 BOSS 开放中岗位（最多 2 分钟）...'
                  : '正在安装并检测虚拟副屏（最多 2 分钟）...'}
            </span>
          </div>
        )}

        {lightItems.length > 0 ? (
          <div className="selfcheck-light-list" aria-label="一键自检逐项指示灯">
            {lightItems.map((item) => {
              const legacyItem = legacyActionByKey.get(item.id) ?? legacyActionByKey.get(item.key);
              return (
                <div
                  key={item.id || item.key}
                  className={`selfcheck-light-row selfcheck-light-row--${item.status}`}
                  data-status={item.status}
                >
                  <div className="selfcheck-light-row__top">
                    <span className="selfcheck-light-row__left">
                      <span
                        className={`selfcheck-light selfcheck-light--${item.status}`}
                        aria-label={`状态：${lightStatusLabel(item.status)}`}
                      />
                      <span className="selfcheck-label">{item.title || item.label}</span>
                    </span>
                    <span className={`selfcheck-status-pill selfcheck-status-pill--${item.status}`}>
                      {lightStatusLabel(item.status)}
                    </span>
                  </div>
                  {item.detail && (
                    <div
                      className={`selfcheck-light-row__detail ${
                        item.status === 'failed' ? 'is-failed' : ''
                      }`}
                    >
                      {item.detail}
                    </div>
                  )}
                  {legacyItem?.action && (
                    <div className="selfcheck-row__actions">
                      {renderSelfCheckAction(legacyItem)}
                    </div>
                  )}
                </div>
              );
            })}
            {allSelfCheckPassed && (
              <div
                className="selfcheck-all-passed-banner"
                role="status"
                data-testid="selfcheck-all-passed-banner"
              >
                <div className="selfcheck-all-passed-banner__title">
                  <CheckCircle2 size={15} />
                  <span>✅ 自检全部通过</span>
                </div>
                <div className="selfcheck-all-passed-banner__sub">
                  {lightItems.length} 项环境检查与岗位缓存全部就绪
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="empty-hint">
            点击「一键自检」逐项检测 BOSS 客户端、登录态、UIA3、画面捕获与在招岗位缓存；全部绿灯后自动进入第二步。
          </div>
        )}
      </CollapsibleCard>

      {/* Step 2: Open Job Mapping & Multi-Job Hosting Configuration */}
      {isPlatformOnline && !isGuestOnline && (
        <BossJobMappingPanel
          platformStatus={platformStatus}
          catalog={selectorCatalog}
          publishedJobs={publishedJobs}
          publishedJobsMeta={publishedJobsMeta}
          jobConfigs={jobConfigs}
          followupTriggers={followupTriggers}
          onFollowupTriggersChange={handleFollowupTriggersChange}
          publishedJobsLoading={busyAction === 'check' || busyAction === 'fetch_jobs'}
          publishedJobsDisabled={isRunning}
          isHostingRunning={isRunning}
          startingHosting={busyAction === 'start'}
          open={step2Open}
          onToggleOpen={setStep2Open}
          onFetchPublishedJobs={handleFetchPublishedJobs}
          onWakeBoss={handleWakeBoss}
          onRefreshCatalog={onRefreshSelectorCatalog}
          onStartHosting={handleStartHostingWithConfigs}
          onNotify={onNotify}
        />
      )}

      {/* Local Offline Fallback Panel (ONLY shown when user explicitly entered offline mode) */}
      {isOfflineMode && (
        <CollapsibleCard
          title="本机离线岗位目录（兜底）"
          stepBadge="第二步"
          icon={<FolderOpen size={15} className="text-brand" />}
          summary={`已发现 ${jobs.length} 个岗位`}
          open={offlineFallbackOpen}
          onToggle={setOfflineFallbackOpen}
          ariaLabel="本机离线岗位目录兜底"
        >
          <div className="field-group">
            <label className="field-label" htmlFor="hosting-job-select">
              本机离线岗位
            </label>
            <SearchableSelect
              id="hosting-job-select"
              ariaLabel="选择本机离线岗位"
              value={selectedJobId}
              options={offlineJobOptions}
              placeholder="本机离线目录暂无岗位文件"
              searchPlaceholder="搜索本地企业或岗位（支持首字母）"
              disabled={jobs.length === 0}
              onChange={onSelectJobId}
            />
          </div>
          <GreetingQuotaField
            key={JSON.stringify([
              platformStatus.base_url,
              platformStatus.user?.id,
              platformStatus.user?.username,
              platformStatus.offline_mode,
              quotaJobId,
              quotaJobTitle,
            ])}
            jobId={isGuestOnline ? '' : quotaJobId}
            jobTitle={quotaJobTitle}
            onNotify={onNotify}
          />
          <div className="followup-trigger-box" data-testid="offline-followup-triggers">
            <label className="job-action-check followup-trigger-row">
              <input
                type="checkbox"
                checked={followupTriggers.followup_after_greeting}
                disabled={busyAction !== null}
                onChange={(e) =>
                  handleFollowupTriggersChange({
                    ...followupTriggers,
                    followup_after_greeting: e.target.checked,
                  })
                }
              />
              <span>在招呼结束后跟进回复</span>
            </label>
            <div className="followup-trigger-time-row">
              <label className="job-action-check">
                <input
                  type="checkbox"
                  checked={followupTriggers.followup_at_time_enabled}
                  disabled={busyAction !== null}
                  onChange={(e) =>
                    handleFollowupTriggersChange({
                      ...followupTriggers,
                      followup_at_time_enabled: e.target.checked,
                    })
                  }
                />
                <span>在</span>
              </label>
              <FocusSafeInput
                type="text"
                inputMode="numeric"
                className={`followup-time-input ${
                  followupTriggers.followup_at_time_enabled &&
                  !isValidFollowupTime(followupTriggers.followup_at_time)
                    ? 'is-invalid'
                    : ''
                }`}
                aria-label="每日定时跟进时间"
                placeholder="18:00"
                maxLength={5}
                disabled={busyAction !== null}
                value={followupTriggers.followup_at_time}
                onChange={(e) =>
                  handleFollowupTriggersChange({
                    ...followupTriggers,
                    followup_at_time: e.target.value,
                  })
                }
              />
              <span className="followup-trigger-suffix">跟进回复</span>
            </div>
          </div>
          <button
            type="button"
            className="btn btn-primary full-width"
            disabled={busyAction !== null || isGuestOnline || isRunning}
            onClick={() => void handleOfflineStart()}
          >
            <Play size={14} />
            开始托管
          </button>
        </CollapsibleCard>
      )}

      {/* Step 3 Workbench — Strict Top-to-Bottom Order:
          1. 运行看板 (Dashboard)
          2. 托管操作 (Controls)
          3. 候选人判断摘要 (Candidate Outcomes) */}

      {/* Workbench Card 1 (Top): Run Dashboard with 本次 / 今日 / 累计 switch */}
      <CollapsibleCard
        title="运行看板"
        icon={<BarChart3 size={15} className="text-brand" />}
        summary={`已招呼 ${dashMetrics.greeted} · 已回复 ${dashMetrics.replied}`}
        summaryTone={isRunning ? 'ok' : 'neutral'}
        open={dashboardOpen}
        onToggle={setDashboardOpen}
        ariaLabel="运行看板"
        testId="workbench-dashboard-card"
        headerActions={
          <div className="dashboard-scope-switch" role="group" aria-label="运行看板统计范围">
            {DASHBOARD_SCOPES.map((item) => (
              <button
                key={item.key}
                type="button"
                aria-pressed={dashboardScope === item.key}
                className={`dashboard-scope-btn ${dashboardScope === item.key ? 'is-active' : ''}`}
                onClick={() => setDashboardScope(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
        }
      >
        <div className="dashboard-meta-strip">
          <span className="dashboard-meta-chip" title={runStatus.active_job_title || '未选定岗位'}>
            岗位：{runStatus.active_job_title || activeMapping?.boss_published_title || '待选定'}
          </span>
          <span
            className="dashboard-meta-chip"
            title={
              activeWordbook
                ? `${activeWordbook.display_label || '云端词库'} (${resolveWordbookVersionText(activeWordbook, '未同步')})`
                : '尚未同步云端词库'
            }
          >
            词库：{resolveWordbookVersionText(activeWordbook, '未同步')}
          </span>
          <span className="dashboard-meta-chip">
            <Clock size={10} /> {isRunning || isPaused ? `运行 ${elapsedLabel}` : '待机'}
          </span>
        </div>

        <div className="stats-grid stats-grid--rich" data-scope={dashboardScope}>
          <div className="stat-tile">
            <span className="stat-val" data-metric="viewed">{dashMetrics.viewed}</span>
            <span className="stat-lbl">已查看</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val" data-metric="judged">{dashMetrics.judged}</span>
            <span className="stat-lbl">已判断</span>
          </div>
          <div className="stat-tile stat-tile--accent">
            <span className="stat-val" data-metric="greeted">{dashMetrics.greeted}</span>
            <span className="stat-lbl">已招呼</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val" data-metric="skipped">{dashMetrics.skipped}</span>
            <span className="stat-lbl">已跳过</span>
          </div>
          <div className="stat-tile stat-tile--warn">
            <span className="stat-val" data-metric="review">{dashMetrics.review}</span>
            <span className="stat-lbl">转人工</span>
          </div>
          <div className="stat-tile stat-tile--accent">
            <span className="stat-val" data-metric="replied">{dashMetrics.replied}</span>
            <span className="stat-lbl">已回复</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val" data-metric="pending_takeover">{dashMetrics.pendingTakeover}</span>
            <span className="stat-lbl">待接管</span>
          </div>
        </div>
      </CollapsibleCard>

      {/* Workbench Card 2 (Middle): Run Controls */}
      <CollapsibleCard
        title="托管操作"
        icon={<Sliders size={15} className="text-brand" />}
        summary={isRunning ? '运行中' : isPaused ? '已暂停' : '待机'}
        summaryTone={isRunning ? 'ok' : isPaused ? 'warn' : 'neutral'}
        open={controlsOpen}
        onToggle={setControlsOpen}
        ariaLabel="托管操作"
        testId="workbench-controls-card"
      >
        <div className="field-row">
          <div className="field-group flex-1">
            <div className="field-label">当前阶段</div>
            <div className="phase-pill" title={runStatus.current_step}>
              <Activity size={12} />
              <span>{runStatus.current_step || '待机中'}</span>
            </div>
          </div>
          {runStatus.hosting_mode === 'reply_only' && isActiveRun && (
            <span className="cloud-pill cloud-pill--brand">纯自动回复挂机</span>
          )}
        </div>

        {isPaused && runStatus.pause_reason === 'overlay_stuck_same_candidate' && (
          <p role="status">上一张简历还未关闭。请返回 BOSS 推荐列表，再点「继续托管」。</p>
        )}

        {isPaused && runStatus.pause_reason === 'recommend_job_mapping_mismatch' && (
          <p role="status">
            自动切换 BOSS 推荐页岗位多轮重试未成功，已暂停以防串岗。请确认 BOSS「推荐」页顶部岗位下拉可正常展开后，再点「继续托管」。
          </p>
        )}

        <div className="control-grid">
          {!isRunning && !isPaused ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={busyAction !== null || isGuestOnline}
              onClick={() => {
                if (isPlatformOnline) {
                  setStep2Open(true);
                } else {
                  void handleOfflineStart();
                }
              }}
            >
              <Play size={14} />
              {isPlatformOnline ? '配置并启动' : '开始托管'}
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-warning"
              disabled={busyAction !== null}
              onClick={() => void handlePauseOrResume()}
            >
              {isPaused ? <Play size={14} /> : <Pause size={14} />}
              {isPaused ? '继续托管' : '暂停'}
            </button>
          )}

          <button
            type="button"
            className="btn btn-danger"
            disabled={(!isRunning && !isPaused) || busyAction !== null}
            onClick={() => void handleStop()}
          >
            <Square size={13} />
            终止
          </button>

          <button
            type="button"
            className="btn btn-secondary"
            disabled={busyAction !== null}
            onClick={() => void handleSwitchDisplay()}
            title={
              isOnSecondaryDisplay
                ? '将 BOSS 窗口拉回主屏并收起悬浮条'
                : '优先切到物理副屏，需要时自动启用已安装的虚拟副屏'
            }
          >
            <Monitor size={13} />
            {isOnSecondaryDisplay ? '拉回主屏' : '切换到副屏'}
          </button>
        </div>

        <div className="force-action-row">
          <button
            type="button"
            className="btn btn-sm full-width btn-force-outline"
            disabled={isRunning || busyAction !== null || isGuestOnline}
            title="清理残留异常告警，不重置回推荐页顶部第 1 张，直接从当前已打开的候选人简历（或当前浏览位置）开始评估打招呼并顺着往下一位推进"
            onClick={() => void handleForceStartFromCurrentResume()}
          >
            <Zap size={13} />
            {busyAction === 'force_start' ? '正在定位当前简历...' : '强制从当前开始打招呼'}
          </button>
        </div>

        {onToggleHudBar && (
          <button
            type="button"
            className={`btn btn-sm full-width hud-toggle-btn ${hudVisible ? 'btn-primary' : 'btn-secondary'}`}
            disabled={busyAction !== null}
            onClick={() => void onToggleHudBar(!hudVisible)}
          >
            <PanelTop size={13} />
            {hudVisible ? '关闭主屏顶部悬浮看板条' : '切换到主屏顶部悬浮看板条'}
          </button>
        )}

        {showVirtualDisplayInstall && (
          <div className="display-single-bar">
            <span className="display-single-hint">
              当前仅 1 块主屏，安装虚拟副屏后即可一键切副屏托管。
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busyAction !== null}
              onClick={() => void handleInstallVirtualDisplay()}
            >
              <MonitorUp size={11} />
              安装虚拟副屏
            </button>
          </div>
        )}
      </CollapsibleCard>

      {/* Workbench Card 3 (Bottom): Recent Candidate Decision Summaries */}
      <CollapsibleCard
        title="候选人判断摘要"
        icon={<UserCheck size={15} className="text-brand" />}
        summary={recentOutcomes && recentOutcomes.length > 0 ? `最近 ${Math.min(3, recentOutcomes.length)} 条` : '暂无'}
        open={outcomesOpen}
        onToggle={setOutcomesOpen}
        ariaLabel="候选人判断摘要"
        testId="workbench-outcomes-card"
        headerActions={
          onOpenGreetingRecords ? (
            <button
              type="button"
              className="link-btn-xs"
              onClick={onOpenGreetingRecords}
            >
              全部招呼记录
              <ChevronRight size={11} />
            </button>
          ) : undefined
        }
      >
        {recentOutcomes && recentOutcomes.length > 0 ? (
          <div className="recent-outcomes-list">
            {recentOutcomes.slice(0, 3).map((rec) => {
              const candidateName = resolveOutcomeCandidateName(rec);
              return (
                <button
                  key={rec.id}
                  type="button"
                  className="recent-outcome-row recent-outcome-row--clickable"
                  title={`点击查看 ${candidateName} 的截图简历与红绿关键词高亮`}
                  onClick={() =>
                    setSelectedResumeModal({ record: rec, nameOverride: candidateName })
                  }
                >
                  <span
                    className={`decision-pill ${
                      rec.decision === 'sent'
                        ? 'decision-pill--sent'
                        : rec.decision === 'review'
                          ? 'decision-pill--review'
                          : 'decision-pill--skipped'
                    }`}
                  >
                    {rec.decision === 'sent'
                      ? '已招呼'
                      : rec.decision === 'review'
                        ? '转人工'
                        : '已跳过'}
                  </span>
                  <span className="recent-outcome-alias">{candidateName}</span>
                  <span
                    className="recent-outcome-reason"
                    title={formatRecordReason(rec.reason_zh, '判定已记录')}
                  >
                    {formatRecordReason(rec.reason_zh, '判定已记录')}
                  </span>
                  <FileImage size={12} className="recent-outcome-resume-icon" aria-hidden="true" />
                </button>
              );
            })}
          </div>
        ) : (
          <div className="empty-hint">开始托管后，此处实时展示最近 3 位候选人的判定与原因。</div>
        )}
      </CollapsibleCard>

      <ResumeScreenshotModal
        record={selectedResumeModal?.record ?? null}
        candidateNameOverride={selectedResumeModal?.nameOverride}
        onClose={() => setSelectedResumeModal(null)}
      />
    </div>
  );
}
