import React, { useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  Download,
  FileUp,
  Save,
  ShieldCheck,
  Sparkles,
  Wifi,
} from 'lucide-react';
import type { AppConfigResult, HostInfo } from '../types/ipc';
import { ipc } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';

interface SettingsTabProps {
  config: AppConfigResult;
  hostInfo: HostInfo | null;
  onConfigUpdated: (next: AppConfigResult) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

const DEEPSEEK_BASE_URL = 'https://api.deepseek.com/v1';
const DEEPSEEK_MODEL = 'deepseek-chat';

export function SettingsTab({
  config,
  hostInfo,
  onConfigUpdated,
  onNotify,
}: SettingsTabProps): React.JSX.Element {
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
  const [autoStartTray, setAutoStartTray] = useState(config.behavior.auto_start_tray);

  const [busy, setBusy] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setPreset(config.llm.provider_preset);
    setLlmBaseUrl(config.llm.base_url);
    setLlmModel(config.llm.model);
    setRagBaseUrl(config.rag.base_url);
    setRagUsername(config.rag.username);
    setHumanMouse(config.behavior.human_mouse_trajectory);
    setInputAvoid(config.behavior.user_input_avoidance);
    setAutoStartTray(config.behavior.auto_start_tray);
  }, [config]);

  const applyDeepSeekPreset = () => {
    setPreset('deepseek');
    setLlmBaseUrl(DEEPSEEK_BASE_URL);
    setLlmModel(DEEPSEEK_MODEL);
  };

  const handleSaveAll = async () => {
    setBusy('save');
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
          auto_start_tray: autoStartTray,
        },
      });
      onConfigUpdated(saved);
      setLlmApiKeyInput('');
      setRagApiKeyInput('');
      onNotify('设置已加密保存至本机 Windows DPAPI', 'info');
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
      onNotify(
        `${res.message}（${res.latency_ms}ms）`,
        res.ok ? 'info' : 'warn',
      );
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
      onNotify(
        `${res.message}（${res.latency_ms}ms）`,
        res.ok ? 'info' : 'warn',
      );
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
      onNotify(res.message || '已导入本地 JSON 配置并加密落盘', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
      e.target.value = '';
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

  const handleCheckUpdate = () => {
    const ver = hostInfo?.app_version ?? '0.1.0';
    const sigState = hostInfo?.updater_pubkey_configured
      ? 'Ed25519 验签公钥已启用'
      : '尚未配置发布验签公钥（构建期注入）';
    onNotify(`当前版本 v${ver} · ${sigState}`, 'info');
  };

  return (
    <div className="tab-stack">
      {/* OpenAI-Compatible Review LLM Config */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">AI 复盘模型（OpenAI 兼容）</div>
          <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={applyDeepSeekPreset}
            >
              <Sparkles size={11} />
              DeepSeek 预设
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busy !== null}
              onClick={handleTestLlm}
            >
              <Wifi size={11} />
              连通测试
            </button>
          </div>
        </div>

        <div className="field-group">
          <label className="field-label" htmlFor="llm-base-url">
            Base URL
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
              Model 名称
            </label>
            <FocusSafeInput
              id="llm-model"
              type="text"
              className="text-input"
              placeholder="deepseek-chat"
              value={llmModel}
              onChange={(e) => setLlmModel(e.target.value)}
            />
          </div>
        </div>

        <div className="field-group">
          <label className="field-label" htmlFor="llm-api-key">
            API Key（DPAPI 加密）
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
                : '请输入模型 API Key'
            }
            value={llmApiKeyInput}
            onChange={(e) => setLlmApiKeyInput(e.target.value)}
          />
        </div>
      </section>

      {/* Cloud RAG Config */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">云端岗位知识库 RAG</div>
          <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busy !== null}
              onClick={() => fileInputRef.current?.click()}
            >
              <FileUp size={11} />
              导入 JSON
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busy !== null}
              onClick={handleTestRag}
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
            onChange={handleImportRagJson}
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
            访问密钥（DPAPI 加密）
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
                : '请输入云端 RAG 密钥'
            }
            value={ragApiKeyInput}
            onChange={(e) => setRagApiKeyInput(e.target.value)}
          />
        </div>
      </section>

      {/* Safety & Interaction Toggles */}
      <section className="card">
        <div className="card-header-mini">操作安全与输入避让</div>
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
          onClick={handleSaveAll}
        >
          <Save size={14} />
          {busy === 'save' ? '正在加密保存...' : '保存全部设置'}
        </button>
      </section>

      {/* Diagnostics & Ed25519 Self-Updater */}
      <section className="card">
        <div className="card-header-mini">诊断与安全更新</div>
        <div className="btn-split">
          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy !== null}
            onClick={handleExportDiagnostics}
          >
            <Download size={13} />
            导出脱敏诊断包
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={busy !== null}
            onClick={handleCheckUpdate}
          >
            <ShieldCheck size={13} />
            检查更新
          </button>
        </div>
        <div className="version-meta">
          v{hostInfo?.app_version ?? '0.1.0'} · 仅允许当前用户 Named Pipe 访问 · Ed25519 + SHA-256 校验
        </div>
      </section>
    </div>
  );
}
