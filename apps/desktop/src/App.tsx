import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Briefcase,
  ChevronRight,
  MessageSquareText,
  Pin,
  PinOff,
  Settings,
  X,
} from 'lucide-react';
import type {
  AppConfigResult,
  BossWindowEvent,
  DockMode,
  HealthAlertEvent,
  HealthLevel,
  HostInfo,
  JobSummary,
  LogEntry,
  ReplyMappingRow,
  ReplyQueueEvent,
  RunStatusResult,
  TakeoverItem,
} from './types/ipc';
import { ipc, isTauriRuntime } from './lib/ipc';
import { EdgeStrip } from './components/EdgeStrip';
import { OnboardingBanner } from './components/OnboardingBanner';
import { HostingTab } from './components/HostingTab';
import { ReplyTab } from './components/ReplyTab';
import { JobsTab } from './components/JobsTab';
import { SettingsTab } from './components/SettingsTab';

type TabKey = 'hosting' | 'reply' | 'jobs' | 'settings';

interface ToastMessage {
  id: number;
  level: 'info' | 'warn' | 'error';
  text: string;
}

const DEFAULT_BOSS_WINDOW: BossWindowEvent = {
  attached: false,
  hwnd: 0,
  pid: 0,
  title: '',
  mode: isTauriRuntime() ? 'docked_strip' : 'docked_drawer',
  folded_inward: false,
  is_zoomed: false,
  is_foreground: false,
  dpi_scale: 1,
  boss_running: false,
  boss_visible: false,
  focus_input_mode: false,
};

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
};

const DEFAULT_REPLY_QUEUE: ReplyQueueEvent = {
  pending_count: 0,
  silence_remaining_sec: 0,
  silence_total_sec: 30,
  active_candidate_label: null,
};

export function App(): React.JSX.Element {
  const [activeTab, setActiveTab] = useState<TabKey>('hosting');
  const [bossWindow, setBossWindow] = useState<BossWindowEvent>(DEFAULT_BOSS_WINDOW);
  const [hostInfo, setHostInfo] = useState<HostInfo | null>(null);
  const [config, setConfig] = useState<AppConfigResult>(DEFAULT_CONFIG);
  const [runStatus, setRunStatus] = useState<RunStatusResult>(DEFAULT_RUN_STATUS);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string>('');
  const [mappings, setMappings] = useState<ReplyMappingRow[]>([]);
  const [replyQueue, setReplyQueue] = useState<ReplyQueueEvent>(DEFAULT_REPLY_QUEUE);
  const [takeovers, setTakeovers] = useState<TakeoverItem[]>([]);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [alertBanner, setAlertBanner] = useState<HealthAlertEvent | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);

  const notify = useCallback((text: string, level: 'info' | 'warn' | 'error' = 'info') => {
    const id = Date.now();
    setToast({ id, level, text });
    window.setTimeout(() => {
      setToast((prev) => (prev && prev.id === id ? null : prev));
    }, 4200);
  }, []);

  // Hydrate initial state from Tauri host + Python sidecar RPC.
  useEffect(() => {
    let active = true;
    const bootstrap = async () => {
      const [dockRes, infoRes] = await Promise.allSettled([
        ipc.getDockStatus(),
        ipc.getHostInfo(),
      ]);
      if (!active) return;
      if (dockRes.status === 'fulfilled') {
        setBossWindow(dockRes.value);
      }
      if (infoRes.status === 'fulfilled') {
        setHostInfo(infoRes.value);
        if (infoRes.value.legacy_conflicts.length > 0) {
          setAlertBanner({
            level: 'warning',
            code: 'legacy_conflict',
            message: `检测到旧版托管进程（${infoRes.value.legacy_conflicts.join(', ')}），请先退出旧版后再托管`,
          });
        }
      }

      const [cfgRes, jobsRes, statusRes, mapRes, takeRes, logRes] = await Promise.allSettled([
        ipc.configGet(),
        ipc.jobsList(),
        ipc.runStatus(),
        ipc.replyMappingsGet(),
        ipc.replyTakeoversList(),
        ipc.logsRecent(60),
      ]);
      if (!active) return;
      if (cfgRes.status === 'fulfilled') setConfig(cfgRes.value);
      if (jobsRes.status === 'fulfilled') {
        setJobs(jobsRes.value);
        if (jobsRes.value.length > 0) {
          setSelectedJobId((prev) => prev || jobsRes.value[0].id);
        }
      }
      if (statusRes.status === 'fulfilled') setRunStatus(statusRes.value);
      if (mapRes.status === 'fulfilled') setMappings(mapRes.value);
      if (takeRes.status === 'fulfilled') setTakeovers(takeRes.value);
      if (logRes.status === 'fulfilled') setLogs(logRes.value);
    };

    void bootstrap();

    let unlisten: (() => void) | undefined;
    void ipc
      .subscribeEvents({
        onBossWindow: (ev) => {
          if (active) setBossWindow(ev);
        },
        onRunState: (st) => {
          if (active) setRunStatus(st);
        },
        onReplyQueue: (q) => {
          if (active) setReplyQueue(q);
        },
        onLog: (entry) => {
          if (active) {
            setLogs((prev) => [...prev.slice(-119), entry]);
          }
        },
        onHealthAlert: (alert) => {
          if (active) setAlertBanner(alert);
        },
      })
      .then((fn) => {
        unlisten = fn;
      });

    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const switchDockMode = useCallback(
    async (mode: DockMode) => {
      try {
        const next = await ipc.setDockMode(mode);
        setBossWindow(next);
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), 'error');
      }
    },
    [notify],
  );

  const healthLevel: HealthLevel = useMemo(() => {
    if (alertBanner?.level === 'error' || runStatus.phase === 'error') return 'error';
    if (
      alertBanner?.level === 'warning' ||
      !config.configured ||
      runStatus.phase === 'paused' ||
      !bossWindow.attached
    ) {
      return 'warning';
    }
    return 'ok';
  }, [alertBanner, config.configured, runStatus.phase, bossWindow.attached]);

  const isStrip = bossWindow.mode === 'docked_strip';
  const isPinned = bossWindow.mode === 'pinned_split';

  if (isStrip) {
    return (
      <div className="shell-root shell-root--strip">
        <EdgeStrip
          health={healthLevel}
          replyQueue={replyQueue}
          onExpand={() => void switchDockMode('docked_drawer')}
        />
      </div>
    );
  }

  return (
    <div className="shell-root shell-root--drawer">
      {/* Top Bar */}
      <header className="drawer-header">
        <div className="brand-block">
          <span className={`brand-dot brand-dot--${healthLevel}`} />
          <h1 className="brand-title">招呼托管</h1>
          <span
            className={`conn-capsule ${
              bossWindow.attached ? 'conn-capsule--ok' : 'conn-capsule--off'
            }`}
          >
            {bossWindow.attached ? 'BOSS 已连接' : 'BOSS 待唤起'}
          </span>
        </div>

        <div className="header-actions">
          <button
            type="button"
            className={`icon-btn ${isPinned ? 'is-pinned' : ''}`}
            title={isPinned ? '取消固定并排（恢复 BOSS 原窗口）' : '固定并排（Pin）'}
            aria-label={isPinned ? '取消固定并排' : '固定并排'}
            onClick={() =>
              void switchDockMode(isPinned ? 'docked_drawer' : 'pinned_split')
            }
          >
            {isPinned ? <PinOff size={14} /> : <Pin size={14} />}
          </button>
          <button
            type="button"
            className="icon-btn"
            title="收起为 10px 贴边状态条"
            aria-label="收起侧边栏"
            onClick={() => void switchDockMode('docked_strip')}
          >
            <ChevronRight size={15} />
          </button>
        </div>
      </header>

      {/* Global Health Alert Banner */}
      {alertBanner && (
        <div className={`alert-banner alert-banner--${alertBanner.level}`}>
          <AlertTriangle size={14} className="alert-icon" />
          <span className="alert-text">{alertBanner.message}</span>
          <button
            type="button"
            className="alert-close"
            aria-label="关闭提示"
            onClick={() => setAlertBanner(null)}
          >
            <X size={13} />
          </button>
        </div>
      )}

      {/* 4 Primary Navigation Tabs */}
      <nav className="tab-bar" aria-label="主功能导航">
        <button
          type="button"
          className={`tab-btn ${activeTab === 'hosting' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('hosting')}
        >
          <Activity size={13} />
          <span>托管</span>
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'reply' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('reply')}
        >
          <MessageSquareText size={13} />
          <span>回复</span>
          {(replyQueue.pending_count > 0 || takeovers.length > 0) && (
            <span className="tab-badge">
              {replyQueue.pending_count + takeovers.length}
            </span>
          )}
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'jobs' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('jobs')}
        >
          <Briefcase size={13} />
          <span>岗位</span>
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === 'settings' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('settings')}
        >
          <Settings size={13} />
          <span>设置</span>
          {!config.configured && <span className="tab-dot" />}
        </button>
      </nav>

      {/* Main Scrollable Content */}
      <main className="drawer-body">
        {!config.configured && activeTab !== 'settings' && (
          <OnboardingBanner onGoToSettings={() => setActiveTab('settings')} />
        )}

        {activeTab === 'hosting' && (
          <HostingTab
            bossWindow={bossWindow}
            runStatus={runStatus}
            jobs={jobs}
            logs={logs}
            selectedJobId={selectedJobId}
            onSelectJobId={setSelectedJobId}
            onRunStatusChange={setRunStatus}
            onNotify={notify}
          />
        )}

        {activeTab === 'reply' && (
          <ReplyTab
            mappings={mappings}
            jobs={jobs}
            replyQueue={replyQueue}
            takeovers={takeovers}
            onMappingsChange={setMappings}
            onNotify={notify}
          />
        )}

        {activeTab === 'jobs' && (
          <JobsTab
            jobs={jobs}
            selectedJobId={selectedJobId}
            onSelectJobId={setSelectedJobId}
            onJobUpdated={(updated) =>
              setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)))
            }
            onNotify={notify}
          />
        )}

        {activeTab === 'settings' && (
          <SettingsTab
            config={config}
            hostInfo={hostInfo}
            onConfigUpdated={setConfig}
            onNotify={notify}
          />
        )}
      </main>

      {/* Toast Notification */}
      {toast && (
        <div className={`toast toast--${toast.level}`} role="status">
          {toast.text}
        </div>
      )}
    </div>
  );
}
