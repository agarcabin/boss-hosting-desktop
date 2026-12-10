import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Briefcase,
  ChevronRight,
  MessageSquareText,
  Pin,
  PinOff,
  Settings,
} from 'lucide-react';
import type {
  ActiveAlert,
  AppConfigResult,
  BossWindowEvent,
  DockMode,
  HealthLevel,
  HostInfo,
  JobSummary,
  LogEntry,
  ReplyMappingRow,
  ReplyQueueEvent,
  RunStatusResult,
  TakeoverItem,
} from './types/ipc';
import { ipc, isTauriRuntime, normalizeHealthAlert, normalizeRunStatus } from './lib/ipc';
import { EdgeStrip } from './components/EdgeStrip';
import { AnomalyAlertBanner, type AlertBusyAction } from './components/AnomalyAlertBanner';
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
  const [activeAlert, setActiveAlert] = useState<ActiveAlert | null>(null);
  const [alertBusyAction, setAlertBusyAction] = useState<AlertBusyAction>(null);
  const [resumeRejectedMessage, setResumeRejectedMessage] = useState<string | null>(null);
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

      const [cfgRes, jobsRes, statusRes, anomalyRes, mapRes, takeRes, logRes] =
        await Promise.allSettled([
          ipc.configGet(),
          ipc.jobsList(),
          ipc.runStatus(),
          ipc.getAnomalyStatus(),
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
      let hydratedAlert: ActiveAlert | null = null;
      if (statusRes.status === 'fulfilled') {
        const normalized = normalizeRunStatus(
          statusRes.value as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          DEFAULT_RUN_STATUS,
        );
        setRunStatus(normalized);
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
          if (!active) return;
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
          if (active) setReplyQueue(q);
        },
        onLog: (entry) => {
          if (active) {
            setLogs((prev) => [...prev.slice(-119), entry]);
          }
        },
        onHealthAlert: (rawAlert) => {
          if (!active) return;
          const normalized = normalizeHealthAlert(rawAlert);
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

  const handleRecallBoss = useCallback(async () => {
    setAlertBusyAction('recall');
    try {
      const res = await ipc.recallBoss();
      if (res.ok) {
        setRunStatus((prev) => ({
          ...prev,
          on_secondary_display: false,
          display: 'primary',
        }));
        setActiveAlert((prev) =>
          prev ? { ...prev, boss_on_secondary_display: false } : prev,
        );
        notify('已将 BOSS 窗口召回至主屏前台，请人工完成验证后再恢复', 'info');
      } else {
        notify(`召回 BOSS 失败（${res.reason ?? '未找到窗口'}）`, 'error');
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setAlertBusyAction(null);
    }
  }, [notify]);

  const handleResumeHosting = useCallback(async () => {
    setAlertBusyAction('resume');
    setResumeRejectedMessage(null);
    try {
      const nextRaw = await ipc.runResume();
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
        const isCaptcha =
          rawMsg.includes('human_verification_required') ||
          activeAlert?.code === 'human_verification_required';
        setResumeRejectedMessage(
          isCaptcha
            ? '页面仍存在人机验证，请完成验证后再试'
            : '页面异常仍未解除，请先处理 BOSS 客户端后再试',
        );
      } else if (rawMsg.includes('no_active_run')) {
        try {
          const check = await ipc.getAnomalyStatus({ inspect: true });
          if (check.active_alert) {
            setActiveAlert(normalizeHealthAlert(check.active_alert));
            setResumeRejectedMessage(
              check.active_alert.code === 'human_verification_required'
                ? '页面仍存在人机验证，请完成验证后再试'
                : '页面异常仍未解除，请先处理 BOSS 客户端后再试',
            );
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
  }, [activeAlert, notify]);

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

  const healthLevel: HealthLevel = useMemo(() => {
    if (
      activeAlert?.severity === 'critical' ||
      activeAlert?.code === 'human_verification_required'
    ) {
      return 'critical';
    }
    if (activeAlert?.severity === 'error' || runStatus.phase === 'error') return 'error';
    if (
      activeAlert?.severity === 'warning' ||
      !config.configured ||
      runStatus.phase === 'paused' ||
      !bossWindow.attached
    ) {
      return 'warning';
    }
    return 'ok';
  }, [activeAlert, config.configured, runStatus.phase, bossWindow.attached]);

  const isStrip = bossWindow.mode === 'docked_strip';
  const isPinned = bossWindow.mode === 'pinned_split';

  if (isStrip) {
    return (
      <div className="shell-root shell-root--strip">
        <EdgeStrip
          health={healthLevel}
          activeAlert={activeAlert}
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

      {/* Global Anomaly / Human-Verification Alert Banner (pinned across all 4 tabs) */}
      {activeAlert && (
        <AnomalyAlertBanner
          alert={activeAlert}
          busyAction={alertBusyAction}
          resumeRejectedMessage={resumeRejectedMessage}
          onRecallBoss={() => void handleRecallBoss()}
          onResumeHosting={() => void handleResumeHosting()}
          onAcknowledge={() => void handleAcknowledgeAlert()}
        />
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

      {/* Toast Notification */}
      {toast && (
        <div className={`toast toast--${toast.level}`} role="status">
          {toast.text}
        </div>
      )}
    </div>
  );
}
