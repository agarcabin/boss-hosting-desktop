import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  Cloud,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  LogIn,
  LogOut,
  Minus,
  RefreshCw,
  RotateCcw,
  Server,
  ShieldCheck,
  Sparkles,
  UserPlus,
  WifiOff,
  X,
} from 'lucide-react';
import type { PlatformRole, PlatformStatusResult } from '../types/ipc';
import { DEFAULT_PLATFORM_BASE_URL, ipc } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';

const ROLE_LABELS: Record<PlatformRole, string> = {
  super_admin: '超管',
  admin: '管理员',
  recruiting_lead: '招聘主管',
  recruiter: '招聘专员',
  sales_bd: '商务BD',
  guest: '游客（仅浏览）',
};

interface PlatformAuthGateProps {
  status: PlatformStatusResult;
  standalone?: boolean;
  appVersion?: string;
  releaseChannel?: 'stable' | 'beta';
  onAuthenticated: (
    next: PlatformStatusResult,
    options?: { autoLaunchBoss: boolean },
  ) => void;
  onEnterOffline: (next: PlatformStatusResult) => void;
  onRefreshPermissions?: () => Promise<PlatformStatusResult>;
  onLogout?: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

/**
 * Standalone centered desktop login & whitelist registration window (and guest gate).
 * Includes 3 default-checked startup options persisted via Windows DPAPI (never plaintext):
 * 1) Remember Password, 2) Auto Login, 3) Launch BOSS on Login.
 */
export function PlatformAuthGate({
  status,
  standalone = false,
  appVersion = '0.0.1',
  releaseChannel = 'stable',
  onAuthenticated,
  onEnterOffline,
  onRefreshPermissions,
  onLogout,
  onNotify,
}: PlatformAuthGateProps): React.JSX.Element {
  const defaultUrl = (status.default_base_url || DEFAULT_PLATFORM_BASE_URL).replace(/\/+$/, '');
  const prefs = status.login_prefs;

  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [baseUrl, setBaseUrl] = useState<string>(status.base_url || defaultUrl);
  const [serverAdvancedOpen, setServerAdvancedOpen] = useState<boolean>(false);
  const [employeeName, setEmployeeName] = useState<string>('');
  const [username, setUsername] = useState<string>(prefs?.saved_username || '');
  const [password, setPassword] = useState<string>('');
  const [showPassword, setShowPassword] = useState<boolean>(false);
  const [useSavedPassword, setUseSavedPassword] = useState<boolean>(
    Boolean(prefs?.has_saved_password),
  );

  // Three startup options — ALL checked (true) by default per spec!
  const [rememberPassword, setRememberPassword] = useState<boolean>(
    prefs ? prefs.remember_password : true,
  );
  const [autoLogin, setAutoLogin] = useState<boolean>(
    prefs ? prefs.auto_login : true,
  );
  const [autoLaunchBoss, setAutoLaunchBoss] = useState<boolean>(
    prefs ? prefs.auto_launch_boss : true,
  );

  const [busy, setBusy] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [needsScroll, setNeedsScroll] = useState<boolean>(false);

  const windowRef = useRef<HTMLDivElement | null>(null);
  const titlebarRef = useRef<HTMLElement | null>(null);
  const gateRef = useRef<HTMLElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const lastHeightRef = useRef<number>(0);
  const didInitialCenterRef = useRef<boolean>(false);

  const normalizedBaseUrl = baseUrl.trim().replace(/\/+$/, '');
  const isDefaultServer = !normalizedBaseUrl || normalizedBaseUrl === defaultUrl;

  const isGuestLocked = Boolean(
    status.authenticated &&
      !status.offline_mode &&
      (status.is_guest || status.user?.role === 'guest'),
  );

  useEffect(() => {
    setBaseUrl(status.base_url || defaultUrl);
  }, [status.base_url, defaultUrl]);

  useEffect(() => {
    if (!prefs) return;
    setRememberPassword(prefs.remember_password);
    setAutoLogin(prefs.auto_login);
    setAutoLaunchBoss(prefs.auto_launch_boss);
    if (prefs.saved_username) {
      setUsername((prev) => prev || prefs.saved_username);
    }
    if (prefs.has_saved_password) {
      setUseSavedPassword(true);
    } else {
      setUseSavedPassword(false);
    }
  }, [
    prefs?.remember_password,
    prefs?.auto_login,
    prefs?.auto_launch_boss,
    prefs?.saved_username,
    prefs?.has_saved_password,
  ]);

  const savedCredReadyForCurrentUser = Boolean(
    mode === 'login' &&
      useSavedPassword &&
      prefs?.has_saved_password &&
      !password &&
      username.trim() !== '' &&
      username.trim() === (prefs?.saved_username || ''),
  );

  // Dynamically sync standalone login window height tightly to rendered content,
  // with +22px DPI/font safety buffer and overflow-y: hidden unless constrained by work_area.height - 48.
  useEffect(() => {
    if (!standalone) return;
    let rafId = 0;

    const syncWindowHeight = () => {
      const contentEl = contentRef.current;
      const gateEl = gateRef.current;
      if (!contentEl || !gateEl) return;

      const titlebarEl = titlebarRef.current;
      const titleH = Math.max(
        titlebarEl?.getBoundingClientRect().height ?? 38,
        titlebarEl?.scrollHeight ?? 38,
        38,
      );
      const gateStyle = window.getComputedStyle(gateEl);
      const padTop = parseFloat(gateStyle.paddingTop) || 0;
      const padBottom = parseFloat(gateStyle.paddingBottom) || 0;
      const contentNaturalH = Math.max(
        contentEl.scrollHeight,
        contentEl.getBoundingClientRect().height,
      );
      const gateNaturalH = Math.max(
        padTop + padBottom + contentNaturalH,
        gateEl.scrollHeight,
      );
      const winStyle = windowRef.current ? window.getComputedStyle(windowRef.current) : null;
      const borderY =
        (parseFloat(winStyle?.borderTopWidth || '1') || 0) +
        (parseFloat(winStyle?.borderBottomWidth || '1') || 0);
      // +22px safety buffer guarantees footer never clips and scrollbar never appears across 100%~200% DPI.
      const rawDesired = Math.ceil(titleH + gateNaturalH + borderY + 22);
      if (!Number.isFinite(rawDesired) || rawDesired < 200) return;

      const screenAvailH =
        typeof window.screen?.availHeight === 'number' && window.screen.availHeight > 200
          ? window.screen.availHeight
          : 900;
      const maxWorkAreaLogicalH = Math.max(360, Math.floor(screenAvailH - 48));
      const shouldScroll = rawDesired > maxWorkAreaLogicalH;
      setNeedsScroll((prev) => (prev === shouldScroll ? prev : shouldScroll));

      const desired = Math.min(rawDesired, maxWorkAreaLogicalH);
      const viewportMatches =
        window.innerHeight >= desired - 2 && window.innerHeight <= desired + 6;
      if (Math.abs(desired - lastHeightRef.current) <= 1 && viewportMatches) return;

      lastHeightRef.current = desired;
      const recenter = !didInitialCenterRef.current;
      didInitialCenterRef.current = true;
      void ipc.resizeStandaloneAuthWindow(desired, recenter).catch(() => {
        // Ignore transient host resize errors in browser preview.
      });
    };

    const scheduleSync = () => {
      window.cancelAnimationFrame(rafId);
      rafId = window.requestAnimationFrame(syncWindowHeight);
    };

    scheduleSync();
    const settleTimer1 = window.setTimeout(scheduleSync, 60);
    const settleTimer2 = window.setTimeout(scheduleSync, 220);

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(scheduleSync);
      if (contentRef.current) observer.observe(contentRef.current);
      if (titlebarRef.current) observer.observe(titlebarRef.current);
      if (windowRef.current) observer.observe(windowRef.current);
    }

    const onWindowResize = () => scheduleSync();
    window.addEventListener('resize', onWindowResize);
    if (document.fonts && document.fonts.ready) {
      void document.fonts.ready.then(scheduleSync).catch(() => {});
    }

    return () => {
      window.cancelAnimationFrame(rafId);
      window.clearTimeout(settleTimer1);
      window.clearTimeout(settleTimer2);
      window.removeEventListener('resize', onWindowResize);
      observer?.disconnect();
    };
  }, [
    standalone,
    mode,
    serverAdvancedOpen,
    errorMsg,
    isGuestLocked,
    savedCredReadyForCurrentUser,
    busy,
  ]);

  const handleToggleRemember = (checked: boolean) => {
    setRememberPassword(checked);
    if (!checked) {
      setAutoLogin(false);
      setUseSavedPassword(false);
    }
  };

  const handleToggleAutoLogin = (checked: boolean) => {
    setAutoLogin(checked);
    if (checked) {
      setRememberPassword(true);
    }
  };

  const handleRefreshGuestRole = async () => {
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = onRefreshPermissions
        ? await onRefreshPermissions()
        : await ipc.platformStatus({ refresh: true });
      const stillGuest = Boolean(next.is_guest || next.user?.role === 'guest');
      if (next.refresh_error) {
        setErrorMsg(`刷新权限失败：${next.refresh_error}`);
      } else if (stillGuest) {
        onNotify('当前仍为游客身份，请联系管理员在平台升级为正式角色后再刷新', 'warn');
      } else {
        onAuthenticated(next, { autoLaunchBoss });
        onNotify(
          `权限已升级为「${next.user ? ROLE_LABELS[next.user.role] ?? next.user.role : '正式成员'}」，已解锁全部托管功能`,
          'info',
        );
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMsg(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    const trimmedUrl = baseUrl.trim() || (serverAdvancedOpen ? '' : defaultUrl);
    const trimmedUser = username.trim();
    if (!trimmedUrl) {
      setErrorMsg('请先填写云端招聘一体化平台地址');
      return;
    }
    if (!trimmedUser) {
      setErrorMsg('请输入登录用户名');
      return;
    }
    if (!password && !savedCredReadyForCurrentUser) {
      setErrorMsg('请输入登录密码');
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
              remember_password: rememberPassword,
              auto_login: autoLogin,
              auto_launch_boss: autoLaunchBoss,
              use_saved_password: savedCredReadyForCurrentUser,
            })
          : await ipc.platformRegister({
              base_url: trimmedUrl,
              employee_name: employeeName.trim(),
              display_name: employeeName.trim(),
              username: trimmedUser,
              password,
              remember_password: rememberPassword,
              auto_login: autoLogin,
              auto_launch_boss: autoLaunchBoss,
            });
      setPassword('');
      onAuthenticated(next, { autoLaunchBoss });
      const isGuestResp = Boolean(next.is_guest || next.user?.role === 'guest');
      onNotify(
        next.message ||
          (isGuestResp
            ? '当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限'
            : next.cloud_ai_ready
              ? '云端登录成功，已自动匹配专属 DeepSeek AI 引擎'
              : '云端平台登录成功'),
        isGuestResp ? 'warn' : 'info',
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

  const handleTitlebarMouseDown = (e: React.MouseEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest('button')) return;
    void ipc.startWindowDrag();
  };

  const renderTitlebar = () =>
    standalone ? (
      <header
        ref={titlebarRef}
        className="auth-titlebar"
        onMouseDown={handleTitlebarMouseDown}
      >
        <div className="auth-titlebar__brand">
          <span className="auth-titlebar__mark" aria-hidden="true">
            <Cloud size={13} />
          </span>
          <span className="auth-titlebar__name">招呼托管桌面端</span>
          <span
            className={`ver-pill ${releaseChannel === 'beta' ? 'ver-pill--beta' : 'ver-pill--stable'}`}
            title={`当前版本 v${appVersion}（${releaseChannel === 'beta' ? '测试版通道 beta' : '正式版通道 stable'}）`}
          >
            {releaseChannel === 'beta' ? `v${appVersion}-beta` : `v${appVersion}`}
          </span>
        </div>
        <div className="auth-titlebar__controls">
          <button
            type="button"
            className="auth-win-btn"
            aria-label="最小化窗口"
            title="最小化"
            onClick={() => void ipc.minimizeWindow()}
          >
            <Minus size={13} />
          </button>
          <button
            type="button"
            className="auth-win-btn auth-win-btn--close"
            aria-label="退出程序"
            title="关闭并退出"
            onClick={() => void ipc.safeExit()}
          >
            <X size={13} />
          </button>
        </div>
      </header>
    ) : null;

  if (isGuestLocked) {
    return (
      <div ref={windowRef} className={standalone ? 'auth-window' : 'auth-embedded'}>
        {renderTitlebar()}
        <section
          ref={gateRef}
          className={`platform-gate guest-gate-card ${
            standalone
              ? `platform-gate--standalone ${needsScroll ? 'platform-gate--scrollable' : ''}`
              : ''
          }`}
          aria-label="游客身份权限限制提示"
        >
          <div ref={contentRef} className="platform-gate__content">
            <div className="platform-gate__hero">
            <div className="platform-gate__icon guest-gate__icon">
              <Lock size={18} />
            </div>
            <div>
              <h2 className="platform-gate__title">游客身份 · 托管功能已锁定</h2>
              <p className="platform-gate__sub">
                账号：{status.user?.display_name || status.user?.username || '游客账号'}（
                {ROLE_LABELS.guest}）
              </p>
            </div>
          </div>

          <div className="guest-gate__notice" role="alert">
            <AlertCircle size={14} />
            <span>
              当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限
            </span>
          </div>

          {errorMsg && (
            <div className="platform-gate__error" role="alert">
              <AlertCircle size={13} />
              <span>{errorMsg}</span>
            </div>
          )}

          <button
            type="button"
            className="btn btn-primary full-width"
            disabled={busy}
            onClick={() => void handleRefreshGuestRole()}
          >
            <RefreshCw size={14} className={busy ? 'spin' : ''} />
            {busy ? '正在查询最新权限状态...' : '刷新权限状态'}
          </button>

          <div className="btn-split">
            {onLogout && (
              <button
                type="button"
                className="btn btn-secondary"
                disabled={busy}
                onClick={onLogout}
              >
                <LogOut size={13} />
                切换账号
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary"
              disabled={busy}
              onClick={() => void handleOffline()}
            >
              <WifiOff size={13} />
              本机离线模式
            </button>
          </div>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div ref={windowRef} className={standalone ? 'auth-window' : 'auth-embedded'}>
      {renderTitlebar()}
      <section
        ref={gateRef}
        className={`platform-gate ${
          standalone
            ? `platform-gate--standalone ${needsScroll ? 'platform-gate--scrollable' : ''}`
            : ''
        }`}
        aria-label="云端招聘平台登录与账号注册"
      >
        <div ref={contentRef} className="platform-gate__content">
        <div className="platform-gate__hero">
          <div className="platform-gate__icon">
            <Cloud size={20} />
          </div>
          <div className="platform-gate__hero-text">
            <h1 className="platform-gate__title">登录招聘一体化平台</h1>
            <p className="platform-gate__sub">
              自动同步云端企业岗位、实时词库与专属 DeepSeek 引擎
            </p>
          </div>
        </div>

        <div className="segmented full-width platform-gate__tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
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
            role="tab"
            aria-selected={mode === 'register'}
            className={`seg-btn flex-1 ${mode === 'register' ? 'is-active' : ''}`}
            disabled={busy}
            onClick={() => {
              setMode('register');
              setErrorMsg(null);
            }}
          >
            账号注册
          </button>
        </div>

        <form className="platform-gate__form" onSubmit={(e) => void handleSubmit(e)}>
          {mode === 'register' && (
            <div className="field-group">
              <label className="field-label" htmlFor="platform-employee-name">
                <span className="field-label__text">
                  花名册姓名
                  <span className="field-req">*</span>
                </span>
              </label>
              <FocusSafeInput
                id="platform-employee-name"
                type="text"
                className="text-input text-input--auth"
                placeholder="请输入管理员预录的花名册真实姓名"
                value={employeeName}
                disabled={busy}
                autoComplete="name"
                onChange={(e) => setEmployeeName(e.target.value)}
              />
            </div>
          )}

          <div className="field-group">
            <label className="field-label" htmlFor="platform-username">
              <span className="field-label__text">
                登录账号
                <span className="field-req">*</span>
              </span>
            </label>
            <FocusSafeInput
              id="platform-username"
              type="text"
              className="text-input text-input--auth"
              placeholder={mode === 'login' ? '请输入平台用户名' : '设置登录用户名（至少 2 位）'}
              value={username}
              disabled={busy}
              autoComplete="username"
              onChange={(e) => {
                const val = e.target.value;
                setUsername(val);
                if (prefs?.saved_username && val.trim() !== prefs.saved_username) {
                  setUseSavedPassword(false);
                }
              }}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="platform-password">
              <span className="field-label__text">
                {mode === 'login' ? '登录密码' : '设置密码（至少 6 位）'}
                <span className="field-req">*</span>
              </span>
              {savedCredReadyForCurrentUser && (
                <span className="saved-pwd-pill">
                  <KeyRound size={11} />
                  DPAPI 已加密记住
                </span>
              )}
            </label>
            <div className="pwd-input-wrap">
              <FocusSafeInput
                id="platform-password"
                type={showPassword ? 'text' : 'password'}
                className="text-input text-input--auth pwd-input"
                placeholder={
                  savedCredReadyForCurrentUser
                    ? '已安全填充加密密码，直接点登录或输入新密码覆盖'
                    : '请输入密码'
                }
                value={password}
                disabled={busy}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                onChange={(e) => {
                  setPassword(e.target.value);
                  if (e.target.value) {
                    setUseSavedPassword(false);
                  }
                }}
              />
              <button
                type="button"
                className="pwd-toggle-btn"
                aria-label={showPassword ? '隐藏密码' : '显示密码'}
                title={showPassword ? '隐藏密码' : '显示密码'}
                tabIndex={-1}
                onClick={() => setShowPassword((prev) => !prev)}
              >
                {showPassword ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
          </div>

          {/* Three Startup Options — Default All Checked (true) */}
          <div className="auth-options-group" role="group" aria-label="启动与登录选项">
            <label className="auth-checkbox" title="经 Windows DPAPI 本机加密保存，绝不明文落盘">
              <input
                type="checkbox"
                checked={rememberPassword}
                disabled={busy}
                onChange={(e) => handleToggleRemember(e.target.checked)}
              />
              <span>记住密码</span>
            </label>

            <label className="auth-checkbox" title="下次打开应用时自动静默登录进入主工作区">
              <input
                type="checkbox"
                checked={autoLogin}
                disabled={busy}
                onChange={(e) => handleToggleAutoLogin(e.target.checked)}
              />
              <span>自动登录</span>
            </label>

            <label className="auth-checkbox" title="登录成功后自动启动 BOSS 官方客户端并平滑磁吸">
              <input
                type="checkbox"
                checked={autoLaunchBoss}
                disabled={busy}
                onChange={(e) => setAutoLaunchBoss(e.target.checked)}
              />
              <span>登录时打开 BOSS</span>
            </label>
          </div>

          {/* Collapsed Server Disclosure */}
          <div className={`platform-server-box ${serverAdvancedOpen ? 'is-open' : ''}`}>
            <div className="platform-server-bar">
              <span
                className={`platform-server-status ${
                  isDefaultServer ? 'platform-server-status--default' : 'platform-server-status--custom'
                }`}
                title={isDefaultServer ? '默认直连团队线上招聘一体化平台' : normalizedBaseUrl}
              >
                {isDefaultServer ? <CheckCircle2 size={12} /> : <Server size={12} />}
                <span>
                  {isDefaultServer ? '默认线上平台' : '自定义服务器'}
                </span>
              </span>
              <button
                type="button"
                className="platform-server-toggle"
                aria-expanded={serverAdvancedOpen}
                aria-controls="platform-server-advanced"
                disabled={busy}
                onClick={() => setServerAdvancedOpen((prev) => !prev)}
              >
                <span>切换服务器 / 高级</span>
                <ChevronDown
                  size={12}
                  className={`platform-server-toggle__chevron ${serverAdvancedOpen ? 'is-open' : ''}`}
                />
              </button>
            </div>

            {serverAdvancedOpen && (
              <div id="platform-server-advanced" className="platform-server-editor">
                <div className="field-group">
                  <div className="platform-server-editor__head">
                    <label className="field-label" htmlFor="platform-base-url">
                      平台服务器地址
                    </label>
                    {!isDefaultServer && (
                      <button
                        type="button"
                        className="btn btn-secondary btn-xs"
                        disabled={busy}
                        onClick={() => setBaseUrl(defaultUrl)}
                      >
                        <RotateCcw size={10} />
                        恢复默认
                      </button>
                    )}
                  </div>
                  <FocusSafeInput
                    id="platform-base-url"
                    type="url"
                    className="text-input"
                    placeholder={defaultUrl}
                    value={baseUrl}
                    disabled={busy}
                    onChange={(e) => setBaseUrl(e.target.value)}
                  />
                  <span className="platform-server-editor__hint">
                    默认直连团队线上 /platform 服务，一般无需修改。
                  </span>
                </div>
              </div>
            )}
          </div>

          {errorMsg && (
            <div className="platform-gate__error" role="alert">
              <AlertCircle size={13} />
              <span>{errorMsg}</span>
            </div>
          )}

          <button type="submit" className="btn btn-primary btn-auth-submit full-width" disabled={busy}>
            {mode === 'login' ? <LogIn size={15} /> : <UserPlus size={15} />}
            {busy
              ? mode === 'login'
                ? '正在安全登录并同步引擎...'
                : '正在核验白名单并注册...'
              : mode === 'login'
                ? '立即登录'
                : '注册并登录'}
          </button>
        </form>

        <div className="auth-footer">
          <span className="auth-footer__sec">
            <ShieldCheck size={12} />
            DPAPI 加密保护 · 无明文落盘
          </span>
          <button
            type="button"
            className="auth-offline-link"
            disabled={busy}
            onClick={() => void handleOffline()}
          >
            <WifiOff size={12} />
            本机离线模式
          </button>
        </div>
        </div>
      </section>
    </div>
  );
}

interface PlatformStatusBarProps {
  status: PlatformStatusResult;
  onOpenAuthGate: () => void;
  onRefreshPermissions?: () => Promise<PlatformStatusResult>;
  onLogout: () => void;
}

/**
 * Compact status bar displayed in the drawer when authenticated or in local offline mode.
 */
export function PlatformStatusBar({
  status,
  onOpenAuthGate,
  onRefreshPermissions,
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
  const isGuest = Boolean(status.is_guest || user?.role === 'guest');
  const roleLabel = user ? ROLE_LABELS[user.role] ?? user.role : '';
  const keyMasked = status.ai_profile?.key_masked || status.ai_profile?.masked_key || '';

  return (
    <div className="platform-strip platform-strip--online">
      <div className="platform-strip__info">
        <div className="platform-strip__row">
          {isGuest ? (
            <Lock size={13} className="text-warn" />
          ) : (
            <ShieldCheck size={13} className="text-ok" />
          )}
          <span className="platform-strip__name">
            {user?.display_name || user?.username || '已登录'}
          </span>
          {roleLabel && <span className="platform-role-tag">{roleLabel}</span>}
        </div>
        <div className="platform-strip__row">
          {isGuest ? (
            <span className="platform-ai-pill platform-ai-pill--fallback">
              游客仅可浏览 · 升级正式角色后可托管
            </span>
          ) : status.cloud_ai_ready ? (
            <span
              className="platform-ai-pill platform-ai-pill--ready"
              title={keyMasked ? `已自动匹配云端 DeepSeek 密钥：${keyMasked}` : '已自动匹配云端 DeepSeek 引擎'}
            >
              <Sparkles size={11} />
              云端 DeepSeek 已就绪{keyMasked ? ` (${keyMasked})` : ''}
            </span>
          ) : (
            <span className="platform-ai-pill platform-ai-pill--fallback">
              云端 Key 未绑定 · 回退本机模型
            </span>
          )}
        </div>
      </div>

      <div className="btn-inline">
        {isGuest && onRefreshPermissions && (
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => void onRefreshPermissions()}
          >
            <RefreshCw size={11} />
            刷新权限
          </button>
        )}
        <button
          type="button"
          className="icon-btn"
          title="退出云端登录（保留已记住账号密码，返回登录窗）"
          aria-label="退出登录"
          onClick={onLogout}
        >
          <LogOut size={13} />
        </button>
      </div>
    </div>
  );
}
