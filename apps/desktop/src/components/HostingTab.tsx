import { BossRestartWait } from './BossRestartWait';
import { BOSS_DESKTOP_DOWNLOAD_URL, waitForBossWindow } from './waitForBossWindow';
import { useElapsedLabel } from './useElapsedLabel';
import { GreetingProgress } from './GreetingProgress';
import { greetingEstimate, replyGreetingBalance } from '../lib/greetingEstimate';
import { displayChecks, reminderCheck } from '../lib/checkPresentation';
import { useCheckVisibility } from './useCheckVisibility';
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { frontendTiming, type StartupData, type StartupSession } from '../lib/startupCheck';
import {
  Activity,
  ArrowUpCircle,
  BarChart3,
  Bell,
  BellOff,
  BriefcaseBusiness,
  ChevronDown,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock,
  Download,
  ExternalLink,
  FileImage,
  FolderOpen,
  MessageSquareText,
  Monitor,
  MonitorUp,
  PanelTop,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Square,
  Trash2,
  UserCheck,
  Zap,
} from 'lucide-react';
import type {
  AppConfigResult,
  BossPublishedJob,
  BossPublishedJobsResult,
  BossWindowEvent,
  ClearManualReminderScope,
  CloudMappingReference,
  DailyMappingResult,
  DashboardScope,
  GreetingRecordItem,
  HostingScheduleConfigResult,
  HostingScheduleSlot,
  HostingScheduleStatus,
  ReplyScope,
  HrSummaryRecordItem,
  JobConfigItem,
  JobSummary,
  PendingGreetingReceipt,
  PlatformStatusResult,
  ReplyConversationMessage,
  RunStatusResult,
  SelectorCatalogResult,
  SelfCheckItem,
  SelfCheckLightStatus,
  SelfCheckProgressEvent,
  SelfCheckProgressItem,
  SelfCheckResult,
  UpdateProgress,
} from '../types/ipc';
import { UpdateTransfer } from './UpdateTransfer';
import { FollowupPanel } from './FollowupPanel';
import { ipc, normalizeRunStatus } from '../lib/ipc';
import { HostingTour, type TourStep } from './HostingTour';
import {
  computeLocalScheduleSummary,
  createDefaultScheduleSlot,
  parseScheduleTimeMinutes,
  validateScheduleSlots,
} from '../lib/hostingSchedule';
import { formatDisplayTimestamp, resolveExactCandidateName } from '../lib/recordMeta';
import { describeInterruption, formatAlertCodeLabel, formatPhaseStep } from '../lib/phaseLabel';
import { formatRecordReason } from '../lib/recordReasons';
import {
  acceptsCheckProgress,
  applyMonthlyReceipt,
  checkItemComplete,
  refreshedJobCheck,
  createActiveVisualQueue,
  createSettledVisualQueue,
  deriveVisualSelfCheckItems,
  SELF_CHECK_ALL_PASSED_DWELL_MS,
  interruptedCheck,
  type SelfCheckVisualQueueState,
} from '../lib/selfCheckQueue';
import { describeActiveWordbookSource, resolveWordbookVersionText } from '../lib/wordbookNotice';
import { DashboardDetails, METRICS, type MetricKey } from './DashboardDetails';
import { BossJobMappingPanel, JobMappingSummary, type MappingTotals } from './BossJobMappingPanel';
import { CollapsibleCard } from './CollapsibleCard';
import { FocusSafeInput } from './FocusSafeField';
import { GreetingQuotaField } from './GreetingQuotaField';
import { PendingReceiptCard } from './PendingReceiptCard';
import {
  ReplyConversationModal,
  type ReplyConversationTarget,
} from './ReplyConversationModal';
import { ResumeScreenshotModal } from './ResumeScreenshotModal';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

const DASHBOARD_SCOPES: ReadonlyArray<{ key: DashboardScope; label: string }> = [
  { key: 'session', label: '本次' },
  { key: 'today', label: '今日' },
  { key: 'total', label: '累计' },
];

// Empty job_keys means all jobs. The mapping still controls each job’s actions.
function scheduledSlot(slot: HostingScheduleSlot): HostingScheduleSlot {
  return { ...slot, enabled: true, greet_enabled: true, reply_enabled: true };
}

export interface HostingTabProps {
  updateProgress?: UpdateProgress;
  startupSelfCheckStarted: React.RefObject<boolean>;
  startupSession: StartupSession;
  onStartupData: (data: StartupData) => void;
  onConfigLoaded: (config: AppConfigResult) => void;
  enableTour?: boolean;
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
  initialScheduleConfig?: HostingScheduleConfigResult | null;
  hudVisible?: boolean;
  takeoverCount?: number;
  mappingRequest?: { title: string; serial: number };
  onIssueChange?: () => void;
  onClearManualReminders?: (scope: ClearManualReminderScope) => Promise<void>;
  onToggleHudBar?: (visible: boolean, hosting?: boolean) => Promise<void>;
  onOpenGreetingRecords?: () => void;
  onOpenReplyRecords?: () => void;
  onPublishedJobsChange: (
    jobs: BossPublishedJob[],
    meta: Omit<BossPublishedJobsResult, 'jobs'> | null,
  ) => void;
  onSelectJobId: (id: string) => void;
  onRunStatusChange: (next: RunStatusResult) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onRefreshEffectiveWordbook?: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onSavedJobLists?: (lists: NonNullable<PlatformStatusResult['saved_job_lists']>) => void;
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
  return items.length > 0 && items.every(checkItemComplete);
}

// The control row stays in view even while the check card scrolls or collapses.
function CheckActivity({ checkId, stage, passed, total }: {
  checkId?: string; stage: string; passed: number; total: number;
}) {
  const marks = useRef<Record<string, number>>({});
  useLayoutEffect(() => {
    const times: Record<string, number> = { mount_ms: Date.now() };
    marks.current = times;
    const frame = window.requestAnimationFrame(() => { times.first_frame_ms = Date.now(); });
    return () => {
      window.cancelAnimationFrame(frame);
      if (checkId) void ipc.reportCheckPanel(checkId, { ...times, end_ms: Date.now() }).catch(() => {});
    };
  }, [checkId]);
  return (
    <div className="check-activity" role="status" aria-label="启动自检进行中">
      <RefreshCw size={13} className="spin" aria-hidden="true" />
      <strong>自检中</strong>
      <span>{stage}</span>
      <span>{passed}/{total}</span>
      <i aria-hidden="true" onAnimationStart={() => { marks.current.animation_ms ??= Date.now(); }} />
    </div>
  );
}

type CloudRetry = { id: string; read: ReturnType<StartupSession['beginRead']> };

export function canApplyCloudRecovery(pending: CloudRetry | null, ev: SelfCheckProgressEvent): boolean {
  const recovery = ev.cloud_recovery;
  return Boolean(pending && recovery && pending.id === recovery.id && pending.read.current() &&
    !ev.running && ev.items.some(item => item.key === 'cloud_jobs' && item.status === 'passed') &&
    Array.isArray(recovery.selector_catalog?.items) && recovery.daily_mappings?.ok &&
    Array.isArray(recovery.daily_mappings.items));
}

export function CloudReferencePanel({ reference }: { reference?: CloudMappingReference }) {
  const rows = reference?.items ?? [];
  const saved = reference?.saved_at ? new Date(reference.saved_at) : null;
  const timestamp = saved && Number.isFinite(saved.valueOf())
    ? saved.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) : '';
  return (
    <CollapsibleCard title="云端岗位待确认" icon={<BriefcaseBusiness size={16} />}
      summary={rows.length ? '仅供查看' : '暂不可托管'} summaryTone="warn" alwaysShowSummary
      defaultOpen testId="cloud-reference">
      <div className="selfcheck-progress-hint" role="status">
        云端确认后才能开始托管。若仍未恢复，请点击「一键自检」。
      </div>
      {rows.length > 0 && (
        <details style={{ overflowWrap: 'anywhere' }}>
          <summary style={{ cursor: 'pointer' }}>上次确认的映射 · {rows.length} 个岗位{timestamp && ' · ' + timestamp}</summary>
          <dl style={{ maxHeight: 180, overflowY: 'auto', margin: 0 }}>
            {rows.map((row, index) => (
              <React.Fragment key={index}>
                <dt style={{ marginTop: 8, fontWeight: 600 }}>{row.boss_published_title}</dt>
                <dd style={{ margin: 0, fontSize: '0.9em' }}>
                  {[row.company_name, row.job_title].filter(Boolean).join(' · ')}
                </dd>
              </React.Fragment>
            ))}
          </dl>
        </details>
      )}
    </CollapsibleCard>
  );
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
      exchanged: scoped.exchanged ?? 0,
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
      exchanged: runStatus.stats.exchanged ?? 0,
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
    exchanged: 0,
    pendingTakeover: fallbackTakeoverCount,
  };
}

export function HostingTab({
  updateProgress,
  startupSelfCheckStarted,
  startupSession,
  onStartupData,
  onConfigLoaded,
  enableTour = false,
  recordsAccount,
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
  initialScheduleConfig = null,
  hudVisible = false,
  takeoverCount = 0,
  mappingRequest,
  onIssueChange,
  onClearManualReminders,
  onToggleHudBar,
  onOpenGreetingRecords,
  onOpenReplyRecords,
  onPublishedJobsChange,
  onSavedJobLists,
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

  const stopRevision = useRef(0);
  const [stopping, setStopping] = useState(false);
  const [forceContinuing, setForceContinuing] = useState(false);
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
  const [selectedReplyModal, setSelectedReplyModal] = useState<ReplyConversationTarget | null>(
    null,
  );
  const [jobConfigs, setJobConfigs] = useState<JobConfigItem[]>(
    () => initialJobConfigs ?? runStatus.job_configs ?? [],
  );
  const [pendingReceipts, setPendingReceipts] = useState<PendingGreetingReceipt[]>(
    () => (Array.isArray(runStatus.pending_receipts) ? runStatus.pending_receipts : []),
  );
  const [resolvingReceiptMode, setResolvingReceiptMode] = useState<'sent' | 'not_sent' | null>(null);

  // Strict 3-stage progressive disclosure:
  // Stage 1 (initial idle): only Step 1 (一键自检) open
  // Stage 2 (self-check all passed): only Step 2 (岗位映射填写) open
  // Stage 3 (hosting active / running / paused): only Step 3 (运行看板) & Step 4 (候选人判断摘要) open
  const initialAllGreen = Boolean(
    initialSelfCheckProgress &&
      !initialSelfCheckProgress.running &&
      initialSelfCheckProgress.complete !== false && isSelfCheckAllPassed(initialSelfCheckProgress.items),
  );
  const [step1Open, setStep1Open] = useState<boolean>(!isActiveRun && !initialAllGreen);
  const [tourStep, setTourStep] = useState<TourStep | null>(null);
  const [step2Open, setStep2Open] = useState<boolean>(!isActiveRun && initialAllGreen);
  const [dashboardOpen, setDashboardOpen] = useState<boolean>(isActiveRun);
  const [mappingTotals, setMappingTotals] = useState<MappingTotals>({
    autoGreetCount: 0, totalGreetTarget: 0, autoReplyCount: 0,
  });
  const startMapping = useRef<() => Promise<void>>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const controls = controlsRef.current;
    const shell = controls?.closest<HTMLElement>('.shell-root--drawer');
    if (!controls || !shell) return;
    // The progress row and wrapped labels change the space needed for focus and notifications.
    const measure = () => {
      const height = controls.getBoundingClientRect().height;
      if (height) shell.style.setProperty('--hosting-actions-height', Math.ceil(height) + 'px');
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(controls, { box: 'border-box' });
    return () => {
      observer.disconnect();
      shell.style.removeProperty('--hosting-actions-height');
    };
  }, []);
  const focusDashboard = () => {
    setDashboardOpen(true);
    requestAnimationFrame(async () => {
      const card = document.querySelector<HTMLElement>('[data-testid="workbench-dashboard-card"]');
      if (!card) return;
      // The scroll height grows during expansion. Wait before aligning the card above the dock.
      const transitions = card.querySelector('.collapsible-card__collapse')?.getAnimations() ?? [];
      await Promise.allSettled(transitions.map(animation => animation.finished));
      if (!card.isConnected || card.dataset.open !== 'true') return;
      card.querySelector<HTMLButtonElement>('.collapsible-card__trigger')?.focus({ preventScroll: true });
      card.scrollIntoView({ block: 'start', behavior: 'instant' });
      const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      card.animate(
        [{ outline: '2px solid var(--brand)' }, { outline: '2px solid transparent' }],
        { duration: 900, easing: reduced ? 'steps(1, end)' : 'ease-out' },
      );
    });
  };
  const [outcomesOpen, setOutcomesOpen] = useState<boolean>(isActiveRun);
  const [offlineFallbackOpen, setOfflineFallbackOpen] = useState<boolean>(false);

  // Requirement 4: Dashboard 3-scope switch (本次 / 今日 / 累计)
  const [openMetric, setOpenMetric] = useState<{ key: MetricKey; account: string } | null>(null);
  const [dashboardScope, setDashboardScope] = useState<DashboardScope>(initialDashboardScope);

  // Multi-slot scheduled hosting state
  const [scheduleEnabled, setScheduleEnabled] = useState<boolean>(
    Boolean(initialScheduleConfig?.enabled),
  );
  const [replyScope, setReplyScope] = useState<ReplyScope>(initialScheduleConfig?.reply_scope ?? 'all_day');
  const [scheduleSlots, setScheduleSlots] = useState<HostingScheduleSlot[]>(
    () => initialScheduleConfig?.slots ?? [],
  );
  const [scheduleStatus, setScheduleStatus] = useState<HostingScheduleStatus | null>(
    () => initialScheduleConfig?.status ?? null,
  );
  // Until the user toggles the card, follow the loaded schedule, including an async first load.
  const [scheduleOpen, setScheduleOpen] = useState<boolean | undefined>(undefined);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const scheduleWrites = useRef(Promise.resolve());
  const scheduleRevision = useRef(0);
  const [scheduleSaving, setScheduleSaving] = useState<boolean>(false);
  const [clearingReminders, setClearingReminders] = useState<boolean>(false);

  const autoTransitionedKeyRef = useRef<string>(
    initialAllGreen
      ? `${initialSelfCheckProgress?.checked_at ?? ''}:${initialSelfCheckProgress?.items.length ?? 0}`
      : '',
  );
  const collapseTimerRef = useRef<number | null>(null);
  const bossDownloadPromptedRef = useRef(false);
  const latestBackendSelfCheckRef = useRef<SelfCheckProgressEvent | null>(initialSelfCheckProgress);
  const activeCheckRef = useRef<string | null>(null);
  const prevPhaseRef = useRef(runStatus.phase);

  const recentOutcomes =
    recordsAccount && recordsAccount === runStatus.records_account
      ? runStatus.recent_outcomes
      : !recordsAccount && !runStatus.records_account
        ? runStatus.recent_outcomes
        : undefined;
  const outcomeIds = JSON.stringify((recentOutcomes ?? []).slice(0, 10).map((row) => row.id));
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

  // Requirement 4: Reset dashboard scope to `本次` (`session`) whenever account changes
  useEffect(() => {
    setDashboardScope(initialDashboardScope);
    setOpenMetric(null);
  }, [recordsAccount, outcomeAccount, initialDashboardScope]);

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
    const wasActive = prev === 'running' || prev === 'paused';
    const nowActive = runStatus.phase === 'running' || runStatus.phase === 'paused';
    if (!wasActive && nowActive) {
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setOutcomesOpen(true);
    }
  }, [runStatus.phase]);

  const hostingSession = busyAction === 'start' || busyAction === 'force_start' || isActiveRun
    || runStatus.phase === 'stopping' || Boolean(scheduleStatus?.armed)
    || (runStatus.phase === 'error' && !!(runStatus.active_alert || runStatus.run_id));
  const canStopHosting = isActiveRun || Boolean(scheduleStatus?.armed)
    || (runStatus.phase === 'error' && !!(runStatus.active_alert || runStatus.run_id));
  const mappingLocked = hostingSession || stopping;
  const hudSession = useRef(false);
  useEffect(() => {
    if (hudSession.current === hostingSession && !(hostingSession && !hudVisible)) return;
    hudSession.current = hostingSession;
    void onToggleHudBar?.(hostingSession, hostingSession);
  }, [hostingSession, hudVisible, onToggleHudBar]);

  const bossNavigationDisabled = isRunning || busyAction !== null;
  const bossNavigationHint = '托管运行中，请先暂停后再执行自检';

  const elapsedLabel = useElapsedLabel(runStatus);
  const estimate = greetingEstimate(runStatus);
  const replyBalance = isActiveRun && runStatus.hosting_mode === 'reply_only'
    ? replyGreetingBalance(runStatus) : null;

  const isOfflineMode = Boolean(platformStatus.offline_mode);
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode,
  );
  const isGuestOnline = Boolean(
    isPlatformOnline &&
      (platformStatus.is_guest || platformStatus.user?.role === 'guest'),
  );

  useEffect(() => {
    if (Array.isArray(runStatus.pending_receipts)) {
      setPendingReceipts(runStatus.pending_receipts);
    }
  }, [runStatus.pending_receipts]);

  const [mappingFocus, setMappingFocus] = useState<{ title: string; serial: number }>();
  const lastRequest = useRef(0);
  const showMapping = useCallback((title: string) => {
    setOpenMetric(null);
    if (!isPlatformOnline || isGuestOnline) {
      onNotify('请先登录有岗位配置权限的账号。', 'warn');
      return;
    }
    setStep2Open(true);
    setMappingFocus({ title, serial: Date.now() });
  }, [isPlatformOnline, isGuestOnline, onNotify]);
  useEffect(() => {
    if (mappingRequest && mappingRequest.serial !== lastRequest.current) {
      lastRequest.current = mappingRequest.serial;
      showMapping(mappingRequest.title);
    }
  }, [mappingRequest, showMapping]);

  const [preventLock, setPreventLock] = useState(true);
  const [keepAwake, setKeepAwake] = useState<boolean | null>(null);
  const [smartBackground, setSmartBackground] = useState(true);
  const [autoBackground, setAutoBackground] = useState(false);
  const appliedBackground = useRef(false);
  const [savingPower, setSavingPower] = useState(false);
  useEffect(() => {
    let live = true;
    void ipc.configGet().then(cfg => {
      if (!live) return;
      onConfigLoaded(cfg);
      setKeepAwake(cfg.behavior.keep_awake ?? true);
      setPreventLock(cfg.behavior.prevent_lock ?? true);
      setAutoBackground(cfg.behavior.background_hosting ?? false);
      setSmartBackground(cfg.behavior.smart_background ?? true);
    }).catch(() => { if (live) onNotify('无法读取托管选项', 'error'); });
    return () => { live = false; };
  }, [onConfigLoaded, onNotify]);
  const saveOption = async (key: 'keep_awake' | 'prevent_lock' | 'smart_background' | 'background_hosting', checked: boolean) => {
    setSavingPower(true);
    try {
      const cfg = await ipc.configSave({ behavior: { [key]: checked } });
      onConfigLoaded(cfg);
      if (key === 'keep_awake') setKeepAwake(cfg.behavior.keep_awake ?? checked);
      else if (key === 'prevent_lock') setPreventLock(cfg.behavior.prevent_lock ?? checked);
      else if (key === 'smart_background') setSmartBackground(cfg.behavior.smart_background ?? checked);
      else {
        setAutoBackground(cfg.behavior.background_hosting ?? checked);
        if (checked) setSmartBackground(true);
      }
    } catch { onNotify('托管选项未保存', 'error'); }
    finally { setSavingPower(false); }
  };

  const reminderId = isPlatformOnline && !isGuestOnline ? platformStatus.user?.id : null;
  const reminderAccount = reminderId ? JSON.stringify([platformStatus.base_url, reminderId]) : '';
  const [checkResult, setCheckResult] = useState<{
    account: string; data: Awaited<ReturnType<typeof ipc.xiaobaStatus>>;
  } | null>(null);
  const [reminderBusy, setReminderBusy] = useState(false);
  const [reminderError, setReminderError] = useState('');
  const reminderRequest = useRef(0);
  const reminder = checkResult?.account === reminderAccount ? checkResult.data : null;
  const checkReminder = useCallback(async (enabled?: boolean, kind: 'exchange' | 'schedule' | 'anomaly' | 'job_switch' = 'exchange') => {
    if (!reminderId) return;
    const request = ++reminderRequest.current;
    setReminderBusy(true);
    setReminderError('');
    try {
      const data = await ipc.xiaobaStatus(reminderId, enabled, kind, enabled === undefined
        ? activeCheckRef.current ?? undefined : undefined);
      if (request === reminderRequest.current) setCheckResult({ account: reminderAccount, data });
    } catch (error) {
      if (request === reminderRequest.current) {
        setCheckResult(null);
        setReminderError(String(error).includes('xiaoba_login_required')
          ? '平台登录已过期，请重新登录后检查小八提醒'
          : enabled === undefined ? '暂时无法检查企微连接' : '未能确认设置，请重新检查');
      }
    } finally {
      if (request === reminderRequest.current) setReminderBusy(false);
    }
  }, [reminderAccount, reminderId]);

  useEffect(() => {
    setCheckResult(null);
    setReminderError('');
    void checkReminder();
    return () => { reminderRequest.current++; };
  }, [checkReminder]);

  const reminderItem = reminderCheck(reminder);
  const reminderRetry = (
    <button type="button" className="btn btn-sm" disabled={reminderBusy}
      onClick={() => void checkReminder()}>{reminderBusy ? '检查中' : '重新检查'}</button>
  );

  const refreshPendingReceipts = useCallback(async () => {
    if (isGuestOnline) return;
    const res = await ipc.runPendingReceipts().catch(() => null);
    if (res?.ok && Array.isArray(res.pending_receipts)) {
      setPendingReceipts(res.pending_receipts);
    }
  }, [isGuestOnline]);

  useEffect(() => {
    if (isGuestOnline || (!isPlatformOnline && !isOfflineMode)) return;
    if (Array.isArray(runStatus.pending_receipts)) return;
    void refreshPendingReceipts();
  }, [
    isGuestOnline,
    isOfflineMode,
    isPlatformOnline,
    platformStatus.user?.id,
    refreshPendingReceipts,
    runStatus.pending_receipts,
  ]);

  const handlePendingReceiptBlockedError = useCallback(
    async (err: unknown): Promise<boolean> => {
      const errText = err instanceof Error ? err.message : String(err ?? '');
      if (!errText.includes('greeting_receipt_pending')) {
        return false;
      }
      await refreshPendingReceipts();
      const latestStatus = await ipc.runStatus().catch(() => null);
      if (latestStatus) {
        onRunStatusChange(
          normalizeRunStatus(
            latestStatus as unknown as Partial<RunStatusResult> & Record<string, unknown>,
            runStatus,
          ),
        );
      }
      onNotify('打招呼结果待确认，可稍后核对', 'warn');
      return true;
    },
    [onNotify, onRunStatusChange, refreshPendingReceipts, runStatus],
  );

  const handleResolvePendingReceipt = useCallback(
    async (resolution: 'sent' | 'not_sent', targetToken: string) => {
      if (resolvingReceiptMode !== null) return;
      setResolvingReceiptMode(resolution);
      try {
        const res = await ipc.resolvePendingReceipt(resolution, targetToken);
        const remaining = Array.isArray(res.pending_receipts) ? res.pending_receipts : [];
        setPendingReceipts(remaining);
        if (res.run_status) {
          onRunStatusChange(
            normalizeRunStatus(
              res.run_status as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              runStatus,
            ),
          );
        } else {
          const refreshed = await ipc.runStatus().catch(() => null);
          if (refreshed) {
            onRunStatusChange(
              normalizeRunStatus(
                refreshed as unknown as Partial<RunStatusResult> & Record<string, unknown>,
                runStatus,
              ),
            );
          }
        }
        onNotify(
          resolution === 'sent'
            ? '本条已记为已招呼'
            : '本条已记为未发出，已释放名额',
          'info',
        );
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), 'error');
      } finally {
        setResolvingReceiptMode(null);
      }
    },
    [onNotify, onRunStatusChange, resolvingReceiptMode, runStatus],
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

  const startupConfigsReceived = useRef(false);
  const pendingCloudRetry = useRef<CloudRetry | null>(null);
  const [cloudFailure, setCloudFailure] = useState<{ reference?: CloudMappingReference } | null>(null);
  const cloudBlocked = isPlatformOnline && !isGuestOnline && !!cloudFailure;
  const applyStartupRead = useCallback((
    read: ReturnType<StartupSession['beginRead']>, data: StartupData,
  ) => {
    const accepted = read.accept(data);
    onStartupData(accepted);
    const configs = accepted.daily_mappings?.job_configs;
    if (Array.isArray(configs)) {
      startupConfigsReceived.current = true;
      setJobConfigs(configs);
    }
  }, [onStartupData]);

  // Only a skipped check lacks a cloud step. Never retry a timed-out
  // cloud step immediately on the same pipe or overwrite edits from a later session.
  const loadWithoutSelfCheck = useCallback((read: ReturnType<StartupSession['beginRead']>) => {
    if (!read.current()) return;
    void ipc.platformSelectorCatalog().then(selector_catalog =>
      applyStartupRead(read, { selector_catalog })).catch(() => {});
    void ipc.platformDailyMappings().then(daily_mappings =>
      applyStartupRead(read, { daily_mappings })).catch(() => {});
  }, [applyStartupRead]);

  const activeSessionHydrated = useRef(false);
  useEffect(() => {
    if (!isActiveRun || !isPlatformOnline || isGuestOnline || startupSelfCheckStarted.current ||
        activeSessionHydrated.current) return;
    activeSessionHydrated.current = true;
    loadWithoutSelfCheck(startupSession.beginRead(true));
  }, [isActiveRun, isPlatformOnline, isGuestOnline, startupSelfCheckStarted, loadWithoutSelfCheck, startupSession]);

  // Use the config snapshot returned by the check whenever available.
  const hydrateCachedJobsAndConfigs = useCallback(
    async (cachedFromEvent?: BossPublishedJob[]) => {
      if (Array.isArray(cachedFromEvent) && cachedFromEvent.length > 0) {
        onPublishedJobsChange(cachedFromEvent, publishedJobsMeta);
      } else if (publishedJobs.length === 0) {
        // Do not hydrate the UI from the previous sidecar cache before the current BOSS account
        // has been identified.  That cache is intentionally process-local and can belong to a
        // different BOSS login.  The startup self-check/fetch supplies the current account's
        // authoritative list and replaces this state.
      }
      if (isPlatformOnline && !isGuestOnline && !startupConfigsReceived.current) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
        }
      }
    },
    [isPlatformOnline, isGuestOnline, onPublishedJobsChange, publishedJobs.length, publishedJobsMeta],
  );

  // Outline and status lights immediately follow the same backend snapshot. Never run a
  // second timer through a batch of checks that has already completed.
  const showCheckProgress = useCallback((ev: SelfCheckProgressEvent) => {
    if (!activeCheckRef.current) {
      const updated = applyMonthlyReceipt(latestBackendSelfCheckRef.current, ev);
      if (updated) {
        latestBackendSelfCheckRef.current = updated;
        setSelfCheckProgress(updated);
        setVisualQueue(createSettledVisualQueue(updated.items));
        setSelfCheck(prev => prev ? { ...prev, complete: updated.complete, check_items: updated.items } : prev);
        return true;
      }
    }
    if (!ev.cloud_recovery &&
        !acceptsCheckProgress(activeCheckRef.current, latestBackendSelfCheckRef.current, ev)) return false;
    latestBackendSelfCheckRef.current = ev;
    setSelfCheckProgress(ev);
    setVisualQueue(createSettledVisualQueue(ev.items));
    return true;
  }, []);

  // Listen to real-time `event.self_check_progress` push events from sidecar
  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;

    const applyProgress = (ev: SelfCheckProgressEvent) => {
      if (!active || !ev || !Array.isArray(ev.items)) return;
      if (ev.cloud_recovery) {
        const pending = pendingCloudRetry.current;
        if (!pending || !canApplyCloudRecovery(pending, ev)) return;
        pendingCloudRetry.current = null;
        applyStartupRead(pending.read, ev.cloud_recovery);
        setCloudFailure(null);
        setSelfCheck(prev => prev ? {
          ...prev, ok: ev.ok === true, check_items: ev.items, cloud_jobs_meta: { ok: true },
          cloud_retry_id: undefined, cloud_reference: undefined,
        } : prev);
        onNotify('云端岗位已重新同步', 'info');
      }
      if (!showCheckProgress(ev)) return;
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
  }, [onPublishedJobsChange, publishedJobsMeta, applyStartupRead, onNotify, showCheckProgress]);

  // Fallback polling of `system.self_check_status` while self-check is running
  useEffect(() => {
    if (busyAction !== 'check') return;
    let active = true;
    let polling = false;
    const id = window.setInterval(() => {
      if (polling || !latestBackendSelfCheckRef.current?.running) return;
      polling = true;
      void ipc
        .systemSelfCheckStatus()
        .then((snap) => {
          if (active && snap && !snap.cloud_recovery && Array.isArray(snap.items) && snap.items.length > 0) {
            showCheckProgress(snap);
          }
        })
        .catch(() => {})
        .finally(() => { polling = false; });
    }, 450);
    return () => {
      active = false;
      window.clearInterval(id);
    };
  }, [busyAction, showCheckProgress]);

  // A receipt can arrive while the foreground RPC is returning or the tab is remounting.
  useEffect(() => {
    if (busyAction === 'check' || selfCheckProgress?.running ||
        !selfCheckProgress?.items.some(i => i.monthly_outcome === 'queued')) return;
    let active = true;
    let timer: number;
    const poll = async () => {
      try {
        const snapshot = await ipc.systemSelfCheckStatus();
        if (active && snapshot?.check_id === selfCheckProgress.check_id && showCheckProgress(snapshot)) return;
      } catch { /* Retry while this check is still waiting for its receipt. */ }
      if (active) timer = window.setTimeout(poll, 2500);
    };
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [busyAction, selfCheckProgress, showCheckProgress]);

  // Dwell 700ms on the green "自检全部通过" banner before auto-collapsing Step 1 & expanding Step 2
  useEffect(() => {
    const latest = latestBackendSelfCheckRef.current ?? selfCheckProgress;
    if (cloudBlocked || !visualQueue.visualAllPassed || visualQueue.animating || reminderBusy) return;
    if (busyAction === 'check' || latest?.running || latest?.ok === false || latest?.complete === false ||
        reminderItem?.status === 'failed') return;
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
        // The user may already be reading dashboard details while the check finishes.
        setOutcomesOpen(false);
      }
      void hydrateCachedJobsAndConfigs(cached);
    }, SELF_CHECK_ALL_PASSED_DWELL_MS);
  }, [busyAction, cloudBlocked, reminderBusy, reminderItem?.status, visualQueue.visualAllPassed, visualQueue.animating, visualQueue.backendItems.length, selfCheckProgress, hydrateCachedJobsAndConfigs, isActiveRun]);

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

  const isSelfCheckRunning =
    busyAction === 'check' || Boolean(selfCheckProgress?.running) || visualQueue.animating;
  const checks = displayChecks(lightItems, reminderItem, Boolean(reminderAccount && reminderBusy));
  const allSelfCheckPassed = !cloudBlocked && selfCheckProgress?.ok !== false && selfCheckProgress?.complete !== false && isSelfCheckAllPassed(checks) && !isSelfCheckRunning && !reminderBusy;
  const selfCheckPassedCount = checks.filter(checkItemComplete).length;
  const pendingCheck = checks.find(item => item.status === 'passed' && !checkItemComplete(item));
  const selfCheckTotalCount = checks.length;
  const currentCheck = checks.find(item => item.status === 'running' && item.id !== 'xiaoba') ??
    checks.find(item => item.status === 'running') ?? checks.find(item => item.status === 'failed');
  const checkListRef = useCheckVisibility(step1Open, isSelfCheckRunning, currentCheck?.id);
  const selfCheckSummaryText = `${pendingCheck && !isSelfCheckRunning ? '已完成' : '检测通过'} ${selfCheckPassedCount}/${selfCheckTotalCount}`;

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
    runStatus.on_secondary_display ?? (runStatus.display_target === 'secondary'),
  );
  const restoreTaskbar = !isOnSecondaryDisplay && runStatus.background_hidden === true;
  const backgroundOnPrimary = smartBackground || autoBackground;
  useEffect(() => {
    if (!hostingSession) { appliedBackground.current = false; return; }
    if (!autoBackground || appliedBackground.current || !hudVisible || !isRunning || stopping ||
        busyAction === 'stop' || runStatus.active_alert) return;
    // Hide only after startup is confirmed and the recovery control is visible.
    // A later manual return to the foreground lasts for the rest of this session.
    appliedBackground.current = true;
    if (isOnSecondaryDisplay || restoreTaskbar) return;
    const revision = stopRevision.current;
    void ipc.runSwitchDisplay('background').then(result => {
      if (revision !== stopRevision.current) return;
      if (result.ok === false) onNotify(result.message || '后台启动失败，保留前台运行', 'warn');
    }).catch(() => onNotify('后台启动失败，保留前台运行', 'warn'));
  }, [autoBackground, hostingSession, hudVisible, isRunning, isOnSecondaryDisplay, restoreTaskbar,
    stopping, busyAction, runStatus.active_alert, onNotify]);
  const showVirtualDisplayInstall =
    !isOnSecondaryDisplay && secondaryDisplayAvailable === false && !selfCheck?.vdd_driver_installed;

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
      await waitForBossWindow(ipc, true);
      onNotify('BOSS 主窗口已打开', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleFetchPublishedJobs = async () => {
    if (mappingLocked) return;
    const previous = latestBackendSelfCheckRef.current;
    const revision = stopRevision.current;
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
      if (activeCheckRef.current || previous !== latestBackendSelfCheckRef.current || revision !== stopRevision.current) return;
      onPublishedJobsChange(list || [], meta);
      const next = refreshedJobCheck(previous, res);
      if (next) {
        latestBackendSelfCheckRef.current = next;
        setSelfCheckProgress(next);
        setVisualQueue(createSettledVisualQueue(next.items));
        const updated = next.items.find(item => item.id === 'boss_published_jobs')!;
        setSelfCheck(prev => prev ? {
          ...prev, check_items: next.items, published_jobs: list, published_jobs_meta: meta,
          items: prev.items.map(it => it.key === updated.id || it.id === updated.id
            ? { ...it, status: checkItemComplete(updated) ? 'pass' : 'warn', light_status: updated.status,
                detail: updated.detail, action: checkItemComplete(updated) ? undefined : it.action }
            : it),
        } : prev);
      }
      if (isPlatformOnline && !isGuestOnline) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
        }
      }
      if (res.ok && res.total_count > 0) {
        onNotify(res.message || `已拉取 ${res.total_count} 个 BOSS 已发布岗位`, (res.platform_scoped ? res.jobs_missing : res.partial) ? 'warn' : 'info');
      } else {
        onNotify(res.message || '暂未读取到已发布岗位', res.ok ? 'warn' : 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSelfCheck = async (startup = false, recoveryId?: string) => {
    if (isRunning || activeCheckRef.current) return;
    const checkId = crypto.randomUUID();
    const revision = stopRevision.current;
    activeCheckRef.current = checkId;
    startupSession.noteCheckStart();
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
      check_id: checkId,
      ok: null,
      running: true,
      checked_at: '',
      items: startedQueue.backendItems,
    };
    setSelfCheckProgress(latestBackendSelfCheckRef.current);
    pendingCloudRetry.current = null;
    const read = isPlatformOnline && !isGuestOnline ? startupSession.beginRead(true) : null;
    startupConfigsReceived.current = false;
    try {
      const pending = ipc.systemSelfCheck({
        startup,
        include_startup_data: !!read,
        frontend_timing: frontendTiming(startup ? startupSession.marks : undefined),
        check_id: checkId,
        recovery_id: recoveryId,
        include_screenshot: true,
        fetch_jobs: true,
        sync_performance: true,
        verify_display_switch: false,
        check_updates: false,
      });
      if (!reminderBusy && !startup) void checkReminder();
      const result = await pending;
      if (revision !== stopRevision.current) return;
      if (read) {
        if (!read.current()) return;
        if (result.cloud_jobs_meta?.ok === false || result.cloud_reference || result.cloud_retry_id) {
          setCloudFailure({ reference: result.cloud_reference });
          if (result.cloud_retry_id) pendingCloudRetry.current = { id: result.cloud_retry_id, read };
        } else if (result.cloud_jobs_meta?.ok === true || result.selector_catalog || result.daily_mappings) {
          applyStartupRead(read, result);
          if (result.cloud_jobs_meta?.ok === true || (result.selector_catalog && result.daily_mappings?.ok)) {
            setCloudFailure(null);
          }
        } else if (startup && !result.cancelled) {
          loadWithoutSelfCheck(read);
        }
      }
      if (result.cancelled) {
        const stopped: SelfCheckProgressEvent = {
          ok: false, running: false, checked_at: result.checked_at,
          items: result.items.map(item => ({ ...item, id: item.key, title: item.label, status: 'failed' as const })),
        };
        latestBackendSelfCheckRef.current = stopped;
        setSelfCheckProgress(stopped);
        setSelfCheck(result);
        setVisualQueue(createSettledVisualQueue(stopped.items));
        onNotify('已取消等待，本次自检已停止', 'info');
        return;
      }
      const hostingBlock = result.items.find((item) => item.key === 'hosting_run_active');
      if (hostingBlock) {
        onNotify(hostingBlock.detail, 'warn');
        setVisualQueue(createSettledVisualQueue([]));
        return;
      }
      setSelfCheck(result);
      const bossClientMissing = result.items.some(
        (item) => item.key === 'boss_proc' && item.status === 'fail' && item.action === 'wake_boss',
      );
      if (bossClientMissing && !bossDownloadPromptedRef.current
          && (await ipc.findBoss().catch(() => null))?.found === false) {
        bossDownloadPromptedRef.current = true;
        if (
          window.confirm(
            '未检测到 BOSS 客户端。是否打开官方桌面客户端下载页面？',
          )
        ) {
          await ipc.openExternalUrl(BOSS_DESKTOP_DOWNLOAD_URL);
        }
      } else if (!bossClientMissing) {
        bossDownloadPromptedRef.current = false;
      }
      // The self-check response contains the authoritative list fetched in this run.
      // Prefer it over the sidecar cache even when the cache is an empty array, otherwise
      // the UI can show zero jobs while the manual「拉取岗位」button returns the correct list.
      const nextOpenJobs = Array.isArray(result.published_jobs)
        ? result.published_jobs
        : result.cached_open_jobs;
      if (Array.isArray(nextOpenJobs)) {
        onPublishedJobsChange(nextOpenJobs, result.published_jobs_meta ?? null);
      } else if (!result.ok && result.items.some(item => item.key === 'boss_proc' && item.status === 'fail')) {
        // A failed workbench probe has no live inventory, even on a repeated check.
        onPublishedJobsChange([], null);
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
        check_id: checkId,
        complete: result.complete,
        ok: result.ok,
        running: false,
        checked_at: result.checked_at,
        items: finalItems,
        cached_open_jobs: nextOpenJobs,
        published_jobs: nextOpenJobs,
      };
      latestBackendSelfCheckRef.current = finalProgress;
      setSelfCheckProgress(finalProgress);
      setVisualQueue(createSettledVisualQueue(finalItems));

      const allPassed = isSelfCheckAllPassed(finalItems);
      if (result.ok && finalItems.some(item => item.scope_unverified)) {
        onNotify('请重新登录平台后自检。月报暂未同步。', 'warn');
      } else if (result.ok && (!allPassed || result.complete === false)) {
        const pending = finalItems.find(item => !checkItemComplete(item));
        const detail = pending?.detail?.trim().replace(/\s*·\s*[\d.]+\s*秒$/, '');
        onNotify(detail ? `${detail}。可继续使用托管。` : '自检有待处理项，请查看自检明细。可继续使用托管。',
          pending?.monthly_outcome === 'queued' ? 'info' : 'warn');
      } else if (result.update_check?.ready_to_restart) {
        onNotify(
          `发现并已自动校验新版本 v${result.update_check.latest_version}，点击自检明细中的「立即重启并更新」即可升级`,
          'info',
        );
      } else {
        onNotify(
          allPassed && result.ok
            ? '工作台检查完成，即将展开托管配置'
            : '自检发现待处理项，请按下方红色异常提示处理',
          allPassed && result.ok ? 'info' : 'warn',
        );
      }
    } catch (err) {
      // An interrupted IPC call may still be executing in the sidecar. Never duplicate its reads.
      if (revision === stopRevision.current) onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      activeCheckRef.current = null;
      const latest = latestBackendSelfCheckRef.current;
      if (latest?.running) {
        const stopped = interruptedCheck(latest);
        latestBackendSelfCheckRef.current = stopped;
        setSelfCheckProgress(stopped);
        setVisualQueue(createSettledVisualQueue(stopped.items));
      }
      if (revision === stopRevision.current) setBusyAction(null);
    }
  };

  // Queue the asynchronous check before panels enqueue their passive effects
  // (config, reminder and schedule reads). The login-scoped guard survives remounts.
  useLayoutEffect(() => {
    if (startupSelfCheckStarted.current) return;
    if (!isPlatformOnline || isGuestOnline || isActiveRun || busyAction !== null) return;
    startupSelfCheckStarted.current = true;
    void handleSelfCheck(true);
  }, [startupSelfCheckStarted, isPlatformOnline, isGuestOnline, isActiveRun, busyAction]);

  // A desktop left open overnight does not go through the login check again.
  // Share the same guard with manual checks and resume after a suspended timer.
  const monthCheck = useRef<() => void>(() => {});
  useLayoutEffect(() => {
    monthCheck.current = () => {
      if (!isPlatformOnline || isGuestOnline || mappingLocked || scheduleSaving || busyAction !== null ||
          isSelfCheckRunning || activeCheckRef.current || !startupSession.previousMonthDue()) return;
      void handleSelfCheck();
    };
  });
  useEffect(() => {
    const tick = () => monthCheck.current();
    const timer = window.setInterval(tick, 60_000);
    window.addEventListener('focus', tick);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', tick);
    };
  }, []);

  const handleDownloadUpdate = async () => {
    setBusyAction('update_download');
    try {
      const res = await ipc.updaterDownload(selfCheck?.update_check);
      if (res.ok && res.ready_to_restart) {
        onNotify(res.message || '更新包已下载并校验完成，请重启应用更新', 'info');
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
    onNotify('正在安装虚拟副屏（若弹出系统授权提示，请点击允许）...', 'info');
    try {
      const installRes = await ipc.displayInstallVirtualDisplay({ verify_after: false });
      if (!installRes.ok) {
        onNotify(installRes.message || '虚拟副屏安装未成功', 'error');
      } else {
        onNotify(
          installRes.message || '虚拟副屏已安装，切到副屏时将自动开启',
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

  const handleSaveJobOrder = useCallback(
    async (configs: JobConfigItem[], accountLabel: string, orderKeys: string[]) => {
      startupSession.mappingChanged();
      try {
        const savedSnap = await ipc.platformJobConfigsSave({
          boss_account_label: accountLabel,
          items: configs,
          order_only: true,
          order_keys: orderKeys,
        });
        if (savedSnap?.ok && Array.isArray(savedSnap.items)) {
          setJobConfigs(savedSnap.items);
        }
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), 'warn');
      }
    },
    [onNotify, startupSession],
  );

  const saveAndVerifyMapping = async (configs: JobConfigItem[], accountLabel: string) => {
    startupSession.mappingChanged();
    const saved = await ipc.platformJobConfigsSave({ boss_account_label: accountLabel, items: configs });
    if (!saved?.ok || !Array.isArray(saved.items)) throw new Error('岗位配置保存失败，请重试。');
    if (saved.mapping_check && !saved.mapping_check.ok) {
      const keys = new Set(saved.mapping_check.issues.map(issue => issue.boss_job_key));
      const titles = configs.filter(cfg => keys.has(cfg.boss_job_key)).map(cfg => cfg.boss_published_title);
      throw new Error('以下岗位的云端绑定或开关未保存，请重新保存。' + titles.slice(0, 3).join('、'));
    }
    return saved;
  };

  const handleStartHostingWithConfigs = async (
    configs: JobConfigItem[],
    accountLabel: string,
  ) => {
    const revision = stopRevision.current;
    if (cloudBlocked) {
      onNotify('云端岗位待确认，请先完成自检', 'warn');
      return false;
    }
    if (isGuestOnline) {
      onNotify('当前账号无法启动托管，请在设置中查看账号权限', 'warn');
      return false;
    }
    if (scheduleEnabled) {
      if (scheduleSlots.length === 0) {
        const msg = '已勾选「定时运行」，请至少添加一个运行时段';
        setStep2Open(true);
        setScheduleOpen(true);
        setScheduleError(msg);
        onNotify(msg, 'warn');
        return false;
      }
      const validationError = validateScheduleSlots(scheduleSlots);
      if (validationError) {
        setStep2Open(true);
        setScheduleOpen(true);
        setScheduleError(validationError);
        onNotify(validationError, 'warn');
        return false;
      }
    }
    setBusyAction('start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (revision !== stopRevision.current) return false;
      if (conflicts.length > 0) {
        onNotify(`检测到旧版程序冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return false;
      }
      // Yesterday's cards can remain on screen overnight, even though the engine expires them.
      const cached = await ipc.bossCachedPublishedJobs();
      if (revision !== stopRevision.current) return false;
      const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
      if (cached.fetched_date && cached.fetched_date !== today &&
          configs.some(item => !item.boss_job_key?.startsWith('manual:'))) {
        onNotify('已跨天，正在重新核对今天的在招岗位', 'info');
        const { jobs, ...meta } = await ipc.bossFetchPublishedJobs({ allow_navigation: true, sync_performance: false });
        if (revision !== stopRevision.current) return false;
        if (!meta.ok || !jobs?.length) {
          onNotify('未能确认今日岗位，已保留原配置，请刷新本地岗位', 'warn');
          return false;
        }
        onPublishedJobsChange(jobs, meta);
        if (configs.some(item => (item.auto_greet || item.auto_reply || item.auto_followup) && !item.boss_job_key?.startsWith('manual:') &&
              !jobs.some(job => job.key && job.key === item.boss_job_key))) {
          onNotify('今天的在招岗位有变化，请核对映射后再启动', 'warn');
          return false;
        }
      }
      const savedSnap = await saveAndVerifyMapping(configs, accountLabel);
      if (savedSnap.saved_job_lists) onSavedJobLists?.(savedSnap.saved_job_lists);
      if (revision !== stopRevision.current) return false;
      if (savedSnap?.ok && Array.isArray(savedSnap.items)) {
        setJobConfigs(savedSnap.items);
      }

      if (scheduleEnabled) {
        ++scheduleRevision.current;
        const schedRes = await ipc.scheduleConfigSave({
          enabled: true,
          slots: scheduleSlots.map(scheduledSlot),
          reply_scope: replyScope,
          start_now: true,
        });
        if (revision !== stopRevision.current) return false;
        if (schedRes?.ok) {
          setScheduleEnabled(Boolean(schedRes.enabled));
          setScheduleSlots(Array.isArray(schedRes.slots) ? schedRes.slots : scheduleSlots);
          setScheduleStatus(schedRes.status ?? null);
          setScheduleError(null);
        }
        // Only the scheduler may choose between greetings and reply-only.
        setStep1Open(false);
        setStep2Open(false);
        setDashboardOpen(true);
        setOutcomesOpen(true);
        onNotify(schedRes?.status?.summary_text || '定时运行计划已开启', 'info');
        return true;
      }

      const next = await ipc.runStart(undefined, undefined, {
        start_mode: 'normal',
        job_configs: configs,
        boss_account_label: accountLabel,
      });
      if (revision !== stopRevision.current) return false;
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (Array.isArray(normalized.job_configs) && normalized.job_configs.length > 0) {
        setJobConfigs(normalized.job_configs);
      }
      // Auto-collapse self-check & job mapping and expand workbench
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setOutcomesOpen(true);

      const isReplyOnly = normalized.hosting_mode === 'reply_only';
      onNotify(
        isReplyOnly
          ? '纯自动回复已启动，正在监听未读消息和当前会话'
          : '托管任务已启动，已自动切换至运行看板',
        'info',
      );
      return true;
    } catch (err) {
      if (revision !== stopRevision.current) return false;
      if (!(await handlePendingReceiptBlockedError(err))) {
        onNotify(err instanceof Error ? err.message : String(err), 'error');
      }
      return false;
    } finally {
      if (revision === stopRevision.current) setBusyAction(null);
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
      onNotify('请先在「托管配置 → 岗位映射」中为在招岗位绑定云端岗位', 'warn');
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
    const revision = stopRevision.current;
    if (scheduleSaving) return;
    const jobId = resolveOfflineOrActiveJobId(false);
    if (!jobId) return;
    setBusyAction('start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (revision !== stopRevision.current) return;
      if (conflicts.length > 0) {
        onNotify(`检测到旧版程序冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      if (scheduleEnabled) {
        if (scheduleSlots.length === 0) {
          const msg = '已勾选「定时运行」，请至少添加一个运行时段';
          setScheduleError(msg);
          onNotify(msg, 'warn');
          return;
        }
        const validationError = validateScheduleSlots(scheduleSlots);
        if (validationError) {
          setScheduleError(validationError);
          onNotify(validationError, 'warn');
          return;
        }
        ++scheduleRevision.current;
        const schedRes = await ipc.scheduleConfigSave({
          enabled: true,
          slots: scheduleSlots.map(scheduledSlot),
          reply_scope: replyScope,
          start_now: true,
        });
        if (revision !== stopRevision.current) return;
        if (schedRes?.ok) {
          setScheduleEnabled(Boolean(schedRes.enabled));
          setScheduleSlots(Array.isArray(schedRes.slots) ? schedRes.slots : scheduleSlots);
          setScheduleStatus(schedRes.status ?? null);
          setScheduleError(null);
        }
        // Only the scheduler may choose between greetings and reply-only.
        setStep1Open(false);
        setStep2Open(false);
        setDashboardOpen(true);
        setOutcomesOpen(true);
        onNotify(schedRes?.status?.summary_text || '定时运行计划已开启', 'info');
        return;
      }
      const next = await ipc.runStart(jobId, undefined, {
        boss_published_title: quotaJobTitle || undefined,
        auto_reply_enabled: jobConfigs.some(c => c.auto_reply && c.cloud_job_id != null),
      });
      if (revision !== stopRevision.current) return;
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      setStep1Open(false);
      setStep2Open(false);
      setDashboardOpen(true);
      setOutcomesOpen(true);
      onNotify(
        next.phase === 'idle' && next.target_count === 0
          ? '当前岗位或轮转岗位均无剩余招呼额度'
          : '托管任务已启动',
        'info',
      );
    } catch (err) {
      if (revision !== stopRevision.current) return;
      if (!(await handlePendingReceiptBlockedError(err))) {
        onNotify(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      if (revision === stopRevision.current) setBusyAction(null);
    }
  };

  const handleForceStartFromCurrentResume = async () => {
    const revision = stopRevision.current;
    if (isRunning || isPaused) {
      setForceContinuing(true);
      try {
        const next = await ipc.runForceStartFromCurrentResume({
          continue_active: true, run_id: runStatus.run_id || undefined,
        });
        if (revision !== stopRevision.current) return;
        onRunStatusChange(normalizeRunStatus({ ...next }, runStatus));
        if (!next.active_alert) onClearStaleAlert?.();
        onNotify(next.detail === 'reply_only_continued' ? '自动回复已继续' : '已请求跳过当前步骤，继续本次托管', 'info');
        return true;
      } catch (err) {
        if (revision !== stopRevision.current) return;
        onNotify(err instanceof Error ? err.message : String(err), 'warn');
      } finally {
        setForceContinuing(false);
      }
      return;
    }
    if (busyAction === 'check') return;
    if (isPlatformOnline && jobConfigs.some(c => c.auto_reply && c.cloud_job_id != null)
        && !jobConfigs.some(c => c.auto_greet && c.cloud_job_id != null)) {
      // The mapping form submits the current selection and respects the schedule.
      await startMapping.current?.();
      return (await ipc.runStatus()).phase === 'running';
    }
    const jobId = resolveOfflineOrActiveJobId(true);
    if (!jobId) return;

    setBusyAction('force_start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (revision !== stopRevision.current) return;
      if (conflicts.length > 0) {
        onNotify(`检测到旧版程序冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const anyAutoReply = jobConfigs.some(c => c.auto_reply && c.cloud_job_id != null);
      const next = await ipc.runForceStartFromCurrentResume({
        job_id: jobId,
        boss_published_title: activeMapping?.boss_published_title || undefined,
        allow_auto_align_mapping: true,
        auto_reply_enabled: anyAutoReply,
      });
      if (revision !== stopRevision.current) return;
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (normalized.phase === 'running' || normalized.phase === 'paused') {
        setStep1Open(false);
        setStep2Open(false);
        setDashboardOpen(true);
        setOutcomesOpen(true);
      }
      if (!normalized.active_alert && onClearStaleAlert) {
        onClearStaleAlert();
      }
      const clearedLabels = Array.isArray(next.cleared_anomalies)
        ? next.cleared_anomalies
            .map((code) => formatAlertCodeLabel(code))
            .filter((label) => Boolean(label))
        : [];
      const clearedHint =
        Array.isArray(next.cleared_anomalies) && next.cleared_anomalies.length > 0
          ? clearedLabels.length > 0
            ? `（已清理历史异常：${clearedLabels.join('、')}）`
            : '（已清理历史异常提醒）'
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
      return normalized.phase === 'running';
    } catch (err) {
      if (revision !== stopRevision.current) return;
      if (!(await handlePendingReceiptBlockedError(err))) {
        onNotify(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      if (revision === stopRevision.current) setBusyAction(null);
    }
  };
  const remoteAction = useRef<() => Promise<boolean | undefined>>(handleForceStartFromCurrentResume);
  const remoteState = useRef({ active: isActiveRun, runId: runStatus.run_id, disabled: true });
  useLayoutEffect(() => {
    remoteAction.current = handleForceStartFromCurrentResume;
    remoteState.current = { active: isActiveRun, runId: runStatus.run_id,
      disabled: stopping || forceContinuing || busyAction === 'force_start' || isGuestOnline ||
        (!isActiveRun && busyAction === 'check') };
  });
  useEffect(() => {
    let disposed = false;
    const listener = ipc.onRemoteContinue?.(async id => {
      if (disposed) return;
      const claim = await ipc.remoteContinue(id).catch(() => null);
      if (!claim?.ok) return;
      let status: 'executed' | 'blocked' | 'changed' = 'changed';
      try {
        const state = remoteState.current;
        if (!disposed && state.active === claim.active &&
            (!claim.run_id || claim.run_id === state.runId)) {
          status = 'blocked';
          if (!state.disabled && await remoteAction.current()) status = 'executed';
        }
      } finally {
        await ipc.remoteContinue(id, status).catch(() => {});
      }
    });
    return () => { disposed = true; void listener?.then(unlisten => unlisten()); };
  }, []);


  const handlePauseOrResume = async () => {
    const revision = stopRevision.current;
    setBusyAction('pause');
    try {
      const next = isPaused ? await ipc.runResume() : await ipc.runPause();
      if (revision !== stopRevision.current) return;
      const normalized = normalizeRunStatus(
        next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
        runStatus,
      );
      onRunStatusChange(normalized);
      if (Array.isArray(normalized.job_configs) && normalized.job_configs.length > 0) {
        setJobConfigs(normalized.job_configs);
      } else if (isPlatformOnline && !isGuestOnline) {
        const cfgSnap = await ipc.platformJobConfigsGet().catch(() => null);
        if (revision !== stopRevision.current) return;
        if (cfgSnap?.ok && Array.isArray(cfgSnap.items)) {
          setJobConfigs(cfgSnap.items);
        }
      }
    } catch (err) {
      if (revision !== stopRevision.current) return;
      if (!(await handlePendingReceiptBlockedError(err))) {
        onNotify(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      if (revision === stopRevision.current) setBusyAction(null);
    }
  };

  const handleStop = async () => {
    if (stopping || !canStopHosting) return;
    ++stopRevision.current;
    const check = latestBackendSelfCheckRef.current;
    if (activeCheckRef.current && check) {
      const stopped = interruptedCheck(check);
      latestBackendSelfCheckRef.current = stopped;
      setSelfCheckProgress(stopped);
      setVisualQueue(createSettledVisualQueue(stopped.items));
    }
    ++scheduleRevision.current;
    setScheduleSaving(false);
    setStopping(true);
    setBusyAction('stop');
    try {
      let next = await ipc.runStop(true);
      // Ignore a schedule refresh that started before termination was acknowledged.
      ++scheduleRevision.current;
      setScheduleStatus(null);
      while (next.phase === 'stopping') {
        await new Promise(resolve => window.setTimeout(resolve, 300));
        next = await ipc.runStatus();
      }
      onRunStatusChange(normalizeRunStatus({ ...next }, runStatus));
      if (next.code === 'termination_failed') {
        onNotify('终止未完成，请检查托管状态和日志', 'error');
      } else {
        onNotify('托管已终止，当前进度已保留', 'info');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setStopping(false);
      setBusyAction(null);
    }
  };

  const handleSwitchDisplay = async () => {
    const revision = stopRevision.current;
    setBusyAction('display');
    try {
      const desiredTarget = isOnSecondaryDisplay ? 'primary'
        : restoreTaskbar ? 'primary'
        : backgroundOnPrimary ? 'background' : 'secondary';
      const rawNext = await ipc.runSwitchDisplay(desiredTarget);
      if (revision !== stopRevision.current) return;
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
          rawNext.message || '后台运行切换暂未完成，请确认外接副屏已连接或虚拟副屏已安装',
          'warn',
        );
      } else {
        onNotify(
          rawNext.message ||
            (normalized.on_secondary_display
              ? 'BOSS 已切换至副屏'
              : 'BOSS 已拉回主屏'),
          'info',
        );
      }
    } catch (err) {
      if (revision !== stopRevision.current) return;
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (revision === stopRevision.current) setBusyAction(null);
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
          {busyAction === 'vdd_install' ? '正在安装虚拟副屏...' : '安装虚拟副屏'}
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
    if (item.action === 'recover_boss' && item.recovery_id) {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null || isRunning}
          onClick={() => {
            if (window.confirm('强制重启当前 BOSS 可能丢失未发送的消息和未保存的内容。确认继续吗？')) {
              void handleSelfCheck(false, item.recovery_id);
            }
          }}
        >
          <RefreshCw size={11} />
          强制重启 BOSS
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
          打开boss
        </button>
      );
    }
    if (item.action === 'fetch_published_jobs' || item.action === 'open_boss_jobs') {
      return (
        <button
          type="button"
          className="btn btn-secondary btn-xs selfcheck-action-btn"
          disabled={mappingLocked || bossNavigationDisabled}
          title={mappingLocked ? '终止托管后可刷新本地岗位' : undefined}
          onClick={() => void handleFetchPublishedJobs()}
        >
          <RefreshCw size={11} className={busyAction === 'fetch_jobs' ? 'spin' : ''} />
          重试刷新本地岗位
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
    if ((item.action === 'download_update' || item.action === 'check_update') &&
        updateProgress && ['downloading', 'verifying'].includes(updateProgress.stage)) {
      return <UpdateTransfer progress={updateProgress} />;
    }
    if (item.action === 'download_update') {
      return (
        <div className="update-download-actions">
        <button
          type="button"
          className="btn btn-primary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleDownloadUpdate()}
        >
          <Download size={11} />
          {busyAction === 'update_download' ? '下载校验中...' : '下载并校验更新'}
        </button>
        </div>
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

  const hrSummaryRecords = useMemo<HrSummaryRecordItem[]>(() => {
    const accountMatched =
      (recordsAccount && recordsAccount === runStatus.records_account) ||
      (!recordsAccount && !runStatus.records_account);
    if (!accountMatched) return [];

    const scopedFeed = runStatus.recent_hr_records_by_scope?.[dashboardScope];
    if (Array.isArray(scopedFeed)) {
      return scopedFeed.slice(0, 10).map((entry) => {
        if (entry.kind === 'greeting' && entry.greeting_record) {
          const resolved = resolveOutcomeCandidateName(entry.greeting_record);
          return {
            ...entry,
            candidate_name:
              resolveExactCandidateName(entry.candidate_name, resolved) || '候选人',
          };
        }
        return entry;
      });
    }

    if (dashboardScope !== 'session' && runStatus.recent_hr_records_by_scope) {
      return [];
    }

    return (recentOutcomes ?? []).slice(0, 10).map((rec) => {
      const candidateName = resolveOutcomeCandidateName(rec);
      const dec = rec.decision;
      const statusLabel =
        dec === 'sent'
          ? '已招呼'
          : dec === 'review'
            ? '转人工'
            : dec === 'unknown'
              ? '待确认'
              : '已跳过';
      const statusTone =
        dec === 'sent' ? 'sent' : dec === 'review' || dec === 'unknown' ? 'review' : 'skipped';
      const formattedTs = formatDisplayTimestamp(rec.timestamp);
      const shortTime =
        formattedTs.length >= 16 ? formattedTs.slice(11, 16) : formattedTs.slice(0, 16);
      return {
        id: `greet:${rec.id}`,
        kind: 'greeting',
        type_label: '招呼',
        status_code: dec,
        status_label: statusLabel,
        status_tone: statusTone,
        candidate_name: candidateName,
        job_title: rec.job_title || '',
        timestamp: rec.timestamp || '',
        time_label: shortTime,
        summary_zh: rec.reason_zh || '判定已记录',
        exchange_badges: [],
        greeting_record: rec,
        reply_record: null,
        takeover_item: null,
      };
    });
  }, [
    dashboardScope,
    outcomeNames,
    outcomeScope,
    recentOutcomes,
    recordsAccount,
    runStatus.recent_hr_records_by_scope,
    runStatus.records_account,
  ]);

  const handleOpenHrSummaryItem = (entry: HrSummaryRecordItem) => {
    if (entry.kind === 'greeting' && entry.greeting_record) {
      setSelectedResumeModal({
        record: entry.greeting_record,
        nameOverride: entry.candidate_name,
      });
      return;
    }
    if (entry.reply_record) {
      const rec = entry.reply_record;
      const displayName =
        resolveExactCandidateName(
          entry.candidate_name,
          rec.candidate_display_name,
          rec.candidate_name,
          rec.candidate_alias,
        ) || '候选人';
      const timeText = formatDisplayTimestamp(rec.sent_at ?? rec.timestamp);
      const fallbackMessages: ReplyConversationMessage[] = [];
      if (rec.question_summary && !rec.question_summary.startsWith('[')) {
        fallbackMessages.push({
          id: `fallback-q-${rec.id}`,
          direction: 'candidate',
          kind: 'text',
          content: rec.question_summary,
          reply_source: 'candidate',
          reply_source_label: '候选人',
          timestamp: timeText,
          sent_at: rec.sent_at ?? null,
        });
      }
      if (rec.reply_text) {
        fallbackMessages.push({
          id: `fallback-r-${rec.id}`,
          direction: 'recruiter',
          kind: 'text',
          content: rec.reply_text,
          reply_source: 'hosting',
          timestamp: timeText,
          sent_at: rec.sent_at ?? null,
        });
      }
      setSelectedReplyModal({
        request: {
          conversation_id: rec.conversation_id ?? null,
          conversation_key: rec.conversation_key ?? null,
          candidate_uid: rec.candidate_uid ?? null,
          candidate_name: displayName !== '候选人' && displayName !== '姓名未获取' ? displayName : null,
          job_title: rec.job_title || entry.job_title || null,
          record_id: rec.id,
          ...(recordsAccount ? { records_account: recordsAccount } : {}),
        },
        displayName,
        jobTitle: rec.job_title || entry.job_title || '',
        fallbackMessages,
        fallbackExchanged: {
          wechat_exchanged: rec.wechat_exchanged,
          phone_exchanged: rec.phone_exchanged,
          resume_exchanged: rec.resume_exchanged,
          exchanged_wechat: rec.exchanged_wechat,
          exchanged_phone: rec.exchanged_phone,
          exchanged_resume: rec.exchanged_resume,
        },
        fallbackResumeRecord: rec.greet_record ?? null,
      });
      return;
    }
    if (entry.takeover_item) {
      const tk = entry.takeover_item;
      const displayName =
        resolveExactCandidateName(
          entry.candidate_name,
          tk.candidate_display_name,
          tk.candidate_name,
          tk.candidate_alias,
        ) || '候选人';
      setSelectedReplyModal({
        request: {
          conversation_id: tk.conversation_id ?? null,
          candidate_name: displayName !== '候选人' && displayName !== '姓名未获取' ? displayName : null,
          job_title: tk.job_title || entry.job_title || null,
          ...(recordsAccount ? { records_account: recordsAccount } : {}),
        },
        displayName,
        jobTitle: tk.job_title || entry.job_title || '',
      });
    }
  };

  useEffect(() => {
    let active = true;
    const initialRevision = ++scheduleRevision.current;
    setScheduleSaving(false);
    const loadSchedule = async () => {
      try {
        await scheduleWrites.current;
        const res = await ipc.scheduleConfigGet();
        if (!active || initialRevision !== scheduleRevision.current || !res?.ok) return;
        setScheduleEnabled(Boolean(res.enabled));
        setReplyScope(res.reply_scope ?? 'all_day');
        setScheduleSlots(Array.isArray(res.slots) ? res.slots : []);
        setScheduleStatus(res.status ?? null);
        setScheduleError(null);
      } catch {
        // Ignore transient startup failure
      }
    };
    if (!initialScheduleConfig) {
      void loadSchedule();
    }
    const timer = window.setInterval(() => {
      const revision = scheduleRevision.current;
      void ipc
        .scheduleConfigGet()
        .then((res) => {
          if (!active || !res?.ok) return;
          if (revision === scheduleRevision.current && res.status) setScheduleStatus(res.status);
        })
        .catch(() => {});
    }, 15000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [outcomeAccount, initialScheduleConfig]);

  const persistSchedule = useCallback(
    async (nextEnabled: boolean, nextSlots: HostingScheduleSlot[], scope: ReplyScope = replyScope) => {
      const revision = ++scheduleRevision.current;
      const validationError = validateScheduleSlots(nextSlots);
      setScheduleStatus(null);
      setReplyScope(scope);
      setScheduleError(validationError);
      setScheduleSaving(true);
      // Keep writes ordered even when a time input fires several changes rapidly.
      // An incomplete input must also withdraw any previous active schedule.
      const write = scheduleWrites.current.then(async () => {
        if (revision !== scheduleRevision.current) return;
        try {
          const res = await ipc.scheduleConfigSave({
            enabled: nextEnabled,
            reply_scope: scope,
            ...(validationError ? {} : { slots: nextSlots.map(scheduledSlot) }),
            start_now: false,
          });
          if (revision === scheduleRevision.current && res?.ok) setScheduleStatus(res.status ?? null);
        } catch (err) {
          if (revision !== scheduleRevision.current) return;
          const msg = '定时设置保存失败，请核对原计划：' + (err instanceof Error ? err.message : String(err));
          setScheduleError(msg);
          onNotify(msg, 'error');
        } finally {
          if (revision === scheduleRevision.current) setScheduleSaving(false);
        }
      });
      scheduleWrites.current = write;
      await write;
    },
    [onNotify, replyScope],
  );

  const handleToggleScheduleEnabled = (checked: boolean) => {
    const nextSlots =
      checked && scheduleSlots.length === 0 ? [createDefaultScheduleSlot([])] : scheduleSlots;
    setScheduleEnabled(checked);
    setScheduleSlots(nextSlots);
    setScheduleStatus(null);
    void persistSchedule(checked, nextSlots);
  };

  const scheduleJobs = publishedJobs.filter(j => !j.status || j.status === 'active').map(j => ({
    key: j.boss_job_id ? 'id:' + j.boss_job_id : j.boss_job_key || j.key,
    title: j.boss_published_title || j.title,
  })).filter(j => j.key);

  const handleAddScheduleSlot = () => {
    const nextSlots = [...scheduleSlots, createDefaultScheduleSlot(scheduleSlots)];
    setScheduleSlots(nextSlots);
    setScheduleStatus(null);
    void persistSchedule(scheduleEnabled, nextSlots);
  };

  const handleUpdateScheduleSlot = (
    slotId: string,
    patch: Partial<HostingScheduleSlot>,
  ) => {
    const current = scheduleSlots.find((s) => s.id === slotId);
    if (!current) return;
    const candidate: HostingScheduleSlot = { ...current, ...patch };
    const nextSlots = scheduleSlots.map((s) => (s.id === slotId ? candidate : s));
    setScheduleSlots(nextSlots);
    setScheduleStatus(null);
    void persistSchedule(scheduleEnabled, nextSlots);
  };

  const handleRemoveScheduleSlot = (slotId: string) => {
    const nextSlots = scheduleSlots.filter((s) => s.id !== slotId);
    setScheduleSlots(nextSlots);
    setScheduleStatus(null);
    void persistSchedule(scheduleEnabled, nextSlots);
  };

  const handleClearHostingReminders = async (scope: ClearManualReminderScope = 'all') => {
    setClearingReminders(true);
    try {
      if (onClearManualReminders) {
        await onClearManualReminders(scope);
      } else {
        const res = await ipc.remindersClearManual(scope, recordsAccount || undefined);
        if (res.run_status) {
          onRunStatusChange(
            normalizeRunStatus(
              res.run_status as unknown as Partial<RunStatusResult> & Record<string, unknown>,
              runStatus,
            ),
          );
        }
        onNotify(scope === 'greeting' ? '已清空招呼转人工提醒' : '已清空全部转人工提醒', 'info');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setClearingReminders(false);
    }
  };

  const dashMetrics = resolveDashboardMetrics(runStatus, dashboardScope, takeoverCount);
  const dashboardCount = (key: MetricKey) =>
    key === 'pending_takeover' ? dashMetrics.pendingTakeover : dashMetrics[key];
  const metricButton = (key: MetricKey, variant = '', wide = false) => {
    const label = METRICS[key];
    const count = dashboardCount(key);
    return (
      <button
        type="button"
        className={('stat-tile ' + variant).trim()}
        aria-haspopup="dialog"
        aria-label={label + ' ' + count + (wide ? ' 次' : '') + '，查看明细'}
        title={key === 'exchanged' ? '已交换微信、电话或简历，按会话去重' : '查看' + label + '明细'}
        onClick={() => setOpenMetric({ key, account: recordsAccount })}
      >
        {wide && <span className="stat-lbl stat-lbl--wide">{label}</span>}
        <span className="stat-val-line">
          <span className="stat-val" data-metric={key}>{count}</span>
          {wide && <span className="stat-unit">次</span>}
        </span>
        {!wide && <span className="stat-lbl">{label}</span>}
      </button>
    );
  };
  const newTakeovers = runStatus.metrics_by_scope?.[dashboardScope]?.pending_takeover_unread
    ?? (dashboardScope === 'session' ? runStatus.stats.pending_takeover_unread : undefined)
    ?? dashMetrics.pendingTakeover;
  const backlog = runStatus.metrics_by_scope?.total;
  const outsideScope = Math.max(0, (backlog?.pending_takeover ?? 0) - dashMetrics.pendingTakeover);
  const totalPendingManualReminders = dashMetrics.review + newTakeovers;
  const scheduleLocked = isGuestOnline || isActiveRun || busyAction === 'start' || runStatus.phase === 'stopping';
  const scheduleSummaryLine = !scheduleStatus?.enabled
    ? '尚未启动，点击「开始托管」后生效'
    : computeLocalScheduleSummary(scheduleEnabled, scheduleSlots, scheduleStatus, new Date(), replyScope);
  const formattedCurrentStep = formatPhaseStep(runStatus.current_step, runStatus.pause_reason);
  const interruption = describeInterruption(runStatus);
  const interruptionAt = formatDisplayTimestamp(interruption?.at);
  const dashboardStatus = {
    idle: interruption?.kind === 'stopped' ? '已终止' : '待机中',
    running: runStatus.hosting_mode === 'reply_only' ? '纯自动回复挂机' : '托管中',
    paused: '已暂停',
    stopping: '停止中',
    error: '运行异常',
  }[runStatus.phase];
  const dashboardDetail = formattedCurrentStep.replace(/^已暂停\s*·\s*/, '');
  const showDashboardDetail = !interruption && runStatus.phase !== 'idle' && dashboardDetail
    && !(isRunning && /暂停|已终止|已安全终止/.test(formattedCurrentStep))
    && ![dashboardStatus, '待机', '待机中', '运行中', '托管中', '已暂停'].includes(dashboardDetail);
  const dashboardJob = runStatus.active_job_title || activeMapping?.boss_published_title || '待选定';

  const optionSummary = [
    keepAwake && preventLock ? '防息屏和锁屏' : keepAwake ? '禁止息屏' : preventLock && '禁止锁屏',
    autoBackground ? '后台托管' : smartBackground && '智能后台',
    reminderAccount && (reminder?.enabled || reminder?.schedule_enabled || reminder?.anomaly_enabled || reminder?.job_switch_enabled) && '小八提醒',
  ].filter(Boolean).join(' · ');
  const schedulePanelNode = (
    <section className="schedule-panel" aria-label="定时运行设置" data-testid="hosting-schedule-panel">
      <div className="schedule-panel__head">
        <label className="schedule-switch-label">
          <input
            type="checkbox"
            data-testid="schedule-enabled-toggle"
            checked={scheduleEnabled}
            disabled={scheduleLocked || scheduleSaving}
            onChange={(e) => handleToggleScheduleEnabled(e.target.checked)}
          />
          <span className="schedule-panel__title">{isOfflineMode ? '定时运行' : '按时段招呼'}</span>
        </label>
        <button
          type="button"
          className="btn btn-secondary btn-xs"
          data-testid="schedule-add-slot-btn"
          disabled={scheduleLocked || scheduleSlots.length >= 24}
          onClick={handleAddScheduleSlot}
        >
          <Plus size={11} />
          添加时段
        </button>
      </div>

      {scheduleEnabled && scheduleSlots.length > 0 && !isOfflineMode && (
        <div className="schedule-timeline" aria-hidden="true">
          <div>{scheduleSlots.map(slot => {
            const start = parseScheduleTimeMinutes(slot.start_time);
            const end = parseScheduleTimeMinutes(slot.end_time);
            if (start === null || end === null || start === end || !slot.greet_enabled) return null;
            const spans = start < end ? [[start, end]] : [[start, 1440], [0, end]];
            return spans.map(([a, b]) => <i key={slot.id + '-' + a}
              style={{ left: a / 14.4 + '%', width: (b - a) / 14.4 + '%' }} />);
          })}</div>
          <span>{['00', '06', '12', '18', '24'].map(time => <b key={time}>{time}</b>)}</span>
        </div>
      )}
      <div className="schedule-greet-row">
        {isOfflineMode && <span>招呼</span>}
      {scheduleSlots.length > 0 ? (
        <div className="schedule-slot-list" data-testid="schedule-slot-list">
          {scheduleSlots.map((slot, index) => (
            <div key={slot.id} className="schedule-slot-row" data-testid={`schedule-slot-row-${index}`}>
              <div className="schedule-slot-row__top">
                <div className="schedule-time-range">
                  <FocusSafeInput
                    type="time"
                    className="schedule-time-input"
                    aria-label={`第 ${index + 1} 个时段开始时间`}
                    data-testid={`schedule-slot-start-${index}`}
                    value={slot.start_time}
                    disabled={scheduleLocked}
                    onChange={(e) =>
                      handleUpdateScheduleSlot(slot.id, { start_time: e.target.value })
                    }
                  />
                  <span className="schedule-time-sep">–</span>
                  <FocusSafeInput
                    type="time"
                    className="schedule-time-input"
                    aria-label={`第 ${index + 1} 个时段结束时间`}
                    data-testid={`schedule-slot-end-${index}`}
                    value={slot.end_time}
                    disabled={scheduleLocked}
                    onChange={(e) =>
                      handleUpdateScheduleSlot(slot.id, { end_time: e.target.value })
                    }
                  />
                </div>
                <button
                  type="button"
                  className="schedule-delete-btn"
                  aria-label={`删除第 ${index + 1} 个时段`}
                  data-testid={`schedule-slot-delete-${index}`}
                  disabled={scheduleLocked}
                  title="删除时段"
                  onClick={() => handleRemoveScheduleSlot(slot.id)}
                >
                  <Trash2 size={12} />
                </button>
              </div>
              {!isOfflineMode && <details className="schedule-job-scope">
                <summary>
                  <BriefcaseBusiness size={14} aria-hidden="true" />
                  <span>{slot.job_keys?.length ? '指定岗位（' + slot.job_keys.length + '）' : '全部岗位'}</span>
                  <ChevronDown className="scope-arrow" size={14} aria-hidden="true" />
                </summary>
                <div className="scope-choices">
                <label><input type="checkbox" checked={!slot.job_keys?.length} disabled={scheduleLocked}
                  onChange={() => handleUpdateScheduleSlot(slot.id, { job_keys: [] })} />全部岗位</label>
                {Array.from(new Set([...scheduleJobs.map(j => j.key), ...(slot.job_keys || [])])).map(key => {
                  const keys = slot.job_keys || [];
                  const checked = keys.includes(key);
                  return <label key={key}><input type="checkbox" checked={checked} disabled={scheduleLocked}
                    onChange={() => handleUpdateScheduleSlot(slot.id, { job_keys: checked
                      ? keys.filter(k => k !== key) : [...keys, key] })} />
                    {scheduleJobs.find(j => j.key === key)?.title || '岗位已失效，请取消勾选'}</label>;
                })}
                </div>
                <small>仅限自动招呼。未指定时使用全部已开启招呼的岗位。</small>
              </details>}
              {!isOfflineMode && !!slot.job_keys?.length && <div className="scope-preview">
                {slot.job_keys.map(key => scheduleJobs.find(j => j.key === key)?.title || '岗位已失效').join('、')}
              </div>}
            </div>
          ))}
        </div>
      ) : (
        <div className="schedule-empty-hint">
          请添加时段，再点击「开始托管」。
        </div>
      )}
      </div>
      <div className="schedule-reply-scope">
        <span>{isOfflineMode ? '回复' : '自动回复'}</span>
        <div role="group" aria-label="自动回复时间">
          {(['all_day', 'slots'] as const).map((scope) => (
            <button type="button" key={scope} aria-pressed={replyScope === scope}
              disabled={scheduleLocked || scheduleSaving}
              onClick={() => {
                if (scope !== replyScope) void persistSchedule(scheduleEnabled, scheduleSlots, scope);
              }}>
              {scope === 'all_day' ? '全天回复' : '时段内回复'}
            </button>
          ))}
        </div>
      </div>

      {scheduleEnabled && (
        <div className="schedule-status-line" role="status" data-testid="schedule-status-line">
          {scheduleSummaryLine}
        </div>
      )}

      {scheduleError && (
        <div className="schedule-error-line" role="alert" data-testid="schedule-error-line">
          {scheduleError}
        </div>
      )}

    </section>
  );

  const hasPendingReceipt =
    pendingReceipts.length > 0 ||
    (isPaused && runStatus.pause_reason === 'greeting_receipt_pending');
  const pendingReceiptCardNode = hasPendingReceipt ? (
    <PendingReceiptCard
      pendingReceipts={pendingReceipts}
      fallbackPending={isPaused && runStatus.pause_reason === 'greeting_receipt_pending'}
      busyResolution={resolvingReceiptMode}
      onResolve={handleResolvePendingReceipt}
    />
  ) : null;

  return (
    <div className="tab-stack hosting-flow-stack">
      {selfCheckProgress?.running && selfCheckProgress.restart_wait && (
        <BossRestartWait key={selfCheckProgress.restart_wait.wait_id} wait={selfCheckProgress.restart_wait} />
      )}
      {/* Top-level pending greeting receipt confirmation card: always visible regardless of folded cards */}
      {pendingReceiptCardNode}

      {enableTour && reminderId && (
        <HostingTour key={reminderId} account={reminderId}
          ready={!cloudBlocked && !isSelfCheckRunning && busyAction === null &&
            !runStatus.active_alert && runStatus.phase === 'idle' && !scheduleStatus?.armed && !openMetric}
          onStep={setTourStep} />
      )}

      {/* Startup Check Card */}
      <CollapsibleCard
        title="启动自检"
        icon={<ClipboardCheck size={15} className="text-brand" />}
        open={step1Open}
        onToggle={setStep1Open}
        ariaLabel="启动自检"
        testId="step1-self-check-card"
        headerStatus={!step1Open && allSelfCheckPassed
          ? <span className="selfcheck-status-pill selfcheck-status-pill--passed">{selfCheckSummaryText}</span>
          : undefined}
      >
        <div className="card-row">
          <div className="startup-check-toolbar">
            <span className="selfcheck-summary-text" data-testid="selfcheck-summary-text">
              {selfCheckSummaryText}
            </span>
            <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busyAction !== null}
              onClick={() => void handleWakeBoss()}
            >
              <ExternalLink size={12} />
              打开boss
            </button>
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={bossNavigationDisabled}
              title={isRunning ? bossNavigationHint : '执行一键自检与开放中岗位同步'}
              onClick={() => void handleSelfCheck()}
            >
              <RefreshCw size={12} className={isSelfCheckRunning ? 'spin' : ''} />
              {isSelfCheckRunning ? '检查中...' : '一键自检'}
            </button>
            </div>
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
                ? currentCheck?.status === 'running' ? currentCheck.detail : '正在核对自检结果…'
                : busyAction === 'fetch_jobs'
                  ? '正在读取 BOSS 开放中岗位，岗位较多时会自动翻页，请稍候...'
                  : '正在安装并检测虚拟副屏（最多 2 分钟）...'}
            </span>
          </div>
        )}

        {lightItems.length > 0 ? (
          <div className="selfcheck-light-list" aria-label="一键自检逐项指示灯" ref={checkListRef}>
            {checks.map((item, index) => {
              const legacyItem = legacyActionByKey.get(item.id) ?? legacyActionByKey.get(item.key);
              const monthly = item.status === 'passed' ? item.monthly_outcome : undefined;
              const pendingSync = item.status === 'passed' && !checkItemComplete(item);
              const statusText = monthly === 'queued' ? '后台上传中' : pendingSync ? item.scope_unverified ? '请登录平台' : item.jobs_partial ? '部分已读' : '待补同步'
                : monthly === 'cached' ? '今日已同步' : monthly === 'complete' ? '已同步' : lightStatusLabel(item.status);
              return (
                <div
                  key={item.id || item.key}
                  className={`selfcheck-light-row selfcheck-light-row--${item.status}`}
                  data-status={item.status}
                  data-confirmed={checkItemComplete(item) ? 'true' : undefined}
                  style={{ '--check-flow-delay': Math.min(index * 22, 240) + 'ms' } as React.CSSProperties}
                  data-check-current={currentCheck?.id === item.id ? 'true' : undefined}
                  data-testid={item.id === 'xiaoba' ? 'xiaoba-check' : undefined}
                >
                  <div className="selfcheck-light-row__top">
                    <span className="selfcheck-light-row__left">
                      <span
                        className={`selfcheck-light selfcheck-light--${item.status}`}
                        aria-label={statusText}
                        style={pendingSync ? { backgroundColor: '#c47a12', boxShadow: 'none' } : undefined}
                      />
                      <span className="selfcheck-label">{item.title || item.label}</span>
                    </span>
                    <span className={'selfcheck-status-pill selfcheck-status-pill--' + item.status}
                      style={pendingSync ? { color: '#85500e', backgroundColor: '#fff2d7' } : undefined}>
                      {statusText}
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
                  {item.id === 'monthly_data' && item.monthly_outcome === 'partial' && !isSelfCheckRunning && (
                    <div className="selfcheck-row__actions">
                      <button type="button" className="btn btn-secondary btn-xs"
                        disabled={bossNavigationDisabled || mappingLocked}
                        onClick={() => void handleSelfCheck()}>
                        <RefreshCw size={12} /> 重新自检补采月报
                      </button>
                    </div>
                  )}
                  {item.id === 'xiaoba' && item.status === 'failed' && (
                    <div className="selfcheck-row__actions">{reminderRetry}</div>
                  )}
                  {legacyItem?.action && (
                    <div className="selfcheck-row__actions">
                      {renderSelfCheckAction(legacyItem)}
                    </div>
                  )}
                </div>
              );
            })}
            {!isSelfCheckRunning && pendingCheck && (
              <div className="check-followup" role="status">
                {pendingCheck.scope_unverified ? '请重新登录平台后自检。' :
                  pendingCheck.jobs_partial ? '还有岗位未读取，可刷新本地岗位。月报进度请查看「月报数据」。' :
                  pendingCheck.monthly_outcome === 'queued' ? '月报正在后台上传，可继续使用托管。' :
                  pendingCheck.monthly_outcome === 'partial' ? '可先启动托管，空闲时再自检补采月报。' :
                  '请查看上方自检明细，仍可使用托管。'}
              </div>
            )}
            {allSelfCheckPassed && (
              <div
                className="selfcheck-all-passed-banner"
                role="status"
                data-testid="selfcheck-all-passed-banner"
              >
                <div className="selfcheck-all-passed-banner__title">
                  <CheckCircle2 size={15} />
                  <span>全部自检项已通过</span>
                </div>
                <div className="selfcheck-all-passed-banner__sub">
                  {selfCheckTotalCount} 项检查已完成
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="empty-hint">
            点击「一键自检」逐项检查 BOSS 客户端、账号登录、页面读取与在招岗位；全部通过后自动展开托管配置。
          </div>
        )}
      </CollapsibleCard>

      {cloudBlocked && <CloudReferencePanel reference={cloudFailure?.reference} />}

      {/* Keep configuration editors mounted when individual sections collapse. */}
      {isPlatformOnline && !isGuestOnline && (
        <BossJobMappingPanel
          onTotalsChange={setMappingTotals}
          mappingRequest={mappingFocus}
          platformStatus={platformStatus}
          catalog={selectorCatalog}
          publishedJobs={publishedJobs}
          publishedJobsMeta={publishedJobsMeta}
          jobConfigs={jobConfigs}
          publishedJobsLoading={busyAction === 'check' || busyAction === 'fetch_jobs'}
          cloudBlocked={cloudBlocked}
          isHostingRunning={isRunning}
          mappingLocked={mappingLocked}
          scheduleSaving={scheduleSaving}
          open={tourStep === 'config' || tourStep === 'jobs' || step2Open}
          tourStep={tourStep}
          contactReminder={(
            <>
            <FollowupPanel isGuestOnline={isGuestOnline} onNotify={onNotify} />
            <CollapsibleCard title="托管选项" className="hosting-options" defaultOpen={false}
              headerStatus={<span className="config-meta">{reminderError ? '提醒待检查' : optionSummary || '未开启'}</span>}
              icon={<Monitor size={15} className="text-brand" />}>
              <section className="xiaoba-preference" aria-label="托管选项与小八提醒">
                <div className="hosting-preferences">
                  <label>
                    <input type="checkbox" checked={keepAwake ?? true}
                      disabled={keepAwake === null || savingPower}
                      onChange={event => void saveOption('keep_awake', event.currentTarget.checked)} />
                    托管时禁止息屏
                  </label>
                  <label title="仅在执行托管时防止空闲自动锁屏，可能同时保持亮屏。手动锁屏和系统强制策略仍有效。">
                    <input type="checkbox" checked={preventLock}
                      disabled={keepAwake === null || savingPower}
                      onChange={event => void saveOption('prevent_lock', event.currentTarget.checked)} />
                    托管时禁止锁屏
                  </label>
                  <label title="平台新启动 BOSS 时始终附带后台渲染参数。智能后台负责自动恢复窗口和切换可用副屏。">
                    <input type="checkbox" checked={smartBackground || autoBackground}
                      disabled={autoBackground || isRunning || keepAwake === null || savingPower}
                      onChange={event => void saveOption('smart_background', event.currentTarget.checked)} />
                    智能后台
                  </label>
                  <label title="开始招呼或回复时自动隐藏 BOSS 窗口和任务栏图标">
                    <input type="checkbox" checked={autoBackground}
                      disabled={hostingSession || keepAwake === null || savingPower}
                      onChange={event => void saveOption('background_hosting', event.currentTarget.checked)} />
                    启动后台托管
                  </label>
                </div>
                {reminderAccount && <>
                  <h4><Bell size={16} aria-hidden="true" />小八提醒
                    <span className="reminder-connection" data-ready={!!reminder?.reachable} role="status">
                      {reminderBusy ? '同步中' : reminder?.reachable ? '企微已连接' :
                        !reminder ? '连接待检查' : reminder.bound ? '暂不可用' : '未绑定'}
                    </span>
                  </h4>
                  <label>
                    <input type="checkbox" checked={reminder?.schedule_enabled ?? false}
                      disabled={reminderBusy || !reminder}
                      onChange={event => void checkReminder(event.currentTarget.checked, 'schedule')} />
                    <span>定时招呼进度与结束提醒</span>
                  </label>
                </>}
                {reminderAccount && <label>
                  <input type="checkbox" checked={reminder?.job_switch_enabled ?? false}
                    disabled={reminderBusy || !reminder}
                    onChange={event => void checkReminder(event.currentTarget.checked, 'job_switch')} />
                  切换岗位时提醒
                </label>}
                {reminderAccount && <label>
                  <input type="checkbox" checked={reminder?.enabled ?? true}
                    disabled={reminderBusy || !reminder}
                    onChange={event => void checkReminder(event.currentTarget.checked)} />
                  收到联系方式时提醒我
                </label>}
                {reminderAccount && <label>
                  <input type="checkbox" checked={reminder?.anomaly_enabled ?? true}
                    disabled={reminderBusy || !reminder}
                    onChange={event => void checkReminder(event.currentTarget.checked, 'anomaly')} />
                  运行异常时立即提醒我（人机验证始终提醒）
                </label>}
                {reminderAccount && (reminder?.enabled || reminder?.schedule_enabled || reminder?.anomaly_enabled || reminder?.job_switch_enabled) &&
                  !reminder.reachable && <div className="xiaoba-hint">
                    {!reminder.bound ? '请先绑定本人企业微信' : '小八暂时无法向你的企微单聊发送提醒'}
                  </div>}
                {reminderAccount && reminderError && (
                  <div className="xiaoba-hint" role="status">{reminderError} {reminderRetry}</div>
                )}
              </section>
            </CollapsibleCard>
            </>
          )}
          scheduleSection={(
            <CollapsibleCard title="定时招呼" className="hosting-schedule"
              icon={<Clock size={15} className="text-brand" />}
              open={scheduleOpen ?? scheduleEnabled} onToggle={setScheduleOpen}
              headerStatus={<span className="config-meta" data-enabled={scheduleEnabled}>
                {scheduleError ? '时段待检查' : scheduleEnabled ? `已开启 · ${scheduleSlots.length} 个时段` : '未开启'}
              </span>}>
              {schedulePanelNode}
            </CollapsibleCard>
          )}
          onToggleOpen={setStep2Open}
          onFetchPublishedJobs={handleFetchPublishedJobs}
          onWakeBoss={handleWakeBoss}
          onRefreshCatalog={onRefreshSelectorCatalog}
          startRef={startMapping}
          onStartHosting={handleStartHostingWithConfigs}
          onSaveJobOrder={handleSaveJobOrder}
          onBindingChange={async (item, label) => {
            startupSession.mappingChanged();
            try {
              const saved = await ipc.platformJobConfigsSave({
                items: [item], boss_account_label: label, single_binding: true,
              });
              if (!saved.ok) throw new Error('岗位映射保存失败');
              setJobConfigs(saved.items);
            } catch (err) {
              onNotify(err instanceof Error ? err.message : String(err), 'warn');
            }
          }}
          deletionLocked={busyAction !== null}
          onDeleteCard={async job => {
            startupSession.mappingChanged();
            const key = job.boss_job_key || job.key;
            const result = await ipc.platformJobConfigsSave({
              items: [], boss_account_label: publishedJobsMeta?.account_label || '', delete_card_key: key,
            });
            if (!result.ok) throw new Error('岗位卡片删除失败');
            if (result.saved_job_lists) onSavedJobLists?.(result.saved_job_lists);
            setJobConfigs(result.items);
            const remaining = publishedJobs.filter(item => (item.boss_job_key || item.key) !== key);
            if (remaining.length !== publishedJobs.length) {
              onPublishedJobsChange(remaining, publishedJobsMeta && {
                ...publishedJobsMeta, total_count: remaining.length, active_count: remaining.length,
              });
            }
          }}
          onNotify={onNotify}
        />
      )}

      {/* Local Offline Fallback Panel (ONLY shown when user explicitly entered offline mode) */}
      {isOfflineMode && (
        <CollapsibleCard
          title="本机离线岗位目录（兜底）"
          icon={<FolderOpen size={15} className="text-brand" />}
          open={offlineFallbackOpen}
          onToggle={setOfflineFallbackOpen}
          ariaLabel="本机离线岗位目录兜底"
        >
          <div className="card-body-toolbar">
            <span className="collapsible-card__summary collapsible-card__summary--neutral">
              已发现 {jobs.length} 个岗位
            </span>
          </div>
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
          {schedulePanelNode}
        </CollapsibleCard>
      )}

      {/* Unified Run Dashboard (Dashboard + Run Controls merged into one card) */}
      <CollapsibleCard
        title="运行看板"
        headerStatus={
          <span className="phase-pill" data-phase={runStatus.phase} data-testid="dashboard-phase-pill">
            <Activity size={12} aria-hidden="true" />
            {dashboardStatus}
          </span>
        }
        icon={<BarChart3 size={15} className="text-brand" />}
        open={tourStep === 'metrics' || dashboardOpen}
        onToggle={setDashboardOpen}
        ariaLabel="运行看板"
        testId="workbench-dashboard-card"
      >
        {showDashboardDetail && <p className="dashboard-detail">{dashboardDetail}</p>}
        <div className="card-body-toolbar dashboard-toolbar">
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
          {isActiveRun && (
            <span className="dashboard-elapsed" role="timer">
              <Clock size={12} aria-hidden="true" />已使用时长 <strong>{elapsedLabel}</strong>
            </span>
          )}
        </div>

        <div className="dashboard-meta-strip">
          <span className="dashboard-job" title={dashboardJob}>岗位：{dashboardJob}</span>
          <span title={activeWordbook ? describeActiveWordbookSource(activeWordbook, '云端词库') : '尚未同步云端词库'}>
            词库：{resolveWordbookVersionText(activeWordbook, '未同步')}
          </span>
        </div>

        {/* Middle Layer: Metrics + Pause Hints + Manual Reminder Bar */}
        <div className="stats-dashboard" data-scope={dashboardScope}>
          <div className="stats-grid stats-grid--primary">
            {metricButton('judged', 'stat-tile--wide', true)}
            {metricButton('viewed', 'stat-tile--wide stat-tile--views', true)}
          </div>
          <div className="stats-grid stats-grid--secondary">
            {metricButton('greeted', 'stat-tile--accent')}
            {metricButton('replied', 'stat-tile--accent')}
            {metricButton('exchanged', 'stat-tile--accent')}
            {metricButton('review', 'stat-tile--warn')}
            {metricButton('pending_takeover')}
          </div>
        </div>

        {isPaused && !runStatus.hosting_interruption && runStatus.pause_reason === 'renderer_unavailable' && (
          <p role="status">请露出 BOSS 窗口，确认工作台正常后点「继续托管」。如需完全遮挡运行，请先停止托管，完全退出 BOSS，再从托管平台打开。</p>
        )}

        {isPaused && !runStatus.hosting_interruption && runStatus.pause_reason === 'overlay_stuck_same_candidate' && (
          <p role="status">上一张简历还未关闭。请返回 BOSS 推荐列表，再点「继续托管」。</p>
        )}

        {isPaused && !runStatus.hosting_interruption && runStatus.pause_reason === 'recommend_job_mapping_mismatch' && (
          <p role="status">
            自动切换 BOSS 推荐页岗位多轮重试未成功，已暂停以防串岗。请确认 BOSS「推荐」页顶部岗位下拉可正常展开后，再点「继续托管」。
          </p>
        )}

        {outsideScope > 0 && dashboardScope !== 'total' && (
          <button type="button" className="btn btn-secondary btn-xs" onClick={() => {
            setDashboardScope('total');
            setOpenMetric({ key: 'pending_takeover', account: recordsAccount });
          }}>另有 {outsideScope} 条历史待接管 · 查看全部</button>
        )}
        <div className="manual-reminder-bar" data-testid="hosting-manual-reminder-bar">
          <span
            className={`manual-reminder-bar__text ${
              totalPendingManualReminders > 0 ? 'is-warn' : ''
            }`}
          >
            {totalPendingManualReminders > 0
              ? `待处理提醒：转人工 ${dashMetrics.review} · 待接管 ${newTakeovers}`
              : dashMetrics.pendingTakeover > 0 ? `已静音 · 仍有 ${dashMetrics.pendingTakeover} 条待接管` : outsideScope > 0 ? '本范围暂无新提醒' : '暂无待处理提醒'}
          </span>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            data-testid="hosting-clear-reminders-btn"
            disabled={totalPendingManualReminders === 0 || clearingReminders}
            onClick={() => void handleClearHostingReminders('all')}
          >
            <BellOff size={11} />
            {clearingReminders ? '清空中...' : '清空提醒'}
          </button>
        </div>

          {showVirtualDisplayInstall && (
            <div className="display-single-bar">
              <span className="display-single-hint">
                当前仅 1 块主屏，安装虚拟副屏后即可一键切副屏后台运行。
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

      {/* Workbench Card 3 (Bottom): Unified 10-Item HR Candidate Summary (Greeting + Reply) */}
      <CollapsibleCard
        title="候选人判断摘要"
        icon={<UserCheck size={15} className="text-brand" />}
        open={outcomesOpen}
        onToggle={setOutcomesOpen}
        ariaLabel="候选人判断摘要"
        testId="workbench-outcomes-card"
      >
        <div className="card-body-toolbar hr-summary-toolbar">
          <span className="collapsible-card__summary collapsible-card__summary--neutral">
            {hrSummaryRecords.length > 0
              ? `最近 ${Math.min(10, hrSummaryRecords.length)} 条`
              : '最近 10 条 · 暂无'}
          </span>
          <div className="btn-inline hr-summary-links">
            {(dashMetrics.review > 0 || dashMetrics.pendingTakeover > 0) && (
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                data-testid="hosting-outcomes-clear-reminders-btn"
                disabled={clearingReminders}
                onClick={() => void handleClearHostingReminders('all')}
              >
                <BellOff size={11} />
                清空提醒
              </button>
            )}
            {onOpenGreetingRecords && (
              <button
                type="button"
                className="link-btn-xs"
                data-testid="hosting-open-greeting-records-link"
                onClick={onOpenGreetingRecords}
              >
                招呼记录
                <ChevronRight size={11} />
              </button>
            )}
            {onOpenReplyRecords && (
              <button
                type="button"
                className="link-btn-xs"
                data-testid="hosting-open-reply-records-link"
                onClick={onOpenReplyRecords}
              >
                回复记录
                <ChevronRight size={11} />
              </button>
            )}
          </div>
        </div>
        {hrSummaryRecords.length > 0 ? (
          <div className="recent-outcomes-list" data-testid="hr-summary-records-list">
            {hrSummaryRecords.slice(0, 10).map((entry) => {
              const formattedSummary = formatRecordReason(
                entry.summary_zh,
                entry.kind === 'reply' ? '已自动处理沟通' : '判定已记录',
              );
              const toneCls =
                entry.status_tone === 'sent'
                  ? 'decision-pill--sent'
                  : entry.status_tone === 'review'
                    ? 'decision-pill--review'
                    : 'decision-pill--skipped';
              const actionHint =
                entry.kind === 'reply'
                  ? `点击查看与 ${entry.candidate_name} 的完整聊天记录与关联简历`
                  : `点击查看 ${entry.candidate_name} 的截图简历与红绿关键词标注`;
              return (
                <button
                  key={entry.id}
                  type="button"
                  data-record-kind={entry.kind}
                  className="recent-outcome-row recent-outcome-row--clickable recent-outcome-row--rich"
                  title={actionHint}
                  onClick={() => handleOpenHrSummaryItem(entry)}
                >
                  <div className="recent-outcome-top">
                    <span className="recent-outcome-badges">
                      <span
                        className={`hr-kind-pill ${
                          entry.kind === 'reply' ? 'hr-kind-pill--reply' : 'hr-kind-pill--greeting'
                        }`}
                      >
                        {entry.type_label}
                      </span>
                      <span className={`decision-pill ${toneCls}`}>{entry.status_label}</span>
                      {(entry.exchange_badges ?? []).map((ex) => (
                        <span key={ex} className="hr-exchange-pill">
                          {ex}
                        </span>
                      ))}
                    </span>
                    <span className="recent-outcome-alias">{entry.candidate_name}</span>
                    {entry.time_label && (
                      <span className="recent-outcome-time">{entry.time_label}</span>
                    )}
                    {entry.kind === 'reply' ? (
                      <MessageSquareText
                        size={12}
                        className="recent-outcome-resume-icon"
                        aria-hidden="true"
                      />
                    ) : (
                      <FileImage
                        size={12}
                        className="recent-outcome-resume-icon"
                        aria-hidden="true"
                      />
                    )}
                  </div>
                  <div className="recent-outcome-bottom">
                    {entry.job_title && (
                      <span className="recent-outcome-job" title={entry.job_title}>
                        {entry.job_title}
                      </span>
                    )}
                    <span className="recent-outcome-reason" title={formattedSummary}>
                      {formattedSummary}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        ) : (
          <div className="empty-hint">
            当前统计范围内暂无招呼或回复记录；运行托管后此处按时间倒序实时汇总最近 10 条记录。
          </div>
        )}
      </CollapsibleCard>

      {openMetric && openMetric.account === recordsAccount && (
        <DashboardDetails
          onConfigureMapping={showMapping}
          onIssueChange={onIssueChange}
          onNotify={onNotify}
          metric={openMetric.key}
          scope={dashboardScope}
          account={recordsAccount}
          count={dashboardCount(openMetric.key)}
          onBack={() => setOpenMetric(null)}
        />
      )}
        {/* Bottom Layer: Run Control Buttons */}
        <div ref={controlsRef} className="dashboard-controls-section hosting-actions" role="group" aria-label="托管控制" data-testid="dashboard-controls-section">
          {interruption && (
            <div className="hosting-interruption" role="status" aria-atomic="true"
              data-manual={interruption.manual} data-testid="hosting-interruption">
              <strong>{interruption.kind === 'paused' ? '暂停原因' : '终止原因'}</strong>
              <p className="dashboard-detail">{interruption.reason}</p>
              {interruptionAt && <time dateTime={interruption.at} title={interruptionAt}>{interruptionAt.slice(-8)}</time>}
            </div>
          )}
          {!mappingLocked && isSelfCheckRunning ? (
            <CheckActivity checkId={selfCheckProgress?.check_id}
              stage={currentCheck?.status === 'running' ? currentCheck.title : '核对自检结果'}
              passed={selfCheckPassedCount} total={selfCheckTotalCount} />
          ) : !mappingLocked && isPlatformOnline && !isGuestOnline && !cloudBlocked ? (
            <div className="hosting-time hosting-job-summary" role="status" aria-atomic="true">
              <JobMappingSummary {...mappingTotals} />
            </div>
          ) : <div className="hosting-time">
            <span>剩余招呼 <strong>{estimate ? estimate.left + ' 人'
              : replyBalance ? replyBalance.left + ' 人' : '—'}</strong></span>
            {replyBalance ? <span>{replyBalance.reason} <strong>{isPaused ? '回复已暂停' : '仅回复'}</strong></span>
              : <span title="按本轮实际招呼速度估算">剩余时长 <strong>{!isActiveRun ? '—'
                : estimate?.left === 0 ? '已完成' : estimate?.duration || '估算中'}</strong></span>}
          </div>}
          {estimate && (
            <GreetingProgress estimate={estimate} />
          )}
          <div className="control-grid">
            {!isRunning && !isPaused && scheduleStatus?.armed ? (
              <button type="button" className="btn btn-primary" disabled><Clock size={14} />等待定时启动</button>
            ) : !isRunning && !isPaused ? (
              <button
                type="button"
                className="btn btn-primary step2-start-btn"
                disabled={mappingLocked || savingPower || busyAction !== null || isGuestOnline || cloudBlocked || scheduleSaving}
                onClick={() => {
                  if (isPlatformOnline) void startMapping.current?.();
                  else void handleOfflineStart();
                }}
              >
                <Play size={14} />
                {stopping ? '正在终止…' : busyAction === 'start' ? '启动中…' : '开始托管'}
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-warning"
                disabled={busyAction !== null}
                onClick={() => void handlePauseOrResume()}
              >
                {isPaused ? <Play size={14} /> : <Pause size={14} />}
                {isPaused ? '继续托管' : '暂停托管'}
              </button>
            )}

            <button
              type="button"
              className="btn btn-danger hosting-stop"
              disabled={!canStopHosting || stopping}
              onClick={() => void handleStop()}
            >
              <Square size={13} />
              {stopping ? '终止中…' : '终止'}
            </button>
          </div>
          <div className="hosting-tools">

            <button
              type="button"
              className="btn btn-secondary"
              disabled={busyAction !== null}
              onClick={() => void handleSwitchDisplay()}
              title={
                isOnSecondaryDisplay
                  ? '将 BOSS 窗口召回主屏'
                  : restoreTaskbar ? '显示 BOSS 窗口和任务栏图标'
                  : backgroundOnPrimary ? '隐藏 BOSS 窗口和任务栏图标，保留悬浮看板'
                  : '移至副屏后台运行并隐藏 BOSS 任务栏图标，必要时创建虚拟屏'
              }
            >
              <Monitor size={13} />
              {busyAction === 'display'
                ? '切换中...'
                : isOnSecondaryDisplay
                  ? '召回主屏'
                  : restoreTaskbar ? '前台运行' : '后台运行'}
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={focusDashboard}
              title="定位到运行看板"
            >
              <BarChart3 size={14} />
              看板数据
            </button>
            <button
              type="button"
              className="btn btn-sm full-width btn-force-outline"
              disabled={stopping || forceContinuing || busyAction === 'force_start' || isGuestOnline ||
                (!isActiveRun && busyAction === 'check')}
              aria-label={isActiveRun ? '强制继续，跳过当前步骤' : '强制从当前开始打招呼'}
              title={isActiveRun ? '跳过当前步骤，保留进度继续托管。安全验证和登录异常需要先处理' : '强制从当前开始打招呼，清理已解决的提醒'}
              onClick={() => void handleForceStartFromCurrentResume()}
            >
              <Zap size={13} />
              {forceContinuing ? '继续中…' : busyAction === 'force_start' ? '定位中…' : '强制继续'}
            </button>

          {onToggleHudBar && (
            <button
              type="button"
              className={`btn btn-sm full-width hud-toggle-btn ${hudVisible ? 'btn-primary' : 'btn-secondary'}`}
              disabled={busyAction !== null}
              aria-label={hostingSession ? '展开悬浮看板' : hudVisible ? '关闭悬浮看板' : '打开悬浮看板'}
              onClick={() => void onToggleHudBar(hostingSession || !hudVisible)}
            >
              <PanelTop size={13} />
              {hostingSession ? '展开悬浮' : hudVisible ? '收起悬浮' : '悬浮看板'}
            </button>
          )}

          </div>
        </div>

      <ResumeScreenshotModal
        record={selectedResumeModal?.record ?? null}
        candidateNameOverride={selectedResumeModal?.nameOverride}
        onClose={() => setSelectedResumeModal(null)}
      />

      <ReplyConversationModal
        target={selectedReplyModal}
        onClose={() => setSelectedReplyModal(null)}
        onOpenResume={(rec) =>
          setSelectedResumeModal({
            record: rec,
            nameOverride:
              resolveExactCandidateName(
                rec.candidate_display_name,
                rec.candidate_name,
                rec.candidate_alias,
              ) || '候选人',
          })
        }
      />
    </div>
  );
}
