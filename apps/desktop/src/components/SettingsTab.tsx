import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowUpCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  Cloud,
  Copy,
  Database,
  Download,
  FileText,
  FileUp,
  ExternalLink,
  MessageSquareWarning,
  MonitorUp,
  RefreshCw,
  RotateCcw,
  Save,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wifi,
} from 'lucide-react';
import type {
  AppConfigResult,
  HostInfo,
  LogEntry,
  PlatformStatusResult,
  UpdateCheckResult,
} from '../types/ipc';
import { DEFAULT_PLATFORM_BASE_URL, ipc } from '../lib/ipc';
import { copyTextToClipboard, formatLogEntriesForCopy } from '../lib/logTools';
import { buildPlatformHomeUrl } from '../lib/authLinks';
import { CollapsibleCard } from './CollapsibleCard';
import { PlatformStatusBar } from './PlatformAuthGate';
import { FocusSafeInput } from './FocusSafeField';

interface SettingsTabProps {
  config: AppConfigResult;
  logs: LogEntry[];
  platformStatus: PlatformStatusResult;
  hostInfo: HostInfo | null;
  updateState: UpdateCheckResult | null;
  errorReportsPending: number;
  onConfigUpdated: (next: AppConfigResult) => void;
  onPlatformStatusUpdated: (next: PlatformStatusResult) => void;
  onUpdateStateChange: (next: UpdateCheckResult | null) => void;
  onErrorPendingChange: (count: number) => void;
  onOpenAuthGate: () => void;
  onRefreshPermissions: () => Promise<PlatformStatusResult>;
  onLogout: () => void;
  onResetTour?: () => void;
  onOpenErrorReport: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

const DEEPSEEK_BASE_URL = 'https://api.deepseek.com/v1';
const DEEPSEEK_MODEL = 'deepseek-flash';

export function SettingsTab({
  config,
  logs,
  platformStatus,
  hostInfo,
  updateState,
  errorReportsPending,
  onConfigUpdated,
  onPlatformStatusUpdated,
  onUpdateStateChange,
  onErrorPendingChange,
  onOpenAuthGate,
  onRefreshPermissions,
  onLogout,
  onResetTour,
  onOpenErrorReport,
  onNotify,
}: SettingsTabProps): React.JSX.Element {
  // Advanced technical parameters remain collapsed by default for regular recruiters.
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);

  const defaultPlatformUrl = (
    platformStatus.default_base_url || DEFAULT_PLATFORM_BASE_URL
  ).replace(/\/+$/, '');
  const [platformBaseUrl, setPlatformBaseUrl] = useState<string>(
    platformStatus.base_url || defaultPlatformUrl,
  );

  const [preset, setPreset] = useState<'deepseek' | 'openai' | 'custom'>(
    config.llm.provider_preset,
  );
  const [llmBaseUrl, setLlmBaseUrl] = useState(config.llm.base_url);
  const [llmModel, setLlmModel] = useState(config.llm.model);
  const [llmApiKeyInput, setLlmApiKeyInput] = useState('');

  const [ragBaseUrl, setRagBaseUrl] = useState(config.rag.base_url);
  const [ragUsername, setRagUsername] = useState(config.rag.username);
  const [ragApiKeyInput, setRagApiKeyInput] = useState('');

  const [humanMouse, setHumanMouse] = useState(config.behavior.human_mouse_trajectory);
  const [inputAvoid, setInputAvoid] = useState(config.behavior.user_input_avoidance);
  const [exitWithBoss, setExitWithBoss] = useState(config.behavior.exit_with_boss ?? true);
  useEffect(() => setExitWithBoss(config.behavior.exit_with_boss ?? true), [config.behavior.exit_with_boss]);
  const [bossWindowLostCheck, setBossWindowLostCheck] = useState(
    config.behavior.boss_window_lost_check_enabled ?? true,
  );
  const [autoStartTray, setAutoStartTray] = useState(config.behavior.auto_start_tray);
  const [checkBetaUpdates, setCheckBetaUpdates] = useState(
    Boolean(config.behavior.check_beta_updates),
  );

  const [busy, setBusy] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const appVersion = hostInfo?.app_version ?? '1.6.80';
  const releaseChannel: 'stable' | 'beta' =
    hostInfo?.release_channel === 'beta' || appVersion.includes('-beta') ? 'beta' : 'stable';

  useEffect(() => {
    setPreset(config.llm.provider_preset);
    setLlmBaseUrl(config.llm.base_url);
    setLlmModel(config.llm.model);
    setRagBaseUrl(config.rag.base_url);
    setRagUsername(config.rag.username);
    setHumanMouse(config.behavior.human_mouse_trajectory);
    setInputAvoid(config.behavior.user_input_avoidance);
    setBossWindowLostCheck(config.behavior.boss_window_lost_check_enabled ?? true);
    setAutoStartTray(config.behavior.auto_start_tray);
    setCheckBetaUpdates(Boolean(config.behavior.check_beta_updates));
  }, [config]);

  useEffect(() => {
    setPlatformBaseUrl(platformStatus.base_url || defaultPlatformUrl);
  }, [platformStatus.base_url, defaultPlatformUrl]);

  const isPlatformOnline = Boolean(platformStatus.authenticated && !platformStatus.offline_mode);
  const cloudRagReady = Boolean(
    isPlatformOnline &&
      (platformStatus.cloud_rag_ready ??
        (platformStatus.rag_profile ? platformStatus.rag_profile.configured : true)),
  );
  const cloudAiReady = Boolean(isPlatformOnline && platformStatus.cloud_ai_ready);
  const bothCloudReady = cloudRagReady && cloudAiReady;
  const aiKeyMasked =
    platformStatus.ai_profile?.key_masked || platformStatus.ai_profile?.masked_key || '';
  const platformUrlChanged =
    platformBaseUrl.trim() !== '' &&
    platformBaseUrl.trim().replace(/\/+$/, '') !==
      (platformStatus.base_url || '').trim().replace(/\/+$/, '');

  const applyDeepSeekPreset = () => {
    setPreset('deepseek');
    setLlmBaseUrl(DEEPSEEK_BASE_URL);
    setLlmModel(DEEPSEEK_MODEL);
  };

  const handleSaveBehavior = async () => {
    setBusy('save_behavior');
    try {
      const saved = await ipc.configSave({
        behavior: {
          human_mouse_trajectory: humanMouse,
          user_input_avoidance: inputAvoid,
          boss_window_lost_check_enabled: bossWindowLostCheck,
          auto_start_tray: autoStartTray,
          check_beta_updates: checkBetaUpdates,
        },
      });
      onConfigUpdated(saved);
      onNotify('常规设置已保存', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const toggleExitWithBoss = async (checked: boolean) => {
    setBusy('save_window_lost_toggle');
    setExitWithBoss(checked);
    try {
      const saved = await ipc.configSave({ behavior: { exit_with_boss: checked } });
      onConfigUpdated(saved);
    } catch (err) {
      setExitWithBoss(!checked);
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleToggleBossWindowLostCheck = async (checked: boolean) => {
    setBossWindowLostCheck(checked);
    setBusy('save_window_lost_toggle');
    try {
      const saved = await ipc.configSave({
        behavior: {
          human_mouse_trajectory: humanMouse,
          user_input_avoidance: inputAvoid,
          boss_window_lost_check_enabled: checked,
          auto_start_tray: autoStartTray,
          check_beta_updates: checkBetaUpdates,
        },
      });
      onConfigUpdated(saved);
      onNotify(
        checked
          ? '已开启「BOSS 窗口丢失判断」（窗口关闭或不可见时将自动暂停并提醒）'
          : '已关闭「BOSS 窗口丢失判断」（不再检测与提醒窗口丢失；人机验证与登录失效保护仍生效）',
        'info',
      );
    } catch (err) {
      setBossWindowLostCheck(!checked);
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleSavePlatformUrl = async () => {
    const trimmed = platformBaseUrl.trim();
    if (!trimmed) {
      onNotify('请先填写有效的云端一体化平台地址', 'warn');
      return;
    }
    setBusy('save_platform');
    try {
      const needsRebind = Boolean(platformStatus.authenticated && platformUrlChanged);
      const next = await ipc.platformStatus({
        base_url: trimmed,
        ...(needsRebind ? { rebind: true } : {}),
      });
      onPlatformStatusUpdated(next);
      if (needsRebind) {
        onNotify('自定义平台地址已更新，请重新登录以同步新平台的默认知识库与智能服务配置', 'info');
        onOpenAuthGate();
      } else {
        onNotify('自定义平台地址已加密保存', 'info');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleSaveAdvanced = async () => {
    setBusy('save_advanced');
    try {
      const saved = await ipc.configSave({
        llm: {
          provider_preset: preset,
          base_url: llmBaseUrl.trim(),
          model: llmModel.trim(),
          ...(llmApiKeyInput.trim() ? { api_key: llmApiKeyInput.trim() } : {}),
        },
        rag: {
          base_url: ragBaseUrl.trim(),
          username: ragUsername.trim(),
          ...(ragApiKeyInput.trim() ? { api_key: ragApiKeyInput.trim() } : {}),
        },
        behavior: {
          human_mouse_trajectory: humanMouse,
          user_input_avoidance: inputAvoid,
          boss_window_lost_check_enabled: bossWindowLostCheck,
          auto_start_tray: autoStartTray,
          check_beta_updates: checkBetaUpdates,
        },
      });
      onConfigUpdated(saved);
      setLlmApiKeyInput('');
      setRagApiKeyInput('');

      const trimmedPlatform = platformBaseUrl.trim();
      if (trimmedPlatform && !platformStatus.authenticated && platformUrlChanged) {
        const nextPlatform = await ipc.platformStatus({ base_url: trimmedPlatform });
        onPlatformStatusUpdated(nextPlatform);
      }

      onNotify(
        isPlatformOnline
          ? '高级配置已在本机加密保存（在线期间仍优先使用平台默认配置）'
          : '高级设置已在本机加密保存',
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleRefreshPlatformDefaults = async () => {
    setBusy('refresh_platform');
    try {
      const next = await ipc.platformStatus({ refresh: true });
      onPlatformStatusUpdated(next);
      const refreshedCfg = await ipc.configGet();
      onConfigUpdated(refreshedCfg);
      if (next.refresh_error) {
        onNotify(`平台状态刷新告警：${next.refresh_error}`, 'warn');
      } else {
        onNotify('已同步云端知识库与智能分析状态', 'info');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleQuickCloudCheck = async () => {
    setBusy('quick_check');
    try {
      const [ragRes, llmRes] = await Promise.all([ipc.configTestRag(), ipc.configTestLlm()]);
      if (ragRes.ok && llmRes.ok) {
        onNotify(
          `平台默认云端知识库与智能分析服务连通正常（知识库 ${ragRes.latency_ms}ms · 智能分析 ${llmRes.latency_ms}ms）`,
          'info',
        );
      } else if (ragRes.ok && !llmRes.ok) {
        onNotify(`云端知识库正常，智能分析异常：${llmRes.message}`, 'warn');
      } else if (!ragRes.ok && llmRes.ok) {
        onNotify(`智能分析正常，云端知识库异常：${ragRes.message}`, 'warn');
      } else {
        onNotify(`连通检测未通过：${ragRes.message}；${llmRes.message}`, 'warn');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleTestLlm = async () => {
    setBusy('test_llm');
    try {
      const res = await ipc.configTestLlm();
      onNotify(`${res.message}（${res.latency_ms}ms）`, res.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleTestRag = async () => {
    setBusy('test_rag');
    try {
      const res = await ipc.configTestRag();
      onNotify(`${res.message}（${res.latency_ms}ms）`, res.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleImportRagJson = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy('import_rag');
    try {
      const text = await file.text();
      const res = await ipc.configImportRagFile(file.name, text);
      if (res.config) {
        onConfigUpdated(res.config);
      } else {
        const refreshed = await ipc.configGet();
        onConfigUpdated(refreshed);
      }
      onNotify(res.message || '已导入配置文件并加密保存', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
      e.target.value = '';
    }
  };

  const [logsCopied, setLogsCopied] = useState<boolean>(false);
  const [lastLogExportPath, setLastLogExportPath] = useState<string>('');

  const handleCopyLogs = async () => {
    setBusy('copy_logs');
    try {
      const result = await ipc.logsCopyText(500).catch((error) => {
        if (logs.length === 0) throw error;
        return null;
      });
      const fallbackLogs = logs.slice(-500);
      const text = result?.text || formatLogEntriesForCopy(fallbackLogs);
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
      onNotify(`已复制 ${result?.text ? result.count : fallbackLogs.length} 条运行日志到剪贴板`, 'info');
    } catch (err) {
      onNotify(`复制日志失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleExportLogs = async () => {
    setBusy('export_logs');
    try {
      const res = await ipc.logsExport({ limit: 500, prefer_desktop: true });
      const savedPath = res.output_path || res.path;
      setLastLogExportPath(savedPath);
      onNotify(`已导出 ${res.line_count} 条运行日志：${savedPath}`, 'info');
    } catch (err) {
      onNotify(`导出日志失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleExportDiagnostics = async () => {
    setBusy('diag');
    try {
      const res = await ipc.diagnosticsExport();
      onNotify(
        `已导出脱敏诊断包（已脱敏 ${res.redacted_items} 项）：${res.output_path}`,
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleToggleBetaUpdates = async (checked: boolean) => {
    setCheckBetaUpdates(checked);
    setBusy('save_beta_toggle');
    try {
      const saved = await ipc.configSave({
        behavior: {
          human_mouse_trajectory: humanMouse,
          user_input_avoidance: inputAvoid,
          boss_window_lost_check_enabled: bossWindowLostCheck,
          auto_start_tray: autoStartTray,
          check_beta_updates: checked,
        },
      });
      onConfigUpdated(saved);
      onNotify(
        checked
          ? '已开启「检测 Beta 版本更新」（下次自检或手动检查将包含测试版通道）'
          : '已关闭「检测 Beta 版本更新」（仅检测正式版稳定通道）',
        'info',
      );
    } catch (err) {
      setCheckBetaUpdates(!checked);
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleCheckUpdate = async () => {
    setBusy('check_update');
    try {
      const res = await ipc.updaterCheck({
        check_beta_updates: checkBetaUpdates,
        auto_download: false,
      });
      onUpdateStateChange(res);
      if (res.ok && res.has_update) await ipc.showUpdateWindow();
      else onNotify(res.message, res.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleDownloadUpdate = async (useAlternate = false) => {
    setBusy('download_update');
    try {
      const res = await ipc.updaterDownload(updateState ?? undefined, useAlternate);
      if (res.ok) onUpdateStateChange(res);
      onNotify(res.message, res.ok ? 'info' : 'error');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleApplyUpdate = async () => {
    setBusy('apply_update');
    try {
      const res = await ipc.updaterApply({ launch: true });
      if (res.ok) {
        onNotify(res.message || '正在启动热更新并重启应用...', 'info');
        if (res.restart_required) {
          window.setTimeout(() => {
            void ipc.safeExit();
          }, 450);
        }
      } else {
        onNotify(res.message || '应用更新失败', 'error');
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleFlushErrorQueue = async () => {
    setBusy('flush_errors');
    try {
      const res = await ipc.errorReportFlush();
      onErrorPendingChange(res.remaining);
      onNotify(res.message, res.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleFlushPlatformRetryQueue = async () => {
    setBusy('flush_platform_queue');
    try {
      const res = await ipc.platformRetryQueueFlush();
      const refreshed = await ipc.platformStatus();
      onPlatformStatusUpdated(refreshed);
      onNotify(
        res.message || `已尝试补传离线遥测队列，剩余 ${res.remaining ?? res.pending_queue_size ?? 0} 条`,
        res.ok ? 'info' : 'warn',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleInstallVddFromSettings = async () => {
    setBusy('vdd_install');
    onNotify('正在检测并启用虚拟副屏（不会自动切屏）...', 'info');
    try {
      const res = await ipc.displayInstallVirtualDisplay({ verify_after: false });
      onNotify(res.message || (res.ok ? '虚拟副屏已就绪' : '虚拟副屏安装或启用未完成'), res.ok ? 'info' : 'warn');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleOpenPlatform = async () => {
    try {
      await ipc.openExternalUrl(buildPlatformHomeUrl(platformStatus.base_url, defaultPlatformUrl));
    } catch {
      onNotify('无法打开网页平台，请检查默认浏览器或平台地址。', 'warn');
    }
  };

  return (
    <div className="tab-stack settings-stack">
      <CollapsibleCard
        title="平台账号"
        icon={<Cloud size={15} className="text-brand" />}
        defaultOpen={false}
        className="settings-account"
        ariaLabel="平台账号"
        testId="settings-account-card"
      >
        <div className="card-body-toolbar">
          <span
            className={`collapsible-card__summary collapsible-card__summary--${
              isPlatformOnline ? 'ok' : 'neutral'
            }`}
          >
            {isPlatformOnline
              ? platformStatus.user?.display_name || '已登录'
              : platformStatus.offline_mode
                ? '离线模式'
                : '未登录'}
          </span>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => void handleOpenPlatform()}
          >
            <ExternalLink size={12} />
            打开网页平台
          </button>
        </div>
        <PlatformStatusBar
          status={platformStatus}
          onOpenAuthGate={onOpenAuthGate}
          onRefreshPermissions={onRefreshPermissions}
          onLogout={onLogout}
        />
      </CollapsibleCard>

      <CollapsibleCard
        title="云端知识库与智能分析"
        icon={isPlatformOnline ? <Cloud size={15} className="text-brand" /> : <Database size={15} className="text-brand" />}
        defaultOpen={false}
        className={`settings-cloud-card ${
          bothCloudReady
            ? 'settings-cloud-card--ready'
            : cloudRagReady || config.configured
              ? 'settings-cloud-card--partial'
              : 'settings-cloud-card--pending'
        }`}
        ariaLabel="云端知识库与智能分析默认状态"
        testId="settings-cloud-card"
      >
        <div className="card-body-toolbar">
          <span
            className={`collapsible-card__summary collapsible-card__summary--${
              bothCloudReady ? 'ok' : cloudRagReady || config.configured ? 'brand' : 'neutral'
            }`}
          >
            {bothCloudReady ? '全部就绪' : cloudRagReady || config.configured ? '部分就绪' : '待配置'}
          </span>
        </div>
        <div className="settings-status-list">
          <div className="settings-status-row">
            <span className="settings-status-row__label">
              <Database size={12} />
              云端知识库
            </span>
            {cloudRagReady ? (
              <span className="cloud-pill cloud-pill--ok">
                <CheckCircle2 size={11} />
                平台默认就绪
              </span>
            ) : config.rag.api_key_set ? (
              <span className="cloud-pill cloud-pill--brand">本机配置已就绪</span>
            ) : (
              <span className="cloud-pill cloud-pill--muted">登录后自动就绪</span>
            )}
          </div>

          <div className="settings-status-row">
            <span className="settings-status-row__label">
              <Sparkles size={12} />
              智能分析引擎
            </span>
            {cloudAiReady ? (
              <span
                className="cloud-pill cloud-pill--ok"
                title={aiKeyMasked ? `平台已自动匹配：${aiKeyMasked}` : '平台默认智能分析服务已就绪'}
              >
                <CheckCircle2 size={11} />
                平台默认就绪{aiKeyMasked ? ` (${aiKeyMasked})` : ''}
              </span>
            ) : config.llm.api_key_set ? (
              <span className="cloud-pill cloud-pill--brand">
                本机备用 ({config.llm.api_key_masked || '已配置'})
              </span>
            ) : (
              <span className="cloud-pill cloud-pill--muted">
                {isPlatformOnline ? '待平台绑定' : '登录后自动匹配'}
              </span>
            )}
          </div>
        </div>

        {isPlatformOnline && (
          <div className="settings-cloud-card__actions">
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={busy !== null}
            onClick={() => void handleRefreshPlatformDefaults()}
          >
            <RefreshCw size={11} className={busy === 'refresh_platform' ? 'spin' : ''} />
            刷新平台配置
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={busy !== null}
            onClick={() => void handleQuickCloudCheck()}
          >
            <Wifi size={11} />
            {busy === 'quick_check' ? '检测中...' : '一键连通检测'}
          </button>
          </div>
        )}
      </CollapsibleCard>

      {/* Safety & Interaction Toggles (Daily Recruiter Settings) */}
      <CollapsibleCard
        title="操作安全与输入避让"
        icon={<ShieldCheck size={15} className="text-brand" />}
        defaultOpen={false}
        testId="settings-safety-card"
      >
        <div className="switch-grid">
          <label className="switch-row switch-row--toggle">
            <span className="switch-label">拟人鼠标轨迹平滑</span>
            <input
              type="checkbox"
              checked={humanMouse}
              onChange={(e) => setHumanMouse(e.target.checked)}
            />
          </label>
          <label className="switch-row switch-row--toggle">
            <span className="switch-label">用户输入避让（键鼠活动自动暂停）</span>
            <input
              type="checkbox"
              checked={inputAvoid}
              onChange={(e) => setInputAvoid(e.target.checked)}
            />
          </label>
          <label className="switch-row switch-row--toggle">
            <span className="switch-label-group">
              <span className="switch-label">BOSS 退出时同步退出托管平台</span>
              <span className="switch-sub-hint">确认 BOSS 进程退出后立即隐藏窗口，后台完成清理。最小化或收起到托盘时保持运行。</span>
            </span>
            <input type="checkbox" data-testid="exit-with-boss" checked={exitWithBoss}
              disabled={busy !== null} onChange={e => void toggleExitWithBoss(e.target.checked)} />
          </label>
          <label className="switch-row switch-row--toggle" data-testid="settings-window-lost-check-row">
            <span className="switch-label-group">
              <span className="switch-label">BOSS 窗口丢失判断</span>
              <span className="switch-sub-hint">
                开启后，检测到 BOSS 窗口关闭或不可见时会自动暂停并提醒；关闭后不再检测与提醒窗口丢失，也不会因此暂停（可用于测试后台运行）
              </span>
            </span>
            <input
              type="checkbox"
              data-testid="settings-window-lost-check-input"
              checked={bossWindowLostCheck}
              disabled={busy !== null}
              onChange={(e) => void handleToggleBossWindowLostCheck(e.target.checked)}
            />
          </label>
          <label className="switch-row switch-row--toggle">
            <span className="switch-label">开机静默驻留托盘</span>
            <input
              type="checkbox"
              checked={autoStartTray}
              onChange={(e) => setAutoStartTray(e.target.checked)}
            />
          </label>
        </div>

        <button
          type="button"
          className="btn btn-primary full-width"
          disabled={busy !== null}
          onClick={() => void handleSaveBehavior()}
        >
          <Save size={14} />
          {busy === 'save_behavior' ? '正在保存...' : '保存常规设置'}
        </button>
      </CollapsibleCard>

      {/* Collapsed-by-Default Advanced Settings Accordion */}
      <CollapsibleCard
        title="高级设置（一般无需修改）"
        icon={<SlidersHorizontal size={15} className="text-brand" />}
        open={advancedOpen}
        defaultOpen={false}
        onToggle={setAdvancedOpen}
        testId="settings-advanced-card"
      >
        <div id="settings-advanced-panel" className="advanced-body">
            {isPlatformOnline && (
              <div className="advanced-priority-note">
                <ShieldCheck size={13} />
                <span>
                  当前已登录云端平台，运行时将自动优先使用平台下发的默认云端知识库与智能分析配置；以下本机参数仅用于离线模式或自定义回退。
                </span>
              </div>
            )}

            {/* Custom Platform Base URL */}
            <div className="advanced-section">
              <div className="card-row">
                <div className="card-header-mini">自定义平台地址</div>
                <div className="btn-inline">
                  {platformBaseUrl.trim().replace(/\/+$/, '') !== defaultPlatformUrl && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      disabled={busy !== null}
                      onClick={() => setPlatformBaseUrl(defaultPlatformUrl)}
                    >
                      <RotateCcw size={11} />
                      恢复默认
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    disabled={busy !== null || !platformBaseUrl.trim()}
                    onClick={() => void handleSavePlatformUrl()}
                  >
                    <Save size={11} />
                    {platformStatus.authenticated && platformUrlChanged
                      ? '切换并重登'
                      : '保存地址'}
                  </button>
                </div>
              </div>
              <div className="field-group">
                <label className="field-label" htmlFor="platform-custom-url">
                  一体化平台服务器地址
                  {platformStatus.authenticated && (
                    <span className="masked-pill">
                      <CheckCircle2 size={11} />
                      已连接
                    </span>
                  )}
                </label>
                <FocusSafeInput
                  id="platform-custom-url"
                  type="url"
                  className="text-input"
                  placeholder={`默认 ${defaultPlatformUrl}`}
                  value={platformBaseUrl}
                  onChange={(e) => setPlatformBaseUrl(e.target.value)}
                />
                <span className="advanced-field-hint">
                  默认直连团队线上招聘一体化平台，一般无需修改；更改已登录地址后需重新登录。
                </span>
              </div>
            </div>

            {/* Cloud Knowledge Base Override & Credential Import */}
            <div className="advanced-section">
              <div className="card-row">
                <div className="card-header-mini">
                  云端岗位知识库
                  {cloudRagReady && (
                    <span className="advanced-inline-tag">平台优先</span>
                  )}
                </div>
                <div className="btn-inline">
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    disabled={busy !== null}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    <FileUp size={11} />
                    导入配置
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    disabled={busy !== null}
                    onClick={() => void handleTestRag()}
                  >
                    <Wifi size={11} />
                    连通测试
                  </button>
                </div>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".json,application/json"
                  style={{ display: 'none' }}
                  onChange={(e) => void handleImportRagJson(e)}
                />
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="rag-url">
                  服务地址
                </label>
                <FocusSafeInput
                  id="rag-url"
                  type="url"
                  className="text-input"
                  placeholder="https://rag.example.com"
                  value={ragBaseUrl}
                  onChange={(e) => setRagBaseUrl(e.target.value)}
                />
              </div>

              <div className="field-row">
                <div className="field-group flex-1">
                  <label className="field-label" htmlFor="rag-user">
                    账号标识
                  </label>
                  <FocusSafeInput
                    id="rag-user"
                    type="text"
                    className="text-input"
                    placeholder="输入团队账号标识"
                    value={ragUsername}
                    onChange={(e) => setRagUsername(e.target.value)}
                  />
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="rag-key">
                  访问密钥（本机加密）
                  {config.rag.api_key_set && (
                    <span className="masked-pill">
                      <CheckCircle2 size={11} />
                      {config.rag.api_key_masked || '已配置'}
                    </span>
                  )}
                </label>
                <FocusSafeInput
                  id="rag-key"
                  type="password"
                  autoComplete="off"
                  className="text-input"
                  placeholder={
                    config.rag.api_key_set
                      ? '留空保持已加密密钥，输入新值可覆盖'
                      : '请输入云端知识库密钥'
                  }
                  value={ragApiKeyInput}
                  onChange={(e) => setRagApiKeyInput(e.target.value)}
                />
              </div>
            </div>

            {/* Custom Analysis Model Config */}
            <div className="advanced-section">
              <div className="card-row">
                <div className="card-header-mini">
                  智能分析模型（自定义）
                  {cloudAiReady && (
                    <span className="advanced-inline-tag">平台优先</span>
                  )}
                </div>
                <div className="btn-inline">
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    onClick={applyDeepSeekPreset}
                  >
                    <Sparkles size={11} />
                    默认预设
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    disabled={busy !== null}
                    onClick={() => void handleTestLlm()}
                  >
                    <Wifi size={11} />
                    连通测试
                  </button>
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="llm-base-url">
                  服务地址
                </label>
                <FocusSafeInput
                  id="llm-base-url"
                  type="url"
                  className="text-input"
                  placeholder="https://api.deepseek.com/v1"
                  value={llmBaseUrl}
                  onChange={(e) => {
                    setLlmBaseUrl(e.target.value);
                    if (e.target.value !== DEEPSEEK_BASE_URL) {
                      setPreset('custom');
                    }
                  }}
                />
              </div>

              <div className="field-row">
                <div className="field-group flex-1">
                  <label className="field-label" htmlFor="llm-model">
                    模型名称
                  </label>
                  <FocusSafeInput
                    id="llm-model"
                    type="text"
                    className="text-input"
                    placeholder="deepseek-flash"
                    value={llmModel}
                    onChange={(e) => setLlmModel(e.target.value)}
                  />
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="llm-api-key">
                  自定义访问密钥（本机加密）
                  {config.llm.api_key_set && (
                    <span className="masked-pill">
                      <CheckCircle2 size={11} />
                      {config.llm.api_key_masked || '已配置'}
                    </span>
                  )}
                </label>
                <FocusSafeInput
                  id="llm-api-key"
                  type="password"
                  autoComplete="off"
                  className="text-input"
                  placeholder={
                    config.llm.api_key_set
                      ? '留空保持已加密密钥，输入新值可覆盖'
                      : '请输入自定义访问密钥'
                  }
                  value={llmApiKeyInput}
                  onChange={(e) => setLlmApiKeyInput(e.target.value)}
                />
              </div>
            </div>

            <button
              type="button"
              className="btn btn-primary full-width"
              disabled={busy !== null}
              onClick={() => void handleSaveAdvanced()}
            >
              <Save size={14} />
              {busy === 'save_advanced' ? '正在加密保存...' : '保存高级设置'}
            </button>
        </div>
      </CollapsibleCard>

      {/* Virtual Display & Offline Telemetry Retry Queue Card */}
      <CollapsibleCard
        title="虚拟副屏与离线队列"
        icon={<MonitorUp size={15} className="text-brand" />}
        defaultOpen={false}
        testId="settings-display-queue-card"
      >
        <div className="kv-list">
          <div className="kv-row">
            <span className="kv-label">虚拟副屏</span>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busy !== null}
              onClick={() => void handleInstallVddFromSettings()}
            >
              <MonitorUp size={11} />
              {busy === 'vdd_install' ? '检测启用中...' : '安装 / 检测虚拟副屏'}
            </button>
          </div>
          <div className="kv-row">
            <span className="kv-label">离线待补传队列</span>
            <div className="btn-inline">
              <span className="badge badge--neutral">
                积压 {platformStatus.pending_queue_size ?? 0} 条
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={busy !== null}
                onClick={() => void handleFlushPlatformRetryQueue()}
              >
                <Send size={11} />
                {busy === 'flush_platform_queue' ? '补传中...' : '立即补传'}
              </button>
            </div>
          </div>
        </div>
      </CollapsibleCard>

      {/* Diagnostics, Error Reporting & Dual-Channel Auto-Updater */}
      <CollapsibleCard
        title="版本更新"
        icon={<ArrowUpCircle size={15} className="text-brand" />}
        defaultOpen={false}
        testId="settings-updater-card"
      >
        <div className="card-body-toolbar">
          <span
            className={`collapsible-card__summary collapsible-card__summary--${
              releaseChannel === 'beta' ? 'brand' : 'ok'
            }`}
          >
            v{appVersion} · {releaseChannel === 'beta' ? '测试版' : '正式版'}
          </span>
        </div>
        <label className="switch-row switch-row--toggle">
          <span className="switch-label-group">
            <span className="switch-label">检测 Beta 版本更新</span>
            <span className="switch-sub-hint">
              默认不勾选（仅检测正式版）；勾选后「一键自检」与手动检测将包含 beta 测试通道
            </span>
          </span>
          <input
            type="checkbox"
            checked={checkBetaUpdates}
            disabled={busy !== null}
            onChange={(e) => void handleToggleBetaUpdates(e.target.checked)}
          />
        </label>

        {updateState && (
          <div
            className={`update-status-box ${
              updateState.ready_to_restart
                ? 'update-status-box--ready'
                : updateState.has_update
                  ? 'update-status-box--avail'
                  : updateState.ok === false
                    ? 'update-status-box--err'
                    : ''
            }`}
          >
            <div className="update-status-box__text">{updateState.message}</div>
            {updateState.progress &&
              (updateState.status === 'downloading' || updateState.status === 'verifying') && (
                <div className="update-progress-track" aria-label="更新下载进度">
                  <div
                    className="update-progress-fill"
                    style={{ width: `${Math.max(4, updateState.progress.percent)}%` }}
                  />
                </div>
              )}
            {updateState.ready_to_restart ? (
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={busy !== null}
                onClick={() => void handleApplyUpdate()}
              >
                <ArrowUpCircle size={12} />
                {busy === 'apply_update' ? '正在启动更新...' : '立即重启并应用更新'}
              </button>
            ) : updateState.has_update && !['downloading', 'verifying'].includes(updateState.status) ? (
              <div className="update-download-actions">
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={busy !== null}
                onClick={() => void handleDownloadUpdate()}
              >
                <Download size={12} />
                {busy === 'download_update' ? '下载并校验中...' : `${updateState.source === 'github_releases' ? 'GitHub 下载' : '平台直连'} v${updateState.latest_version}`}
              </button>
              {updateState.alternate_download_available && (
                <button type="button" className="btn btn-secondary btn-xs" disabled={busy !== null}
                  onClick={() => void handleDownloadUpdate(true)}>GitHub 备用下载</button>
              )}
              </div>
            ) : null}
          </div>
        )}

        <button
          type="button"
          className="btn btn-secondary"
          disabled={busy !== null}
          onClick={() => void handleCheckUpdate()}
        >
          <ShieldCheck size={13} />
          {busy === 'check_update' ? '检测中...' : '检查更新'}
        </button>
      </CollapsibleCard>

      <CollapsibleCard
        title="问题反馈"
        icon={<MessageSquareWarning size={15} className="text-brand" />}
        defaultOpen={false}
        ariaLabel="问题反馈"
        testId="settings-feedback-card"
      >
        <div className="field-hint">
          遇到操作异常、界面显示问题或使用建议时，可在此收集脱敏诊断信息并一键反馈给支持团队。
        </div>
        <button
          type="button"
          className="btn btn-primary"
          data-testid="settings-feedback-btn"
          disabled={busy !== null}
          onClick={onOpenErrorReport}
        >
          <MessageSquareWarning size={13} />
          提交异常反馈
        </button>
        {onResetTour && (
          <button type="button" className="btn btn-secondary full-width" onClick={onResetTour}>
            <RotateCcw size={15} /> 重置新手教程
          </button>
        )}
        {errorReportsPending > 0 && (
          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy !== null}
            onClick={() => void handleFlushErrorQueue()}
          >
            <Send size={13} />
            补传待发送反馈 ({errorReportsPending})
          </button>
        )}
      </CollapsibleCard>

      <details className="card settings-diagnostics">
        <summary className="settings-diagnostics__summary">
          <span className="collapsible-card__title-group">
            <FileText size={15} className="text-brand" aria-hidden="true" />
            <span className="collapsible-card__title">运行日志与诊断导出</span>
          </span>
          <ChevronDown size={16} className="settings-diagnostics__chevron" aria-hidden="true" />
        </summary>
        <div className="settings-diagnostics__body">
          <div className="log-stream" aria-label="实时阶段日志">
            {logs.length === 0 ? (
              <div className="empty-hint">暂无运行日志</div>
            ) : (
              logs.slice(-40).map((entry) => (
                <div key={entry.id} className={'log-line log-line--' + entry.level}>
                  <span className="log-time">{entry.timestamp}</span>
                  <span className="log-stage">[{entry.stage}]</span>
                  <span className="log-msg">{entry.message}</span>
                </div>
              ))
            )}
          </div>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy !== null}
            onClick={onOpenErrorReport}
          >
            <MessageSquareWarning size={13} />
            问题反馈
          </button>

          <div className="btn-split">
            <button
              type="button"
              className={`btn btn-secondary ${logsCopied ? 'btn-copied' : ''}`}
              disabled={busy !== null}
              onClick={() => void handleCopyLogs()}
            >
              {logsCopied ? <Check size={13} /> : <Copy size={13} />}
              {logsCopied ? '已复制' : '复制日志'}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy !== null}
              onClick={() => void handleExportLogs()}
            >
              <Download size={13} />
              {busy === 'export_logs' ? '导出中...' : '导出日志'}
            </button>
          </div>

          {lastLogExportPath && (
            <div className="log-export-banner" title={lastLogExportPath}>
              <span>最近导出：{lastLogExportPath}</span>
            </div>
          )}

          <div className="btn-split">
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy !== null}
              onClick={() => void handleExportDiagnostics()}
            >
              <Download size={13} />
              导出脱敏诊断包
            </button>
            {errorReportsPending > 0 && (
              <button
                type="button"
                className="btn btn-secondary"
                disabled={busy !== null}
                onClick={() => void handleFlushErrorQueue()}
              >
                <Send size={13} />
                补传待发送反馈 ({errorReportsPending})
              </button>
            )}
          </div>

          <div className="version-meta">
            v{appVersion} ({releaseChannel === 'beta' ? '测试版' : '正式版'}) · 本机安全隔离 · 安装包完整性校验
          </div>
        </div>
      </details>
    </div>
  );
}
