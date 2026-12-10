import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import type {
  AppConfigResult,
  AppConfigSavePayload,
  BossWindowEvent,
  ConnectivityTestResult,
  DiagnosticsExportResult,
  DockMode,
  HealthAlertEvent,
  HostInfo,
  JobDetail,
  JobSummary,
  JobSwitches,
  LogEntry,
  ReplyMappingRow,
  ReplyQueueEvent,
  RunStatusResult,
  SelfCheckResult,
  SystemHealthResult,
  TakeoverItem,
} from '../types/ipc';

export function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

/**
 * Pure-browser read-only preview state (used ONLY when running `vite dev` outside Tauri).
 * Contains strictly synthetic placeholders and zero real credentials, domains, or customer names.
 */
const previewState: {
  dockMode: DockMode;
  configured: boolean;
  config: AppConfigResult;
  runStatus: RunStatusResult;
  jobs: JobSummary[];
  mappings: ReplyMappingRow[];
  takeovers: TakeoverItem[];
  logs: LogEntry[];
} = {
  dockMode: 'docked_drawer',
  configured: false,
  config: {
    configured: false,
    llm: {
      provider_preset: 'deepseek',
      base_url: 'https://api.deepseek.com/v1',
      model: 'deepseek-chat',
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
      auto_start_tray: false,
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
  mappings: [
    {
      boss_job_name: '高级前端工程师',
      config_job_id: 'demo-company/frontend-engineer',
      reply_enabled: true,
      pending_count: 0,
    },
    {
      boss_job_name: '产品经理',
      config_job_id: 'demo-company/product-manager',
      reply_enabled: false,
      pending_count: 0,
    },
  ],
  takeovers: [],
  logs: [
    {
      id: 'preview-1',
      timestamp: '17:00:00',
      level: 'info',
      stage: 'preview',
      message: '当前为纯浏览器只读预览模式；请在 Windows 桌面端中连接 BOSS 客户端与本地内核。',
    },
  ],
};

async function rpcCall<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  if (isTauriRuntime()) {
    return invoke<T>('rpc_call', { method, params });
  }
  return previewRpc<T>(method, params);
}

function previewRpc<T>(method: string, params: Record<string, unknown>): T {
  switch (method) {
    case 'system.health':
      return {
        ok: true,
        sidecar_version: '0.1.0-preview',
        boss_running: true,
        boss_visible: true,
        boss_logged_in: false,
        uia_ready: true,
        dpapi_ready: true,
        summary: '预览模式（只读演示）',
      } satisfies SystemHealthResult as T;

    case 'system.wake_boss':
      return { ok: true, message: '预览模式：已模拟发送 BOSS 唤起信号' } as T;

    case 'system.self_check':
      return {
        ok: true,
        checked_at: new Date().toLocaleTimeString(),
        items: [
          { key: 'boss_proc', label: 'BOSS 官方客户端进程', status: 'pass', detail: '已就绪（预览）' },
          { key: 'uia3', label: 'Win32 UIA3 COM 引擎', status: 'pass', detail: 'LegacyIAccessible 优先' },
          { key: 'dpapi', label: 'Windows DPAPI 凭据加密', status: 'pass', detail: '未明文落盘' },
          {
            key: 'config',
            label: 'AI 复盘与云端 RAG 配置',
            status: previewState.config.configured ? 'pass' : 'warn',
            detail: previewState.config.configured ? '已完成配置' : '待首次配置',
          },
        ],
      } satisfies SelfCheckResult as T;

    case 'config.get':
      return structuredClone(previewState.config) as T;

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
      }
      previewState.config.configured =
        previewState.config.llm.api_key_set || previewState.config.rag.api_key_set;
      return structuredClone(previewState.config) as T;
    }

    case 'config.import_rag_file':
      return {
        ok: true,
        message: '预览模式：已解析本地 JSON 配置模板',
        config: structuredClone(previewState.config),
      } as T;

    case 'config.test_llm':
      return {
        ok: previewState.config.llm.api_key_set,
        latency_ms: 142,
        message: previewState.config.llm.api_key_set
          ? '预览模式：模型接口格式校验通过'
          : '请先填写并保存复盘模型 API Key',
      } satisfies ConnectivityTestResult as T;

    case 'config.test_rag':
      return {
        ok: Boolean(previewState.config.rag.base_url && previewState.config.rag.api_key_set),
        latency_ms: 118,
        message:
          previewState.config.rag.base_url && previewState.config.rag.api_key_set
            ? '预览模式：云端 RAG 凭据格式校验通过'
            : '请先填写云端 RAG 地址与密钥',
      } satisfies ConnectivityTestResult as T;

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

    case 'run.status':
      return structuredClone(previewState.runStatus) as T;

    case 'run.start': {
      const jobId = String(params.job_id ?? previewState.jobs[0].id);
      const job = previewState.jobs.find((j) => j.id === jobId);
      previewState.runStatus.phase = 'running';
      previewState.runStatus.active_job_id = jobId;
      previewState.runStatus.active_job_title = job?.title ?? jobId;
      previewState.runStatus.target_count = Number(params.target_count ?? 25);
      previewState.runStatus.current_step = '预览模式：模拟托管运行中';
      return structuredClone(previewState.runStatus) as T;
    }

    case 'run.pause':
      previewState.runStatus.phase = 'paused';
      previewState.runStatus.current_step = '已暂停';
      return structuredClone(previewState.runStatus) as T;

    case 'run.resume':
      previewState.runStatus.phase = 'running';
      previewState.runStatus.current_step = '继续托管中';
      return structuredClone(previewState.runStatus) as T;

    case 'run.stop':
      previewState.runStatus.phase = 'idle';
      previewState.runStatus.current_step = '已安全终止';
      return structuredClone(previewState.runStatus) as T;

    case 'run.switch_display':
      previewState.runStatus.on_secondary_display = !previewState.runStatus.on_secondary_display;
      return structuredClone(previewState.runStatus) as T;

    case 'reply.mappings.get':
      return structuredClone(previewState.mappings) as T;

    case 'reply.mappings.save': {
      const rows = params.mappings as ReplyMappingRow[];
      if (Array.isArray(rows)) {
        previewState.mappings = structuredClone(rows);
      }
      return structuredClone(previewState.mappings) as T;
    }

    case 'reply.takeovers.list':
      return structuredClone(previewState.takeovers) as T;

    case 'logs.recent':
      return structuredClone(previewState.logs) as T;

    case 'diagnostics.export':
      return {
        ok: true,
        output_path: '%LOCALAPPDATA%\\BossHostingDesktop\\diagnostics\\diag-preview.zip',
        redacted_items: 12,
      } satisfies DiagnosticsExportResult as T;

    default:
      throw new Error(`Unsupported preview RPC method: ${method}`);
  }
}

export const ipc = {
  // --- System ---
  systemHealth: () => rpcCall<SystemHealthResult>('system.health'),
  systemWakeBoss: () => rpcCall<{ ok: boolean; message?: string }>('system.wake_boss'),
  systemSelfCheck: () => rpcCall<SelfCheckResult>('system.self_check'),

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
  configTestRag: () => rpcCall<ConnectivityTestResult>('config.test_rag'),

  // --- Jobs ---
  jobsList: () => rpcCall<JobSummary[]>('jobs.list'),
  jobsGet: (id: string) => rpcCall<JobDetail>('jobs.get', { id }),
  jobsUpdateSwitches: (id: string, switches: Partial<JobSwitches>) =>
    rpcCall<JobSummary>('jobs.update_switches', { id, switches }),

  // --- Run control ---
  runStatus: () => rpcCall<RunStatusResult>('run.status'),
  runStart: (jobId: string, targetCount: number) =>
    rpcCall<RunStatusResult>('run.start', { job_id: jobId, target_count: targetCount }),
  runPause: () => rpcCall<RunStatusResult>('run.pause'),
  runResume: () => rpcCall<RunStatusResult>('run.resume'),
  runStop: () => rpcCall<RunStatusResult>('run.stop'),
  runSwitchDisplay: () => rpcCall<RunStatusResult>('run.switch_display'),

  // --- Reply mappings & takeovers ---
  replyMappingsGet: () => rpcCall<ReplyMappingRow[]>('reply.mappings.get'),
  replyMappingsSave: (mappings: ReplyMappingRow[]) =>
    rpcCall<ReplyMappingRow[]>('reply.mappings.save', { mappings }),
  replyTakeoversList: () => rpcCall<TakeoverItem[]>('reply.takeovers.list'),

  // --- Logs & diagnostics ---
  logsRecent: (limit = 80) => rpcCall<LogEntry[]>('logs.recent', { limit }),
  diagnosticsExport: () => rpcCall<DiagnosticsExportResult>('diagnostics.export'),

  // --- Native Tauri Rust Host commands ---
  setDockMode: async (mode: DockMode): Promise<BossWindowEvent> => {
    if (isTauriRuntime()) {
      return invoke<BossWindowEvent>('set_dock_mode', { mode });
    }
    previewState.dockMode = mode;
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
    };
  },

  setInputFocusMode: async (enabled: boolean): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('set_input_focus_mode', { enabled });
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
    };
  },

  wakeBossClient: async (): Promise<string> => {
    if (isTauriRuntime()) {
      return invoke<string>('wake_boss_client');
    }
    return 'preview://boss-zhipin.exe';
  },

  openDesktopDir: async (subdir?: string): Promise<string> => {
    if (isTauriRuntime()) {
      return invoke<string>('open_desktop_dir', { subdir: subdir ?? null });
    }
    return `Desktop\\自动招呼${subdir ? `\\${subdir}` : ''}`;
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
      app_version: '0.1.0',
      sidecar_connected: true,
      legacy_conflicts: [],
      updater_pubkey_configured: false,
    };
  },

  safeExit: async (): Promise<void> => {
    if (isTauriRuntime()) {
      await invoke<void>('safe_exit');
    }
  },

  // --- Event subscriptions ---
  subscribeEvents: async (handlers: {
    onRunState?: (payload: RunStatusResult) => void;
    onReplyQueue?: (payload: ReplyQueueEvent) => void;
    onBossWindow?: (payload: BossWindowEvent) => void;
    onLog?: (payload: LogEntry) => void;
    onHealthAlert?: (payload: HealthAlertEvent) => void;
  }): Promise<() => void> => {
    if (!isTauriRuntime()) {
      return () => {};
    }
    const unlisteners: UnlistenFn[] = [];
    if (handlers.onRunState) {
      unlisteners.push(
        await listen<RunStatusResult>('event.run_state', (e) => handlers.onRunState?.(e.payload)),
      );
    }
    if (handlers.onReplyQueue) {
      unlisteners.push(
        await listen<ReplyQueueEvent>('event.reply_queue', (e) => handlers.onReplyQueue?.(e.payload)),
      );
    }
    if (handlers.onBossWindow) {
      unlisteners.push(
        await listen<BossWindowEvent>('event.boss_window', (e) => handlers.onBossWindow?.(e.payload)),
      );
    }
    if (handlers.onLog) {
      unlisteners.push(await listen<LogEntry>('event.log', (e) => handlers.onLog?.(e.payload)));
    }
    if (handlers.onHealthAlert) {
      unlisteners.push(
        await listen<HealthAlertEvent>('event.health_alert', (e) =>
          handlers.onHealthAlert?.(e.payload),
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
