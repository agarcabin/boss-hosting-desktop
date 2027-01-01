export type DockMode =
  | 'detached_hidden'
  | 'docked_strip'
  | 'docked_drawer'
  | 'pinned_split';

export type DockSide = 'right_external' | 'left_external' | 'right_embedded';

export type HealthLevel = 'ok' | 'warning' | 'error' | 'critical';

export type AlertSeverity = 'info' | 'warning' | 'error' | 'critical';

export type AnomalyCode =
  | 'human_verification_required'
  | 'boss_app_error'
  | 'login_expired'
  | 'message_disconnected'
  | 'rate_limited'
  | 'window_lost'
  | 'capture_black_frame'
  | 'selector_mismatch'
  | (string & {});

export type RunPhase = 'idle' | 'running' | 'paused' | 'stopping' | 'error';

export interface BossWindowEvent {
  attached: boolean;
  hwnd: number;
  pid: number;
  title: string;
  mode: DockMode;
  folded_inward: boolean;
  is_zoomed: boolean;
  is_foreground: boolean;
  dpi_scale: number;
  boss_running: boolean;
  boss_visible: boolean;
  focus_input_mode: boolean;
  is_pinned?: boolean;
  is_fullscreen_embedded?: boolean;
  dock_side?: DockSide;
  standalone_auth?: boolean;
}

export type ReleaseChannel = 'stable' | 'beta';

export interface HostInfo {
  app_version: string;
  release_channel?: ReleaseChannel;
  sidecar_connected: boolean;
  legacy_conflicts: string[];
  updater_pubkey_configured: boolean;
}

export interface SystemHealthResult {
  ok: boolean;
  app_version?: string;
  release_channel?: ReleaseChannel;
  sidecar_version: string;
  error_reports_pending?: number;
  boss_running: boolean;
  boss_visible: boolean;
  boss_logged_in: boolean;
  uia_ready: boolean;
  dpapi_ready: boolean;
  summary: string;
  active_alert?: ActiveAlert | null;
  pending_receipts?: PendingGreetingReceipt[];
  pending_receipt_count?: number;
}

export interface DisplayMonitorInfo {
  index: number;
  is_primary: boolean;
  device?: string;
  rect: [number, number, number, number];
  work_rect: [number, number, number, number];
  width: number;
  height: number;
  work_width?: number;
  work_height?: number;
}

export type SelfCheckLightStatus = 'pending' | 'running' | 'passed' | 'failed';

export interface SelfCheckProgressItem {
  id: string;
  key: string;
  title: string;
  label: string;
  status: SelfCheckLightStatus;
  detail: string;
  will_navigate?: boolean;
  duration_ms?: number | null;
  scope_unverified?: boolean;
  jobs_partial?: boolean;
  monthly_outcome?: 'queued' | 'complete' | 'partial' | 'cached' | 'incomplete' | 'skipped';
}

export interface BossWindowRect {
  hwnd?: number | null;
  x: number;
  y: number;
  width: number;
  height: number;
  rect?: [number, number, number, number];
}

export interface BossJobsFetchTimingBaseline {
  sample_count: number;
  avg_ms: number;
  median_ms: number;
  p90_ms: number;
  last_ms: number | null;
  recommended_duration_ms: number;
  source?: string;
}

export interface BossJobsFetchStateEvent {
  phase: 'started' | 'progress' | 'update_target' | 'finished';
  progress?: number;
  stage_label?: string;
  remaining_ms?: number;
  active: boolean;
  source?: string;
  step_id?: string;
  ok?: boolean;
  count?: number;
  duration_ms?: number | null;
  boss_window?: BossWindowRect | null;
  timing_baseline?: BossJobsFetchTimingBaseline;
}

export interface BossRestartWaitState {
  timed_out?: boolean;
  wait_id: string;
  elapsed_ms: number;
  can_open: boolean;
  requested: boolean;
}

export interface CloudMappingReference {
  saved_at: string;
  items: { boss_published_title: string; company_name: string; job_title: string }[];
}

export interface SelfCheckProgressEvent {
  complete?: boolean;
  check_id?: string;
  sequence?: number;
  cloud_recovery?: {
    id: string;
    selector_catalog: SelectorCatalogResult;
    daily_mappings?: PlatformDailyMappingsResult;
  };
  restart_wait?: BossRestartWaitState | null;
  ok: boolean | null;
  running: boolean;
  checked_at: string;
  active_step_id?: string | null;
  suggested_step_animation_ms?: number;
  items: SelfCheckProgressItem[];
  cached_open_jobs?: BossPublishedJob[];
  published_jobs?: BossPublishedJob[];
  boss_window?: BossWindowRect | null;
  boss_jobs_fetch_timing?: BossJobsFetchTimingBaseline;
}

export interface SelfCheckItem {
  recovery_id?: string;
  id?: string;
  key: string;
  title?: string;
  label: string;
  status: 'pass' | 'ok' | 'warn' | 'fail';
  light_status?: SelfCheckLightStatus;
  detail: string;
  action?: string;
  will_navigate?: boolean;
}

export interface PerformanceMetrics8 {
  viewed_by_me: number;
  viewed_me: number;
  greeted_by_me: number;
  candidate_new_greetings: number;
  chatted_by_me: number;
  resumes_received: number;
  exchanged_contact: number;
  interview_accepted: number;
}

export interface PerformanceSyncStatus {
  ok: boolean;
  synced: boolean;
  uploaded?: boolean;
  queued?: boolean;
  skipped_cached?: boolean;
  stat_date: string;
  synced_on_date?: string;
  synced_at?: string;
  boss_account_label?: string;
  records_count?: number;
  per_job_count?: number;
  owner?: string;
  dashboard_uploaded?: boolean;
  dashboard_result?: 'applied' | 'not_applied' | 'unconfirmed' | 'unavailable';
  all_jobs_metrics?: Partial<Record<keyof PerformanceMetrics8, number | null>>;
  skipped_jobs?: string[];
  upload_error?: string;
  code?: string;
  message: string;
}

export interface BossPublishedJob {
  key: string;
  boss_job_key?: string;
  title: string;
  boss_published_title?: string;
  boss_job_id?: string | null;
  title_aliases?: string[];
  raw_title?: string;
  company?: string;
  city?: string;
  salary?: string;
  experience?: string;
  education?: string;
  is_collective?: boolean;
  is_competitive?: boolean;
  status: 'active' | 'pending' | 'inactive' | 'unknown';
  status_label: string;
  viewed_me_count?: number;
  chatted_count?: number;
  interested_count?: number;
  metrics_available?: boolean;
  summary?: string;
  source?: string;
}

export interface CachedPublishedJobsResult {
  ok: boolean;
  jobs: BossPublishedJob[];
  cached_open_jobs: BossPublishedJob[];
  total_count: number;
  fetched_date?: string | null;
  account_label: string;
  meta?: Record<string, unknown>;
}

export interface JobConfigItem {
  boss_job_key: string;
  boss_account_id?: string | number | null;
  boss_original_title?: string;
  boss_display_title?: string;
  boss_title_aliases?: string[];
  boss_job_id?: string | null;
  boss_published_title: string;
  boss_account_label?: string;
  boss_city?: string;
  boss_salary?: string;
  boss_job_status?: string;
  company_id: number | null;
  company_name?: string;
  wordbook_ready?: boolean;
  rag_ready?: boolean;
  cloud_job_id: number | null;
  job_id?: number | null;
  cloud_job_name?: string;
  job_title?: string;
  wordbook_id?: number | null;
  auto_reply: boolean;
  auto_followup?: boolean;
  reply_enabled?: boolean;
  auto_greet: boolean;
  greet_target: number;
  greet_initial_target?: number;
  greet_completed?: number;
  sort_order?: number;
}

export interface SavedJobList {
  account_id: string;
  account_label: string;
  saved_at: string;
  items: Array<{ key: string; id: string; title: string; display: string; city: string; company: string; position: string; mapped?: boolean }>;
}

export interface JobConfigsSnapshot {
  saved_job_lists?: SavedJobList[];
  ok: boolean;
  mapping_check?: { ok: boolean; checked: number; failed: number; issues: { boss_job_key: string; reason: string }[] };
  items: JobConfigItem[];
  total_greet_target: number;
  auto_greet_job_count: number;
  auto_reply_job_count: number;
  followup_before_greeting?: boolean;
  followup_after_greeting?: boolean;
  followup_at_time_enabled?: boolean;
  followup_at_time?: string;
  followup_interval_enabled?: boolean;
  followup_interval_hours?: number;
  followup_config?: FollowupConfig;
}

export interface BossPublishedJobsResult {
  previous_job_list?: SavedJobList | null;
  platform_scoped?: boolean;
  jobs_missing?: boolean;
  daily_cached?: boolean;
  scope_unverified?: boolean;
  partial?: boolean;
  paging?: { complete?: boolean; expected_rows?: number; reason?: string };
  boss_account_id?: string | number | null;
  observed_account_label?: string;
  ok: boolean;
  code: string;
  message: string;
  action_hint?: string;
  source: string;
  sources?: string[];
  account_label: string;
  jobs: BossPublishedJob[];
  total_count: number;
  active_count: number;
  closed_count: number;
  mappings_metrics_synced?: number;
  performance_sync?: PerformanceSyncStatus;
  fetched_at: string;
}

export interface DisplaySwitchVerifyResult {
  ok: boolean;
  verified: boolean;
  code: string;
  message: string;
  hwnd?: number;
  secondary_device?: string;
  monitor_count: number;
  secondary_display_available: boolean;
  returned_to_primary?: boolean;
}

export interface VirtualDisplayInstallResult {
  ok: boolean;
  state?: string;
  code?: string;
  message: string;
  device?: string;
  mode?: string;
  driver_installed?: boolean;
  driver_installed_now?: boolean;
  virtual_display_active?: boolean;
  monitors?: DisplayMonitorInfo[];
  monitor_count?: number;
  secondary_display_available?: boolean;
  secondary_display_ready?: boolean;
  secondary_switch_verified?: boolean;
  window_moved?: boolean;
  switch_verification?: DisplaySwitchVerifyResult;
}

export interface FrontendTiming {
  dispatch_at_ms: number;
  prefs_ms?: number;
  login_rpc_ms?: number;
  boss_wait_ms?: number;
  mount_ms?: number;
  login_to_dispatch_ms?: number;
}

export interface SelfCheckResult {
  complete?: boolean;
  cloud_retry_id?: string;
  cloud_reference?: CloudMappingReference;
  selector_catalog?: SelectorCatalogResult;
  daily_mappings?: PlatformDailyMappingsResult;
  cancelled?: boolean;
  ok: boolean;
  checked_at: string;
  items: SelfCheckItem[];
  check_items?: SelfCheckProgressItem[];
  cached_open_jobs?: BossPublishedJob[];
  monitors?: DisplayMonitorInfo[];
  monitor_count?: number;
  secondary_display_available?: boolean;
  secondary_switch_verified?: boolean;
  secondary_display_ready?: boolean;
  secondary_switch_error?: string;
  vdd_driver_installed?: boolean;
  virtual_display_active?: boolean;
  display_target?: 'primary' | 'secondary';
  on_secondary_display?: boolean;
  published_jobs?: BossPublishedJob[];
  published_jobs_meta?: Omit<BossPublishedJobsResult, 'jobs'>;
  performance_sync?: PerformanceSyncStatus;
  update_check?: UpdateCheckResult;
  update_check_scheduled?: boolean;
  queue_flush_scheduled?: boolean;
  yesterday_performance_scheduled?: boolean;
  cloud_jobs_count?: number;
  cloud_jobs_meta?: Record<string, unknown>;
  boss_window?: BossWindowRect | null;
  boss_jobs_fetch_timing?: BossJobsFetchTimingBaseline;
}

export interface LlmConfig {
  provider_preset: 'deepseek' | 'openai' | 'custom';
  base_url: string;
  model: string;
  api_key_masked: string;
  api_key_set: boolean;
  source?: 'cloud_platform' | 'local_dpapi' | 'unconfigured';
  using_platform_default?: boolean;
}

export interface RagConfig {
  base_url: string;
  username: string;
  api_key_masked: string;
  api_key_set: boolean;
  source?: 'cloud_platform' | 'local_dpapi' | 'unconfigured';
  using_platform_default?: boolean;
}

export interface BehaviorConfig {
  human_mouse_trajectory: boolean;
  user_input_avoidance: boolean;
  boss_window_lost_check_enabled?: boolean;
  exit_with_boss?: boolean;
  keep_awake?: boolean;
  prevent_lock?: boolean;
  background_hosting?: boolean;
  secondary_hosting?: boolean;
  smart_background?: boolean;
  auto_start_tray: boolean;
  check_beta_updates?: boolean;
}

export interface AppConfigResult {
  configured: boolean;
  platform_managed_ready?: boolean;
  llm: LlmConfig;
  rag: RagConfig;
  behavior: BehaviorConfig;
}

export interface AppConfigSavePayload {
  llm?: {
    provider_preset?: 'deepseek' | 'openai' | 'custom';
    base_url?: string;
    model?: string;
    api_key?: string;
  };
  rag?: {
    base_url?: string;
    username?: string;
    api_key?: string;
  };
  behavior?: Partial<BehaviorConfig>;
}

export interface ConnectivityTestResult {
  ok: boolean;
  latency_ms: number;
  message: string;
  engine_source?: string;
}

export interface JobSwitches {
  greeting_mode: 'single' | 'triple';
  ai_review_enabled: boolean;
  colleague_days: number;
  rest_interval_minutes: number;
}

export interface JobSummary {
  id: string;
  company: string;
  title: string;
  file_path: string;
  updated_at: string;
  switches: JobSwitches;
}

export interface JobDetail extends JobSummary {
  markdown_preview: string;
}

export type DashboardScope = 'session' | 'today' | 'total';

export interface ScopedRunMetrics {
  viewed: number;
  judged: number;
  list_judged?: number;
  resume_views?: number;
  electronic_opened?: number;
  greeted: number;
  skipped: number;
  review: number;
  replied: number;
  exchanged?: number;
  contact_exchanged?: number;
  pending_takeover: number;
  pending_takeover_unread?: number;
}

export type MetricsByScope = Record<DashboardScope, ScopedRunMetrics>;

export interface TodayStats {
  judged: number;
  viewed: number;
  list_judged?: number;
  resume_views?: number;
  electronic_opened?: number;
  greeted: number;
  replied: number;
  takeover: number;
  skipped?: number;
  sent?: number;
  review?: number;
  review_unread?: number;
  review_total?: number;
  exchanged?: number;
  contact_exchanged?: number;
  pending_takeover?: number;
  pending_takeover_unread?: number;
}

export interface ResumeHighlightItem {
  keyword: string;
  kind: 'positive' | 'negative';
  score_delta: number;
  label: string;
  source_text: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface ResumeHighlights {
  version: 1;
  image_width: number;
  image_height: number;
  items: ResumeHighlightItem[];
}

export interface GreetingRecordItem {
  id: string;
  run_id: string;
  timestamp: string;
  candidate_display_name?: string;
  candidate_name?: string;
  candidate_name_state?: 'source_full' | 'source_masked' | 'missing' | string;
  conversation_key?: string;
  chat_link_state?: 'linked' | 'unlinked' | string;
  candidate_alias: string;
  job_title: string;
  decision: 'sent' | 'skipped' | 'review' | 'unknown' | string;
  score: number | null;
  hits: string[];
  negative_hits: string[];
  reason_code: string;
  reason_zh: string;
  duration_seconds: number | null;
  ai_decision: string;
  resume_image_path?: string | null;
  resume_image_url?: string | null;
  resume_summary?: string | null;
  resume_highlights?: ResumeHighlights | null;
  candidate_uid?: string | null;
  native_candidate_id?: string | null;
  native_geek_id?: string | null;
  replied?: boolean;
  reply_count?: number;
  wechat_exchanged?: boolean;
  phone_exchanged?: boolean;
  resume_exchanged?: boolean;
  exchanged_wechat?: string | boolean | null;
  exchanged_phone?: string | boolean | null;
  exchanged_resume?: string | boolean | null;
  wechat_id?: string | null;
  phone?: string | null;
  resume_name?: string | null;
}

export interface ResumeImageResult {
  ok: boolean;
  data_url?: string;
  mime_type?: string;
  byte_size?: number;
  path?: string;
  code?: string;
  message?: string;
}

export type FollowupDateRange = 'today' | 'recent_3d' | 'all';

export interface FollowupConfig {
  followup_interval_enabled: boolean;
  followup_interval_hours: number;
  date_range: FollowupDateRange;
  reply_peer_read_unreplied: boolean;
  reply_we_unreplied: boolean;
  followup_before_greeting?: boolean;
  followup_after_greeting: boolean;
  followup_at_time_enabled: boolean;
  followup_at_time: string;
}

export interface FollowupConfigResult extends FollowupConfig {
  ok: boolean;
  config: FollowupConfig;
}

export interface FollowupStats {
  pages_scanned?: number;
  scanned: number;
  in_range: number;
  opened: number;
  history_synced: number;
  replied_we_unreplied: number;
  replied_peer_read: number;
  skipped_sent_unread?: number;
  backfilled_sent_unread: number;
  backfill_skipped_dedup: number;
  exchange_triggered: number;
  exchange_succeeded: number;
  skipped: number;
  handoffs: number;
  errors: number;
}

export interface FollowupSchedulerState {
  followup_interval_enabled?: boolean;
  followup_interval_hours?: number;
  pending_interval?: boolean;
  followup_before_greeting?: boolean;
  followup_after_greeting: boolean;
  followup_at_time_enabled: boolean;
  followup_at_time: string;
  last_scheduled_date: string;
  last_scheduled_triggered_at: string;
  pending_scheduled: boolean;
}

export interface FollowupStatusResult {
  ok: boolean;
  state: 'idle' | 'running' | 'stopping' | 'completed' | 'stopped' | 'frozen' | 'error' | string;
  run_id: string;
  trigger: 'manual' | 'after_greeting' | 'scheduled' | '' | string;
  started_at: string;
  finished_at: string;
  current_candidate: string;
  current_job_title: string;
  current_stage:
    | 'idle'
    | 'scanning'
    | 'scrolling'
    | 'opening'
    | 'syncing_history'
    | 'replying'
    | 'finished'
    | 'stopped'
    | 'frozen'
    | 'error'
    | string;
  message: string;
  stop_reason: string;
  config: FollowupConfig;
  stats: FollowupStats;
  context_skips?: Record<string, number>;
  scheduler: FollowupSchedulerState;
  active_alert?: ActiveAlert | null;
  already_running?: boolean;
}

export interface GreetingRecordsResult {
  ok: boolean;
  items: GreetingRecordItem[];
  counts: {
    all: number;
    sent: number;
    skipped: number;
    review: number;
    review_unread?: number;
    unknown: number;
  };
  review_reminder_count?: number;
  filter: string;
  scope?: 'recent' | 'today' | 'all';
  effective_scope?: string;
  scope_label?: string;
  latest_run_id?: string | null;
  total_history?: number;
}

export interface SentReplyRecordItem {
  resume_record?: GreetingRecordItem | null;
  run_id?: string | null;
  id: string;
  timestamp: string;
  sent_at?: string | null;
  candidate_alias: string;
  candidate_display_name?: string | null;
  candidate_name?: string | null;
  source_name_masked?: boolean | null;
  account_key?: string | null;
  conversation_key?: string | null;
  conversation_id?: string | null;
  candidate_uid?: string | null;
  job_title: string;
  question_summary: string;
  reply_text: string;
  knowledge_track: string;
  reply_source?: string | null;
  reply_source_label?: string | null;
  source?: string | null;
  wechat_exchanged?: boolean;
  phone_exchanged?: boolean;
  resume_exchanged?: boolean;
  exchanged_wechat?: string | boolean | null;
  exchanged_phone?: string | boolean | null;
  exchanged_resume?: string | boolean | null;
  wechat_id?: string | null;
  phone?: string | null;
  resume_name?: string | null;
  greeted?: boolean;
  greeted_at?: string | null;
  greet_job_title?: string | null;
  greet_score?: number | null;
  greet_record?: GreetingRecordItem | null;
}

export type ReplyHostingPhase = 'idle' | 'running' | 'paused' | 'combined';

export interface ReplyHostingStats {
  scanned_rounds: number;
  unread_detected: number;
  replied: number;
  fallback_replied: number;
  handoffs: number;
  skipped: number;
}

export interface ReplyHostingStatus {
  recovery_items?: { label: string; attempts: number; review: boolean; reason: string }[];
  ok: boolean;
  state: ReplyHostingPhase;
  standalone_state?: 'idle' | 'running' | 'paused';
  stopping?: boolean;
  combined_active?: boolean;
  poll_interval_sec?: number;
  last_scan_at?: string;
  last_activity?: string;
  active_candidate_label?: string | null;
  stats: ReplyHostingStats;
  message?: string;
}

export interface ForceCurrentDialogReplyResult {
  ok: boolean;
  preview_only?: boolean;
  action: 'replied' | 'preview' | 'manual' | 'skipped' | 'frozen' | 'error' | string;
  reason?: string;
  candidate_alias?: string;
  candidate_name?: string;
  job_title?: string;
  question_summary?: string;
  reply_text?: string;
  reply_source?: string | null;
  segments?: string[];
  needs_verification?: boolean;
  cleared_anomalies?: string[];
  active_alert?: ActiveAlert | null;
  message: string;
}

export interface ReplyRecordsResult {
  ok: boolean;
  sent_records: SentReplyRecordItem[];
  total: number;
  takeovers: TakeoverItem[];
  quiet_queue: Array<Record<string, unknown>>;
  rag_channel: string;
  reply_status?: ReplyHostingStatus;
}

export interface ReplyConversationMessage {
  id: string;
  direction: 'candidate' | 'recruiter' | 'system' | string;
  kind?: string;
  content: string;
  reply_source?: 'hosting' | 'manual' | 'candidate' | 'system' | string;
  reply_source_label?: string;
  timestamp: string;
  sent_at?: string | null;
  source_kind?: string;
}

export interface ReplyConversationDetailRequest {
  conversation_id?: string | null;
  conversation_key?: string | null;
  candidate_uid?: string | null;
  candidate_name?: string | null;
  job_title?: string | null;
  record_id?: string | null;
  records_account?: string | null;
}

export interface ReplyConversationDetailResult {
  ok: boolean;
  candidate_name: string;
  job_title: string;
  conversation_id?: string | null;
  conversation_key?: string | null;
  candidate_uid?: string | null;
  wechat_exchanged?: boolean;
  phone_exchanged?: boolean;
  resume_exchanged?: boolean;
  exchanged_wechat?: string | boolean | null;
  exchanged_phone?: string | boolean | null;
  exchanged_resume?: string | boolean | null;
  messages: ReplyConversationMessage[];
  total_messages: number;
  handoff?: { reason: string; updated_at?: string } | null;
  resume_record_id?: string | null;
  has_resume_image?: boolean;
  resume_record?: GreetingRecordItem | null;
  sources_used?: string[];
  cloud_synced?: boolean;
  message?: string;
}

export interface HudStateEvent {
  visible: boolean;
  expanded?: boolean;
}

export interface PlatformRetryQueueFlushResult {
  ok: boolean;
  flushed?: number;
  succeeded?: number;
  remaining?: number;
  pending_queue_size?: number;
  message?: string;
}

export interface PendingGreetingReceipt {
  token: string;
  day: string;
  opened_at: string;
  opened_time?: string;
  job_title?: string | null;
}

export interface PendingReceiptsListResult {
  ok: boolean;
  pending_receipts: PendingGreetingReceipt[];
  pending_count: number;
}

export interface ResolvePendingReceiptResult {
  ok: boolean;
  resolution: 'sent' | 'not_sent';
  resolved_tokens: string[];
  resolved_count: number;
  pending_receipts: PendingGreetingReceipt[];
  pending_count: number;
  run_status?: RunStatusResult;
}

export interface GreetingQuota {
  target: number;
  completed: number;
  remaining: number;
  day: string;
  pending: { token: string; day: string; opened_at: string } | null;
}

export interface HrSummaryRecordItem {
  id: string;
  kind: 'greeting' | 'reply';
  type_label: '招呼' | '回复' | '主动招呼' | '牛人联系' | string;
  status_code: string;
  status_label: string;
  status_tone: 'sent' | 'review' | 'skipped' | string;
  candidate_name: string;
  job_title: string;
  timestamp: string;
  time_label: string;
  summary_zh: string;
  exchange_badges?: string[];
  greeting_record?: GreetingRecordItem | null;
  reply_record?: SentReplyRecordItem | null;
  takeover_item?: TakeoverItem | null;
}

export type RecentHrRecordsByScope = Record<DashboardScope, HrSummaryRecordItem[]>;

export interface HostingInterruption {
  kind: 'paused' | 'stopped';
  reason: string;
  manual: boolean;
  at: string;
}

export interface RunStatusResult {
  display_revision?: number;
  health?: { average: number | null; greeting_average?: number | null; rate: number | null; pending: number; errors: number; stage: string; seconds: number };
  records_account?: string;
  active_seconds?: number;
  ok?: boolean;
  code?: string;
  message?: string;
  phase: RunPhase;
  state?: RunPhase;
  reply_processing?: boolean;
  hosting_mode?: 'combined' | 'reply_only' | 'greeting_only' | string;
  run_id?: string | null;
  active_job_id: string | null;
  active_job_title: string | null;
  active_wordbook?: EffectiveWordbookInfo | null;
  target_count: number;
  completed_count: number;
  remaining_count?: number;
  greeting_eta_seconds?: number | null;
  reply_handoff?: { reason: string; target: number; max_views: number } | null;
  total_greet_target?: number;
  current_step: string;
  on_secondary_display: boolean;
  background_hidden?: boolean;
  display?: 'primary' | 'secondary' | string;
  display_target?: 'primary' | 'secondary';
  monitor_count?: number;
  secondary_display_available?: boolean;
  pause_reason?: string | null;
  stop_reason?: string | null;
  hosting_interruption?: HostingInterruption | null;
  active_alert?: ActiveAlert | null;
  pending_receipts?: PendingGreetingReceipt[];
  pending_receipt_count?: number;
  started_at?: string | null;
  start_mode?: 'normal' | 'force_current_resume';
  cleared_anomalies?: string[];
  aligned_boss_job?: string;
  recent_outcomes?: GreetingRecordItem[];
  recent_hr_records_by_scope?: RecentHrRecordsByScope;
  job_configs?: JobConfigItem[];
  metrics_by_scope?: MetricsByScope;
  stats: TodayStats;
}

export interface ReplyQueueEvent {
  notice_skipped?: boolean;
  pending_count: number;
  silence_remaining_sec: number;
  silence_total_sec: number;
  active_candidate_label: string | null;
  state?: ReplyHostingPhase;
  stats?: ReplyHostingStats;
  last_activity?: string;
}

export type ReplyReceiptAction = 'verify' | 'sent' | 'not_sent';

export interface ReplyReceiptItem {
  token: string;
  candidate_name: string;
  job_title: string;
  created_at: string;
  segments: number;
  confirmed: number;
  state: 'pending' | 'partial';
  detail: string;
  attempts: number;
  last_check_at?: string | null;
  can_verify: boolean;
  preview?: string;
  submitted?: number;
  unavailable?: boolean;
}

export interface TakeoverItem {
  token?: string;
  issue_kind?: string;
  muted?: boolean;
  first_seen?: string;
  last_seen?: string;
  hits?: number;
  conversation_key?: string | null;
  receipt_token?: string | null;
  resume_record?: GreetingRecordItem | null;
  id: string;
  conversation_id?: string | null;
  candidate_alias: string;
  candidate_display_name?: string | null;
  candidate_name?: string | null;
  job_title: string;
  reason: string;
  created_at: string;
  created_at_iso?: string | null;
  updated_at_ts?: number | null;
}

export interface LogEntry {
  id: string;
  timestamp: string;
  level: 'info' | 'warn' | 'error';
  stage: string;
  message: string;
}

export interface LogPage {
  ok: boolean;
  items: LogEntry[];
  total: number;
  matched: number;
  has_more: boolean;
}

export interface ActiveAlert {
  severity: AlertSeverity;
  code: AnomalyCode;
  title: string;
  detail: string;
  requires_manual_resume: boolean;
  play_sound: boolean;
  send_toast: boolean;
  boss_on_secondary_display: boolean;
  detected_at: string;
  source?: string;
  matched_signal?: string;
  run_id?: string | null;
  acknowledged?: boolean;
  acknowledged_at?: string | null;
  reminder?: boolean;
}

export interface HealthAlertEvent {
  severity?: AlertSeverity;
  level?: AlertSeverity;
  code: AnomalyCode;
  title?: string;
  detail?: string;
  message?: string;
  issues?: string[];
  requires_manual_resume?: boolean;
  play_sound?: boolean;
  send_toast?: boolean;
  boss_on_secondary_display?: boolean;
  detected_at?: string;
  at?: number;
  source?: string;
  matched_signal?: string;
  run_id?: string | null;
  acknowledged?: boolean;
  acknowledged_at?: string | null;
  reminder?: boolean;
}

export interface RecallBossResult {
  ok: boolean;
  hwnd?: number;
  recalled: boolean;
  was_on_secondary_display?: boolean;
  moved_to_primary?: boolean;
  display: string;
  brought_to_foreground?: boolean;
  reason?: string;
  active_alert?: ActiveAlert | null;
  cleared_window_lost?: boolean;
}

export interface AnomalyStatusResult {
  review_code?: string;
  running: boolean;
  interval_seconds: number;
  last_checked_at: string | null;
  active_alert: ActiveAlert | null;
  history_count: number;
}

export interface AnomalyAcknowledgeResult {
  ok: boolean;
  acknowledged: boolean;
  reason?: string;
  active_alert: ActiveAlert | null;
}

export interface DiagnosticsExportResult {
  ok: boolean;
  output_path: string;
  redacted_items: number;
}

export interface LogsCopyTextResult {
  ok: boolean;
  text: string;
  count: number;
  sanitized: boolean;
}

export interface LogsExportResult {
  ok: boolean;
  path: string;
  output_path: string;
  filename: string;
  line_count: number;
  bytes: number;
  sanitized: boolean;
}

export type PlatformRole =
  | 'super_admin'
  | 'admin'
  | 'recruiting_lead'
  | 'recruiter'
  | 'sales_bd'
  | 'guest';

export interface EffectiveWordbookInfo {
  ok?: boolean;
  job_id: number | null;
  wordbook_id: number | null;
  title: string;
  company_name: string;
  job_title: string;
  source: 'personal_override' | 'team_published';
  effective_source: 'personal_override' | 'team_published';
  is_personal_override: boolean;
  has_personal_override?: boolean;
  published_version: number;
  version_label?: string;
  active_version?: string | null;
  previous_published_version?: number | null;
  previous_version_label?: string;
  version_changed?: boolean;
  override_base_version: number | null;
  override_base_version_label?: string | null;
  has_newer_team_version: boolean;
  override_note?: string;
  display_label: string;
  cache_path?: string;
  fetched_at?: string;
}

export interface PlatformUser {
  id: number | null;
  username: string;
  display_name: string;
  role: PlatformRole;
  team_id: string | null;
  team_name: string;
  is_active: boolean;
}

export interface PlatformAiProfile {
  configured: boolean;
  provider: string;
  model: string;
  base_url: string;
  key_masked: string;
  masked_key?: string;
  source: string;
}

export interface PlatformRagProfile {
  configured: boolean;
  managed_by_platform: boolean;
  base_url_masked: string;
  username_masked: string;
  key_masked: string;
  source: string;
}

export interface PlatformLoginPrefs {
  recent_accounts?: Array<{ username: string; has_saved_password: boolean }>;
  remember_password: boolean;
  auto_launch_boss: boolean;
  saved_username: string;
  has_saved_password: boolean;
}

export interface DailyMappingResult {
  boss_account_id?: string | number | null;
  boss_job_id?: string | null;
  boss_job_key?: string;
  auto_followup?: boolean;
  company_name?: string;
  mapped_company_name?: string;
  cloud_job_name?: string;
  mapped_job_title?: string;
  job_title?: string;
  wordbook_ready?: boolean;
  rag_ready?: boolean;
  id: number;
  mapping_date: string;
  recruiter_id?: number;
  boss_account_label: string;
  boss_published_title: string;
  company_id: number;
  job_id: number;
  wordbook_id: number | null;
  reply_enabled: boolean;
  boss_job_status?: string;
  boss_city?: string;
  boss_salary?: string;
  viewed_me_count?: number;
  chatted_count?: number;
  interested_count?: number;
  effective_wordbook?: EffectiveWordbookInfo | null;
  hot_reloaded?: boolean;
  daily_mappings?: DailyMappingResult[];
  created_at?: string | null;
  updated_at?: string | null;
}

export interface OperationCounts {
  owner: string;
  greeted: number;
  replied: number;
}

export interface PlatformStatusResult {
  saved_job_lists?: SavedJobList[];
  operation_stats_owner?: string;
  ok?: boolean;
  authenticated: boolean;
  is_guest?: boolean;
  offline_mode: boolean;
  base_url: string;
  default_base_url?: string;
  using_default_base_url?: boolean;
  base_url_masked: string;
  token_masked: string;
  user: PlatformUser | null;
  ai_profile: PlatformAiProfile | null;
  cloud_ai_ready: boolean;
  rag_profile?: PlatformRagProfile | null;
  cloud_rag_ready?: boolean;
  active_mapping: DailyMappingResult | null;
  daily_mappings?: DailyMappingResult[];
  active_wordbook?: EffectiveWordbookInfo | null;
  pending_queue_size: number;
  login_prefs?: PlatformLoginPrefs;
  message?: string;
  matched_ai_engine?: PlatformAiProfile | null;
  refresh_error?: string;
  refreshed?: boolean;
}

export interface PlatformDailyMappingsResult {
  ok: boolean;
  source: string;
  mapping_date: string;
  count: number;
  items: DailyMappingResult[];
  active_mapping: DailyMappingResult | null;
  job_configs?: JobConfigItem[];
  total_greet_target?: number;
}

export interface PlatformLoginPayload {
  base_url?: string;
  username: string;
  password: string;
  remember_password?: boolean;
  auto_launch_boss?: boolean;
  use_saved_password?: boolean;
}

export interface PlatformRegisterPayload {
  base_url?: string;
  employee_name: string;
  display_name?: string;
  username: string;
  password: string;
  remember_password?: boolean;
  auto_launch_boss?: boolean;
}

export interface PlatformRuntimeAiResult extends PlatformAiProfile {
  ok: boolean;
  cloud_ai_ready: boolean;
  ai_profile: PlatformAiProfile;
}

export interface SelectorWordbookInfo {
  version_label?: string | null;
  active_version?: string | null;
  effective_source?: "personal_override" | "team_published";
  id: number;
  code: string;
  title: string;
  version: number;
}

export interface SelectorRagSyncInfo {
  rag_pending?: boolean;
  active_slices: number;
  last_synced_at: string | null;
  rag_ready: boolean;
}

export interface SelectorJobItem {
  wordbook_ready?: boolean;
  rag_ready?: boolean;
  job_id: number;
  job_code: string;
  title: string;
  salary_structure: string;
  work_location: string;
  status: string;
  content_sha256: string;
  wordbook: SelectorWordbookInfo | null;
  rag_sync: SelectorRagSyncInfo;
}

export interface SelectorCompanyGroup {
  company_color?: string;
  company_id: number;
  company_code: string;
  company_name: string;
  city: string;
  status: string;
  jobs: SelectorJobItem[];
}

export interface SelectorCatalogResult {
  items: SelectorCompanyGroup[];
  company_count: number;
  job_count: number;
}

export interface DailyMappingPayload {
  boss_account_label: string;
  boss_published_title: string;
  company_id?: number | null;
  job_id: number;
  wordbook_id?: number | null;
  reply_enabled?: boolean;
  mapping_date?: string;
  boss_job_status?: string;
  boss_city?: string;
  boss_salary?: string;
  viewed_me_count?: number;
  chatted_count?: number;
  interested_count?: number;
}

export interface SyncedWordbookItem {
  wordbook_id: number;
  code: string;
  title: string;
  company_id?: number | null;
  job_id?: number | null;
  company_name: string;
  job_title: string;
  effective_source: 'local_override' | 'team_published';
  published_version: number;
  version_label?: string;
  active_version?: string | null;
  previous_published_version?: number | null;
  previous_version_label?: string;
  version_changed?: boolean;
  has_personal_override?: boolean;
  is_personal_override?: boolean;
  override_base_version: number | null;
  override_base_version_label?: string | null;
  has_newer_team_version: boolean;
  override_note?: string;
}

export interface WordbooksSyncResult {
  ok: boolean;
  source: string;
  count: number;
  items: SyncedWordbookItem[];
  version_changed?: boolean;
  has_personal_override?: boolean;
  changed_wordbooks?: Array<{
    wordbook_id?: number | null;
    job_id?: number | null;
    title?: string;
    job_title?: string;
    published_version: number;
    version_label?: string;
    previous_published_version?: number | null;
    previous_version_label?: string;
    version_changed?: boolean;
    has_personal_override?: boolean;
    has_newer_team_version?: boolean;
  }>;
  synced_at: string;
}

export interface UpdateProgress {
  mirror_host?: string;
  bytes_per_second?: number;
  eta_seconds?: number | null;
  route?: 'platform' | 'github' | 'mirror';
  use_alternate?: boolean;
  selecting_route?: boolean;
  switch_count?: number;
  stage: 'idle' | 'downloading' | 'verifying' | 'ready_to_restart' | 'error' | string;
  version?: string;
  percent: number;
  downloaded_bytes: number;
  total_bytes: number;
}

export interface UpdateCheckResult {
  package_bytes?: number;
  alternate_download_available?: boolean;
  version?: string;
  ok: boolean;
  checked?: boolean;
  current_version: string;
  current_channel: ReleaseChannel;
  requested_channel: ReleaseChannel;
  check_beta_updates: boolean;
  has_update: boolean;
  reason?: string;
  ignored_legacy_version?: string;
  latest_version: string;
  target_channel?: ReleaseChannel;
  download_url?: string;
  portable_url?: string;
  sha256?: string;
  release_notes?: string;
  published_at?: string;
  source?: string;
  install_mode?: 'portable' | 'installed';
  status: 'up_to_date' | 'update_available' | 'downloading' | 'verifying' | 'ready_to_restart' | 'error' | string;
  ready_to_restart?: boolean;
  artifact_path?: string;
  progress?: UpdateProgress;
  error?: string;
  message: string;
  checked_at?: string;
}

export interface UpdateApplyResult {
  ok: boolean;
  launched: boolean;
  restart_required: boolean;
  version?: string;
  install_mode?: 'portable' | 'installed';
  error?: string;
  message: string;
}

export interface UpdaterStatusResult {
  ok: boolean;
  current_version: string;
  current_channel: ReleaseChannel;
  check_beta_updates: boolean;
  install_mode: 'portable' | 'installed';
  install_dir: string;
  last_check: UpdateCheckResult | null;
  prepared_update: UpdateCheckResult | null;
  download_progress: UpdateProgress;
}

export type ErrorTriggerStage =
  | 'startup'
  | 'login'
  | 'self_check'
  | 'boss_fetch_jobs'
  | 'display_switch'
  | 'auto_greet'
  | 'auto_reply'
  | 'cloud_sync'
  | 'auto_update'
  | 'manual_feedback';

export type ErrorReportType =
  | 'crash'
  | 'rpc_error'
  | 'boss_ui_error'
  | 'display_error'
  | 'network_error'
  | 'captcha_freeze'
  | 'update_error'
  | 'manual_report';

export interface ErrorReportSubmitPayload {
  title: string;
  trigger_stage?: ErrorTriggerStage;
  error_type?: ErrorReportType;
  severity?: AlertSeverity;
  message?: string;
  stack_trace?: string;
  sanitized_logs?: string;
  context_json?: Record<string, unknown>;
  manual?: boolean;
  include_recent_logs?: boolean;
}

export interface ErrorReportSubmitResult {
  ok: boolean;
  uploaded: boolean;
  queued: boolean;
  deduplicated?: boolean;
  report_id?: number | null;
  flushed_offline?: number;
  pending_count: number;
  error?: string;
  message: string;
}

export interface ErrorReportStatusResult {
  ok: boolean;
  app_version: string;
  release_channel: ReleaseChannel;
  pending_count: number;
  online_ready: boolean;
  last_report: ErrorReportSubmitResult | null;
}

export interface ErrorReportFlushResult {
  ok: boolean;
  succeeded: number;
  requeued: number;
  dropped: number;
  remaining: number;
  message: string;
}

export interface HostingScheduleSlot {
  job_keys?: string[];
  id: string;
  enabled: boolean;
  start_time: string;
  end_time: string;
  greet_enabled: boolean;
  reply_enabled: boolean;
}

export interface HostingScheduleNextSlot {
  id: string;
  start_time: string;
  end_time: string;
  greet_enabled: boolean;
  reply_enabled: boolean;
  mode: 'combined' | 'greeting_only' | 'reply_only' | null;
  mode_label: string;
  is_tomorrow: boolean;
  starts_in_minutes: number;
}

export type ReplyScope = 'all_day' | 'slots';

export interface HostingScheduleStatus {
  armed?: boolean;
  reply_scope?: ReplyScope;
  next_greet?: HostingScheduleNextSlot | null;
  notice?: string;
  enabled: boolean;
  active: boolean;
  in_window: boolean;
  manual_stopped_current: boolean;
  blocked_by_anomaly: boolean;
  managed_running: boolean;
  greet_enabled: boolean;
  reply_enabled: boolean;
  mode: 'combined' | 'greeting_only' | 'reply_only' | null;
  mode_label: string;
  window_label: string;
  active_slots: HostingScheduleSlot[];
  next_slot: HostingScheduleNextSlot | null;
  summary_text: string;
}

export interface HostingScheduleConfigResult {
  reply_scope?: ReplyScope;
  ok: boolean;
  enabled: boolean;
  slots: HostingScheduleSlot[];
  updated_at?: string | null;
  status?: HostingScheduleStatus;
}

export type ClearManualReminderScope = 'all' | 'greeting' | 'reply';

export interface ClearManualRemindersResult {
  ok: boolean;
  scope: ClearManualReminderScope;
  cleared_at: number;
  cleared_reply_count: number;
  remaining_greeting_reminders: number;
  remaining_reply_takeovers: number;
  run_status?: RunStatusResult;
}
