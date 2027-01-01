import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import type {
  ActiveAlert,
  AlertSeverity,
  AnomalyAcknowledgeResult,
  AnomalyStatusResult,
  AppConfigResult,
  AppConfigSavePayload,
  BossJobsFetchStateEvent,
  BossPublishedJob,
  BossPublishedJobsResult,
  BossWindowEvent,
  CachedPublishedJobsResult,
  ClearManualReminderScope,
  ClearManualRemindersResult,
  ConnectivityTestResult,
  DailyMappingPayload,
  DailyMappingResult,
  DiagnosticsExportResult,
  DisplaySwitchVerifyResult,
  DockMode,
  DockSide,
  EffectiveWordbookInfo,
  ErrorReportFlushResult,
  ErrorReportStatusResult,
  ErrorReportSubmitPayload,
  ErrorReportSubmitResult,
  FollowupConfig,
  FollowupConfigResult,
  FollowupDateRange,
  FollowupStatusResult,
  ForceCurrentDialogReplyResult,
  FrontendTiming,
  GreetingQuota,
  GreetingRecordItem,
  GreetingRecordsResult,
  HealthAlertEvent,
  HostInfo,
  HostingScheduleConfigResult,
  ReplyScope,
  HostingScheduleSlot,
  HudStateEvent,
  JobConfigItem,
  JobConfigsSnapshot,
  JobDetail,
  JobSummary,
  JobSwitches,
  LogEntry,
  LogPage,
  LogsCopyTextResult,
  LogsExportResult,
  MetricsByScope,
  PendingGreetingReceipt,
  PendingReceiptsListResult,
  PerformanceSyncStatus,
  OperationCounts,
  PlatformDailyMappingsResult,
  PlatformLoginPayload,
  PlatformLoginPrefs,
  PlatformRegisterPayload,
  PlatformRetryQueueFlushResult,
  PlatformRuntimeAiResult,
  PlatformStatusResult,
  RecallBossResult,
  ReplyConversationDetailRequest,
  ReplyConversationDetailResult,
  ReplyHostingStatus,
  ReplyQueueEvent,
  ReplyRecordsResult,
  ResolvePendingReceiptResult,
  ResumeImageResult,
  RunPhase,
  RunStatusResult,
  ScopedRunMetrics,
  SelectorCatalogResult,
  SelfCheckProgressEvent,
  SelfCheckProgressItem,
  SelfCheckResult,
  SystemHealthResult,
  TakeoverItem,
  ReplyReceiptAction,
  ReplyReceiptItem,
  UpdateApplyResult,
  UpdateCheckResult,
  UpdaterStatusResult,
  VirtualDisplayInstallResult,
  WordbooksSyncResult,
} from '../types/ipc';

export const DEFAULT_PLATFORM_BASE_URL = 'https://new.jiebo.vip/platform';

export const DEFAULT_RPC_TIMEOUT_MS = 30_000;
export const LONG_RPC_TIMEOUT_MS = 120_000;
/** Paged BOSS job reading (12–30+ jobs) and the self-check that embeds it need an elastic budget. */
export const JOB_PAGING_RPC_TIMEOUT_MS = 360_000;

const JOB_PAGING_RPC_METHODS = new Set<string>(['system.self_check', 'boss.fetch_published_jobs']);

const LONG_RUNNING_RPC_METHODS = new Set<string>([
  'system.self_check',
  'boss.fetch_published_jobs',
  'boss.fetch_daily_performance',
  'boss.sync_yesterday_performance',
  'display.install_virtual_display',
  'display.verify_switch',
  'run.switch_display',
  'run.start',
  'run.force_start_from_current_resume',
  'reply.force_current_dialog',
  'updater.download',
  'updater.check',
]);

export function getRpcTimeoutMs(method: string): number {
  if (method === 'updater.download') return 1_800_000;
  if (JOB_PAGING_RPC_METHODS.has(method)) return JOB_PAGING_RPC_TIMEOUT_MS;
  return LONG_RUNNING_RPC_METHODS.has(method) ? LONG_RPC_TIMEOUT_MS : DEFAULT_RPC_TIMEOUT_MS;
}

export function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

const DEFAULT_ALERT_TITLES: Record<string, string> = {
  human_verification_required: '检测到人机验证，已自动暂停托管',
  boss_app_error: '检测到 BOSS 客户端自身错误弹窗，已自动暂停托管',
  login_expired: 'BOSS 登录态已失效，已自动暂停托管',
  message_disconnected: 'BOSS 消息连接已断开',
  rate_limited: '触发 BOSS 频控或上限限制，已自动暂停托管',
  window_lost: 'BOSS 客户端窗口已关闭或失联，已自动暂停托管',
  capture_black_frame: '检测到 BOSS 截图异常，已自动暂停托管',
  selector_mismatch: 'BOSS 页面核心控件失配，已自动暂停托管',
  boss_self_check_blocked: 'BOSS 环境自检发现待处理项',
  legacy_instance_conflict: '检测到旧版托管进程冲突',
};

function coerceSeverity(raw?: string): AlertSeverity {
  const s = (raw ?? '').trim().toLowerCase();
  if (s === 'critical' || s === 'error' || s === 'warning' || s === 'info') {
    return s;
  }
  return 'warning';
}

/**
 * Normalize either a structured Python `AnomalyAlert` or a legacy host `event.health_alert`
 * into a uniform `ActiveAlert` consumed by the React alert banner and 10px edge strip.
 */
export function normalizeHealthAlert(raw: HealthAlertEvent): ActiveAlert {
  const code = String(raw.code || 'unknown_alert');
  const severity = coerceSeverity(raw.severity ?? raw.level);
  const title =
    (raw.title && raw.title.trim()) ||
    DEFAULT_ALERT_TITLES[code] ||
    (severity === 'critical' ? '检测到严重异常，已自动暂停托管' : '系统健康提醒');
  const detail =
    (raw.detail && raw.detail.trim()) ||
    (raw.message && raw.message.trim()) ||
    (Array.isArray(raw.issues) && raw.issues.length > 0 ? raw.issues.join('；') : '');
  const detectedAt =
    raw.detected_at ||
    (typeof raw.at === 'number' && Number.isFinite(raw.at)
      ? new Date(raw.at * 1000).toISOString()
      : new Date().toISOString());

  const requiresManualResume =
    typeof raw.requires_manual_resume === 'boolean'
      ? raw.requires_manual_resume
      : severity === 'critical' || code === 'human_verification_required';

  return {
    severity,
    code,
    title,
    detail,
    requires_manual_resume: requiresManualResume,
    play_sound: Boolean(raw.play_sound),
    send_toast: Boolean(raw.send_toast),
    boss_on_secondary_display: Boolean(raw.boss_on_secondary_display),
    detected_at: detectedAt,
    source: raw.source,
    matched_signal: raw.matched_signal,
    run_id: raw.run_id ?? null,
    acknowledged: Boolean(raw.acknowledged),
    acknowledged_at: raw.acknowledged_at ?? null,
    reminder: Boolean(raw.reminder),
  };
}

function normalizeScopedMetrics(
  raw: unknown,
  fallback?: ScopedRunMetrics,
): ScopedRunMetrics {
  const obj = (raw && typeof raw === 'object' ? raw : {}) as Partial<ScopedRunMetrics>;
  const num = (v: unknown, fb: number) => (typeof v === 'number' && Number.isFinite(v) ? v : fb);
  const viewed = num(obj.resume_views ?? obj.electronic_opened ?? obj.viewed, fallback?.viewed ?? 0);
  const judged = num(obj.list_judged ?? obj.judged, fallback?.judged ?? 0);
  return {
    viewed,
    judged,
    list_judged: judged,
    resume_views: viewed,
    electronic_opened: viewed,
    greeted: num(obj.greeted, fallback?.greeted ?? 0),
    skipped: num(obj.skipped, fallback?.skipped ?? 0),
    review: num(obj.review, fallback?.review ?? 0),
    replied: num(obj.replied, fallback?.replied ?? 0),
    exchanged: num(obj.exchanged, fallback?.exchanged ?? 0),
    contact_exchanged: num(obj.contact_exchanged, fallback?.contact_exchanged ?? 0),
    pending_takeover: num(obj.pending_takeover, fallback?.pending_takeover ?? 0),
    pending_takeover_unread: num(obj.pending_takeover_unread, num(obj.pending_takeover,
      fallback?.pending_takeover_unread ?? fallback?.pending_takeover ?? 0)),
  };
}

/**
 * Normalize a `run.status` or `event.run_state` payload across Python sidecar and preview shapes.
 */
export function normalizeRunStatus(
  raw: Partial<RunStatusResult> & Record<string, unknown>,
  fallback: RunStatusResult,
): RunStatusResult {
  const rawPhase = (raw.phase ?? raw.state ?? fallback.phase) as RunPhase;
  // Display-only events omit interruption details. Never carry a previous
  // pause through a resume, a different run or a change of account.
  const samePhase = rawPhase === fallback.phase
    && (!raw.run_id || raw.run_id === fallback.run_id)
    && (!raw.records_account || !fallback.records_account || raw.records_account === fallback.records_account);
  const previous = samePhase && raw.hosting_interruption !== null ? fallback : undefined;
  const changedReason = (raw.pause_reason && raw.pause_reason !== fallback.pause_reason)
    || (raw.stop_reason && raw.stop_reason !== fallback.stop_reason);
  const interruption = raw.hosting_interruption === undefined
    ? (changedReason ? null : previous?.hosting_interruption) : raw.hosting_interruption;
  const canPause = rawPhase === 'paused' || rawPhase === 'error';
  const canStop = rawPhase === 'idle' || rawPhase === 'error';
  const displayTargetStr =
    typeof raw.display_target === 'string'
      ? raw.display_target
      : typeof raw.display === 'string'
        ? raw.display
        : undefined;
  const staleDisplay = typeof raw.display_revision === 'number' &&
    raw.display_revision < (fallback.display_revision ?? 0);
  const onSecondary = staleDisplay ? fallback.on_secondary_display :
    typeof raw.on_secondary_display === 'boolean'
      ? raw.on_secondary_display
      : displayTargetStr !== undefined
        ? displayTargetStr === 'secondary' || displayTargetStr === '副屏'
        : fallback.on_secondary_display;

  const rawScopes =
    raw.metrics_by_scope && typeof raw.metrics_by_scope === 'object'
      ? (raw.metrics_by_scope as Partial<MetricsByScope>)
      : undefined;
  const metricsByScope: MetricsByScope | undefined = rawScopes
    ? {
        session: normalizeScopedMetrics(rawScopes.session, fallback.metrics_by_scope?.session),
        today: normalizeScopedMetrics(rawScopes.today, fallback.metrics_by_scope?.today),
        total: normalizeScopedMetrics(rawScopes.total, fallback.metrics_by_scope?.total),
      }
    : fallback.metrics_by_scope;

  const rawStats = (raw.stats ?? {}) as Partial<RunStatusResult['stats']> & {
    sent?: number;
    skipped?: number;
    review?: number;
    pending_takeover?: number;
  };
  const sessionScope = metricsByScope?.session;
  const resolvedViewed =
    typeof rawStats.resume_views === 'number'
      ? rawStats.resume_views
      : typeof rawStats.electronic_opened === 'number'
        ? rawStats.electronic_opened
        : typeof rawStats.viewed === 'number'
          ? rawStats.viewed
          : (sessionScope?.viewed ?? fallback.stats.viewed);
  const resolvedJudged =
    typeof rawStats.list_judged === 'number'
      ? rawStats.list_judged
      : typeof rawStats.judged === 'number'
        ? rawStats.judged
        : (sessionScope?.judged ??
          (typeof rawStats.viewed === 'number' ? rawStats.viewed : fallback.stats.judged));
  const stats = {
    judged: resolvedJudged,
    viewed: resolvedViewed,
    list_judged: resolvedJudged,
    resume_views: resolvedViewed,
    electronic_opened: resolvedViewed,
    greeted:
      typeof rawStats.greeted === 'number'
        ? rawStats.greeted
        : typeof rawStats.sent === 'number'
          ? rawStats.sent
          : (sessionScope?.greeted ?? fallback.stats.greeted),
    replied:
      typeof rawStats.replied === 'number'
        ? rawStats.replied
        : (sessionScope?.replied ?? fallback.stats.replied),
    takeover:
      typeof rawStats.takeover === 'number'
        ? rawStats.takeover
        : typeof rawStats.review === 'number'
          ? rawStats.review
          : (sessionScope?.review ?? fallback.stats.takeover),
    skipped:
      typeof rawStats.skipped === 'number'
        ? rawStats.skipped
        : (sessionScope?.skipped ?? fallback.stats.skipped ?? 0),
    sent:
      typeof rawStats.sent === 'number'
        ? rawStats.sent
        : typeof rawStats.greeted === 'number'
          ? rawStats.greeted
          : (sessionScope?.greeted ?? fallback.stats.sent ?? fallback.stats.greeted),
    review:
      typeof rawStats.review === 'number'
        ? rawStats.review
        : typeof rawStats.takeover === 'number'
          ? rawStats.takeover
          : (sessionScope?.review ?? fallback.stats.review ?? fallback.stats.takeover),
    review_unread:
      typeof rawStats.review_unread === 'number'
        ? rawStats.review_unread
        : typeof rawStats.review === 'number'
          ? rawStats.review
          : typeof rawStats.takeover === 'number'
            ? rawStats.takeover
            : (sessionScope?.review ?? fallback.stats.review_unread ?? fallback.stats.review ?? fallback.stats.takeover),
    exchanged: rawStats.exchanged ?? sessionScope?.exchanged ?? fallback.stats.exchanged ?? 0,
    contact_exchanged: rawStats.contact_exchanged ?? sessionScope?.contact_exchanged ?? fallback.stats.contact_exchanged ?? 0,
    pending_takeover_unread: rawStats.pending_takeover_unread ?? rawStats.pending_takeover
      ?? sessionScope?.pending_takeover_unread ?? fallback.stats.pending_takeover_unread,
    pending_takeover:
      typeof rawStats.pending_takeover === 'number'
        ? rawStats.pending_takeover
        : (sessionScope?.pending_takeover ?? fallback.stats.pending_takeover ?? 0),
  };

  const activeAlertRaw = raw.active_alert as HealthAlertEvent | null | undefined;
  const activeAlert =
    activeAlertRaw === null
      ? null
      : activeAlertRaw !== undefined
        ? normalizeHealthAlert(activeAlertRaw)
        : fallback.active_alert ?? null;

  const recentOutcomes = Array.isArray(raw.recent_outcomes)
    ? (raw.recent_outcomes as GreetingRecordItem[])
    : (fallback.recent_outcomes ?? []);

  const rawHrRecordsByScope = raw.recent_hr_records_by_scope as
    | RunStatusResult['recent_hr_records_by_scope']
    | undefined;
  const recentHrRecordsByScope =
    rawHrRecordsByScope && typeof rawHrRecordsByScope === 'object'
      ? {
          session: Array.isArray(rawHrRecordsByScope.session) ? rawHrRecordsByScope.session : [],
          today: Array.isArray(rawHrRecordsByScope.today) ? rawHrRecordsByScope.today : [],
          total: Array.isArray(rawHrRecordsByScope.total) ? rawHrRecordsByScope.total : [],
        }
      : fallback.recent_hr_records_by_scope;

  const jobConfigs = Array.isArray(raw.job_configs)
    ? (raw.job_configs as JobConfigItem[])
    : fallback.job_configs;

  const pendingReceipts = Array.isArray(raw.pending_receipts)
    ? (raw.pending_receipts as PendingGreetingReceipt[])
    : (fallback.pending_receipts ?? []);

  return {
    ...fallback,
    ...raw,
    phase: rawPhase,
    state: rawPhase,
    on_secondary_display: onSecondary,
    background_hidden: staleDisplay ? fallback.background_hidden :
      (raw.background_hidden ?? fallback.background_hidden ?? false),
    display_target: onSecondary ? 'secondary' : 'primary',
    display_revision: staleDisplay ? fallback.display_revision : raw.display_revision ?? fallback.display_revision,
    pause_reason: canPause ? (raw.pause_reason === undefined ? previous?.pause_reason ?? null : raw.pause_reason) : null,
    stop_reason: canStop ? (raw.stop_reason === undefined ? previous?.stop_reason ?? null : raw.stop_reason) : null,
    hosting_interruption: interruption && ((canPause && interruption.kind === 'paused')
      || (canStop && interruption.kind === 'stopped')) ? interruption : null,
    active_alert: activeAlert,
    pending_receipts: pendingReceipts,
    pending_receipt_count:
      typeof raw.pending_receipt_count === 'number'
        ? raw.pending_receipt_count
        : pendingReceipts.length,
    recent_outcomes: recentOutcomes,
    ...(recentHrRecordsByScope ? { recent_hr_records_by_scope: recentHrRecordsByScope } : {}),
    ...(metricsByScope ? { metrics_by_scope: metricsByScope } : {}),
    ...(jobConfigs ? { job_configs: jobConfigs } : {}),
    stats,
  };
}

interface PreviewEventHandlers {
  onRunState?: (payload: RunStatusResult) => void;
  onReplyQueue?: (payload: ReplyQueueEvent) => void;
  onFollowupProgress?: (payload: FollowupStatusResult) => void;
  onBossJobsFetchState?: (payload: BossJobsFetchStateEvent) => void;
  onBossWindow?: (payload: BossWindowEvent) => void;
  onLog?: (payload: LogEntry) => void;
  onHealthAlert?: (payload: HealthAlertEvent) => void;
  onUpdateStatus?: (payload: UpdateCheckResult) => void;
  onHudState?: (payload: HudStateEvent) => void;
  onSelfCheckProgress?: (payload: SelfCheckProgressEvent) => void;
}

const previewSubscribers = new Set<PreviewEventHandlers>();

function emitPreviewEvent<K extends keyof PreviewEventHandlers>(
  key: K,
  payload: Parameters<NonNullable<PreviewEventHandlers[K]>>[0],
): void {
  for (const sub of previewSubscribers) {
    const fn = sub[key] as ((arg: typeof payload) => void) | undefined;
    fn?.(payload);
  }
}

/**
 * Pure-browser read-only preview state (used ONLY when running `vite dev` outside Tauri).
 * Contains strictly synthetic placeholders and zero real credentials, domains, or customer names.
 */
const previewState: {
  dockMode: DockMode;
  dockPinned: boolean;
  dockSide: DockSide;
  standaloneAuth: boolean;
  configured: boolean;
  config: AppConfigResult;
  runStatus: RunStatusResult;
  activeAlert: ActiveAlert | null;
  previewResumeRejectOnce: boolean;
  jobs: JobSummary[];
  publishedJobs: BossPublishedJob[];
  jobConfigs: JobConfigItem[];
  followupConfig: FollowupConfig;
  followupStatus: FollowupStatusResult;
  selfCheckProgress: SelfCheckProgressEvent;
  previewHasSecondaryDisplay: boolean;
  previewSwitchVerified: boolean;
  takeovers: TakeoverItem[];
  hostingSchedule: { reply_scope: ReplyScope; enabled: boolean; slots: HostingScheduleSlot[] };
  logs: LogEntry[];
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult;
  syncedWordbooks: WordbooksSyncResult;
  savedPasswordInMemory: string;
} = {
  dockMode: 'docked_drawer',
  dockPinned: false,
  dockSide: 'right_external',
  standaloneAuth: false,
  configured: false,
  activeAlert: null,
  previewResumeRejectOnce: false,
  previewHasSecondaryDisplay: true,
  previewSwitchVerified: true,
  savedPasswordInMemory: '',
  config: {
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
  },
  runStatus: {
    phase: 'idle',
    active_job_id: 'demo-company/frontend-engineer',
    active_job_title: '高级前端工程师（示例）',
    target_count: 25,
    completed_count: 0,
    current_step: '待机中（预览模式）',
    on_secondary_display: false,
    stats: {
      judged: 0,
      viewed: 0,
      greeted: 0,
      replied: 0,
      takeover: 0,
      skipped: 0,
      pending_takeover: 0,
    },
    metrics_by_scope: {
      session: { viewed: 0, judged: 0, greeted: 0, skipped: 0, review: 0, replied: 0, pending_takeover: 0 },
      today: { viewed: 0, judged: 0, greeted: 0, skipped: 0, review: 0, replied: 0, pending_takeover: 0 },
      total: { viewed: 0, judged: 0, greeted: 0, skipped: 0, review: 0, replied: 0, pending_takeover: 0 },
    },
  },
  jobs: [
    {
      id: 'demo-company/frontend-engineer',
      company: '示例科技',
      title: '高级前端工程师（示例）',
      file_path: 'Desktop\\自动招呼\\02 招呼配置\\示例科技\\高级前端工程师.md',
      updated_at: '2026-12-10 16:30',
      switches: {
        greeting_mode: 'triple',
        ai_review_enabled: true,
        colleague_days: 7,
        rest_interval_minutes: 15,
      },
    },
    {
      id: 'demo-company/product-manager',
      company: '示例科技',
      title: '产品经理（示例）',
      file_path: 'Desktop\\自动招呼\\02 招呼配置\\示例科技\\产品经理.md',
      updated_at: '2026-12-10 15:10',
      switches: {
        greeting_mode: 'single',
        ai_review_enabled: true,
        colleague_days: 14,
        rest_interval_minutes: 20,
      },
    },
  ],
  publishedJobs: [
    {
      key: 'boss:数控车床操作工',
      boss_job_key: 'boss:数控车床操作工',
      title: '数控车床操作工',
      boss_published_title: '数控车床操作工',
      company: '示例智造科技',
      city: '苏州',
      salary: '7-9K',
      status: 'active',
      status_label: '开放中',
      viewed_me_count: 41,
      chatted_count: 13,
      interested_count: 2,
      metrics_available: true,
      summary: '苏州 · 7-9K · 示例智造科技 · 开放中',
      source: 'job_management',
    },
    {
      key: 'boss:SMT 质检员',
      boss_job_key: 'boss:SMT 质检员',
      title: 'SMT 质检员',
      boss_published_title: 'SMT 质检员',
      company: '测试秋水半导体',
      city: '无锡',
      salary: '6-8K',
      status: 'active',
      status_label: '开放中',
      viewed_me_count: 26,
      chatted_count: 9,
      interested_count: 1,
      metrics_available: true,
      summary: '无锡 · 6-8K · 测试秋水半导体 · 开放中',
      source: 'job_management',
    },
  ],
  jobConfigs: [
    {
      boss_job_key: 'boss:数控车床操作工',
      boss_published_title: '数控车床操作工',
      boss_account_label: '演示BOSS账号',
      boss_city: '苏州',
      boss_salary: '7-9K',
      boss_job_status: '开放中',
      company_id: 101,
      cloud_job_id: 201,
      job_id: 201,
      cloud_job_name: '数控车床操作工（示例）',
      job_title: '数控车床操作工（示例）',
      wordbook_id: 301,
      auto_reply: true,
      reply_enabled: true,
      auto_greet: true,
      greet_target: 15,
      greet_initial_target: 15,
      greet_completed: 0,
    },
    {
      boss_job_key: 'boss:SMT 质检员',
      boss_published_title: 'SMT 质检员',
      boss_account_label: '演示BOSS账号',
      boss_city: '无锡',
      boss_salary: '6-8K',
      boss_job_status: '开放中',
      company_id: 101,
      cloud_job_id: 202,
      job_id: 202,
      cloud_job_name: 'SMT 质检员（示例）',
      job_title: 'SMT 质检员（示例）',
      wordbook_id: 302,
      auto_reply: true,
      reply_enabled: true,
      auto_greet: false,
      greet_target: 0,
      greet_initial_target: 0,
      greet_completed: 0,
    },
  ],
  followupConfig: {
    date_range: 'today',
    reply_peer_read_unreplied: true,
    reply_we_unreplied: true,
    followup_before_greeting: false,
    followup_after_greeting: true,
    followup_at_time_enabled: false,
    followup_at_time: '18:00',
    followup_interval_enabled: false,
    followup_interval_hours: 2,
  },
  followupStatus: {
    ok: true,
    state: 'idle',
    run_id: '',
    trigger: '',
    started_at: '',
    finished_at: '',
    current_candidate: '',
    current_job_title: '',
    current_stage: 'idle',
    message: '跟进回复待机中（预览模式）',
    stop_reason: '',
    config: {
      date_range: 'today',
      reply_peer_read_unreplied: true,
      reply_we_unreplied: true,
      followup_before_greeting: false,
      followup_after_greeting: true,
      followup_at_time_enabled: false,
      followup_at_time: '18:00',
      followup_interval_enabled: false,
      followup_interval_hours: 2,
    },
    stats: {
      pages_scanned: 0,
      scanned: 0,
      in_range: 0,
      opened: 0,
      history_synced: 0,
      replied_we_unreplied: 0,
      replied_peer_read: 0,
      skipped_sent_unread: 0,
      backfilled_sent_unread: 0,
      backfill_skipped_dedup: 0,
      exchange_triggered: 0,
      exchange_succeeded: 0,
      skipped: 0,
      handoffs: 0,
      errors: 0,
    },
    scheduler: {
      followup_before_greeting: false,
      followup_after_greeting: true,
      followup_at_time_enabled: false,
      followup_at_time: '18:00',
      followup_interval_enabled: false,
      followup_interval_hours: 2,
      last_scheduled_date: '',
      last_scheduled_triggered_at: '',
      pending_scheduled: false,
    },
  },
  selfCheckProgress: {
    ok: null,
    running: false,
    checked_at: '',
    items: [],
    cached_open_jobs: [],
    published_jobs: [],
  },
  takeovers: [],
  hostingSchedule: { reply_scope: 'all_day', enabled: false, slots: [] },
  logs: [
    {
      id: 'preview-1',
      timestamp: '17:00:00',
      level: 'info',
      stage: 'preview',
      message: '当前为纯浏览器只读预览模式；请在 Windows 桌面端中连接 BOSS 客户端与本地内核。',
    },
  ],
  platformStatus: {
    authenticated: false,
    offline_mode: false,
    base_url: DEFAULT_PLATFORM_BASE_URL,
    default_base_url: DEFAULT_PLATFORM_BASE_URL,
    using_default_base_url: true,
    base_url_masked: 'https://ne***ip/platform',
    token_masked: '',
    user: null,
    ai_profile: null,
    cloud_ai_ready: false,
    rag_profile: null,
    cloud_rag_ready: false,
    active_mapping: null,
    daily_mappings: [],
    pending_queue_size: 0,
    login_prefs: {
      remember_password: true,
      auto_launch_boss: true,
      saved_username: '',
      has_saved_password: false,
    },
  },
  selectorCatalog: {
    company_count: 3,
    job_count: 4,
    items: [
      {
        company_id: 101,
        company_code: 'COMP-DEMO01',
        company_name: '示例智造科技有限公司',
        city: '苏州',
        status: 'active',
        jobs: [
          {
            job_id: 201,
            job_code: 'JOB-DEMO01',
            title: '数控车床操作工（示例）',
            salary_structure: '综合 7500-9500 元/月，包吃住',
            work_location: '示例园区东区',
            status: 'active',
            content_sha256: 'demo_sha_201',
            wordbook: {
              id: 301,
              code: 'WB-DEMO01',
              title: '数控车床筛选词库',
              version: 3,
              version_label: 'v1.2',
            },
            rag_sync: {
              active_slices: 5,
              last_synced_at: '2026-12-11T08:00:00Z',
              rag_ready: true,
            },
          },
          {
            job_id: 202,
            job_code: 'JOB-DEMO02',
            title: 'SMT 质检员（示例）',
            salary_structure: '综合 6500-8000 元/月，两班倒',
            work_location: '示例园区南区',
            status: 'active',
            content_sha256: 'demo_sha_202',
            wordbook: {
              id: 302,
              code: 'WB-DEMO02',
              title: 'SMT 质检筛选词库',
              version: 2,
              version_label: 'v1.1',
            },
            rag_sync: {
              active_slices: 0,
              last_synced_at: null,
              rag_ready: false,
            },
          },
        ],
      },
      {
        company_id: 102,
        company_code: 'COMP-DEMO02',
        company_name: '测试秋水半导体科技',
        city: '无锡',
        status: 'active',
        jobs: [
          {
            job_id: 203,
            job_code: 'JOB-DEMO03',
            title: '晶圆测试技术员（示例）',
            salary_structure: '综合 8000-11000 元/月',
            work_location: '高新区示例路',
            status: 'active',
            content_sha256: 'demo_sha_203',
            wordbook: {
              id: 303,
              code: 'WB-DEMO03',
              title: '晶圆测试词库',
              version: 4,
              version_label: 'v1.3',
            },
            rag_sync: {
              active_slices: 8,
              last_synced_at: '2026-12-11T08:30:00Z',
              rag_ready: true,
            },
          },
        ],
      },
      {
        company_id: 103,
        company_code: 'COMP-DEMO03',
        company_name: '演示美康精密电子',
        city: '昆山',
        status: 'active',
        jobs: [
          {
            job_id: 204,
            job_code: 'JOB-DEMO04',
            title: '产线装配技工（示例）',
            salary_structure: '综合 6800-8500 元/月',
            work_location: '开发西区示例厂区',
            status: 'active',
            content_sha256: 'demo_sha_204',
            wordbook: {
              id: 304,
              code: 'WB-DEMO04',
              title: '装配技工词库',
              version: 2,
              version_label: 'v1.0',
            },
            rag_sync: {
              active_slices: 4,
              last_synced_at: '2026-12-11T09:00:00Z',
              rag_ready: true,
            },
          },
        ],
      },
    ],
  },
  syncedWordbooks: {
    ok: true,
    source: 'effective',
    count: 2,
    synced_at: '2026-12-11T08:00:00Z',
    items: [
      {
        wordbook_id: 301,
        code: 'WB-DEMO01',
        title: '数控车床筛选词库',
        company_id: 101,
        job_id: 201,
        company_name: '示例智造科技有限公司',
        job_title: '数控车床操作工（示例）',
        effective_source: 'team_published',
        published_version: 3,
        version_label: 'v1.2',
        active_version: 'v1.2',
        version_changed: false,
        has_personal_override: false,
        override_base_version: null,
        has_newer_team_version: false,
      },
      {
        wordbook_id: 302,
        code: 'WB-DEMO02',
        title: 'SMT 质检筛选词库',
        company_id: 101,
        job_id: 202,
        company_name: '示例智造科技有限公司',
        job_title: 'SMT 质检员（示例）',
        effective_source: 'local_override',
        published_version: 2,
        version_label: 'v1.1',
        active_version: 'v1.1',
        version_changed: false,
        has_personal_override: true,
        override_base_version: 1,
        has_newer_team_version: true,
        override_note: '预览模式个人调优词库',
      },
    ],
  },
};

async function rpcCall<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  if (isTauriRuntime()) {
    return invoke<T>('rpc_call', { method, params });
  }
  return previewRpc<T>(method, params);
}

const previewReminders = { enabled: true, schedule_enabled: false, anomaly_enabled: true, job_switch_enabled: false };

function previewRpc<T>(method: string, params: Record<string, unknown>): T {
  switch (method) {
    case 'platform.xiaoba': {
      const key = params.kind === 'schedule' ? 'schedule_enabled' : params.kind === 'anomaly' ? 'anomaly_enabled' : params.kind === 'job_switch' ? 'job_switch_enabled' : 'enabled';
      if (typeof params.enabled === 'boolean') previewReminders[key] = params.enabled;
      return { ...previewReminders, bound: true, online: true, reachable: true } as T;
    }
    case 'system.health':
      return {
        ok: true,
        app_version: '1.6.145',
        release_channel: 'stable',
        sidecar_version: '1.6.145',
        error_reports_pending: 0,
        boss_running: true,
        boss_visible: true,
        boss_logged_in: false,
        uia_ready: true,
        dpapi_ready: true,
        summary: '预览模式（只读演示）',
      } satisfies SystemHealthResult as T;

    case 'system.restart_wait_action':
      return { ok: false, reason: 'expired' } as T;
    case 'system.self_check_status':
      return structuredClone(previewState.selfCheckProgress) as T;

    case 'boss.cached_published_jobs':
      return {
        ok: true,
        jobs: structuredClone(previewState.publishedJobs),
        cached_open_jobs: structuredClone(previewState.publishedJobs),
        total_count: previewState.publishedJobs.length,
        fetched_date: new Date().toISOString().slice(0, 10),
        account_label: '演示BOSS账号',
        meta: { ok: true, code: 'ok', source: 'job_management' },
      } satisfies CachedPublishedJobsResult as T;

    case 'system.wake_boss':
      return { ok: true, message: '预览模式：已模拟发送 BOSS 唤起信号' } as T;

    case 'system.recall_boss': {
      const wasSecondary =
        previewState.runStatus.on_secondary_display ||
        Boolean(previewState.activeAlert?.boss_on_secondary_display);
      previewState.runStatus.on_secondary_display = false;
      previewState.runStatus.display = 'primary';
      if (previewState.activeAlert) {
        previewState.activeAlert = {
          ...previewState.activeAlert,
          boss_on_secondary_display: false,
        };
        previewState.runStatus.active_alert = structuredClone(previewState.activeAlert);
        emitPreviewEvent('onHealthAlert', structuredClone(previewState.activeAlert));
      }
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return {
        ok: true,
        hwnd: 0x3102a,
        recalled: true,
        was_on_secondary_display: wasSecondary,
        moved_to_primary: wasSecondary,
        display: '主屏',
        brought_to_foreground: true,
      } satisfies RecallBossResult as T;
    }

    case 'anomaly.status':
      return {
        running: true,
        interval_seconds: 1.5,
        last_checked_at: new Date().toISOString(),
        active_alert: previewState.activeAlert ? structuredClone(previewState.activeAlert) : null,
        history_count: previewState.activeAlert ? 1 : 0,
      } satisfies AnomalyStatusResult as T;

    case 'anomaly.acknowledge': {
      if (!previewState.activeAlert) {
        return {
          ok: true,
          acknowledged: false,
          active_alert: null,
        } satisfies AnomalyAcknowledgeResult as T;
      }
      const reqCode = typeof params.code === 'string' ? params.code.trim() : '';
      if (reqCode && reqCode !== previewState.activeAlert.code) {
        return {
          ok: false,
          acknowledged: false,
          reason: 'alert_code_mismatch',
          active_alert: structuredClone(previewState.activeAlert),
        } satisfies AnomalyAcknowledgeResult as T;
      }
      const acked: ActiveAlert = {
        ...previewState.activeAlert,
        acknowledged: true,
        acknowledged_at: new Date().toISOString(),
      };
      previewState.activeAlert = acked.requires_manual_resume ? acked : null;
      previewState.runStatus.active_alert = previewState.activeAlert
        ? structuredClone(previewState.activeAlert)
        : null;
      return {
        ok: true,
        acknowledged: true,
        active_alert: acked,
      } satisfies AnomalyAcknowledgeResult as T;
    }

    case 'boss.fetch_published_jobs': {
      const yesterday = new Date(Date.now() - 86400_000).toISOString().slice(0, 10);
      return {
        ok: true,
        code: 'ok',
        message: `已拉取 ${previewState.publishedJobs.length} 个 BOSS 已发布岗位（预览）`,
        source: 'job_management',
        account_label: '演示BOSS账号',
        jobs: structuredClone(previewState.publishedJobs),
        total_count: previewState.publishedJobs.length,
        active_count: previewState.publishedJobs.length,
        closed_count: 0,
        ...(params.sync_performance
          ? {
              performance_sync: {
                ok: true,
                synced: true,
                uploaded: true,
                skipped_cached: false,
                stat_date: yesterday,
                synced_at: new Date().toLocaleTimeString(),
                records_count: 3,
                per_job_count: 2,
                all_jobs_metrics: {
                  viewed_by_me: 96,
                  viewed_me: 41,
                  greeted_by_me: 52,
                  candidate_new_greetings: 11,
                  chatted_by_me: 18,
                  resumes_received: 5,
                  exchanged_contact: 3,
                  interview_accepted: 1,
                },
                message: `昨日业绩(${yesterday})已同步`,
              },
            }
          : {}),
        fetched_at: new Date().toLocaleTimeString(),
      } satisfies BossPublishedJobsResult as T;
    }

    case 'boss.performance_sync_status':
    case 'boss.sync_yesterday_performance': {
      const yesterday = new Date(Date.now() - 86400_000).toISOString().slice(0, 10);
      return {
        ok: true,
        synced: true,
        uploaded: true,
        skipped_cached: method === 'boss.performance_sync_status',
        stat_date: yesterday,
        synced_at: new Date().toLocaleTimeString(),
        records_count: 3,
        per_job_count: 2,
        all_jobs_metrics: {
          viewed_by_me: 96,
          viewed_me: 41,
          greeted_by_me: 52,
          candidate_new_greetings: 11,
          chatted_by_me: 18,
          resumes_received: 5,
          exchanged_contact: 3,
          interview_accepted: 1,
        },
        message: `昨日业绩(${yesterday})已同步`,
      } satisfies PerformanceSyncStatus as T;
    }

    case 'display.install_virtual_display': {
      previewState.previewHasSecondaryDisplay = true;
      previewState.previewSwitchVerified = true;
      return {
        ok: true,
        state: 'started',
        device: 'DISPLAY2',
        mode: 'persistent',
        driver_installed: true,
        driver_installed_now: false,
        virtual_display_active: true,
        monitor_count: 2,
        secondary_display_available: true,
        secondary_display_ready: true,
        secondary_switch_verified: true,
        window_moved: false,
        message: '预览模式：已启用虚拟副屏（系统已识别副屏并就绪，未自动切屏）',
      } satisfies VirtualDisplayInstallResult as T;
    }

    case 'display.verify_switch': {
      if (!previewState.previewHasSecondaryDisplay) {
        return {
          ok: false,
          verified: false,
          code: 'no_secondary_display',
          message: '当前仅检测到 1 块主显示器，请先安装/启用虚拟副屏',
          monitor_count: 1,
          secondary_display_available: false,
        } satisfies DisplaySwitchVerifyResult as T;
      }
      previewState.previewSwitchVerified = true;
      return {
        ok: true,
        verified: true,
        code: 'verified',
        secondary_device: 'DISPLAY2',
        monitor_count: 2,
        secondary_display_available: true,
        returned_to_primary: true,
        message: '副屏可切换性验证通过（BOSS 窗口已成功移入副屏并无异常切回主屏）',
      } satisfies DisplaySwitchVerifyResult as T;
    }

    case 'system.self_check': {
      const hasSec = previewState.previewHasSecondaryDisplay;
      const verified = hasSec && previewState.previewSwitchVerified;
      const monitors = hasSec
        ? [
            {
              index: 0,
              is_primary: true,
              device: 'DISPLAY1',
              rect: [0, 0, 2560, 1600] as [number, number, number, number],
              work_rect: [0, 0, 2560, 1520] as [number, number, number, number],
              width: 2560,
              height: 1600,
            },
            {
              index: 1,
              is_primary: false,
              device: 'DISPLAY2',
              rect: [2560, 0, 4480, 1080] as [number, number, number, number],
              work_rect: [2560, 0, 4480, 1040] as [number, number, number, number],
              width: 1920,
              height: 1080,
            },
          ]
        : [
            {
              index: 0,
              is_primary: true,
              device: 'DISPLAY1',
              rect: [0, 0, 2560, 1600] as [number, number, number, number],
              work_rect: [0, 0, 2560, 1520] as [number, number, number, number],
              width: 2560,
              height: 1600,
            },
          ];
      const checkItems: SelfCheckProgressItem[] = [
        {
          id: 'boss_proc',
          key: 'boss_proc',
          title: 'BOSS 官方客户端进程',
          label: 'BOSS 官方客户端进程',
          status: 'passed',
          detail: '已就绪（预览）',
          will_navigate: false,
          duration_ms: 28,
        },
        {
          id: 'boss_login',
          key: 'boss_login',
          title: 'BOSS 工作台登录状态',
          label: 'BOSS 工作台登录状态',
          status: 'passed',
          detail: '工作台已登录就绪',
          will_navigate: false,
          duration_ms: 22,
        },
        {
          id: 'uia3',
          key: 'uia3',
          title: '页面控件读取',
          label: '页面控件读取',
          status: 'passed',
          detail: '页面控件读取正常',
          will_navigate: false,
          duration_ms: 35,
        },
        {
          id: 'screenshot',
          key: 'screenshot',
          title: '页面画面捕获',
          label: '页面画面捕获',
          status: 'passed',
          detail: '页面画面捕获正常',
          will_navigate: false,
          duration_ms: 42,
        },
        {
          id: 'anomaly',
          key: 'anomaly',
          title: '页面异常 / 人机验证',
          label: '页面异常 / 人机验证',
          status: 'passed',
          detail: '未检测到滑块/人机验证或页面异常',
          will_navigate: false,
          duration_ms: 16,
        },
        {
          id: 'secondary_display',
          key: 'secondary_display',
          title: '副屏 / 虚拟副屏检测',
          label: '副屏 / 虚拟副屏检测',
          status: hasSec ? 'passed' : 'failed',
          detail: hasSec
            ? '已检测到 2 块显示器，副屏已就绪（分辨率 1920x1080），可随时手动切副屏'
            : '当前仅检测到 1 块主显示器（无副屏），请点击「安装/启用虚拟副屏」自动部署并检测就绪',
          will_navigate: false,
          duration_ms: 18,
        },
        {
          id: 'config',
          key: 'config',
          title: '智能分析与云端服务',
          label: '智能分析与云端服务',
          status: 'passed',
          detail:
            previewState.platformStatus.cloud_ai_ready &&
            previewState.platformStatus.cloud_rag_ready
              ? '已登录云端平台，云端知识库与智能分析服务已就绪'
              : '预览模式配置就绪',
          will_navigate: false,
          duration_ms: 12,
        },
        {
          id: 'cloud_jobs',
          key: 'cloud_jobs',
          title: '拉取云端岗位',
          label: '拉取云端岗位',
          status: 'passed',
          detail: `已同步 ${previewState.selectorCatalog.company_count} 家企业、${previewState.selectorCatalog.job_count} 个云端岗位`,
          will_navigate: false,
          duration_ms: 95,
        },
        {
          id: 'boss_published_jobs',
          key: 'boss_published_jobs',
          title: '拉取 BOSS 岗位',
          label: '拉取 BOSS 岗位',
          status: 'passed',
          detail: `已拉取 ${previewState.publishedJobs.length} 个已发布在招岗位（账号：演示BOSS账号）`,
          will_navigate: true,
          duration_ms: 420,
        },
        {
          id: 'monthly_data', key: 'monthly_data', title: '月报数据', label: '月报数据',
          status: 'passed', detail: '今日已完成同步，无需重复读取', will_navigate: false, duration_ms: 1,
        },
      ];
      const checkedAt = new Date().toLocaleTimeString();
      previewState.selfCheckProgress = {
        ok: hasSec,
        running: false,
        checked_at: checkedAt,
        items: checkItems,
        cached_open_jobs: structuredClone(previewState.publishedJobs),
        published_jobs: structuredClone(previewState.publishedJobs),
      };
      emitPreviewEvent('onSelfCheckProgress', structuredClone(previewState.selfCheckProgress));
      return {
        ok: hasSec,
        ...(params.include_startup_data === true && {
          selector_catalog: structuredClone(previewState.selectorCatalog),
          daily_mappings: previewRpc<PlatformDailyMappingsResult>('platform.daily_mappings', {}),
        }),
        checked_at: checkedAt,
        monitors,
        monitor_count: monitors.length,
        secondary_display_available: hasSec,
        secondary_switch_verified: verified,
        secondary_display_ready: verified,
        vdd_driver_installed: hasSec,
        virtual_display_active: false,
        display_target: previewState.runStatus.on_secondary_display ? 'secondary' : 'primary',
        on_secondary_display: previewState.runStatus.on_secondary_display,
        cached_open_jobs: structuredClone(previewState.publishedJobs),
        published_jobs: structuredClone(previewState.publishedJobs),
        published_jobs_meta: {
          ok: true,
          code: 'ok',
          message: `已拉取 ${previewState.publishedJobs.length} 个 BOSS 已发布岗位`,
          source: 'job_management',
          account_label: '演示BOSS账号',
          total_count: previewState.publishedJobs.length,
          active_count: previewState.publishedJobs.length,
          closed_count: 0,
          fetched_at: checkedAt,
        },
        check_items: checkItems,
        items: [
          { key: 'boss_proc', label: 'BOSS 客户端运行状态', status: 'pass', detail: '已就绪（预览）' },
          {
            key: 'boss_published_jobs',
            label: 'BOSS 已发布岗位拉取',
            status: 'pass',
            detail: `已拉取 ${previewState.publishedJobs.length} 个已发布在招岗位（账号：演示BOSS账号）`,
          },
          { key: 'uia3', label: '页面控件读取', status: 'pass', detail: '页面控件读取正常' },
          {
            key: 'config',
            label: '智能分析与云端服务',
            status:
              previewState.config.configured ||
              previewState.platformStatus.cloud_ai_ready ||
              previewState.platformStatus.cloud_rag_ready
                ? 'pass'
                : 'warn',
            detail:
              previewState.platformStatus.cloud_ai_ready &&
              previewState.platformStatus.cloud_rag_ready
                ? '已登录云端平台，云端知识库与智能分析服务已就绪'
                : previewState.config.configured
                  ? '已完成本机加密配置'
                  : '待登录云端平台或高级设置配置',
          },
          {
            key: 'secondary_display',
            label: '副屏 / 虚拟副屏检测',
            status: hasSec ? 'pass' : 'fail',
            detail: hasSec
              ? '已检测到 2 块显示器，副屏已就绪（分辨率 1920x1080），可随时手动切副屏'
              : '当前仅检测到 1 块主显示器（无副屏），请点击「安装/启用虚拟副屏」自动部署并检测就绪',
            action: hasSec ? undefined : 'install_virtual_display',
          },
        ],
      } satisfies SelfCheckResult as T;
    }

    case 'config.get': {
      const cloudAiReady = Boolean(previewState.platformStatus.cloud_ai_ready);
      const cloudRagReady = Boolean(previewState.platformStatus.cloud_rag_ready);
      const out = structuredClone(previewState.config);
      out.platform_managed_ready = cloudAiReady || cloudRagReady;
      out.llm.using_platform_default = cloudAiReady;
      out.llm.source = cloudAiReady
        ? 'cloud_platform'
        : out.llm.api_key_set
          ? 'local_dpapi'
          : 'unconfigured';
      out.rag.using_platform_default = cloudRagReady;
      out.rag.source = cloudRagReady
        ? 'cloud_platform'
        : out.rag.api_key_set
          ? 'local_dpapi'
          : 'unconfigured';
      return out as T;
    }

    case 'config.save': {
      const payload = params as AppConfigSavePayload;
      if (payload.llm) {
        if (payload.llm.provider_preset) {
          previewState.config.llm.provider_preset = payload.llm.provider_preset;
        }
        if (payload.llm.base_url !== undefined) {
          previewState.config.llm.base_url = payload.llm.base_url;
        }
        if (payload.llm.model !== undefined) {
          previewState.config.llm.model = payload.llm.model;
        }
        if (payload.llm.api_key && payload.llm.api_key.trim().length > 0) {
          previewState.config.llm.api_key_set = true;
          previewState.config.llm.api_key_masked = '****已加密保存****';
        }
      }
      if (payload.rag) {
        if (payload.rag.base_url !== undefined) {
          previewState.config.rag.base_url = payload.rag.base_url;
        }
        if (payload.rag.username !== undefined) {
          previewState.config.rag.username = payload.rag.username;
        }
        if (payload.rag.api_key && payload.rag.api_key.trim().length > 0) {
          previewState.config.rag.api_key_set = true;
          previewState.config.rag.api_key_masked = '****已加密保存****';
        }
      }
      if (payload.behavior) {
        previewState.config.behavior = {
          ...previewState.config.behavior,
          ...payload.behavior,
        };
        if (
          payload.behavior.boss_window_lost_check_enabled === false &&
          previewState.activeAlert?.code === 'window_lost'
        ) {
          previewState.activeAlert = null;
          emitPreviewEvent('onHealthAlert', {
            cleared: true,
            cleared_code: 'window_lost',
            code: 'window_lost',
          } as unknown as HealthAlertEvent);
        }
      }
      previewState.config.configured =
        previewState.config.llm.api_key_set || previewState.config.rag.api_key_set;
      return structuredClone(previewState.config) as T;
    }

    case 'config.import_rag_file':
      return {
        ok: true,
        message: '预览模式：已解析本地配置模板',
        config: structuredClone(previewState.config),
      } as T;

    case 'config.test_llm':
      if (previewState.platformStatus.cloud_ai_ready) {
        return {
          ok: true,
          latency_ms: 96,
          engine_source: 'cloud_platform',
          message: '预览模式：AI 复盘模型连通正常（平台默认 DeepSeek 引擎）',
        } satisfies ConnectivityTestResult as T;
      }
      return {
        ok: previewState.config.llm.api_key_set,
        latency_ms: 142,
        engine_source: previewState.config.llm.api_key_set ? 'local_dpapi' : 'none',
        message: previewState.config.llm.api_key_set
          ? '预览模式：模型接口格式校验通过'
          : '请先登录云端平台或在「高级设置」填写复盘模型 API Key',
      } satisfies ConnectivityTestResult as T;

    case 'config.test_rag': {
      const preferLocal = Boolean(params.prefer_local);
      if (!preferLocal && previewState.platformStatus.cloud_rag_ready) {
        return {
          ok: true,
          latency_ms: 84,
          engine_source: 'cloud_platform',
          message: '预览模式：云端知识库连通正常（平台默认托管）',
        } satisfies ConnectivityTestResult as T;
      }
      return {
        ok: Boolean(previewState.config.rag.base_url && previewState.config.rag.api_key_set),
        latency_ms: 118,
        engine_source:
          previewState.config.rag.base_url && previewState.config.rag.api_key_set
            ? 'local_dpapi'
            : 'none',
        message:
          previewState.config.rag.base_url && previewState.config.rag.api_key_set
            ? '预览模式：云端知识库连接信息校验通过'
            : '请先登录云端平台，或在「高级设置」中填写云端知识库地址与密钥',
      } satisfies ConnectivityTestResult as T;
    }

    case 'jobs.list':
      return structuredClone(previewState.jobs) as T;

    case 'jobs.get': {
      const id = String(params.id ?? '');
      const found = previewState.jobs.find((j) => j.id === id) ?? previewState.jobs[0];
      return {
        ...found,
        markdown_preview: `# ${found.title}\n\n- 公司：${found.company}\n- 问候模式：${found.switches.greeting_mode === 'triple' ? '三句连发' : '单句精简'}\n- AI 复盘：${found.switches.ai_review_enabled ? '开启' : '关闭'}\n- 同事去重天数：${found.switches.colleague_days} 天`,
      } satisfies JobDetail as T;
    }

    case 'jobs.update_switches': {
      const id = String(params.id ?? '');
      const switches = params.switches as Partial<JobSwitches>;
      const target = previewState.jobs.find((j) => j.id === id);
      if (target && switches) {
        target.switches = { ...target.switches, ...switches };
      }
      return structuredClone(target ?? previewState.jobs[0]) as T;
    }

    case 'run.greeting_quota':
      return { target: 0, completed: 0, remaining: 0, day: '', pending: null } as T;
    case 'run.pending_receipts': {
      const pending = Array.isArray(previewState.runStatus.pending_receipts)
        ? structuredClone(previewState.runStatus.pending_receipts)
        : [];
      return {
        ok: true,
        pending_receipts: pending,
        pending_count: pending.length,
      } satisfies PendingReceiptsListResult as T;
    }
    case 'run.resolve_pending_receipt': {
      const rawRes = String(params.resolution ?? params.result ?? '').trim().toLowerCase();
      const normRes: 'sent' | 'not_sent' = rawRes === 'sent' ? 'sent' : 'not_sent';
      const token = typeof params.token === 'string' && params.token.trim() ? params.token.trim() : null;
      const current = Array.isArray(previewState.runStatus.pending_receipts)
        ? previewState.runStatus.pending_receipts
        : [];
      const resolvedTokens = token
        ? current.filter((item) => item.token === token).map((item) => item.token)
        : current.map((item) => item.token);
      const remaining = token ? current.filter((item) => item.token !== token) : [];
      previewState.runStatus.pending_receipts = remaining;
      previewState.runStatus.pending_receipt_count = remaining.length;
      if (remaining.length === 0 && previewState.runStatus.pause_reason === 'greeting_receipt_pending') {
        previewState.runStatus.pause_reason = null;
        previewState.runStatus.current_step = '打招呼结果已确认，可继续托管';
      }
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return {
        ok: true,
        resolution: normRes,
        resolved_tokens: resolvedTokens,
        resolved_count: resolvedTokens.length,
        pending_receipts: structuredClone(remaining),
        pending_count: remaining.length,
        run_status: structuredClone(previewState.runStatus),
      } satisfies ResolvePendingReceiptResult as T;
    }
    case 'statistics.operations':
      return null as T;
    case 'run.status':
      return structuredClone(previewState.runStatus) as T;

    case 'run.start':
    case 'run.force_start_from_current_resume': {
      if (params.continue_active) {
        previewState.runStatus.phase = 'running';
        previewState.runStatus.hosting_interruption = null;
        previewState.runStatus.pause_reason = null;
        return structuredClone(previewState.runStatus) as T;
      }
      const isForceCurrent =
        method === 'run.force_start_from_current_resume' ||
        params.start_mode === 'force_current_resume';
      const inlineConfigs = Array.isArray(params.job_configs)
        ? (params.job_configs as JobConfigItem[])
        : null;
      if (inlineConfigs) {
        previewState.jobConfigs = structuredClone(inlineConfigs).map((it) => ({
          ...it,
          greet_target: it.auto_greet ? Math.max(0, Math.min(500, Math.trunc(it.greet_target || 0))) : 0,
        }));
        const greetItems = previewState.jobConfigs.filter(
          (it) => it.auto_greet && it.cloud_job_id != null && it.greet_target > 0,
        );
        const replyItems = previewState.jobConfigs.filter(
          (it) => it.auto_reply && it.cloud_job_id != null,
        );
        if (greetItems.length === 0 && replyItems.length === 0) {
          throw new Error(
            '请至少为一个已上架岗位勾选「自动回复」，或勾选「自动招呼」并设置大于 0 的招呼目标数量',
          );
        }
        const totalTarget = greetItems.reduce((sum, it) => sum + it.greet_target, 0);
        previewState.runStatus.phase = 'running';
        previewState.runStatus.hosting_interruption = null;
        previewState.runStatus.pause_reason = null;
        previewState.runStatus.state = 'running';
        previewState.runStatus.hosting_mode = greetItems.length > 0 ? 'combined' : 'reply_only';
        previewState.runStatus.active_job_id = greetItems[0]
          ? `cloud:${greetItems[0].cloud_job_id}`
          : replyItems[0]
            ? `cloud:${replyItems[0].cloud_job_id}`
            : null;
        previewState.runStatus.active_job_title =
          greetItems[0]?.boss_published_title ?? replyItems[0]?.boss_published_title ?? null;
        previewState.runStatus.target_count = totalTarget;
        previewState.runStatus.remaining_count = totalTarget;
        previewState.runStatus.total_greet_target = totalTarget;
        previewState.runStatus.job_configs = structuredClone(previewState.jobConfigs);
        previewState.runStatus.current_step =
          greetItems.length > 0 ? '预览模式：多岗托管运行中' : '仅自动回复挂机中';
        emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
        return structuredClone(previewState.runStatus) as T;
      }
      const jobId = String(params.job_id ?? previewState.runStatus.active_job_id ?? previewState.jobs[0].id);
      let resolvedTitle = jobId;
      if (jobId.startsWith('cloud:')) {
        const numericId = Number(jobId.slice('cloud:'.length));
        for (const comp of previewState.selectorCatalog.items) {
          const foundCloud = comp.jobs.find((j) => j.job_id === numericId);
          if (foundCloud) {
            resolvedTitle = `${comp.company_name} · ${foundCloud.title}`;
            break;
          }
        }
      } else {
        const job = previewState.jobs.find((j) => j.id === jobId);
        resolvedTitle = job?.title ?? jobId;
      }
      if (isForceCurrent && previewState.activeAlert?.code !== 'human_verification_required') {
        previewState.activeAlert = null;
        previewState.runStatus.active_alert = null;
        previewState.runStatus.pause_reason = null;
      }
      previewState.runStatus.phase = 'running';
      previewState.runStatus.hosting_interruption = null;
      previewState.runStatus.pause_reason = null;
      previewState.runStatus.active_job_id = jobId;
      previewState.runStatus.active_job_title = resolvedTitle;
      previewState.runStatus.target_count = Number(params.target_count ?? 25);
      previewState.runStatus.start_mode = isForceCurrent ? 'force_current_resume' : 'normal';
      previewState.runStatus.current_step = isForceCurrent
        ? '预览模式：强制从当前简历开始打招呼推进中'
        : '预览模式：模拟托管运行中';
      return structuredClone(previewState.runStatus) as T;
    }

    case 'run.pause':
      previewState.runStatus.phase = 'paused';
      previewState.runStatus.pause_reason = 'manual_pause';
      previewState.runStatus.hosting_interruption = {
        kind: 'paused', reason: '你点击了暂停托管', manual: true, at: new Date().toISOString(),
      };
      previewState.runStatus.current_step = '已暂停';
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return structuredClone(previewState.runStatus) as T;

    case 'run.resume': {
      if (
        previewState.activeAlert &&
        previewState.activeAlert.requires_manual_resume &&
        previewState.previewResumeRejectOnce
      ) {
        previewState.previewResumeRejectOnce = false;
        const reminder: ActiveAlert = {
          ...previewState.activeAlert,
          reminder: true,
          detected_at: new Date().toISOString(),
        };
        previewState.activeAlert = reminder;
        previewState.runStatus.active_alert = structuredClone(reminder);
        emitPreviewEvent('onHealthAlert', structuredClone(reminder));
        throw new Error(`anomaly_still_active:${reminder.code}`);
      }
      previewState.activeAlert = null;
      previewState.previewResumeRejectOnce = false;
      previewState.runStatus.phase = 'running';
      previewState.runStatus.state = 'running';
      previewState.runStatus.hosting_interruption = null;
      previewState.runStatus.pause_reason = null;
      previewState.runStatus.active_alert = null;
      previewState.runStatus.current_step = '继续托管中';
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return structuredClone(previewState.runStatus) as T;
    }

    case 'run.stop':
      if (previewState.runStatus.phase !== 'idle') {
        previewState.runStatus.hosting_interruption = {
          kind: 'stopped', reason: '你点击了终止', manual: true, at: new Date().toISOString(),
        };
      }
      previewState.runStatus.phase = 'idle';
      previewState.runStatus.pause_reason = null;
      previewState.runStatus.background_hidden = false;
      previewState.runStatus.current_step = '已安全终止';
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return structuredClone(previewState.runStatus) as T;

    case 'run.switch_display': {
      const requested = typeof params.target === 'string' ? params.target : '';
      if (requested === 'background' || requested === 'show_taskbar') {
        previewState.runStatus.background_hidden = requested === 'background';
        return { ...structuredClone(previewState.runStatus), ok: true,
          message: requested === 'background' ? '已隐藏 BOSS 窗口和任务栏图标' : '已恢复 BOSS 窗口和任务栏图标' } as T;
      }
      previewState.runStatus.background_hidden = false;
      const nextSecondary =
        requested === 'secondary'
          ? true
          : requested === 'primary'
            ? false
            : !previewState.runStatus.on_secondary_display;
      previewState.runStatus.on_secondary_display = nextSecondary;
      previewState.runStatus.display_target = nextSecondary ? 'secondary' : 'primary';
      previewState.runStatus.display = nextSecondary ? 'secondary' : 'primary';
      previewState.runStatus.secondary_display_available = true;
      previewState.runStatus.monitor_count = 2;
      return {
        ...structuredClone(previewState.runStatus),
        ok: true,
        message: nextSecondary ? 'BOSS 已切换至副屏' : 'BOSS 已拉回主屏',
      } as T;
    }

    case 'reply.status':
    case 'reply.start':
    case 'reply.pause':
    case 'reply.resume':
    case 'reply.stop': {
      const stateMap: Record<string, 'idle' | 'running' | 'paused'> = {
        'reply.start': 'running',
        'reply.resume': 'running',
        'reply.pause': 'paused',
        'reply.stop': 'idle',
      };
      const nextState = stateMap[method] ?? (previewState.runStatus.phase === 'running' ? 'running' : 'idle');
      return {
        ok: true,
        state: previewState.runStatus.phase === 'running' && method === 'reply.status' ? 'combined' : nextState,
        standalone_state: nextState,
        combined_active: previewState.runStatus.phase === 'running',
        poll_interval_sec: 4,
        last_scan_at: new Date().toLocaleTimeString(),
        last_activity:
          nextState === 'running'
            ? '[auto_reply] 高频监听 BOSS「消息」未读红点与候选人对话中'
            : '自动回复待机中',
        active_candidate_label: null,
        stats: {
          scanned_rounds: 6,
          unread_detected: 1,
          replied: previewState.runStatus.stats.replied,
          fallback_replied: 0,
          handoffs: previewState.takeovers.length,
          skipped: 0,
        },
      } satisfies ReplyHostingStatus as T;
    }

    case 'reply.force_current_dialog': {
      const previewOnly = Boolean(params.preview_only);
      if (!previewOnly) {
        previewState.runStatus.stats.replied += 1;
      }
      return {
        ok: true,
        preview_only: previewOnly,
        action: previewOnly ? 'preview' : 'replied',
        candidate_alias: '张*',
        job_title: previewState.platformStatus.active_mapping?.boss_published_title ?? '示例岗位',
        question_summary: '请问上班时间和薪资怎么算？',
        reply_text: '您好，本岗位长白班 8:00-17:30，综合薪资按计件与补贴按月准时发放，方便可以详细聊聊',
        segments: ['您好，本岗位长白班 8:00-17:30，综合薪资按计件与补贴按月准时发放，方便可以详细聊聊'],
        needs_verification: false,
        cleared_anomalies: [],
        message: previewOnly
          ? '预览模式：已生成当前对话框拟回复内容'
          : '预览模式：已直接向当前打开的聊天对话框发送回复',
      } satisfies ForceCurrentDialogReplyResult as T;
    }

    case 'reply.receipts.list':
      return { ok: true, items: [] } as T;
    case 'reply.receipt.resolve':
    case 'reply.handoff.resolve':
      return { ok: false, resolved: false, message: '请在桌面端核对。' } as T;

    case 'reply.takeovers.list':
      return structuredClone(previewState.takeovers) as T;

    case 'logs.page': {
      const query = String(params.query ?? '').trim().toLowerCase();
      const rows = previewState.logs.slice().reverse().filter((entry) =>
        [entry.timestamp, entry.stage, entry.level, entry.message].some((value) =>
          value.toLowerCase().includes(query)),
      );
      const start = params.before ? rows.findIndex((entry) => entry.id === params.before) + 1 : 0;
      const limit = Math.min(100, Math.max(1, Number(params.limit) || 80));
      return {
        ok: true, items: rows.slice(start, start + limit), total: previewState.logs.length,
        matched: rows.length, has_more: start + limit < rows.length,
      } as T;
    }
    case 'logs.recent':
      return structuredClone(previewState.logs.slice(-Number(params.limit || 80))) as T;

    case 'logs.copy_text': {
      const lines = previewState.logs.map((e) => `[${e.timestamp}] [${e.stage}] ${e.message}`);
      return {
        ok: true,
        text: lines.join('\n'),
        count: lines.length,
        sanitized: true,
      } satisfies LogsCopyTextResult as T;
    }

    case 'logs.feedback':
      throw new Error('预览模式无法发送反馈，请在桌面端操作。');

    case 'logs.export':
      return {
        ok: true,
        path: '%USERPROFILE%\\Desktop\\boss-hosting-log-preview.log',
        output_path: '%USERPROFILE%\\Desktop\\boss-hosting-log-preview.log',
        filename: 'boss-hosting-log-preview.log',
        line_count: previewState.logs.length,
        bytes: 256,
        sanitized: true,
      } satisfies LogsExportResult as T;

    case 'diagnostics.export':
      return {
        ok: true,
        output_path: '%LOCALAPPDATA%\\BossHostingDesktop\\diagnostics\\diag-preview.zip',
        redacted_items: 12,
      } satisfies DiagnosticsExportResult as T;

    case 'platform.status': {
      if (typeof params.set_offline_mode === 'boolean') {
        previewState.platformStatus.offline_mode = params.set_offline_mode;
      }
      if (typeof params.base_url === 'string' && params.base_url.trim()) {
        const trimmed = params.base_url.trim().replace(/\/+$/, '');
        const rebind = Boolean(params.rebind);
        if (!previewState.platformStatus.authenticated) {
          previewState.platformStatus.base_url = trimmed;
          previewState.platformStatus.base_url_masked = trimmed;
          previewState.platformStatus.using_default_base_url =
            trimmed === DEFAULT_PLATFORM_BASE_URL;
        } else if (rebind && trimmed !== previewState.platformStatus.base_url) {
          previewState.platformStatus.authenticated = false;
          previewState.platformStatus.token_masked = '';
          previewState.platformStatus.user = null;
          previewState.platformStatus.ai_profile = null;
          previewState.platformStatus.rag_profile = null;
          previewState.platformStatus.active_mapping = null;
          previewState.platformStatus.base_url = trimmed;
          previewState.platformStatus.base_url_masked = trimmed;
          previewState.platformStatus.using_default_base_url =
            trimmed === DEFAULT_PLATFORM_BASE_URL;
        }
      }
      const online =
        previewState.platformStatus.authenticated && !previewState.platformStatus.offline_mode;
      const isGuest = previewState.platformStatus.user?.role === 'guest';
      previewState.platformStatus.is_guest = isGuest;
      previewState.platformStatus.cloud_ai_ready = Boolean(
        online && !isGuest && previewState.platformStatus.ai_profile?.configured,
      );
      previewState.platformStatus.cloud_rag_ready = Boolean(
        online &&
          !isGuest &&
          (previewState.platformStatus.rag_profile
            ? previewState.platformStatus.rag_profile.configured
            : true),
      );
      return structuredClone(previewState.platformStatus) as T;
    }

    case 'platform.login': {
      const username = String(params.username ?? '').trim() || 'demo_recruiter';
      const password = String(params.password ?? '');
      const rememberPwd = params.remember_password !== false;
      const autoLaunchBoss = params.auto_launch_boss !== false;
      const baseUrl =
        String(params.base_url ?? previewState.platformStatus.base_url)
          .trim()
          .replace(/\/+$/, '') || DEFAULT_PLATFORM_BASE_URL;
      const isGuest = username.toLowerCase().startsWith('guest');
      if (rememberPwd && password) {
        previewState.savedPasswordInMemory = password;
      } else if (!rememberPwd) {
        previewState.savedPasswordInMemory = '';
      }
      const aiProfile = isGuest
        ? {
            configured: false,
            provider: 'deepseek',
            model: 'deepseek-flash',
            base_url: '',
            key_masked: '',
            masked_key: '',
            source: 'none',
          }
        : {
            configured: true,
            provider: 'deepseek',
            model: 'deepseek-flash',
            base_url: 'https://api.deepseek.com/v1',
            key_masked: 'ds****mock',
            masked_key: 'ds****mock',
            source: 'vault',
          };
      const ragProfile = isGuest
        ? null
        : {
            configured: true,
            managed_by_platform: true,
            base_url_masked: baseUrl,
            username_masked: `${username.slice(0, 2)}****`,
            key_masked: 'rag_****mock',
            source: 'platform_default',
          };
      previewState.platformStatus = {
        ...previewState.platformStatus,
        ok: true,
        authenticated: true,
        is_guest: isGuest,
        offline_mode: false,
        base_url: baseUrl,
        default_base_url: DEFAULT_PLATFORM_BASE_URL,
        using_default_base_url: baseUrl === DEFAULT_PLATFORM_BASE_URL,
        base_url_masked: baseUrl,
        token_masked: 'tok****mock',
        user: {
          id: 7,
          username,
          display_name: isGuest
            ? '游客演示账号'
            : username === 'demo_recruiter'
              ? '演示招聘专员'
              : username,
          role: isGuest ? 'guest' : 'recruiter',
          team_id: isGuest ? null : '一组',
          team_name: isGuest ? '待分配' : '一组',
          is_active: true,
        },
        ai_profile: aiProfile,
        cloud_ai_ready: !isGuest,
        rag_profile: ragProfile,
        cloud_rag_ready: !isGuest,
        login_prefs: {
          remember_password: rememberPwd,
          auto_launch_boss: autoLaunchBoss,
          saved_username: username,
          has_saved_password: Boolean(rememberPwd && previewState.savedPasswordInMemory),
        },
        message: isGuest
          ? '当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限'
          : '登录成功，已自动就绪云端知识库与智能分析服务',
      };
      return structuredClone(previewState.platformStatus) as T;
    }

    case 'platform.login_prefs.save': {
      const prev = previewState.platformStatus.login_prefs ?? {
        remember_password: true,
        auto_launch_boss: true,
        saved_username: '',
        has_saved_password: false,
      };
      const nextRemember =
        typeof params.remember_password === 'boolean'
          ? params.remember_password
          : prev.remember_password;
      const nextBoss =
        typeof params.auto_launch_boss === 'boolean'
          ? params.auto_launch_boss
          : prev.auto_launch_boss;
      if (!nextRemember || params.clear_saved_password) {
        previewState.savedPasswordInMemory = '';
      }
      const updated: PlatformLoginPrefs = {
        ...prev,
        remember_password: nextRemember,
        auto_launch_boss: nextBoss,
        has_saved_password: Boolean(nextRemember && previewState.savedPasswordInMemory),
      };
      previewState.platformStatus.login_prefs = updated;
      return { ok: true, login_prefs: structuredClone(updated) } as T;
    }

    case 'platform.register': {
      const employeeName = String(params.employee_name ?? params.display_name ?? '').trim();
      const username = String(params.username ?? '').trim();
      const baseUrl =
        String(params.base_url ?? previewState.platformStatus.base_url)
          .trim()
          .replace(/\/+$/, '') || DEFAULT_PLATFORM_BASE_URL;
      if (!employeeName) {
        throw new Error('请填写花名册白名单姓名');
      }
      if (employeeName.includes('拒绝') || employeeName.includes('非白名单')) {
        throw new Error('该姓名不在启用中的花名册白名单中，禁止注册');
      }
      const aiProfile = {
        configured: true,
        provider: 'deepseek',
        model: 'deepseek-flash',
        base_url: 'https://api.deepseek.com/v1',
        key_masked: 'ds****mock',
        masked_key: 'ds****mock',
        source: 'whitelist',
      };
      const ragProfile = {
        configured: true,
        managed_by_platform: true,
        base_url_masked: baseUrl,
        username_masked: `${(username || 'new_recruiter').slice(0, 2)}****`,
        key_masked: 'rag_****mock',
        source: 'platform_default',
      };
      previewState.platformStatus = {
        ...previewState.platformStatus,
        ok: true,
        authenticated: true,
        offline_mode: false,
        base_url: baseUrl,
        default_base_url: DEFAULT_PLATFORM_BASE_URL,
        using_default_base_url: baseUrl === DEFAULT_PLATFORM_BASE_URL,
        base_url_masked: baseUrl,
        token_masked: 'tok****mock',
        user: {
          id: 8,
          username: username || 'new_recruiter',
          display_name: employeeName,
          role: 'recruiter',
          team_id: '一组',
          team_name: '一组',
          is_active: true,
        },
        ai_profile: aiProfile,
        matched_ai_engine: aiProfile,
        cloud_ai_ready: true,
        rag_profile: ragProfile,
        cloud_rag_ready: true,
        message: '注册成功，已自动就绪云端知识库与智能分析服务',
      };
      return structuredClone(previewState.platformStatus) as T;
    }

    case 'platform.logout': {
      const prevPrefs = previewState.platformStatus.login_prefs;
      previewState.platformStatus = {
        ...previewState.platformStatus,
        ok: true,
        authenticated: false,
        token_masked: '',
        user: null,
        ai_profile: null,
        cloud_ai_ready: false,
        rag_profile: null,
        cloud_rag_ready: false,
        active_mapping: null,
        login_prefs: prevPrefs ?? {
          remember_password: true,
          auto_launch_boss: true,
          saved_username: '',
          has_saved_password: false,
        },
      };
      return structuredClone(previewState.platformStatus) as T;
    }

    case 'platform.job_configs.get': {
      const items = structuredClone(previewState.jobConfigs);
      return {
        ok: true,
        items,
        total_greet_target: items.reduce((s, x) => s + (x.auto_greet ? x.greet_target : 0), 0),
        auto_greet_job_count: items.filter((x) => x.auto_greet && x.greet_target > 0).length,
        auto_reply_job_count: items.filter((x) => x.auto_reply).length,
      } satisfies JobConfigsSnapshot as T;
    }

    case 'platform.job_configs.save': {
      if (params.delete_card_key) {
        previewState.publishedJobs = previewState.publishedJobs.filter(job =>
          (job.boss_job_key || job.key) !== params.delete_card_key);
        params = { ...params, items: previewState.jobConfigs.filter(job => job.boss_job_key !== params.delete_card_key) };
      }
      const rawItems = Array.isArray(params.items)
        ? (params.items as JobConfigItem[])
        : Array.isArray(params.job_configs)
          ? (params.job_configs as JobConfigItem[])
          : [];
      previewState.jobConfigs = rawItems.map((x) => ({
        ...x,
        greet_target: x.auto_greet ? Math.max(0, Math.min(500, Math.trunc(x.greet_target || 0))) : 0,
      }));
      const items = structuredClone(previewState.jobConfigs);
      return {
        ok: true,
        items,
        total_greet_target: items.reduce((s, x) => s + (x.auto_greet ? x.greet_target : 0), 0),
        auto_greet_job_count: items.filter((x) => x.auto_greet && x.greet_target > 0).length,
        auto_reply_job_count: items.filter((x) => x.auto_reply).length,
      } satisfies JobConfigsSnapshot as T;
    }

    case 'platform.daily_mappings':
      return {
        ok: true,
        source: 'local_cache',
        mapping_date: new Date().toISOString().slice(0, 10),
        count: (previewState.platformStatus.daily_mappings ?? []).length,
        items: structuredClone(previewState.platformStatus.daily_mappings ?? []),
        active_mapping: previewState.platformStatus.active_mapping
          ? structuredClone(previewState.platformStatus.active_mapping)
          : null,
        job_configs: structuredClone(previewState.jobConfigs),
        total_greet_target: previewState.jobConfigs.reduce(
          (s, x) => s + (x.auto_greet ? x.greet_target : 0),
          0,
        ),
      } satisfies PlatformDailyMappingsResult as T;

    case 'platform.runtime_ai': {
      const profile = previewState.platformStatus.ai_profile ?? {
        configured: false,
        provider: 'deepseek',
        model: 'deepseek-flash',
        base_url: '',
        key_masked: '',
        masked_key: '',
        source: 'none',
      };
      return {
        ok: true,
        cloud_ai_ready: previewState.platformStatus.cloud_ai_ready,
        ai_profile: structuredClone(profile),
        ...structuredClone(profile),
      } satisfies PlatformRuntimeAiResult as T;
    }

    case 'platform.selector_catalog':
      if (params.knowledge_only) return { items: previewState.selectorCatalog.items.flatMap(
        c => c.jobs.map(j => [j.job_id, j.rag_sync.active_slices, Boolean(j.rag_sync.rag_pending)])
      ) } as T;
      return structuredClone(previewState.selectorCatalog) as T;

    case 'platform.confirm_mapping': {
      const today = new Date().toISOString().slice(0, 10);
      const jobIdNum = Number(params.job_id ?? 201);
      const wbIdNum = params.wordbook_id != null ? Number(params.wordbook_id) : 301;
      const syncedMatch = previewState.syncedWordbooks.items.find(
        (item) => item.job_id === jobIdNum || item.wordbook_id === wbIdNum,
      );
      const isPersonal = syncedMatch?.effective_source === 'local_override';
      const pubVer = syncedMatch?.published_version ?? 3;
      const resolvedLabel = syncedMatch?.version_label || 'v1.2';
      const effectiveWordbook: EffectiveWordbookInfo = {
        ok: true,
        job_id: jobIdNum,
        wordbook_id: wbIdNum,
        title: syncedMatch?.title ?? '云端岗位筛选词库',
        company_name: syncedMatch?.company_name ?? '示例智造科技有限公司',
        job_title: String(params.boss_published_title ?? syncedMatch?.job_title ?? '示例岗位'),
        source: isPersonal ? 'personal_override' : 'team_published',
        effective_source: isPersonal ? 'personal_override' : 'team_published',
        is_personal_override: isPersonal,
        has_personal_override: isPersonal,
        published_version: pubVer,
        version_label: resolvedLabel,
        active_version: resolvedLabel,
        version_changed: Boolean(syncedMatch?.version_changed),
        override_base_version: syncedMatch?.override_base_version ?? null,
        has_newer_team_version: Boolean(syncedMatch?.has_newer_team_version),
        display_label: isPersonal
          ? `云端实时词库（个人草稿 · 基 ${resolvedLabel}）`
          : `云端实时词库（正式版 ${resolvedLabel}）`,
        override_base_version_label: isPersonal ? resolvedLabel : null,
      };
      const mapping: DailyMappingResult = {
        id: Date.now() % 100000,
        mapping_date: String(params.mapping_date ?? today),
        recruiter_id: previewState.platformStatus.user?.id ?? 7,
        boss_account_label: String(params.boss_account_label ?? '当前BOSS账号'),
        boss_published_title: String(params.boss_published_title ?? ''),
        company_id: Number(params.company_id ?? 101),
        job_id: jobIdNum,
        wordbook_id: wbIdNum,
        reply_enabled: params.reply_enabled !== false,
        effective_wordbook: effectiveWordbook,
        hot_reloaded: previewState.runStatus.phase === 'running',
        updated_at: new Date().toISOString(),
      };
      previewState.platformStatus.active_mapping = mapping;
      previewState.platformStatus.active_wordbook = effectiveWordbook;
      const prevList = previewState.platformStatus.daily_mappings ?? [];
      const idx = prevList.findIndex(
        (m) => m.boss_published_title === mapping.boss_published_title,
      );
      if (idx >= 0) {
        prevList[idx] = mapping;
      } else {
        prevList.push(mapping);
      }
      previewState.platformStatus.daily_mappings = prevList;
      mapping.daily_mappings = structuredClone(prevList);
      return structuredClone(mapping) as T;
    }

    case 'platform.sync_wordbooks':
      return structuredClone(previewState.syncedWordbooks) as T;

    case 'platform.effective_wordbook': {
      const existing = previewState.platformStatus.active_wordbook;
      if (existing) {
        return structuredClone(existing) as T;
      }
      const fallbackWb: EffectiveWordbookInfo = {
        ok: true,
        job_id: previewState.platformStatus.active_mapping?.job_id ?? 201,
        wordbook_id: previewState.platformStatus.active_mapping?.wordbook_id ?? 301,
        title: '数控车床筛选词库',
        company_name: '示例智造科技有限公司',
        job_title: '数控车床操作工（示例）',
        source: 'team_published',
        effective_source: 'team_published',
        is_personal_override: false,
        has_personal_override: false,
        published_version: 3,
        version_label: 'v1.2',
        active_version: 'v1.2',
        version_changed: false,
        override_base_version: null,
        has_newer_team_version: false,
        display_label: '云端实时词库（正式版 v1.2）',
      };
      previewState.platformStatus.active_wordbook = fallbackWb;
      return structuredClone(fallbackWb) as T;
    }

    case 'updater.status': {
      const checkBeta = Boolean(previewState.config.behavior.check_beta_updates);
      return {
        ok: true,
        current_version: '1.6.145',
        current_channel: 'beta',
        check_beta_updates: checkBeta,
        install_mode: 'portable',
        install_dir: 'dist/latest/portable',
        last_check: null,
        prepared_update: null,
        download_progress: {
          stage: 'idle',
          percent: 0,
          downloaded_bytes: 0,
          total_bytes: 0,
        },
      } satisfies UpdaterStatusResult as T;
    }

    case 'updater.check': {
      const checkBeta = Boolean(
        params.check_beta_updates ?? previewState.config.behavior.check_beta_updates,
      );
      const reqCh = checkBeta ? 'beta' : 'stable';
      return {
        ok: true,
        checked: true,
        current_version: '1.6.145',
        current_channel: 'beta',
        requested_channel: reqCh,
        check_beta_updates: checkBeta,
        has_update: false,
        ignored_legacy_version: '0.1.0',
        latest_version: '1.6.145',
        target_channel: 'beta',
        source: 'preview',
        install_mode: 'portable',
        status: 'up_to_date',
        message: '当前已是最新版本 v1.6.145（已自动忽略历史归档版本 v0.1.0）',
        checked_at: new Date().toLocaleTimeString(),
      } satisfies UpdateCheckResult as T;
    }

    case 'updater.download':
      return {
        ok: false,
        current_version: '1.6.145',
        current_channel: 'beta',
        requested_channel: 'stable',
        check_beta_updates: Boolean(previewState.config.behavior.check_beta_updates),
        has_update: false,
        latest_version: '1.6.145',
        status: 'up_to_date',
        message: '预览模式：当前无待下载更新',
      } satisfies UpdateCheckResult as T;

    case 'updater.apply':
      return {
        ok: true,
        launched: false,
        restart_required: false,
        version: '1.6.145',
        install_mode: 'portable',
        message: '预览模式：未执行真实重启替换',
      } satisfies UpdateApplyResult as T;

    case 'error_report.submit':
      return {
        ok: true,
        uploaded: true,
        queued: false,
        report_id: 1001,
        pending_count: 0,
        message: '预览模式：错误报告已脱敏上传（模拟单号 #1001）',
      } satisfies ErrorReportSubmitResult as T;

    case 'error_report.status':
      return {
        ok: true,
        app_version: '1.6.145',
        release_channel: 'stable',
        pending_count: 0,
        online_ready: true,
        last_report: null,
      } satisfies ErrorReportStatusResult as T;

    case 'records.account':
      return '' as T;
    case 'run.recent_outcome_names':
      return {} as T;
    case 'run.greeting_records': {
      const dec = String(params.decision || 'all');
      const sample: GreetingRecordItem[] = [
        {
          id: 'preview-rec-1',
          run_id: 'preview-run',
          timestamp: new Date().toISOString(),
          candidate_alias: '王**',
          job_title: previewState.runStatus.active_job_title || '示例在招岗位',
          decision: 'sent',
          score: 78,
          hits: ['装配', '检验'],
          negative_hits: [],
          reason_code: 'hr_job_eligible|button_flipped_to:继续沟通',
          reason_zh: '命中电子简历正向词库且分值达标，已确认打招呼成功',
          duration_seconds: 9.2,
          ai_decision: '',
        },
        {
          id: 'preview-rec-2',
          run_id: 'preview-run',
          timestamp: new Date().toISOString(),
          candidate_alias: '李**',
          job_title: previewState.runStatus.active_job_title || '示例在招岗位',
          decision: 'skipped',
          score: 40,
          hits: [],
          negative_hits: ['兼职'],
          reason_code: 'list_veto',
          reason_zh: '命中列表卡片否决词，自动跳过',
          duration_seconds: 0.2,
          ai_decision: '',
        },
      ];
      const scope = String(params.scope || 'all');
      const filtered = params.dashboard_metric === 'viewed' ? sample.slice(0, 1)
        : dec === 'all' ? sample : sample.filter((x) => x.decision === dec);
      return {
        ok: true,
        items: filtered.slice(Number(params.offset || 0), Number(params.offset || 0) + Number(params.limit || 100)),
        counts: { all: params.dashboard_metric ? filtered.length : sample.length, sent: 1, skipped: 1, review: 0, unknown: 0 },
        filter: dec,
        scope: scope === 'recent' || scope === 'today' ? scope : 'all',
        effective_scope: scope,
        scope_label: scope === 'recent' ? '本次' : scope === 'today' ? '今日' : '累计',
        latest_run_id: 'preview-run',
        total_history: sample.length,
      } satisfies GreetingRecordsResult as T;
    }

    case 'reply.records.list':
      return {
        ok: true,
        sent_records: [],
        total: 0,
        takeovers: structuredClone(previewState.takeovers),
        quiet_queue: [],
        rag_channel: 'external',
      } satisfies ReplyRecordsResult as T;

    case 'reply.conversation.detail': {
      const cand = String(params.candidate_name || '候选人').trim() || '候选人';
      const job = String(params.job_title || '').trim();
      return {
        ok: true,
        candidate_name: cand,
        job_title: job,
        conversation_id: String(params.conversation_id || '') || null,
        conversation_key: String(params.conversation_key || '') || null,
        candidate_uid: String(params.candidate_uid || '') || null,
        wechat_exchanged: false,
        phone_exchanged: false,
        resume_exchanged: false,
        messages: [
          {
            id: 'preview-msg-1',
            direction: 'candidate',
            kind: 'text',
            content: '请问这个岗位工作时间怎么安排？',
            reply_source: 'candidate',
            reply_source_label: '候选人',
            timestamp: '2026-12-20 09:30:00',
            sent_at: '2026-12-20T09:30:00+08:00',
            source_kind: 'preview',
          },
          {
            id: 'preview-msg-2',
            direction: 'recruiter',
            kind: 'text',
            content: '您好，具体排班和薪资福利这边可以详细为您介绍，方便留个微信沟通吗？',
            reply_source: 'hosting',
            timestamp: '2026-12-20 09:30:28',
            sent_at: '2026-12-20T09:30:28+08:00',
            source_kind: 'preview',
          },
        ],
        total_messages: 2,
        handoff: null,
        resume_record_id: null,
        has_resume_image: false,
        resume_record: null,
        sources_used: ['preview'],
        cloud_synced: false,
      } satisfies ReplyConversationDetailResult as T;
    }

    case 'platform.retry_queue.flush':
      return {
        ok: true,
        flushed: 0,
        succeeded: 0,
        remaining: 0,
        pending_queue_size: 0,
        message: '当前无积压的离线待上报记录',
      } satisfies PlatformRetryQueueFlushResult as T;

    case 'error_report.flush':
      return {
        ok: true,
        succeeded: 0,
        requeued: 0,
        dropped: 0,
        remaining: 0,
        message: '暂无待补传的离线错误报告',
      } satisfies ErrorReportFlushResult as T;

    case 'run.resume_image': {
      const p = String(params.path || '').trim();
      if (!p) {
        return { ok: false, code: 'missing_path', message: '未提供本地简历截图路径' } satisfies ResumeImageResult as T;
      }
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="1000"><rect width="800" height="1000" fill="#ffffff"/><text x="48" y="80" font-size="28" fill="#0f172a">简历预览（本地截图演示）</text></svg>`;
      return {
        ok: true,
        data_url: `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`,
        mime_type: 'image/svg+xml',
        byte_size: svg.length,
        path: p,
      } satisfies ResumeImageResult as T;
    }

    case 'schedule.config.get': {
      return {
        ok: true,
        reply_scope: previewState.hostingSchedule.reply_scope,
        enabled: previewState.hostingSchedule.enabled,
        slots: structuredClone(previewState.hostingSchedule.slots),
      } satisfies HostingScheduleConfigResult as T;
    }

    case 'schedule.config.save': {
      const enabled =
        typeof params.enabled === 'boolean' ? params.enabled : previewState.hostingSchedule.enabled;
      const slots = Array.isArray(params.slots)
        ? (params.slots as HostingScheduleSlot[])
        : previewState.hostingSchedule.slots;
      previewState.hostingSchedule = {
        reply_scope: params.reply_scope === 'slots' || params.reply_scope === 'all_day'
          ? params.reply_scope : previewState.hostingSchedule.reply_scope,
        enabled,
        slots: structuredClone(slots),
      };
      return {
        ok: true,
        reply_scope: previewState.hostingSchedule.reply_scope,
        enabled: previewState.hostingSchedule.enabled,
        slots: structuredClone(previewState.hostingSchedule.slots),
      } satisfies HostingScheduleConfigResult as T;
    }

    case 'reminders.clear_manual': {
      const scope = (typeof params.scope === 'string' ? params.scope : 'all') as ClearManualReminderScope;
      const clearedReplyCount = scope === 'all' || scope === 'reply' ? previewState.takeovers.length : 0;
      if (scope === 'all' || scope === 'reply') {
        previewState.takeovers = [];
        previewState.runStatus.stats.pending_takeover = 0;
        if (previewState.runStatus.metrics_by_scope) {
          previewState.runStatus.metrics_by_scope.session.pending_takeover = 0;
          previewState.runStatus.metrics_by_scope.today.pending_takeover = 0;
          previewState.runStatus.metrics_by_scope.total.pending_takeover = 0;
        }
      }
      if (scope === 'all' || scope === 'greeting') {
        previewState.runStatus.stats.review = 0;
        previewState.runStatus.stats.review_unread = 0;
        previewState.runStatus.stats.takeover = 0;
        if (previewState.runStatus.metrics_by_scope) {
          previewState.runStatus.metrics_by_scope.session.review = 0;
          previewState.runStatus.metrics_by_scope.today.review = 0;
          previewState.runStatus.metrics_by_scope.total.review = 0;
        }
      }
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return {
        ok: true,
        scope,
        cleared_at: Date.now() / 1000,
        cleared_reply_count: clearedReplyCount,
        remaining_greeting_reminders: previewState.runStatus.stats.review ?? 0,
        remaining_reply_takeovers: previewState.takeovers.length,
        run_status: structuredClone(previewState.runStatus),
      } satisfies ClearManualRemindersResult as T;
    }

    case 'followup.config.get': {
      const cfg = structuredClone(previewState.followupConfig);
      return {
        ok: true,
        config: cfg,
        ...cfg,
      } satisfies FollowupConfigResult as T;
    }

    case 'followup.config.save': {
      const raw =
        (params.config && typeof params.config === 'object'
          ? (params.config as Record<string, unknown>)
          : params.followup_config && typeof params.followup_config === 'object'
            ? (params.followup_config as Record<string, unknown>)
            : params) ?? {};
      const next: FollowupConfig = { ...previewState.followupConfig };
      if (raw.date_range !== undefined) {
        const dr = String(raw.date_range) as FollowupDateRange;
        if (dr !== 'today' && dr !== 'recent_3d' && dr !== 'all') {
          throw new Error('invalid_followup_date_range');
        }
        next.date_range = dr;
      }
      if (raw.reply_peer_read_unreplied !== undefined) {
        next.reply_peer_read_unreplied = Boolean(raw.reply_peer_read_unreplied);
      }
      if (raw.reply_we_unreplied !== undefined) {
        next.reply_we_unreplied = Boolean(raw.reply_we_unreplied);
      }
      if (raw.followup_before_greeting !== undefined) {
        next.followup_before_greeting = Boolean(raw.followup_before_greeting);
      }
      if (raw.followup_after_greeting !== undefined) {
        next.followup_after_greeting = Boolean(raw.followup_after_greeting);
      }
      if (raw.followup_at_time_enabled !== undefined) {
        next.followup_at_time_enabled = Boolean(raw.followup_at_time_enabled);
      }
      if (raw.followup_interval_enabled !== undefined) {
        next.followup_interval_enabled = raw.followup_interval_enabled === true;
      }
      if (raw.followup_interval_hours !== undefined) {
        const hours = Number(raw.followup_interval_hours);
        if (!Number.isInteger(hours) || hours < 1 || hours > 168) throw new Error('invalid_followup_interval_hours');
        next.followup_interval_hours = hours;
      }
      if (raw.followup_at_time !== undefined) {
        const tm = String(raw.followup_at_time).trim();
        if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(tm)) {
          throw new Error('invalid_followup_at_time');
        }
        next.followup_at_time = tm;
      }
      previewState.followupConfig = next;
      previewState.followupStatus = {
        ...previewState.followupStatus,
        config: structuredClone(next),
        scheduler: {
          ...previewState.followupStatus.scheduler,
          followup_before_greeting: next.followup_before_greeting,
          followup_after_greeting: next.followup_after_greeting,
          followup_at_time_enabled: next.followup_at_time_enabled,
          followup_at_time: next.followup_at_time,
          followup_interval_enabled: next.followup_interval_enabled,
          followup_interval_hours: next.followup_interval_hours,
        },
      };
      return {
        ok: true,
        config: structuredClone(next),
        ...structuredClone(next),
      } satisfies FollowupConfigResult as T;
    }

    case 'followup.start': {
      const cfg: FollowupConfig = {
        ...previewState.followupConfig,
        ...(params.date_range ? { date_range: String(params.date_range) as FollowupDateRange } : {}),
        ...(params.reply_peer_read_unreplied !== undefined
          ? { reply_peer_read_unreplied: Boolean(params.reply_peer_read_unreplied) }
          : {}),
        ...(params.reply_we_unreplied !== undefined
          ? { reply_we_unreplied: Boolean(params.reply_we_unreplied) }
          : {}),
      };
      previewState.followupStatus = {
        ...previewState.followupStatus,
        ok: true,
        state: 'running',
        run_id: `followup-${Date.now().toString(16)}`,
        trigger: String(params.trigger || 'manual'),
        started_at: new Date().toISOString(),
        finished_at: '',
        current_candidate: '示例候选人',
        current_job_title: '数控车床操作工',
        current_stage: 'scanning',
        message: '正在按所选日期范围扫描沟通列表（预览模式）',
        stop_reason: '',
        config: cfg,
      };
      emitPreviewEvent('onFollowupProgress', structuredClone(previewState.followupStatus));
      return structuredClone(previewState.followupStatus) as T;
    }

    case 'followup.stop': {
      previewState.followupStatus = {
        ...previewState.followupStatus,
        ok: true,
        state: 'stopped',
        finished_at: new Date().toISOString(),
        current_stage: 'stopped',
        message: '已手动停止跟进回复',
        stop_reason: 'manual_stop',
      };
      emitPreviewEvent('onFollowupProgress', structuredClone(previewState.followupStatus));
      return structuredClone(previewState.followupStatus) as T;
    }

    case 'followup.status':
      return structuredClone(previewState.followupStatus) as T;

    default:
      throw new Error(`Unsupported preview RPC method: ${method}`);
  }
}

let openingUpdate: Promise<void> | undefined;

export const ipc = {
  // --- System, BOSS Jobs, Virtual Display & Anomaly ---
  systemHealth: () => rpcCall<SystemHealthResult>('system.health'),
  findBoss: () => rpcCall<{ found: boolean }>('system.find_boss'),
  systemWakeBoss: () => rpcCall<{ ok: boolean; message?: string }>('system.wake_boss'),
  xiaobaStatus: (userId: number, enabled?: boolean, kind: "exchange" | "schedule" | "anomaly" | "job_switch" = "exchange", checkId?: string) =>
    rpcCall<{ enabled: boolean; bound: boolean; online: boolean; reachable: boolean; last_failed?: boolean; schedule_enabled?: boolean; anomaly_enabled?: boolean; job_switch_enabled?: boolean }>(
      'platform.xiaoba', { user_id: userId, enabled, kind, ...(checkId ? {check_id: checkId} : {}) },
    ),
  openRestartWindow: (waitId: string) =>
    invoke<void>('open_restart_window', { waitId }),
  closeRestartWindow: (waitId: string) =>
    invoke<void>('close_restart_window', { waitId }),
  setRestartWaitVisible: async (waitId: string, visible: boolean) => {
    if (isTauriRuntime()) await invoke<void>('set_restart_wait_visible', { waitId, visible });
  },
  restartWaitAction: (wait_id: string, action: 'open' | 'cancel') =>
    rpcCall<{ ok: boolean; reason?: string }>('system.restart_wait_action', { wait_id, action }),
  reportCheckPanel: (check_id: string, times: Record<string, number>) =>
    isTauriRuntime() ? rpcCall('system.self_check_panel', { check_id, ...times }) : Promise.resolve(),
  systemSelfCheckStatus: () => rpcCall<SelfCheckProgressEvent>('system.self_check_status'),
  systemSelfCheck: (options?: {
    check_id?: string;
    recovery_id?: string;
    include_startup_data?: boolean;
    frontend_timing?: FrontendTiming;
    startup?: boolean;
    include_screenshot?: boolean;
    fetch_jobs?: boolean;
    sync_performance?: boolean;
    verify_display_switch?: boolean;
    check_updates?: boolean;
    auto_download_update?: boolean;
  }) =>
    rpcCall<SelfCheckResult>('system.self_check', {
      ...(options?.check_id ? { check_id: options.check_id } : {}),
      ...(options?.startup ? { startup: true } : {}),
      ...(options?.include_startup_data ? { include_startup_data: true } : {}),
      ...(options?.frontend_timing ? { frontend_timing: options.frontend_timing } : {}),
      ...(options?.recovery_id ? { recovery_id: options.recovery_id } : {}),
      ...(options?.include_screenshot !== undefined
        ? { include_screenshot: options.include_screenshot }
        : {}),
      ...(options?.fetch_jobs !== undefined ? { fetch_jobs: options.fetch_jobs } : {}),
      ...(options?.sync_performance !== undefined
        ? { sync_performance: options.sync_performance }
        : {}),
      ...(options?.verify_display_switch !== undefined
        ? { verify_display_switch: options.verify_display_switch }
        : {}),
      ...(options?.check_updates !== undefined ? { check_updates: options.check_updates } : {}),
      ...(options?.auto_download_update !== undefined
        ? { auto_download_update: options.auto_download_update }
        : {}),
    }),
  bossCachedPublishedJobs: () =>
    rpcCall<CachedPublishedJobsResult>('boss.cached_published_jobs'),
  bossFetchPublishedJobs: (options?: {
    allow_navigation?: boolean;
    include_closed?: boolean;
    sync_performance?: boolean;
    force_performance?: boolean;
  }) =>
    rpcCall<BossPublishedJobsResult>('boss.fetch_published_jobs', {
      allow_navigation: true, include_closed: false, ...options,
    }),
  bossPerformanceSyncStatus: () =>
    rpcCall<PerformanceSyncStatus>('boss.performance_sync_status'),
  bossSyncYesterdayPerformance: (options?: {
    force?: boolean;
    stat_date?: string;
    collect_per_job?: boolean;
    allow_navigation?: boolean;
  }) =>
    rpcCall<PerformanceSyncStatus>('boss.sync_yesterday_performance', {
      force: options?.force ?? true,
      ...(options?.stat_date ? { stat_date: options.stat_date } : {}),
      ...(options?.collect_per_job !== undefined
        ? { collect_per_job: options.collect_per_job }
        : {}),
      ...(options?.allow_navigation !== undefined
        ? { allow_navigation: options.allow_navigation }
        : {}),
    }),
  displayInstallVirtualDisplay: (options?: { verify_after?: boolean }) =>
    rpcCall<VirtualDisplayInstallResult>('display.install_virtual_display', {
      verify_after: options?.verify_after ?? false,
    }),
  displayVerifySwitch: () => rpcCall<DisplaySwitchVerifyResult>('display.verify_switch'),
  recallBoss: async (): Promise<RecallBossResult> => {
    if (isTauriRuntime()) {
      return invoke<RecallBossResult>('recall_boss');
    }
    return previewRpc<RecallBossResult>('system.recall_boss', {});
  },
  acknowledgeAnomaly: async (code?: string): Promise<AnomalyAcknowledgeResult> => {
    if (isTauriRuntime()) {
      return invoke<AnomalyAcknowledgeResult>('acknowledge_anomaly', { code: code ?? null });
    }
    return previewRpc<AnomalyAcknowledgeResult>('anomaly.acknowledge', code ? { code } : {});
  },
  getAnomalyStatus: async (options?: {
    inspect?: boolean;
    clear_if_resolved?: boolean;
    check_screenshot?: boolean;
    check_selectors?: boolean;
  }): Promise<AnomalyStatusResult> => {
    if (isTauriRuntime()) {
      return invoke<AnomalyStatusResult>('get_anomaly_status', {
        inspect: options?.inspect ?? false,
        clearIfResolved: options?.clear_if_resolved ?? false,
        checkScreenshot: options?.check_screenshot ?? false,
        checkSelectors: options?.check_selectors ?? false,
      });
    }
    return previewRpc<AnomalyStatusResult>('anomaly.status', {
      inspect: options?.inspect ?? false,
      clear_if_resolved: options?.clear_if_resolved ?? false,
      check_screenshot: options?.check_screenshot ?? false,
      check_selectors: options?.check_selectors ?? false,
    });
  },

  // --- Config ---
  configGet: () => rpcCall<AppConfigResult>('config.get'),
  configSave: (payload: AppConfigSavePayload) =>
    rpcCall<AppConfigResult>('config.save', payload as unknown as Record<string, unknown>),
  configImportRagFile: (filePath?: string, jsonContent?: string) =>
    rpcCall<{ ok: boolean; message: string; config?: AppConfigResult }>('config.import_rag_file', {
      ...(filePath ? { file_path: filePath } : {}),
      ...(jsonContent ? { json_content: jsonContent } : {}),
    }),
  configTestLlm: () => rpcCall<ConnectivityTestResult>('config.test_llm'),
  configTestRag: (options?: { prefer_local?: boolean }) =>
    rpcCall<ConnectivityTestResult>(
      'config.test_rag',
      options?.prefer_local !== undefined ? { prefer_local: options.prefer_local } : {},
    ),

  // --- Jobs ---
  jobsList: () => rpcCall<JobSummary[]>('jobs.list'),
  jobsGet: (id: string) => rpcCall<JobDetail>('jobs.get', { id }),
  jobsUpdateSwitches: (id: string, switches: Partial<JobSwitches>) =>
    rpcCall<JobSummary>('jobs.update_switches', { id, switches }),

  // --- Run control ---
  operationCounts: () => rpcCall<OperationCounts | null>('statistics.operations'),
  onOperationSessionChange: (callback: () => void): Promise<UnlistenFn> =>
    isTauriRuntime() ? listen('event:operation_session', callback) : Promise.resolve(() => {}),
  onRemoteContinue: (callback: (id: string) => void) =>
    isTauriRuntime() ? listen<{id: string}>('event:remote_continue', e => callback(e.payload.id)) : Promise.resolve(() => {}),
  remoteContinue: (id: string, status?: 'executed' | 'blocked' | 'changed') =>
    rpcCall<{ok: boolean; active?: boolean; run_id?: string}>('run.remote_continue', {id, status}),
  runStatus: () => rpcCall<RunStatusResult>('run.status'),
  hudRunStatus: () => rpcCall<RunStatusResult>('run.status', { include_health: true }),
  greetingQuota: (jobId: string, title: string) =>
    rpcCall<GreetingQuota>('run.greeting_quota', { job_id: jobId, boss_published_title: title }),
  setGreetingQuota: (jobId: string, title: string, target: number) =>
    rpcCall<GreetingQuota>('run.set_greeting_quota', { job_id: jobId, boss_published_title: title, target }),
  resolveGreetingReceipt: (attempt: string, result: 'sent' | 'not-sent') =>
    rpcCall<{ ok: boolean; pending_count?: number }>('run.resolve_greeting_receipt', { attempt, result }),
  runPendingReceipts: () => rpcCall<PendingReceiptsListResult>('run.pending_receipts'),
  resolvePendingReceipt: (resolution: 'sent' | 'not_sent', token?: string) =>
    rpcCall<ResolvePendingReceiptResult>('run.resolve_pending_receipt', {
      ...(token ? { token } : {}),
      resolution,
    }),
  runStart: (
    jobId: string | undefined,
    targetCount: number | undefined,
    options?: {
      boss_published_title?: string;
      auto_reply_enabled?: boolean;
      start_mode?: 'normal' | 'force_current_resume';
      clear_anomalies?: boolean;
      job_configs?: JobConfigItem[];
      boss_account_label?: string;
      followup_before_greeting?: boolean;
      followup_after_greeting?: boolean;
      followup_at_time_enabled?: boolean;
      followup_at_time?: string;
      followup_config?: Partial<FollowupConfig>;
    },
  ) =>
    rpcCall<RunStatusResult>('run.start', {
      ...(jobId ? { job_id: jobId } : {}),
      ...(options?.job_configs
        ? { job_configs: options.job_configs }
        : targetCount === undefined
          ? { daily_quota: true }
          : { target_count: targetCount }),
      ...(options?.boss_account_label
        ? { boss_account_label: options.boss_account_label }
        : {}),
      ...(options?.boss_published_title ? { boss_published_title: options.boss_published_title } : {}),
      ...(options?.auto_reply_enabled !== undefined
        ? { auto_reply_enabled: options.auto_reply_enabled }
        : {}),
      ...(options?.start_mode ? { start_mode: options.start_mode } : {}),
      ...(options?.clear_anomalies !== undefined ? { clear_anomalies: options.clear_anomalies } : {}),
      ...(options?.followup_before_greeting !== undefined
        ? { followup_before_greeting: options.followup_before_greeting }
        : {}),
      ...(options?.followup_after_greeting !== undefined
        ? { followup_after_greeting: options.followup_after_greeting }
        : {}),
      ...(options?.followup_at_time_enabled !== undefined
        ? { followup_at_time_enabled: options.followup_at_time_enabled }
        : {}),
      ...(options?.followup_at_time !== undefined
        ? { followup_at_time: options.followup_at_time }
        : {}),
      ...(options?.followup_config ? { followup_config: options.followup_config } : {}),
    }),
  runForceStartFromCurrentResume: (options?: {
    continue_active?: boolean;
    run_id?: string;
    job_id?: string;
    boss_published_title?: string;
    allow_auto_align_mapping?: boolean;
    target_count?: number;
    auto_reply_enabled?: boolean;
  }) =>
    rpcCall<RunStatusResult & { detail?: string }>('run.force_start_from_current_resume', {
      ...(options?.continue_active ? { continue_active: true, run_id: options.run_id } : {}),
      ...(options?.job_id ? { job_id: options.job_id } : {}),
      ...(options?.boss_published_title ? { boss_published_title: options.boss_published_title } : {}),
      ...(options?.allow_auto_align_mapping !== undefined
        ? { allow_auto_align_mapping: options.allow_auto_align_mapping }
        : {}),
      ...(options?.target_count !== undefined ? { target_count: options.target_count } : { daily_quota: true }),
      ...(options?.auto_reply_enabled !== undefined
        ? { auto_reply_enabled: options.auto_reply_enabled }
        : {}),
    }),
  runPause: () => rpcCall<RunStatusResult>('run.pause'),
  runResume: () => rpcCall<RunStatusResult>('run.resume'),
  runStop: (endSchedule = false) => rpcCall<RunStatusResult>('run.stop', { end_schedule: endSchedule }),
  runSwitchDisplay: async (target?: 'primary' | 'secondary' | 'background' | 'show_taskbar') => {
    const res = await rpcCall<RunStatusResult>('run.switch_display', { target, source: 'sidebar' });
    if (
      isTauriRuntime() &&
      res.ok !== false &&
      target !== 'background' && target !== 'show_taskbar' &&
      (target === 'primary' || (!res.on_secondary_display && res.display_target === 'primary'))
    ) {
      await invoke('focus_boss_on_primary').catch(() => {});
    }
    return res;
  },
  recordsAccount: () => rpcCall<string>('records.account', {}),
  runRecentOutcomeNames: (ids: string[], records_account: string, run_id?: string | null) =>
    rpcCall<Record<string, string>>('run.recent_outcome_names', { ids, records_account, run_id }),
  runGreetingRecords: (options?: {
    dashboard_metric?: 'judged' | 'viewed' | 'greeted' | 'skipped' | 'review';
    records_account?: string;
    run_id?: string;
    decision?: string;
    scope?: 'recent' | 'today' | 'all';
    limit?: number;
    offset?: number;
  }) => rpcCall<GreetingRecordsResult>('run.greeting_records', options ?? {}),
  runResumeImage: (path: string) =>
    rpcCall<ResumeImageResult>('run.resume_image', { path }),

  // --- Multi-slot scheduled hosting & manual reminder clearing ---
  scheduleConfigGet: () => rpcCall<HostingScheduleConfigResult>('schedule.config.get'),
  scheduleConfigSave: (payload: { enabled?: boolean; slots?: HostingScheduleSlot[]; reply_scope?: ReplyScope; start_now?: boolean }) =>
    rpcCall<HostingScheduleConfigResult>('schedule.config.save', payload as Record<string, unknown>),
  remindersClearManual: (scope: ClearManualReminderScope = 'all', recordsAccount?: string) =>
    rpcCall<ClearManualRemindersResult>('reminders.clear_manual', {
      scope,
      ...(recordsAccount ? { records_account: recordsAccount } : {}),
    }),

  // --- Followup reply & scheduling ---
  followupConfigGet: () => rpcCall<FollowupConfigResult>('followup.config.get'),
  followupConfigSave: (patch: Partial<FollowupConfig>) =>
    rpcCall<FollowupConfigResult>(
      'followup.config.save',
      patch as unknown as Record<string, unknown>,
    ),
  followupStart: (options?: {
    date_range?: FollowupDateRange;
    reply_peer_read_unreplied?: boolean;
    reply_we_unreplied?: boolean;
    trigger?: 'manual' | 'after_greeting' | 'scheduled';
  }) => rpcCall<FollowupStatusResult>('followup.start', (options ?? {}) as Record<string, unknown>),
  followupStop: (options?: { join_timeout?: number }) =>
    rpcCall<FollowupStatusResult>('followup.stop', (options ?? {}) as Record<string, unknown>),
  followupStatus: () => rpcCall<FollowupStatusResult>('followup.status'),

  // --- Reply hosting, force-current dialog, mappings, takeovers & records ---
  replyStatus: () => rpcCall<ReplyHostingStatus>('reply.status'),
  replyStart: () => rpcCall<ReplyHostingStatus>('reply.start'),
  replyPause: () => rpcCall<ReplyHostingStatus>('reply.pause'),
  replyResume: () => rpcCall<ReplyHostingStatus>('reply.resume'),
  replyStop: () => rpcCall<ReplyHostingStatus>('reply.stop'),
  replyForceCurrentDialog: (options?: { preview_only?: boolean }) =>
    rpcCall<ForceCurrentDialogReplyResult>('reply.force_current_dialog', {
      preview_only: options?.preview_only ?? false,
    }),
  replyReceiptsList: (records_account: string) =>
    rpcCall<{ ok: boolean; items: ReplyReceiptItem[] }>('reply.receipts.list', { records_account }),
  replyReceiptResolve: (records_account: string, token: string, action: ReplyReceiptAction) =>
    rpcCall<{ ok: boolean; resolved: boolean; status: 'sent' | 'not_sent' | 'partial' | 'pending' | 'unavailable'; message: string }>(
      'reply.receipt.resolve', { records_account, token, action }),
  replyHandoffResolve: (records_account: string, token: string) =>
    rpcCall<{ ok: boolean; resolved: boolean; reason?: string }>('reply.handoff.resolve', { records_account, token }),
  replyTakeoversList: (recordsAccount?: string) =>
    rpcCall<TakeoverItem[]>('reply.takeovers.list', recordsAccount === undefined ? {} : { records_account: recordsAccount }),
  replyRecordsList: (options?: { dashboard_metric?: 'replied' | 'exchanged' | 'pending_takeover'; records_account?: string; limit?: number; offset?: number; scope?: 'recent' | 'today' | 'all' }) =>
    rpcCall<ReplyRecordsResult>('reply.records.list', options ?? {}),
  replyConversationDetail: (options: ReplyConversationDetailRequest) =>
    rpcCall<ReplyConversationDetailResult>('reply.conversation.detail', {
      ...(options.conversation_id ? { conversation_id: options.conversation_id } : {}),
      ...(options.conversation_key ? { conversation_key: options.conversation_key } : {}),
      ...(options.candidate_uid ? { candidate_uid: options.candidate_uid } : {}),
      ...(options.candidate_name ? { candidate_name: options.candidate_name } : {}),
      ...(options.job_title ? { job_title: options.job_title } : {}),
      ...(options.record_id ? { record_id: options.record_id } : {}),
      ...(options.records_account ? { records_account: options.records_account } : {}),
    }),

  // --- Logs, diagnostics, auto-updater & error reports ---
  logsPage: (query = '', before?: string, limit = 80) =>
    rpcCall<LogPage>('logs.page', { query, ...(before ? { before } : {}), limit }),
  logsRecent: (limit = 80) => rpcCall<LogEntry[]>('logs.recent', { limit }),
  logsCopyText: (limit = 500) => rpcCall<LogsCopyTextResult>('logs.copy_text', { limit }),
  logsExport: (options?: { limit?: number; output_path?: string; prefer_desktop?: boolean }) =>
    rpcCall<LogsExportResult>('logs.export', {
      ...(options?.limit !== undefined ? { limit: options.limit } : {}),
      ...(options?.output_path ? { output_path: options.output_path } : {}),
      ...(options?.prefer_desktop !== undefined ? { prefer_desktop: options.prefer_desktop } : {}),
    }),
  logsFeedback: (feedback: { account: string; message: string; request_id: string }) =>
    rpcCall<{ ok: boolean; delivered: boolean; queued: boolean; line_count: number; filename: string }>(
      'logs.feedback', feedback,
    ),
  diagnosticsExport: () => rpcCall<DiagnosticsExportResult>('diagnostics.export'),
  showUpdateWindow: () => {
    if (!isTauriRuntime()) return Promise.resolve();
    return openingUpdate ??= invoke<void>('show_update_window').finally(() => { openingUpdate = undefined; });
  },
  updaterStatus: () => rpcCall<UpdaterStatusResult>('updater.status'),
  updaterCheck: (options?: { check_beta_updates?: boolean; auto_download?: boolean }) =>
    rpcCall<UpdateCheckResult>('updater.check', {
      ...(options?.check_beta_updates !== undefined
        ? { check_beta_updates: options.check_beta_updates }
        : {}),
      ...(options?.auto_download !== undefined ? { auto_download: options.auto_download } : {}),
    }),
  updaterDownload: (updateInfo?: UpdateCheckResult) =>
    rpcCall<UpdateCheckResult>(
      'updater.download',
      {
        ...(updateInfo ? { update_info: updateInfo as unknown as Record<string, unknown> } : {}),
      },
    ),
  updaterApply: (options?: { launch?: boolean }) =>
    rpcCall<UpdateApplyResult>('updater.apply', { launch: options?.launch ?? true }),
  errorReportSubmit: (payload: ErrorReportSubmitPayload) =>
    rpcCall<ErrorReportSubmitResult>(
      'error_report.submit',
      payload as unknown as Record<string, unknown>,
    ),
  errorReportStatus: () => rpcCall<ErrorReportStatusResult>('error_report.status'),
  errorReportFlush: (maxItems?: number) =>
    rpcCall<ErrorReportFlushResult>(
      'error_report.flush',
      maxItems !== undefined ? { max_items: maxItems } : {},
    ),

  // --- Unified Recruiting Platform Sync ---
  platformStatus: (options?: {
    refresh?: boolean;
    set_offline_mode?: boolean;
    base_url?: string;
    rebind?: boolean;
  }) =>
    rpcCall<PlatformStatusResult>('platform.status', {
      ...(options?.refresh !== undefined ? { refresh: options.refresh } : {}),
      ...(options?.set_offline_mode !== undefined
        ? { set_offline_mode: options.set_offline_mode }
        : {}),
      ...(options?.base_url ? { base_url: options.base_url } : {}),
      ...(options?.rebind !== undefined ? { rebind: options.rebind } : {}),
    }),
  platformLogin: (payload: PlatformLoginPayload) =>
    rpcCall<PlatformStatusResult>(
      'platform.login',
      { ...payload, defer_queue_flush: true },
    ),
  platformSaveLoginPrefs: (prefs: {
    username?: string;
    remember_password?: boolean;
    auto_launch_boss?: boolean;
    clear_saved_password?: boolean;
  }) =>
    rpcCall<{ ok: boolean; login_prefs: PlatformLoginPrefs }>(
      'platform.login_prefs.save',
      prefs as unknown as Record<string, unknown>,
    ),
  platformRegister: (payload: PlatformRegisterPayload) =>
    rpcCall<PlatformStatusResult>(
      'platform.register',
      payload as unknown as Record<string, unknown>,
    ),
  platformLogout: (options?: { revoke_remote?: boolean; clear_saved_password?: boolean }) =>
    rpcCall<PlatformStatusResult>('platform.logout', {
      revoke_remote: options?.revoke_remote ?? true,
      ...(options?.clear_saved_password !== undefined
        ? { clear_saved_password: options.clear_saved_password }
        : {}),
    }),
  platformJobConfigsGet: () => rpcCall<JobConfigsSnapshot>('platform.job_configs.get'),
  platformJobConfigsSave: (payload: {
    boss_account_label?: string;
    mapping_date?: string;
    items: JobConfigItem[];
    delete_card_key?: string;
    order_only?: boolean;
    single_binding?: boolean;
    order_keys?: string[];
    followup_before_greeting?: boolean;
    followup_after_greeting?: boolean;
    followup_at_time_enabled?: boolean;
    followup_at_time?: string;
    followup_config?: Partial<FollowupConfig>;
  }) =>
    rpcCall<JobConfigsSnapshot>(
      'platform.job_configs.save',
      payload as unknown as Record<string, unknown>,
    ),
  platformDailyMappings: (options?: { mapping_date?: string }) =>
    rpcCall<PlatformDailyMappingsResult>(
      'platform.daily_mappings',
      options?.mapping_date ? { mapping_date: options.mapping_date } : {},
    ),
  platformRuntimeAi: (options?: { refresh?: boolean }) =>
    rpcCall<PlatformRuntimeAiResult>('platform.runtime_ai', {
      refresh: options?.refresh ?? true,
    }),
  platformKnowledgeStatus: () =>
    rpcCall<{ items: [number, number, boolean][] }>('platform.selector_catalog', { knowledge_only: true }),
  platformSelectorCatalog: (options?: { active_only?: boolean }) =>
    rpcCall<SelectorCatalogResult>('platform.selector_catalog', {
      active_only: options?.active_only ?? true,
      include_paused: options?.active_only == null,
    }),
  platformConfirmMapping: (payload: DailyMappingPayload) =>
    rpcCall<DailyMappingResult>(
      'platform.confirm_mapping',
      payload as unknown as Record<string, unknown>,
    ),
  platformSyncWordbooks: (options?: { company_id?: number; job_id?: number }) =>
    rpcCall<WordbooksSyncResult>('platform.sync_wordbooks', {
      ...(options?.company_id !== undefined ? { company_id: options.company_id } : {}),
      ...(options?.job_id !== undefined ? { job_id: options.job_id } : {}),
    }),
  platformEffectiveWordbook: (options?: { job_id?: number; wordbook_id?: number }) =>
    rpcCall<EffectiveWordbookInfo>('platform.effective_wordbook', {
      ...(options?.job_id !== undefined ? { job_id: options.job_id } : {}),
      ...(options?.wordbook_id !== undefined ? { wordbook_id: options.wordbook_id } : {}),
    }),
  platformRetryQueueFlush: () =>
    rpcCall<PlatformRetryQueueFlushResult>('platform.retry_queue.flush'),

  // --- Top Floating HUD Bar Window ---
  setHudBarVisible: async (visible: boolean, hosting?: boolean): Promise<boolean> => {
    if (isTauriRuntime()) {
      return invoke<boolean>('set_hud_bar_visible', { visible, hosting });
    }
    emitPreviewEvent('onHudState', { visible, expanded: false });
    return visible;
  },
  getHudBarVisible: async (): Promise<boolean> => {
    if (isTauriRuntime()) {
      return invoke<boolean>('get_hud_bar_visible');
    }
    return false;
  },
  getHudBarState: async (): Promise<HudStateEvent> => {
    if (isTauriRuntime()) {
      return invoke<HudStateEvent>('get_hud_bar_state');
    }
    return { visible: false, expanded: false };
  },
  hudBarPointerEnter: async (): Promise<HudStateEvent> => {
    if (isTauriRuntime()) {
      return invoke<HudStateEvent>('hud_bar_pointer_enter');
    }
    const next = { visible: true, expanded: true };
    emitPreviewEvent('onHudState', next);
    return next;
  },
  hudBarPointerLeave: async (): Promise<HudStateEvent> => {
    if (isTauriRuntime()) {
      return invoke<HudStateEvent>('hud_bar_pointer_leave');
    }
    const next = { visible: true, expanded: false };
    emitPreviewEvent('onHudState', next);
    return next;
  },
  hudBarAlertPeek: async (durationMs?: number): Promise<HudStateEvent> => {
    if (isTauriRuntime()) {
      return invoke<HudStateEvent>(
        'hud_bar_alert_peek',
        durationMs !== undefined ? { durationMs } : {},
      );
    }
    const next = { visible: true, expanded: true };
    emitPreviewEvent('onHudState', next);
    return next;
  },
  restoreFromHud: async (): Promise<RunStatusResult> => {
    if (isTauriRuntime()) {
      return invoke<RunStatusResult>('restore_from_hud');
    }
    emitPreviewEvent('onHudState', { visible: false, expanded: false });
    return previewRpc<RunStatusResult>('run.switch_display', { target: 'primary' });
  },

  // --- Native Tauri Rust Host commands ---
  setDockMode: async (mode: DockMode): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('set_dock_mode', { mode });
    }
    previewState.dockMode = mode;
    if (mode === 'docked_strip') {
      previewState.dockPinned = false;
    } else if (mode === 'pinned_split') {
      previewState.dockPinned = true;
    }
    return {
      attached: mode !== 'detached_hidden',
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode,
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: false,
      is_pinned: previewState.dockPinned,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
    };
  },

  setDockPinned: async (pinned: boolean): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('set_dock_pinned', { pinned });
    }
    previewState.dockPinned = pinned;
    previewState.dockMode = 'docked_drawer';
    return {
      attached: true,
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: previewState.dockMode,
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: false,
      is_pinned: previewState.dockPinned,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
    };
  },

  dockPointerEnter: async (): Promise<BossWindowEvent | null> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent | null>('dock_pointer_enter');
    }
    if (previewState.dockMode !== 'docked_strip') {
      return null;
    }
    previewState.dockMode = 'docked_drawer';
    return {
      attached: true,
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: 'docked_drawer',
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: false,
      is_pinned: previewState.dockPinned,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
    };
  },

  dockPointerLeave: async (): Promise<BossWindowEvent | null> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent | null>('dock_pointer_leave');
    }
    if (previewState.dockPinned || previewState.dockMode !== 'docked_drawer') {
      return null;
    }
    previewState.dockMode = 'docked_strip';
    return {
      attached: true,
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: 'docked_strip',
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: false,
      is_pinned: false,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
    };
  },

  setInputFocusMode: async (enabled: boolean): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('set_input_focus_mode', { enabled });
    }
  },

  setStandaloneAuthMode: async (enabled: boolean): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('set_standalone_auth_mode', { enabled });
    }
    previewState.standaloneAuth = enabled;
    if (!enabled) {
      previewState.dockPinned = true;
      previewState.dockMode = 'pinned_split';
      previewState.dockSide = 'right_embedded';
    }
    return {
      attached: !enabled && previewState.dockMode !== 'detached_hidden',
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: enabled ? 'detached_hidden' : previewState.dockMode,
      folded_inward: false,
      is_zoomed: !enabled,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: enabled,
      is_pinned: enabled ? false : previewState.dockPinned,
      is_fullscreen_embedded: !enabled && previewState.dockMode === 'pinned_split',
      dock_side: enabled ? 'right_external' : previewState.dockSide,
      standalone_auth: enabled,
    };
  },

  showMainWindow: async (): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('show_main_window');
    }
    return {
      attached: !previewState.standaloneAuth,
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: previewState.standaloneAuth ? 'detached_hidden' : 'docked_drawer',
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: previewState.standaloneAuth,
      is_pinned: previewState.dockPinned,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
      standalone_auth: previewState.standaloneAuth,
    };
  },

  ensureMainWindowVisible: async (): Promise<boolean> => {
    if (isTauriRuntime()) {
      return invoke<boolean>('ensure_main_window_visible');
    }
    return false;
  },

  resizeStandaloneAuthWindow: async (logicalHeight: number, recenter = false): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('resize_standalone_auth_window', {
        logicalHeight: Math.round(logicalHeight),
        recenter,
      });
    }
  },

  startWindowDrag: async (): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('start_window_drag');
    }
  },

  minimizeWindow: async (): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('minimize_window');
    }
  },

  getDockStatus: async (): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('get_dock_status');
    }
    return {
      attached: true,
      hwnd: 0x3102a,
      pid: 113264,
      title: 'BOSS直聘（预览）',
      mode: previewState.dockMode,
      folded_inward: false,
      is_zoomed: false,
      is_foreground: true,
      dpi_scale: 1.75,
      boss_running: true,
      boss_visible: true,
      focus_input_mode: false,
      is_pinned: previewState.dockPinned,
      is_fullscreen_embedded: false,
      dock_side: previewState.dockSide,
    };
  },

  wakeBossClient: async (startup = false): Promise<string> => {
    if (isTauriRuntime()) {
      return invoke<string>('wake_boss_client', { startup });
    }
    return 'preview://boss-zhipin.exe';
  },

  openDesktopDir: async (subdir?: string): Promise<string> => {
    if (isTauriRuntime()) {
      return invoke<string>('open_desktop_dir', { subdir: subdir ?? null });
    }
    return `Desktop\\自动招呼${subdir ? `\\${subdir}` : ''}`;
  },

  openExternalUrl: async (url: string): Promise<string> => {
    if (isTauriRuntime()) {
      return invoke<string>('open_external_url', { url });
    }
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(url, '_blank', 'noopener,noreferrer');
    }
    return url;
  },

  checkLegacyConflicts: async (): Promise<string[]> => {
    if (isTauriRuntime()) {
      return invoke<string[]>('check_legacy_conflicts');
    }
    return [];
  },

  getHostInfo: async (): Promise<HostInfo> => {
    if (isTauriRuntime()) {
      return invoke<HostInfo>('get_host_info');
    }
    return {
      app_version: '1.6.145',
      release_channel: 'stable',
      sidecar_connected: true,
      legacy_conflicts: [],
      updater_pubkey_configured: false,
    };
  },

  notifySystemAlert: async (payload: {
    code: string;
    title: string;
    detail: string;
    event_key?: string;
  }): Promise<boolean> => {
    if (isTauriRuntime()) {
      return invoke<boolean>('notify_system_alert', {
        code: payload.code,
        title: payload.title,
        detail: payload.detail,
        eventKey: payload.event_key ?? null,
      });
    }
    return false;
  },

  clearSystemAlertState: async (code: string): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('clear_system_alert_state', { code });
    }
  },

  safeExit: async (): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('safe_exit');
    }
  },

  // --- Pure-browser preview helper (no-op in Tauri production runtime) ---
  triggerPreviewHealthAlert: (
    preset: 'human_verification_required' | 'warning' | 'clear',
    options?: { rejectFirstResume?: boolean; onSecondaryDisplay?: boolean },
  ): void => {
    if (isTauriRuntime()) {
      return;
    }
    if (preset === 'clear') {
      previewState.activeAlert = null;
      previewState.previewResumeRejectOnce = false;
      previewState.runStatus.active_alert = null;
      previewState.runStatus.pause_reason = null;
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      return;
    }

    if (preset === 'human_verification_required') {
      const onSecondary = options?.onSecondaryDisplay ?? true;
      const alert: ActiveAlert = {
        severity: 'critical',
        code: 'human_verification_required',
        title: '检测到人机验证，已自动暂停托管',
        detail: '在 BOSS 客户端检测到安全/人机验证提示，已冻结所有操作等待人工处理。',
        requires_manual_resume: true,
        play_sound: true,
        send_toast: true,
        boss_on_secondary_display: onSecondary,
        detected_at: new Date().toISOString(),
        source: 'preview_mock',
        matched_signal: '安全验证',
        run_id: 'preview-run-01',
        acknowledged: false,
        acknowledged_at: null,
        reminder: false,
      };
      previewState.activeAlert = alert;
      previewState.previewResumeRejectOnce = options?.rejectFirstResume ?? true;
      previewState.runStatus.phase = 'paused';
      previewState.runStatus.state = 'paused';
      previewState.runStatus.pause_reason = 'human_verification_required';
      previewState.runStatus.hosting_interruption = {
        kind: 'paused', reason: 'BOSS 要求完成人机验证', manual: false, at: alert.detected_at,
      };
      previewState.runStatus.on_secondary_display = onSecondary;
      previewState.runStatus.display = onSecondary ? 'secondary' : 'primary';
      previewState.runStatus.current_step = '人机验证暂停（等待人工完成）';
      previewState.runStatus.active_alert = structuredClone(alert);
      emitPreviewEvent('onRunState', structuredClone(previewState.runStatus));
      emitPreviewEvent('onHealthAlert', structuredClone(alert));
      return;
    }

    const warningAlert: ActiveAlert = {
      severity: 'warning',
      code: 'boss_self_check_blocked',
      title: 'BOSS 环境自检发现一般告警',
      detail: '预览模式：检测到轻微页面加载延迟，不影响人工查看，确认后可点击「知道了」关闭。',
      requires_manual_resume: false,
      play_sound: false,
      send_toast: false,
      boss_on_secondary_display: false,
      detected_at: new Date().toISOString(),
      source: 'preview_mock',
      acknowledged: false,
      acknowledged_at: null,
      reminder: false,
    };
    previewState.activeAlert = warningAlert;
    previewState.previewResumeRejectOnce = false;
    emitPreviewEvent('onHealthAlert', structuredClone(warningAlert));
  },

  // --- Event subscriptions ---
  onSelfCheckProgress: (callback: (payload: SelfCheckProgressEvent) => void): Promise<UnlistenFn> => {
    if (!isTauriRuntime()) {
      const handler: PreviewEventHandlers = { onSelfCheckProgress: callback };
      previewSubscribers.add(handler);
      return Promise.resolve(() => {
        previewSubscribers.delete(handler);
      });
    }
    return listen<SelfCheckProgressEvent>('event:self_check_progress', (e) => callback(e.payload));
  },

  onFollowupProgress: (callback: (payload: FollowupStatusResult) => void): Promise<UnlistenFn> => {
    if (!isTauriRuntime()) {
      const handler: PreviewEventHandlers = { onFollowupProgress: callback };
      previewSubscribers.add(handler);
      return Promise.resolve(() => {
        previewSubscribers.delete(handler);
      });
    }
    return listen<FollowupStatusResult>('event:followup_progress', (e) => callback(e.payload));
  },

  onBossJobsFetchState: (callback: (payload: BossJobsFetchStateEvent) => void): Promise<UnlistenFn> => {
    if (!isTauriRuntime()) {
      const handler: PreviewEventHandlers = { onBossJobsFetchState: callback };
      previewSubscribers.add(handler);
      return Promise.resolve(() => {
        previewSubscribers.delete(handler);
      });
    }
    return listen<BossJobsFetchStateEvent>('event:boss_jobs_fetch_state', (e) => callback(e.payload));
  },

  subscribeEvents: async (handlers: {
    onRunState?: (payload: RunStatusResult) => void;
    onReplyQueue?: (payload: ReplyQueueEvent) => void;
    onFollowupProgress?: (payload: FollowupStatusResult) => void;
    onBossJobsFetchState?: (payload: BossJobsFetchStateEvent) => void;
    onBossWindow?: (payload: BossWindowEvent) => void;
    onLog?: (payload: LogEntry) => void;
    onHealthAlert?: (payload: HealthAlertEvent) => void;
    onUpdateStatus?: (payload: UpdateCheckResult) => void;
    onHudState?: (payload: HudStateEvent) => void;
    onSelfCheckProgress?: (payload: SelfCheckProgressEvent) => void;
  }): Promise<() => void> => {
    if (!isTauriRuntime()) {
      previewSubscribers.add(handlers);
      return () => {
        previewSubscribers.delete(handlers);
      };
    }
    const unlisteners: UnlistenFn[] = [];
    if (handlers.onRunState) {
      unlisteners.push(
        await listen<RunStatusResult>('event:run_state', (e) => handlers.onRunState?.(e.payload)),
        await listen<RunStatusResult>('event:display_sync', (e) => handlers.onRunState?.(e.payload)),
      );
    }
    if (handlers.onReplyQueue) {
      unlisteners.push(
        await listen<ReplyQueueEvent>('event:reply_queue', (e) => handlers.onReplyQueue?.(e.payload)),
      );
    }
    if (handlers.onFollowupProgress) {
      unlisteners.push(
        await listen<FollowupStatusResult>('event:followup_progress', (e) =>
          handlers.onFollowupProgress?.(e.payload),
        ),
      );
    }
    if (handlers.onBossJobsFetchState) {
      unlisteners.push(
        await listen<BossJobsFetchStateEvent>('event:boss_jobs_fetch_state', (e) =>
          handlers.onBossJobsFetchState?.(e.payload),
        ),
      );
    }
    if (handlers.onBossWindow) {
      unlisteners.push(
        await listen<BossWindowEvent>('event:boss_window', (e) => handlers.onBossWindow?.(e.payload)),
      );
    }
    if (handlers.onLog) {
      unlisteners.push(await listen<LogEntry>('event:log', (e) => handlers.onLog?.(e.payload)));
      unlisteners.push(await listen<string>('event:second_launch', ({ payload }) => {
        // Persist the native action with the other events so it can be searched and exported.
        void rpcCall('logs.second_launch', { action: payload }).catch(() => {});
      }));
    }
    if (handlers.onHealthAlert) {
      unlisteners.push(
        await listen<HealthAlertEvent>('event:health_alert', (e) =>
          handlers.onHealthAlert?.(e.payload),
        ),
      );
    }
    if (handlers.onUpdateStatus) {
      unlisteners.push(
        await listen<UpdateCheckResult>('event:update_status', (e) =>
          handlers.onUpdateStatus?.(e.payload),
        ),
      );
    }
    if (handlers.onHudState) {
      unlisteners.push(
        await listen<HudStateEvent>('event:hud_state', (e) => handlers.onHudState?.(e.payload)),
      );
    }
    if (handlers.onSelfCheckProgress) {
      unlisteners.push(
        await listen<SelfCheckProgressEvent>('event:self_check_progress', (e) =>
          handlers.onSelfCheckProgress?.(e.payload),
        ),
      );
    }
    return () => {
      for (const fn of unlisteners) {
        fn();
      }
    };
  },
};
