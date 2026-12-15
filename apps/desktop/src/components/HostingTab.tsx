import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowUpCircle,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  FolderOpen,
  Monitor,
  MonitorUp,
  PanelTop,
  Pause,
  Play,
  RefreshCw,
  Square,
  XCircle,
  Zap,
} from 'lucide-react';
import type {
  BossPublishedJob,
  BossPublishedJobsResult,
  BossWindowEvent,
  DailyMappingResult,
  JobSummary,
  LogEntry,
  PerformanceSyncStatus,
  PlatformStatusResult,
  RunStatusResult,
  SelectorCatalogResult,
  SelfCheckItem,
  SelfCheckResult,
} from '../types/ipc';
import { ipc, normalizeRunStatus } from '../lib/ipc';
import { copyTextToClipboard, formatLogEntriesForCopy } from '../lib/logTools';
import { GreetingQuotaField } from './GreetingQuotaField';
import { BossJobMappingPanel } from './BossJobMappingPanel';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

interface HostingTabProps {
  bossWindow: BossWindowEvent;
  runStatus: RunStatusResult;
  jobs: JobSummary[];
  logs: LogEntry[];
  selectedJobId: string;
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult | null;
  publishedJobs: BossPublishedJob[];
  publishedJobsMeta: Omit<BossPublishedJobsResult, 'jobs'> | null;
  performanceSync: PerformanceSyncStatus | null;
  hudVisible?: boolean;
  takeoverCount?: number;
  onToggleHudBar?: (visible: boolean) => Promise<void>;
  onOpenGreetingRecords?: () => void;
  onPublishedJobsChange: (
    jobs: BossPublishedJob[],
    meta: Omit<BossPublishedJobsResult, 'jobs'> | null,
  ) => void;
  onPerformanceSyncChange: (next: PerformanceSyncStatus | null) => void;
  onSelectJobId: (id: string) => void;
  onRunStatusChange: (next: RunStatusResult) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onRefreshEffectiveWordbook?: () => Promise<void>;
  onRefreshPermissions?: () => Promise<PlatformStatusResult>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onOpenAuthGate: () => void;
  onClearStaleAlert?: () => void;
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
  publishedJobs,
  publishedJobsMeta,
  performanceSync,
  hudVisible = false,
  takeoverCount = 0,
  onToggleHudBar,
  onOpenGreetingRecords,
  onPublishedJobsChange,
  onPerformanceSyncChange,
  onSelectJobId,
  onRunStatusChange,
  onRefreshSelectorCatalog,
  onRefreshEffectiveWordbook,
  onRefreshPermissions,
  onMappingConfirmed,
  onOpenAuthGate,
  onClearStaleAlert,
  onNotify,
}: HostingTabProps): React.JSX.Element {
  const [autoReplyEnabled, setAutoReplyEnabled] = useState<boolean>(
    platformStatus.active_mapping?.reply_enabled !== false,
  );
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selfCheck, setSelfCheck] = useState<SelfCheckResult | null>(null);
  const [offlineFallbackOpen, setOfflineFallbackOpen] = useState<boolean>(false);
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  const [logsCopied, setLogsCopied] = useState<boolean>(false);
  const [exportingLogs, setExportingLogs] = useState<boolean>(false);
  const [lastExportPath, setLastExportPath] = useState<string>('');

  const handleCopyLogs = async () => {
    try {
      let text = '';
      let count = 0;
      try {
        const res = await ipc.logsCopyText(500);
        text = res.text || '';
        count = res.count || 0;
      } catch {
        // Fallback to client-side sanitized formatting if Sidecar RPC is unavailable
      }
      if (!text && logs.length > 0) {
        text = formatLogEntriesForCopy(logs);
        count = logs.length;
      }
      if (!text) {
        onNotify('当前暂无可复制的运行日志', 'warn');
        return;
      }
      const ok = await copyTextToClipboard(text);
      if (!ok) {
        onNotify('写入系统剪贴板失败，请改用「导出日志」', 'warn');
        return;
      }
      setLogsCopied(true);
      window.setTimeout(() => setLogsCopied(false), 2000);
      onNotify(`已复制 ${count || logs.length} 条脱敏运行日志到剪贴板`, 'info');
    } catch (err) {
      onNotify(`复制日志失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    }
  };

  const handleExportLogs = async () => {
    setExportingLogs(true);
    try {
      const res = await ipc.logsExport({ limit: 500, prefer_desktop: true });
      const savedPath = res.output_path || res.path;
      setLastExportPath(savedPath);
      onNotify(`已导出 ${res.line_count} 条脱敏日志：${savedPath}`, 'info');
    } catch (err) {
      onNotify(`导出日志失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setExportingLogs(false);
    }
  };

  const outcomeIds = JSON.stringify((runStatus.recent_outcomes ?? []).slice(0, 3).map((row) => row.id));
  const outcomeAccount = JSON.stringify([platformStatus.base_url, platformStatus.user, platformStatus.authenticated]);
  const [outcomeNames, setOutcomeNames] = useState<{ scope: string; names: Record<string, string> }>();
  const outcomeScope = outcomeAccount + outcomeIds;
  useEffect(() => {
    let current = true;
    const ids: string[] = JSON.parse(outcomeIds);
    if (ids.length) {
      void ipc.runRecentOutcomeNames(ids).then((names) => {
        if (current) setOutcomeNames({ scope: outcomeScope, names });
      }).catch(() => {
        if (current) setOutcomeNames(undefined);
      });
    }
    return () => { current = false; };
  }, [outcomeScope, outcomeIds, runStatus.recent_outcomes]);

  const isRunning = runStatus.phase === 'running';
  const isPaused = runStatus.phase === 'paused';

  useEffect(() => {
    if (!isRunning && !isPaused) {
      setElapsedSec(0);
      return;
    }
    const activeSeconds = runStatus.active_seconds ?? 0;
    const receivedAt = performance.now();
    const tick = () => setElapsedSec(activeSeconds + (
      isRunning ? Math.floor((performance.now() - receivedAt) / 1000) : 0
    ));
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
    ? (activeMapping ? `cloud:${activeMapping.job_id}` : '')
    : (isOfflineMode ? selectedJobId || jobs[0]?.id || '' : '');
  const quotaJobTitle = isPlatformOnline ? activeMapping?.boss_published_title || '' : '';
  useEffect(() => {
    if (activeMapping && typeof activeMapping.reply_enabled === 'boolean') {
      setAutoReplyEnabled(activeMapping.reply_enabled);
    }
  }, [activeMapping?.job_id, activeMapping?.reply_enabled]);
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
    setBusyAction('fetch_jobs');
    try {
      const res = await ipc.bossFetchPublishedJobs({
        allow_navigation: true,
        sync_performance: true,
      });
      const { jobs: list, ...meta } = res;
      onPublishedJobsChange(list || [], meta);
      if (res.performance_sync) {
        onPerformanceSyncChange(res.performance_sync);
      }
      if (res.ok && res.total_count > 0) {
        const perfHint = res.performance_sync?.synced ? '（含昨日业绩已同步）' : '';
        onNotify(`已拉取 ${res.total_count} 个 BOSS 已发布岗位${perfHint}`, 'info');
      } else {
        onNotify(res.message || '暂未读取到已发布岗位', res.ok ? 'warn' : 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSyncYesterdayPerformance = async (force = true) => {
    setBusyAction('perf_sync');
    try {
      const res = await ipc.bossSyncYesterdayPerformance({
        force,
        collect_per_job: true,
        allow_navigation: true,
      });
      onPerformanceSyncChange(res);
      onNotify(
        res.message || (res.synced ? '昨日业绩已同步至云端' : '昨日业绩暂未采集完成'),
        res.synced ? 'info' : res.ok ? 'warn' : 'error',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleSelfCheck = async () => {
    setBusyAction('check');
    try {
      const result = await ipc.systemSelfCheck({
        include_screenshot: true,
        fetch_jobs: true,
        sync_performance: true,
        verify_display_switch: false,
        check_updates: true,
        auto_download_update: true,
      });
      setSelfCheck(result);
      if (Array.isArray(result.published_jobs)) {
        onPublishedJobsChange(
          result.published_jobs,
          result.published_jobs_meta ?? null,
        );
      }
      if (result.performance_sync) {
        onPerformanceSyncChange(result.performance_sync);
      }
      const hasFail = result.items.some((item) => item.status === 'fail');
      if (result.update_check?.ready_to_restart) {
        onNotify(
          `发现并已自动校验新版本 v${result.update_check.latest_version}，点击自检明细中的「立即重启并更新」即可升级`,
          'info',
        );
      } else {
        onNotify(
          result.ok && !hasFail
            ? '一键自检全部通过（含 BOSS 岗位、副屏就绪检测与版本更新检测）'
            : '自检发现待处理项，请按下方操作按钮一键修复',
          result.ok && !hasFail ? 'info' : 'warn',
        );
      }
    } catch (err) {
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
    onNotify('正在检测并启用 Parsec VDD 虚拟副屏（若弹出 UAC 请允许管理员授权）...', 'info');
    try {
      const installRes = await ipc.displayInstallVirtualDisplay({ verify_after: false });
      if (!installRes.ok) {
        onNotify(installRes.message || '虚拟副屏安装或启用失败', 'error');
      } else if (installRes.secondary_display_ready || installRes.secondary_display_available) {
        onNotify(
          installRes.message || '虚拟副屏已启用并检测就绪（不会自动切屏，可随时手动切副屏）',
          'info',
        );
      } else {
        onNotify(
          installRes.message || '虚拟副屏已启用，正在复检副屏状态',
          'warn',
        );
      }
      // Re-run self-check in read-only detection mode (never auto-moves BOSS window)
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

  const resolveEffectiveJobId = (allowActiveFallback = false): string | null => {
    if (isGuestOnline) {
      onNotify(
        '当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限',
        'warn',
      );
      return null;
    }
    if (isPlatformOnline) {
      const targetCloudJobId = activeMapping?.job_id ?? null;
      if (targetCloudJobId !== null) {
        return `cloud:${targetCloudJobId}`;
      }
      if (allowActiveFallback && runStatus.active_job_id) {
        return runStatus.active_job_id;
      }
      onNotify(
        '请先在上方「BOSS 岗位 ⇄ 云端映射库」中为 BOSS 岗位选择云端企业与统一岗位',
        'warn',
      );
      return null;
    }
    if (isOfflineMode) {
      const jobId = selectedJobId || jobs[0]?.id || (allowActiveFallback ? runStatus.active_job_id || '' : '');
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

  const handleStart = async () => {
    const jobId = resolveEffectiveJobId(false);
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
        auto_reply_enabled: autoReplyEnabled,
      });
      onRunStatusChange(
        normalizeRunStatus(
          next as unknown as Partial<RunStatusResult> & Record<string, unknown>,
          runStatus,
        ),
      );
      onNotify(
        next.active_wordbook
          ? `托管任务已启动（已加载${next.active_wordbook.display_label}${autoReplyEnabled ? ' · 已联动自动回复' : ''}）`
          : (next.phase === 'idle' && next.target_count === 0 ? '当前轮转岗位均无剩余招呼额度' : '托管任务已启动'),
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleForceStartFromCurrentResume = async () => {
    const jobId = resolveEffectiveJobId(true);
    if (!jobId) return;

    setBusyAction('force_start');
    try {
      const conflicts = await ipc.checkLegacyConflicts();
      if (conflicts.length > 0) {
        onNotify(`检测到旧版进程冲突（${conflicts.join(', ')}），已阻止启动`, 'error');
        return;
      }
      const next = await ipc.runForceStartFromCurrentResume({
        job_id: jobId,
        boss_published_title: activeMapping?.boss_published_title || undefined,
        allow_auto_align_mapping: true,
        auto_reply_enabled: autoReplyEnabled,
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
          rawNext.message || '当前仅检测到 1 块主显示器，请先安装/启用虚拟副屏',
          'warn',
        );
      } else {
        // Auto-link primary top floating HUD bar when switching to/from secondary display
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

  const renderSelfCheckAction = (item: SelfCheckItem) => {
    if (!item.action) return null;
    if (item.action === 'install_virtual_display') {
      return (
        <button
          type="button"
          className="btn btn-primary btn-xs selfcheck-action-btn"
          disabled={busyAction !== null}
          onClick={() => void handleInstallVirtualDisplay()}
        >
          <MonitorUp size={11} className={busyAction === 'vdd_install' ? 'spin' : ''} />
          {busyAction === 'vdd_install' ? '安装启用中...' : '安装/启用虚拟副屏'}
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
          disabled={busyAction !== null}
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
          disabled={busyAction !== null}
          onClick={() => void handleSelfCheck()}
        >
          <RefreshCw size={11} />
          重试检测更新
        </button>
      );
    }
    return null;
  };

  return (
    <div className="tab-stack">
      {/* BOSS Client Status & One-Click Self-Check Card */}
      <section className="card">
        <div className="card-row">
          <div>
            <div className="card-label">BOSS 客户端与环境自检</div>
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
              onClick={() => void handleWakeBoss()}
            >
              <ExternalLink size={12} />
              唤起
            </button>
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={busyAction !== null}
              title={busyAction === 'check' ? '正在自检与同步岗位（最多 2 分钟）...' : '执行一键环境自检与开放中岗位同步'}
              onClick={() => void handleSelfCheck()}
            >
              <RefreshCw size={12} className={busyAction === 'check' ? 'spin' : ''} />
              {busyAction === 'check' ? '自检与同步中...' : '一键自检'}
            </button>
          </div>
        </div>

        {(busyAction === 'check' ||
          busyAction === 'fetch_jobs' ||
          busyAction === 'perf_sync' ||
          busyAction === 'vdd_install') && (
          <div className="selfcheck-progress-hint" role="status" aria-live="polite">
            <RefreshCw size={12} className="spin" />
            <span>
              {busyAction === 'check'
                ? '正在自检与同步岗位（最多 2 分钟）...'
                : busyAction === 'fetch_jobs'
                  ? '正在拉取 BOSS 开放中岗位（最多 2 分钟）...'
                  : busyAction === 'perf_sync'
                    ? '正在采集昨日业绩（最多 2 分钟）...'
                    : '正在安装并检测虚拟副屏（最多 2 分钟）...'}
            </span>
          </div>
        )}

        {selfCheck && (
          <div className="selfcheck-list" aria-label="一键自检明细">
            {selfCheck.items.map((item) => {
              const isPass = item.status === 'pass' || item.status === 'ok';
              return (
                <div
                  key={item.key}
                  className={`selfcheck-row selfcheck-row--${isPass ? 'pass' : item.status}`}
                >
                  <div className="selfcheck-row__top">
                    <span className="selfcheck-row__title">
                      {isPass && <CheckCircle2 size={13} className="text-ok" />}
                      {item.status === 'warn' && <AlertTriangle size={13} className="text-warn" />}
                      {item.status === 'fail' && <XCircle size={13} className="text-err" />}
                      <span className="selfcheck-label">{item.label}</span>
                    </span>
                    <span
                      className={`status-chip status-chip--${isPass ? 'pass' : item.status}`}
                    >
                      {isPass ? '通过' : item.status === 'warn' ? '待确认' : '未通过'}
                    </span>
                  </div>
                  <div className="selfcheck-row__detail">{item.detail}</div>
                  {item.action && (
                    <div className="selfcheck-row__actions">
                      {renderSelfCheckAction(item)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Real-Time BOSS Published Jobs <-> Cloud Mapping Library (Single Control Center) */}
      {isPlatformOnline && !isGuestOnline && (
        <BossJobMappingPanel
          platformStatus={platformStatus}
          catalog={selectorCatalog}
          publishedJobs={publishedJobs}
          publishedJobsMeta={publishedJobsMeta}
          performanceSync={performanceSync}
          performanceSyncing={busyAction === 'perf_sync'}
          isHostingRunning={isRunning || isPaused}
          onFetchPublishedJobs={handleFetchPublishedJobs}
          onSyncPerformance={handleSyncYesterdayPerformance}
          onWakeBoss={handleWakeBoss}
          onRefreshCatalog={onRefreshSelectorCatalog}
          onMappingConfirmed={onMappingConfirmed}
          onNotify={onNotify}
        />
      )}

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
                    : '云端实时词库（已就绪）'}
                </div>
                <div className="wordbook-live-banner__sub">
                  当前映射：{activeMapping.boss_published_title}
                  {activeWordbook?.is_personal_override
                    ? ' · 优先个人草稿词库'
                    : activeWordbook
                      ? ` · 正式版 v${activeWordbook.published_version}`
                      : ' · 个人草稿优先于正式版'}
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
                <div className="wordbook-live-banner__title">尚未选定当前映射岗位</div>
                <div className="wordbook-live-banner__sub">
                  在上方选择任意 BOSS 岗位对应的云端企业与岗位后，将立即生效并同步加载最新云端词库。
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

      {/* Hosting Target & Run Controls */}
      <section className="card">
        {isPlatformOnline && activeMapping && (
          <div className="cloud-active-job-summary">
            <span className="field-label">当前打招呼目标</span>
            <div className="cloud-active-job-summary__val">
              {activeMapping.boss_published_title}
            </div>
          </div>
        )}

        <div className="field-row">
          {!isPlatformOnline && <GreetingQuotaField
            key={JSON.stringify([platformStatus.base_url, platformStatus.user?.id, platformStatus.user?.username, platformStatus.offline_mode, quotaJobId, quotaJobTitle])}
            jobId={isGuestOnline ? '' : quotaJobId}
            jobTitle={quotaJobTitle}
            onNotify={onNotify}
          />}
          <div className="field-group flex-1">
            <div className="field-label">当前阶段</div>
            <div className="phase-pill" title={runStatus.current_step}>
              <Activity size={12} />
              <span>{runStatus.current_step || '待机中'}</span>
            </div>
          </div>
        </div>

        <div className="auto-reply-toggle-row">
          <label className="auto-reply-toggle-label">
            <input
              type="checkbox"
              checked={autoReplyEnabled}
              disabled={isRunning}
              onChange={(e) => setAutoReplyEnabled(e.target.checked)}
            />
            <span>同步启用自动回复（检测到未读消息及时穿插回复）</span>
          </label>
          <span className="badge badge--neutral">{autoReplyEnabled ? '联动开启' : '仅打招呼'}</span>
        </div>

        <div className="control-grid">
          {!isRunning && !isPaused ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={busyAction !== null || isGuestOnline}
              onClick={() => void handleStart()}
            >
              <Play size={14} />
              开始托管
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
            disabled={switchDisplayDisabled}
            onClick={() => void handleSwitchDisplay()}
            title={
              !isOnSecondaryDisplay && secondaryDisplayAvailable === false
                ? '未检测到副屏，请点击下方「安装/启用虚拟副屏」或连接物理副屏'
                : isOnSecondaryDisplay
                  ? '将 BOSS 窗口拉回主屏并收起悬浮条'
                  : '将 BOSS 窗口切换至副屏，同时在主屏顶部展开悬浮看板条'
            }
          >
            <Monitor size={13} />
            {isOnSecondaryDisplay ? '拉回主屏' : '切到副屏'}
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

        {!isOnSecondaryDisplay && secondaryDisplayAvailable === false && (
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
            </div>
          )}
        </section>
      )}

      {/* Rich Hosting Run Dashboard */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">今日托管运行看板</div>
          <span className="badge badge--neutral">
            <Clock size={10} /> {isRunning || isPaused ? `运行 ${elapsedLabel}` : '待机'}
          </span>
        </div>

        {/* Efficiency & Live Status Bar */}
        <div className="dashboard-meta-strip">
          <span className="dashboard-meta-chip" title={runStatus.active_job_title || '未选定岗位'}>
            岗位：{runStatus.active_job_title || activeMapping?.boss_published_title || '待选定'}
          </span>
          <span className="dashboard-meta-chip">
            词库：{activeWordbook ? `v${activeWordbook.published_version}` : '待同步'}
          </span>
          <span className="dashboard-meta-chip dashboard-meta-chip--stage" title={runStatus.current_step}>
            环节：{runStatus.current_step || '待机中'}
          </span>
        </div>

        {/* 7-Metric Hosting Grid */}
        <div className="stats-grid stats-grid--rich">
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.viewed}</span>
            <span className="stat-lbl">已查看</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.judged}</span>
            <span className="stat-lbl">已判断</span>
          </div>
          <div className="stat-tile stat-tile--accent">
            <span className="stat-val">{runStatus.stats.greeted}</span>
            <span className="stat-lbl">已招呼</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.skipped ?? 0}</span>
            <span className="stat-lbl">已跳过</span>
          </div>
          <div className="stat-tile stat-tile--warn">
            <span className="stat-val">{runStatus.stats.review ?? runStatus.stats.takeover}</span>
            <span className="stat-lbl">转人工</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{runStatus.stats.replied}</span>
            <span className="stat-lbl">已回复</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{takeoverCount}</span>
            <span className="stat-lbl">待接管</span>
          </div>
        </div>

        {/* Recent 3 Candidate Decision Summaries */}
        <div className="recent-outcomes-box">
          <div className="recent-outcomes-head">
            <span className="recent-outcomes-title">最近候选人判断摘要</span>
            {onOpenGreetingRecords && (
              <button
                type="button"
                className="link-btn-xs"
                onClick={onOpenGreetingRecords}
              >
                全部招呼记录
                <ChevronRight size={11} />
              </button>
            )}
          </div>
          {runStatus.recent_outcomes && runStatus.recent_outcomes.length > 0 ? (
            <div className="recent-outcomes-list">
              {runStatus.recent_outcomes.slice(0, 3).map((rec) => (
                <div key={rec.id} className="recent-outcome-row">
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
                  <span className="recent-outcome-alias">{(outcomeNames?.scope === outcomeScope && outcomeNames.names[rec.id]) || rec.candidate_alias}</span>
                  <span className="recent-outcome-reason" title={rec.reason_zh}>
                    {rec.reason_zh}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <div className="empty-hint">开始托管后，此处实时展示最近 3 位候选人的判定与原因。</div>
          )}
        </div>
      </section>

      {/* Live Phase Log Stream */}
      <section className="card card-grow">
        <div className="card-row log-panel-header">
          <div className="card-header-mini">
            实时阶段日志{logs.length > 0 ? ` (${logs.length})` : ''}
          </div>
          <div className="log-actions">
            <button
              type="button"
              className={`btn btn-secondary btn-xs ${logsCopied ? 'btn-copied' : ''}`}
              disabled={logs.length === 0 && !logsCopied}
              title="将脱敏后的完整运行日志复制到系统剪贴板"
              onClick={() => void handleCopyLogs()}
            >
              {logsCopied ? <Check size={11} /> : <Copy size={11} />}
              {logsCopied ? '已复制' : '复制日志'}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={exportingLogs}
              title="导出严格脱敏的 UTF-8 .log 日志文件到桌面或日志目录"
              onClick={() => void handleExportLogs()}
            >
              <Download size={11} className={exportingLogs ? 'spin' : ''} />
              {exportingLogs ? '导出中...' : '导出日志'}
            </button>
          </div>
        </div>
        {lastExportPath && (
          <div className="log-export-banner" title={lastExportPath}>
            <span>已导出至：{lastExportPath}</span>
          </div>
        )}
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
