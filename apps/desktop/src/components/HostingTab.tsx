import React, { useState } from 'react';
import {
  Activity,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  AlertTriangle,
  XCircle,
  Play,
  Pause,
  Square,
  Monitor,
  ExternalLink,
  FolderOpen,
  RefreshCw,
} from 'lucide-react';
import type {
  BossWindowEvent,
  DailyMappingResult,
  JobSummary,
  LogEntry,
  PlatformStatusResult,
  RunStatusResult,
  SelectorCatalogResult,
  SelfCheckResult,
} from '../types/ipc';
import { ipc, normalizeRunStatus } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';
import { CloudJobSelectorCard, type CloudJobSelection } from './CloudJobSelectorCard';

interface HostingTabProps {
  bossWindow: BossWindowEvent;
  runStatus: RunStatusResult;
  jobs: JobSummary[];
  logs: LogEntry[];
  selectedJobId: string;
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult | null;
  onSelectJobId: (id: string) => void;
  onRunStatusChange: (next: RunStatusResult) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onRefreshEffectiveWordbook?: () => Promise<void>;
  onRefreshPermissions?: () => Promise<PlatformStatusResult>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onOpenAuthGate: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function HostingTab({
  bossWindow,
  runStatus,
  jobs,
  logs,
  selectedJobId,
  platformStatus,
  selectorCatalog,
  onSelectJobId,
  onRunStatusChange,
  onRefreshSelectorCatalog,
  onRefreshEffectiveWordbook,
  onRefreshPermissions,
  onMappingConfirmed,
  onOpenAuthGate,
  onNotify,
}: HostingTabProps): React.JSX.Element {
  const [targetCount, setTargetCount] = useState<number>(runStatus.target_count || 25);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selfCheck, setSelfCheck] = useState<SelfCheckResult | null>(null);
  const [selectedCloudJob, setSelectedCloudJob] = useState<CloudJobSelection | null>(null);
  const [offlineFallbackOpen, setOfflineFallbackOpen] = useState<boolean>(false);

  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';
  const isOfflineMode = Boolean(platformStatus.offline_mode);
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode,
  );
  const isGuestOnline = Boolean(
    isPlatformOnline &&
      (platformStatus.is_guest || platformStatus.user?.role === 'guest'),
  );
  const activeMapping = platformStatus.active_mapping;
  const activeWordbook =
    runStatus.active_wordbook ??
    platformStatus.active_wordbook ??
    activeMapping?.effective_wordbook ??
    null;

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
  const switchDisplayDisabled =
    busyAction !== null || (!isOnSecondaryDisplay && secondaryDisplayAvailable === false);

  const dockSideLabel = bossWindow.is_fullscreen_embedded
    ? '全屏内嵌固定'
    : bossWindow.dock_side === 'left_external'
      ? '外挂左侧'
      : '外挂右侧';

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

  const handleSelfCheck = async () => {
    setBusyAction('check');
    try {
      const result = await ipc.systemSelfCheck();
      setSelfCheck(result);
      onNotify(result.ok ? '一键自检通过' : '自检发现待处理项，请查看下方明细', result.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStart = async () => {
    if (isGuestOnline) {
      onNotify(
        '当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限',
        'warn',
      );
      return;
    }

    let jobId = '';
    if (isPlatformOnline) {
      const targetCloudJobId = selectedCloudJob?.job_id ?? activeMapping?.job_id ?? null;
      if (targetCloudJobId !== null) {
        jobId = `cloud:${targetCloudJobId}`;
      } else {
        onNotify(
          '请先在上方「云端托管岗位与映射」中选择企业与统一岗位（点击「刷新目录」同步最新云端岗位）',
          'warn',
        );
        return;
      }
    } else if (isOfflineMode) {
      jobId = selectedJobId || jobs[0]?.id || '';
      if (!jobId) {
        onNotify(
          '当前为本机离线模式，请先在下方折叠的「本机离线岗位目录」中准备本地岗位，或登录云端平台同步岗位',
          'warn',
        );
        return;
      }
    } else {
      onNotify('请先登录云端平台同步企业、岗位与实时词库后再开始托管', 'warn');
      onOpenAuthGate();
      return;
    }

    setBusyAction('start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (conflicts.length > 0) {
        onNotify(`检测到旧版进程冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const next = await ipc.runStart(jobId, Math.max(1, targetCount));
      onRunStatusChange(
        normalizeRunStatus(
          next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          runStatus,
        ),
      );
      onNotify(
        next.active_wordbook
          ? `托管任务已启动（已加载${next.active_wordbook.display_label}）`
          : '托管任务已启动',
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleRefreshWordbook = async () => {
    if (!onRefreshEffectiveWordbook) return;
    setBusyAction('wordbook');
    try {
      await onRefreshEffectiveWordbook();
      onNotify('已拉取该映射岗位的最新云端实时词库', 'info');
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
      onRunStatusChange(next);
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
      onRunStatusChange(next);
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
          rawNext.message || '当前仅检测到 1 块主显示器，无法切换至副屏',
          'warn',
        );
      } else {
        onNotify(
          rawNext.message ||
            (normalized.on_secondary_display ? 'BOSS 已切换至副屏' : 'BOSS 已拉回主屏'),
          'info',
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="tab-stack">
      {/* BOSS Client Status Card */}
      <section className="card">
        <div className="card-row">
          <div>
            <div className="card-label">BOSS 客户端连接</div>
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
          </div>
          <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busyAction !== null}
              onClick={handleWakeBoss}
            >
              <ExternalLink size={12} />
              唤起 BOSS
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busyAction !== null}
              onClick={handleSelfCheck}
            >
              <RefreshCw size={12} className={busyAction === 'check' ? 'spin' : ''} />
              一键自检
            </button>
          </div>
        </div>

        {selfCheck && (
          <div className="selfcheck-list">
            {selfCheck.items.map((item) => (
              <div key={item.key} className="selfcheck-item">
                {(item.status === 'pass' || item.status === 'ok') && (
                  <CheckCircle2 size={13} className="text-ok" />
                )}
                {item.status === 'warn' && <AlertTriangle size={13} className="text-warn" />}
                {item.status === 'fail' && <XCircle size={13} className="text-err" />}
                <span className="selfcheck-label">{item.label}</span>
                <span className="selfcheck-detail">{item.detail}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Primary Entry: Unified Cloud Jobs & Daily Mapping */}
      <CloudJobSelectorCard
        platformStatus={platformStatus}
        catalog={selectorCatalog}
        activeMapping={platformStatus.active_mapping}
        activeWordbook={activeWordbook}
        title="云端托管岗位与映射"
        disabled={isRunning || isGuestOnline}
        onRefreshCatalog={onRefreshSelectorCatalog}
        onMappingConfirmed={onMappingConfirmed}
        onSelectionChange={setSelectedCloudJob}
        onOpenAuthGate={onOpenAuthGate}
        onNotify={onNotify}
      />

      {/* Live Cloud Wordbook Source Status / Unmapped Guidance Banner */}
      {isPlatformOnline && !isGuestOnline && (
        activeMapping ? (
          <section
            className={`wordbook-live-banner ${
              activeWordbook?.is_personal_override
                ? 'wordbook-live-banner--draft'
                : 'wordbook-live-banner--published'
            }`}
            aria-label="当前生效云端实时词库"
          >
            <div className="wordbook-live-banner__info">
              <BookOpen size={13} />
              <div>
                <div className="wordbook-live-banner__title">
                  当前生效：
                  {activeWordbook
                    ? activeWordbook.display_label
                    : '云端实时词库（启动托管时自动拉取最新词库）'}
                </div>
                <div className="wordbook-live-banner__sub">
                  映射岗位：{activeMapping.boss_published_title}
                  {activeWordbook?.is_personal_override
                    ? ' · 优先执行您的个人草稿词库'
                    : activeWordbook
                      ? ` · 已同步团队正式版 v${activeWordbook.published_version}`
                      : ' · 将优先匹配个人草稿，无草稿则使用正式版'}
                </div>
              </div>
            </div>
            {onRefreshEffectiveWordbook && (
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={busyAction !== null}
                onClick={() => void handleRefreshWordbook()}
              >
                <RefreshCw size={11} className={busyAction === 'wordbook' ? 'spin' : ''} />
                刷新词库
              </button>
            )}
          </section>
        ) : (
          <section
            className="wordbook-live-banner wordbook-live-banner--unmapped"
            role="status"
            aria-label="尚未确认今日岗位映射提示"
          >
            <div className="wordbook-live-banner__info">
              <AlertTriangle size={14} />
              <div>
                <div className="wordbook-live-banner__title">尚未确认今日岗位映射</div>
                <div className="wordbook-live-banner__sub">
                  请先在上方「云端融合岗位选择器」中选定企业与统一岗位并点击「确认今日映射」，确认后将自动加载云端实时词库（个人草稿优先于正式版）。
                </div>
              </div>
            </div>
          </section>
        )
      )}

      {isGuestOnline && (
        <section className="wordbook-live-banner wordbook-live-banner--unmapped" role="alert">
          <div className="wordbook-live-banner__info">
            <AlertTriangle size={14} />
            <div>
              <div className="wordbook-live-banner__title">游客身份无法启动托管</div>
              <div className="wordbook-live-banner__sub">
                当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限。
              </div>
            </div>
          </div>
          {onRefreshPermissions && (
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={busyAction !== null}
              onClick={() => void onRefreshPermissions()}
            >
              <RefreshCw size={11} />
              刷新权限状态
            </button>
          )}
        </section>
      )}

      {/* Hosting Target & Run Controls (Cloud-first; no local desktop folder dependency) */}
      <section className="card">
        {isPlatformOnline && (selectedCloudJob || activeMapping) && (
          <div className="cloud-active-job-summary">
            <span className="field-label">当前托管目标</span>
            <div className="cloud-active-job-summary__val">
              {selectedCloudJob
                ? `${selectedCloudJob.company_name} · ${selectedCloudJob.job_title}`
                : activeMapping?.boss_published_title}
            </div>
          </div>
        )}

        <div className="field-row">
          <div className="field-group flex-1">
            <label className="field-label" htmlFor="hosting-target-count">
              目标打招呼人数
            </label>
            <FocusSafeInput
              id="hosting-target-count"
              type="number"
              min={1}
              max={500}
              className="text-input"
              value={targetCount}
              disabled={isRunning}
              onChange={(e) => setTargetCount(Math.max(1, Number(e.target.value) || 1))}
            />
          </div>
          <div className="field-group flex-1">
            <div className="field-label">当前阶段</div>
            <div className="phase-pill" title={runStatus.current_step}>
              <Activity size={12} />
              <span>{runStatus.current_step || '待机中'}</span>
            </div>
          </div>
        </div>

        <div className="control-grid">
          {!isRunning && !isPaused ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={busyAction !== null || isGuestOnline}
              onClick={handleStart}
            >
              <Play size={14} />
              开始托管
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-warning"
              disabled={busyAction !== null}
              onClick={handlePauseOrResume}
            >
              {isPaused ? <Play size={14} /> : <Pause size={14} />}
              {isPaused ? '继续托管' : '暂停'}
            </button>
          )}

          <button
            type="button"
            className="btn btn-danger"
            disabled={(!isRunning && !isPaused) || busyAction !== null}
            onClick={handleStop}
          >
            <Square size={13} />
            终止
          </button>

          <button
            type="button"
            className="btn btn-secondary"
            disabled={switchDisplayDisabled}
            onClick={handleSwitchDisplay}
            title={
              !isOnSecondaryDisplay && secondaryDisplayAvailable === false
                ? '未检测到副屏（当前仅检测到 1 块主显示器，接入外接副屏后点击「一键自检」即可启用）'
                : isOnSecondaryDisplay
                  ? '将 BOSS 窗口拉回主屏'
                  : '将 BOSS 窗口切换至副屏（待机与运行中均可随时切换）'
            }
          >
            <Monitor size={13} />
            {isOnSecondaryDisplay ? '拉回主屏' : '切到副屏'}
          </button>
        </div>

        {!isOnSecondaryDisplay && secondaryDisplayAvailable === false && (
          <div className="display-single-hint">
            未检测到副屏（当前仅 1 块主显示器，接入外接副屏后点击「一键自检」即可启用）
          </div>
        )}
      </section>

      {/* Local Offline Fallback Panel (ONLY shown when user explicitly entered offline mode) */}
      {isOfflineMode && (
        <section className="card advanced-card" aria-label="本机离线岗位目录兜底">
          <button
            type="button"
            className="advanced-toggle"
            aria-expanded={offlineFallbackOpen}
            onClick={() => setOfflineFallbackOpen((prev) => !prev)}
          >
            <div className="advanced-toggle__left">
              <FolderOpen size={14} className="advanced-toggle__icon" />
              <div className="advanced-toggle__text">
                <span className="advanced-toggle__title">本机离线岗位目录（兜底）</span>
                <span className="advanced-toggle__sub">
                  仅离线模式下使用本地规则文件（已发现 {jobs.length} 个岗位）
                </span>
              </div>
            </div>
            <ChevronDown
              size={14}
              className={`advanced-toggle__chevron ${offlineFallbackOpen ? 'is-open' : ''}`}
            />
          </button>

          {offlineFallbackOpen && (
            <div className="advanced-body">
              <div className="field-group">
                <label className="field-label" htmlFor="hosting-job-select">
                  本机离线岗位
                </label>
                <select
                  id="hosting-job-select"
                  className="select-input"
                  value={selectedJobId}
                  onChange={(e) => onSelectJobId(e.target.value)}
                  disabled={isRunning}
                >
                  {jobs.length === 0 ? (
                    <option value="">本机离线目录暂无岗位文件</option>
                  ) : (
                    jobs.map((job) => (
                      <option key={job.id} value={job.id}>
                        {job.company} · {job.title}
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>
          )}
        </section>
      )}

      {/* Today's 5 KPI Metrics */}
      <section className="card">
        <div className="card-header-mini">今日托管统计</div>
        <div className="stats-grid">
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.judged}</span>
            <span className="stat-lbl">已判断</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.viewed}</span>
            <span className="stat-lbl">已查看</span>
          </div>
          <div className="stat-tile stat-tile--accent">
            <span className="stat-val">{runStatus.stats.greeted}</span>
            <span className="stat-lbl">已招呼</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.replied}</span>
            <span className="stat-lbl">已回复</span>
          </div>
          <div className="stat-tile stat-tile--warn">
            <span className="stat-val">{runStatus.stats.takeover}</span>
            <span className="stat-lbl">转人工</span>
          </div>
        </div>
      </section>

      {/* Live Phase Log Stream */}
      <section className="card card-grow">
        <div className="card-header-mini">实时阶段日志</div>
        <div className="log-stream">
          {logs.length === 0 ? (
            <div className="empty-hint">暂无运行日志，启动托管或执行自检后实时更新。</div>
          ) : (
            logs.slice(-40).map((entry) => (
              <div key={entry.id} className={`log-line log-line--${entry.level}`}>
                <span className="log-time">{entry.timestamp}</span>
                <span className="log-stage">[{entry.stage}]</span>
                <span className="log-msg">{entry.message}</span>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
