import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  Cloud,
  LogIn,
  LogOut,
  ShieldCheck,
  Sparkles,
  UserPlus,
  WifiOff,
} from 'lucide-react';
import type { PlatformRole, PlatformStatusResult } from '../types/ipc';
import { ipc } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';

const ROLE_LABELS: Record<PlatformRole, string> = {
  super_admin: '超管',
  admin: '管理员',
  recruiting_lead: '招聘主管',
  recruiter: '招聘专员',
  sales_bd: '商务BD',
};

interface PlatformAuthGateProps {
  status: PlatformStatusResult;
  onAuthenticated: (next: PlatformStatusResult) => void;
  onEnterOffline: (next: PlatformStatusResult) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

/**
 * Startup cloud-platform authentication & whitelist registration card.
 * Never embeds any default credentials or internal domains; always offers
 * an immediate local offline fallback so offline workflows are never blocked.
 */
export function PlatformAuthGate({
  status,
  onAuthenticated,
  onEnterOffline,
  onNotify,
}: PlatformAuthGateProps): React.JSX.Element {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [baseUrl, setBaseUrl] = useState<string>(status.base_url || 'http://127.0.0.1:8095');
  const [employeeName, setEmployeeName] = useState<string>('');
  const [username, setUsername] = useState<string>('');
  const [password, setPassword] = useState<string>('');
  const [busy, setBusy] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (status.base_url) {
      setBaseUrl(status.base_url);
    }
  }, [status.base_url]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    const trimmedUrl = baseUrl.trim();
    const trimmedUser = username.trim();
    if (!trimmedUrl) {
      setErrorMsg('请先填写云端招聘一体化平台地址');
      return;
    }
    if (!trimmedUser || !password) {
      setErrorMsg('请填写完整的用户名与密码');
      return;
    }
    if (mode === 'register') {
      if (!employeeName.trim()) {
        setErrorMsg('白名单注册需要填写花名册中的真实姓名');
        return;
      }
      if (password.length < 6) {
        setErrorMsg('密码长度至少需要 6 位');
        return;
      }
    }

    setBusy(true);
    try {
      const next =
        mode === 'login'
          ? await ipc.platformLogin({
              base_url: trimmedUrl,
              username: trimmedUser,
              password,
            })
          : await ipc.platformRegister({
              base_url: trimmedUrl,
              employee_name: employeeName.trim(),
              display_name: employeeName.trim(),
              username: trimmedUser,
              password,
            });
      setPassword('');
      onAuthenticated(next);
      onNotify(
        next.message ||
          (next.cloud_ai_ready
            ? '云端登录成功，已自动匹配专属 DeepSeek AI 引擎'
            : '云端平台登录成功'),
        'info',
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMsg(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleOffline = async () => {
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await ipc.platformStatus({ set_offline_mode: true });
      onEnterOffline(next);
      onNotify('已切换至本机离线模式，可随时在顶部重新登录云端平台', 'info');
    } catch {
      onEnterOffline({ ...status, offline_mode: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="platform-gate" aria-label="云端招聘平台登录与白名单注册">
      <div className="platform-gate__hero">
        <div className="platform-gate__icon">
          <Cloud size={18} />
        </div>
        <div>
          <h2 className="platform-gate__title">连接招聘一体化平台</h2>
          <p className="platform-gate__sub">
            登录后自动就绪云端 RAG 知识库与专属 DeepSeek 引擎，并同步统一岗位、词库与运行记录。
          </p>
        </div>
      </div>

      <div className="platform-ai-hint">
        <Sparkles size={13} />
        <span>自动匹配云端 DeepSeek 引擎 · 凭据经 Windows DPAPI 加密保存</span>
      </div>

      <div className="segmented full-width platform-gate__tabs">
        <button
          type="button"
          className={`seg-btn flex-1 ${mode === 'login' ? 'is-active' : ''}`}
          disabled={busy}
          onClick={() => {
            setMode('login');
            setErrorMsg(null);
          }}
        >
          账号登录
        </button>
        <button
          type="button"
          className={`seg-btn flex-1 ${mode === 'register' ? 'is-active' : ''}`}
          disabled={busy}
          onClick={() => {
            setMode('register');
            setErrorMsg(null);
          }}
        >
          白名单注册
        </button>
      </div>

      <form className="platform-gate__form" onSubmit={(e) => void handleSubmit(e)}>
        <div className="field-group">
          <label className="field-label" htmlFor="platform-base-url">
            平台服务器地址
          </label>
          <FocusSafeInput
            id="platform-base-url"
            type="url"
            className="text-input"
            placeholder="例如 http://127.0.0.1:8095 或 https://example.invalid/platform"
            value={baseUrl}
            disabled={busy}
            onChange={(e) => setBaseUrl(e.target.value)}
          />
        </div>

        {mode === 'register' && (
          <div className="field-group">
            <label className="field-label" htmlFor="platform-employee-name">
              花名册白名单姓名
            </label>
            <FocusSafeInput
              id="platform-employee-name"
              type="text"
              className="text-input"
              placeholder="请输入管理员预录的白名单姓名"
              value={employeeName}
              disabled={busy}
              onChange={(e) => setEmployeeName(e.target.value)}
            />
          </div>
        )}

        <div className="field-group">
          <label className="field-label" htmlFor="platform-username">
            登录用户名
          </label>
          <FocusSafeInput
            id="platform-username"
            type="text"
            className="text-input"
            placeholder={mode === 'login' ? '输入平台账号用户名' : '设置登录用户名（至少 2 位）'}
            value={username}
            disabled={busy}
            onChange={(e) => setUsername(e.target.value)}
          />
        </div>

        <div className="field-group">
          <label className="field-label" htmlFor="platform-password">
            {mode === 'login' ? '登录密码' : '设置密码（至少 6 位）'}
          </label>
          <FocusSafeInput
            id="platform-password"
            type="password"
            className="text-input"
            placeholder="请输入密码"
            value={password}
            disabled={busy}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>

        {errorMsg && (
          <div className="platform-gate__error" role="alert">
            <AlertCircle size={13} />
            <span>{errorMsg}</span>
          </div>
        )}

        <button type="submit" className="btn btn-primary full-width" disabled={busy}>
          {mode === 'login' ? <LogIn size={14} /> : <UserPlus size={14} />}
          {busy
            ? mode === 'login'
              ? '正在登录并匹配引擎...'
              : '正在核验白名单并注册...'
            : mode === 'login'
              ? '登录云端平台'
              : '白名单注册并登录'}
        </button>
      </form>

      <div className="platform-gate__divider">
        <span>或</span>
      </div>

      <button
        type="button"
        className="btn btn-secondary full-width"
        disabled={busy}
        onClick={() => void handleOffline()}
      >
        <WifiOff size={13} />
        暂以本机离线模式进入
      </button>
    </section>
  );
}

interface PlatformStatusBarProps {
  status: PlatformStatusResult;
  onOpenAuthGate: () => void;
  onLogout: () => void;
}

/**
 * Compact status bar displayed in the drawer when authenticated or in local offline mode.
 */
export function PlatformStatusBar({
  status,
  onOpenAuthGate,
  onLogout,
}: PlatformStatusBarProps): React.JSX.Element {
  if (!status.authenticated) {
    return (
      <div className="platform-strip platform-strip--offline">
        <div className="platform-strip__left">
          <WifiOff size={12} />
          <span className="platform-strip__name">本机离线模式</span>
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-xs"
          onClick={onOpenAuthGate}
        >
          <Cloud size={11} />
          登录云端
        </button>
      </div>
    );
  }

  const user = status.user;
  const roleLabel = user ? ROLE_LABELS[user.role] ?? user.role : '';
  const keyMasked = status.ai_profile?.key_masked || status.ai_profile?.masked_key || '';

  return (
    <div className="platform-strip platform-strip--online">
      <div className="platform-strip__info">
        <div className="platform-strip__row">
          <ShieldCheck size={13} className="text-ok" />
          <span className="platform-strip__name">
            {user?.display_name || user?.username || '已登录'}
          </span>
          {roleLabel && <span className="platform-role-tag">{roleLabel}</span>}
        </div>
        <div className="platform-strip__row">
          {status.cloud_ai_ready ? (
            <span
              className="platform-ai-pill platform-ai-pill--ready"
              title={keyMasked ? `已自动匹配云端 DeepSeek 密钥：${keyMasked}` : '已自动匹配云端 DeepSeek 引擎'}
            >
              <Sparkles size={11} />
              已自动匹配云端 DeepSeek 引擎{keyMasked ? ` (${keyMasked})` : ''}
            </span>
          ) : (
            <span className="platform-ai-pill platform-ai-pill--fallback">
              云端 Key 未绑定 · 回退本机模型
            </span>
          )}
        </div>
      </div>

      <button
        type="button"
        className="icon-btn"
        title="退出云端登录（保留本机离线能力）"
        aria-label="退出云端登录"
        onClick={onLogout}
      >
        <LogOut size={13} />
      </button>
    </div>
  );
}
