import React, { useState } from 'react';
import {
  Activity,
  BookOpen,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Play,
  Pause,
  Square,
  Monitor,
  ExternalLink,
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
import { ipc } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';
import { CloudJobSelectorCard } from './CloudJobSelectorCard';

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
  onNotify,
}: HostingTabProps): React.JSX.Element {
  const [targetCount, setTargetCount] = useState<number>(runStatus.target_count || 25);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selfCheck, setSelfCheck] = useState<SelfCheckResult | null>(null);

  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';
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
    const cloudJobRef = isPlatformOnline && activeMapping ? `cloud:${activeMapping.job_id}` : '';
    const jobId = cloudJobRef || selectedJobId || jobs[0]?.id;
    if (!jobId) {
      onNotify(
        isPlatformOnline
          ? '请先在上方「云端融合岗位选择器」中选定企业与岗位并点击「确认今日映射」'
          : '请先在桌面「02 招呼配置」中准备至少一个岗位规则',
        'warn',
      );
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
      onRunStatusChange(next);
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
      const next = await ipc.runSwitchDisplay();
      onRunStatusChange(next);
      onNotify(next.on_secondary_display ? 'BOSS 已移至副屏运行' : 'BOSS 已召回主屏', 'info');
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
                {item.status === 'pass' && <CheckCircle2 size={13} className="text-ok" />}
                {item.status === 'warn' && <AlertTriangle size={13} className="text-warn" />}
                {item.status === 'fail' && <XCircle size={13} className="text-err" />}
                <span className="selfcheck-label">{item.label}</span>
                <span className="selfcheck-detail">{item.detail}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Unified Cloud Selector & Daily Mapping (shown when logged into platform) */}
      <CloudJobSelectorCard
        platformStatus={platformStatus}
        catalog={selectorCatalog}
        activeMapping={platformStatus.active_mapping}
        disabled={isRunning || isGuestOnline}
        onRefreshCatalog={onRefreshSelectorCatalog}
        onMappingConfirmed={onMappingConfirmed}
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

      {/* Job & Target Controls */}
      <section className="card">
        <div className="field-group">
          <label className="field-label" htmlFor="hosting-job-select">
            {isPlatformOnline && activeMapping
              ? '本地备用岗位目录（已启用云端实时词库，无需手动维护）'
              : '桌面托管岗位（02 招呼配置）'}
          </label>
          <select
            id="hosting-job-select"
            className="select-input"
            value={selectedJobId}
            onChange={(e) => onSelectJobId(e.target.value)}
            disabled={isRunning}
          >
            {jobs.length === 0 ? (
              <option value="">暂无岗位配置，请先检查桌面目录</option>
            ) : (
              jobs.map((job) => (
                <option key={job.id} value={job.id}>
                  {job.company} · {job.title}
                </option>
              ))
            )}
          </select>
        </div>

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
            disabled={busyAction !== null}
            onClick={handleSwitchDisplay}
            title="将 BOSS 切换至副屏/虚拟副屏，或召回主屏"
          >
            <Monitor size={13} />
            {runStatus.on_secondary_display ? '召回主屏' : '切副屏'}
          </button>
        </div>
      </section>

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
