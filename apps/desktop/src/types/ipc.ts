export type DockMode =
  | 'detached_hidden'
  | 'docked_strip'
  | 'docked_drawer'
  | 'pinned_split';

export type HealthLevel = 'ok' | 'warning' | 'error' | 'critical';

export type AlertSeverity = 'info' | 'warning' | 'error' | 'critical';

export type AnomalyCode =
  | 'human_verification_required'
  | 'login_expired'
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
}

export interface HostInfo {
  app_version: string;
  sidecar_connected: boolean;
  legacy_conflicts: string[];
  updater_pubkey_configured: boolean;
}

export interface SystemHealthResult {
  ok: boolean;
  sidecar_version: string;
  boss_running: boolean;
  boss_visible: boolean;
  boss_logged_in: boolean;
  uia_ready: boolean;
  dpapi_ready: boolean;
  summary: string;
  active_alert?: ActiveAlert | null;
}

export interface SelfCheckItem {
  key: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface SelfCheckResult {
  ok: boolean;
  checked_at: string;
  items: SelfCheckItem[];
}

export interface LlmConfig {
  provider_preset: 'deepseek' | 'openai' | 'custom';
  base_url: string;
  model: string;
  api_key_masked: string;
  api_key_set: boolean;
}

export interface RagConfig {
  base_url: string;
  username: string;
  api_key_masked: string;
  api_key_set: boolean;
}

export interface BehaviorConfig {
  human_mouse_trajectory: boolean;
  user_input_avoidance: boolean;
  auto_start_tray: boolean;
}

export interface AppConfigResult {
  configured: boolean;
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

export interface TodayStats {
  judged: number;
  viewed: number;
  greeted: number;
  replied: number;
  takeover: number;
}

export interface RunStatusResult {
  phase: RunPhase;
  state?: RunPhase;
  run_id?: string | null;
  active_job_id: string | null;
  active_job_title: string | null;
  target_count: number;
  completed_count: number;
  current_step: string;
  on_secondary_display: boolean;
  display?: 'primary' | 'secondary';
  pause_reason?: string | null;
  active_alert?: ActiveAlert | null;
  stats: TodayStats;
}

export interface ReplyMappingRow {
  boss_job_name: string;
  config_job_id: string;
  reply_enabled: boolean;
  pending_count: number;
}

export interface ReplyQueueEvent {
  pending_count: number;
  silence_remaining_sec: number;
  silence_total_sec: number;
  active_candidate_label: string | null;
}

export interface TakeoverItem {
  id: string;
  candidate_alias: string;
  job_title: string;
  reason: string;
  created_at: string;
}

export interface LogEntry {
  id: string;
  timestamp: string;
  level: 'info' | 'warn' | 'error';
  stage: string;
  message: string;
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
}

export interface AnomalyStatusResult {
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
