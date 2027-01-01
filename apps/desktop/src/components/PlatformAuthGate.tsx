import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  ChevronDown,
  Cloud,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  LogIn,
  LogOut,
  Minus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  WifiOff,
  X,
} from 'lucide-react';
import type { PlatformRole, PlatformStatusResult } from '../types/ipc';
import type { LoginStart } from '../lib/startupCheck';
import { DEFAULT_PLATFORM_BASE_URL, ipc } from '../lib/ipc';
import {
  buildPlatformRegisterUrl,
  STANDALONE_LOGIN_WINDOW_TITLE,
} from '../lib/authLinks';
import { BOSS_DESKTOP_DOWNLOAD_URL, BossClientMissingError } from './waitForBossWindow';
import { BrandCloudIcon } from './BrandCloudIcon';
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
  connectionPending?: boolean;
  appVersion?: string;
  releaseChannel?: 'stable' | 'beta';
  onAuthenticated: (
    next: PlatformStatusResult,
    options?: { autoLaunchBoss: boolean; login?: LoginStart },
  ) => Promise<void>;
  onEnterOffline: (next: PlatformStatusResult) => void;
  onRefreshPermissions?: () => Promise<PlatformStatusResult>;
  onLogout?: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

/**
 * Standalone centered desktop login & whitelist registration window (and guest gate).
 * Windows DPAPI stores the remembered password and launch preferences.
 */
export function PlatformAuthGate({
  status,
  standalone = false,
  connectionPending = false,
  appVersion = '1.6.145',
  releaseChannel = appVersion.includes('-beta') ? 'beta' : 'stable',
  onAuthenticated,
  onEnterOffline,
  onRefreshPermissions,
  onLogout,
  onNotify,
}: PlatformAuthGateProps): React.JSX.Element {
  const defaultUrl = (status.default_base_url || DEFAULT_PLATFORM_BASE_URL).replace(/\/+$/, '');
  const prefs = status.login_prefs;

  const [baseUrl, setBaseUrl] = useState<string>(status.base_url || defaultUrl);
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);
  const [username, setUsername] = useState<string>(prefs?.saved_username || '');
  const [password, setPassword] = useState<string>('');
  const [showPassword, setShowPassword] = useState<boolean>(false);
  const [useSavedPassword, setUseSavedPassword] = useState<boolean>(
    Boolean(prefs?.has_saved_password),
  );

  const [rememberPassword, setRememberPassword] = useState<boolean>(
    prefs ? prefs.remember_password : true,
  );
  const [autoLaunchBoss, setAutoLaunchBoss] = useState<boolean>(
    prefs ? prefs.auto_launch_boss : true,
  );

  const [busy, setBusy] = useState<boolean>(false);
  const formDisabled = busy || connectionPending;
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
  const registerUrl = buildPlatformRegisterUrl(baseUrl, defaultUrl);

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
    prefs?.auto_launch_boss,
    prefs?.saved_username,
    prefs?.has_saved_password,
  ]);

  const [forgotten, setForgotten] = useState<string[]>([]);
  const [accountsOpen, setAccountsOpen] = useState(false);
  const pickerRef = useRef<HTMLDivElement>(null);
  const pickerButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!accountsOpen) return;
    if (formDisabled) { setAccountsOpen(false); return; }
    const dismiss = (event: PointerEvent) => {
      if (!pickerRef.current?.contains(event.target as Node)) setAccountsOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [accountsOpen, formDisabled]);
  const recentAccounts = prefs?.recent_accounts ?? (prefs?.saved_username ? [prefs] : []).map(p => ({
    username: p.saved_username, has_saved_password: p.has_saved_password,
  }));
  const selectAccount = (name: string, fromMenu = false) => {
    setAccountsOpen(false);
    const saved = recentAccounts.find(a => a.username === name);
    setUsername(name);
    setPassword('');
    setShowPassword(false);
    setErrorMsg('');
    setUseSavedPassword(Boolean(saved?.has_saved_password && !forgotten.includes(name)));
    if (fromMenu) {
      setRememberPassword(!saved || (saved.has_saved_password && !forgotten.includes(name)));
      document.getElementById(name ? 'platform-password' : 'platform-username')?.focus();
    }
  };
  const savedCredReadyForCurrentUser = Boolean(
    normalizedBaseUrl === (status.base_url || defaultUrl).replace(/\/+$/, '') &&
      rememberPassword &&
      useSavedPassword &&
      recentAccounts.some(a => a.username === username.trim() && a.has_saved_password) &&
      !password &&
      username.trim() !== '' &&
      !forgotten.includes(username.trim()),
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
      const shell = windowRef.current?.parentElement;
      const style = shell ? window.getComputedStyle(shell) : null;
      const shadowGutters = (parseFloat(style?.paddingTop || '0') || 0)
        + (parseFloat(style?.paddingBottom || '0') || 0);
      const rawDesired = Math.ceil(titleH + gateNaturalH + borderY + shadowGutters + 22);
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
    advancedOpen,
    errorMsg,
    isGuestLocked,
    savedCredReadyForCurrentUser,
    busy,
  ]);

  const preferenceWrite = useRef(Promise.resolve());
  const persistPrefs = (patch: Parameters<typeof ipc.platformSaveLoginPrefs>[0]) => {
    preferenceWrite.current = preferenceWrite.current
      .then(() => ipc.platformSaveLoginPrefs(patch))
      .then(() => {})
      .catch(() => setErrorMsg('登录设置保存失败，请重新选择或登录后再试'));
  };

  const handleToggleRemember = (checked: boolean) => {
    if (!checked) setForgotten(prev => [...prev, username.trim()]);
    persistPrefs({ remember_password: checked, username: username.trim() });
    setRememberPassword(checked);
    if (!checked) {
      setUseSavedPassword(false);
    }
  };

  const bossDownloadDialog = useRef<HTMLDialogElement>(null);
  const handleLoginError = (err: unknown) => {
    setErrorMsg(err instanceof Error ? err.message : String(err));
    if (err instanceof BossClientMissingError) bossDownloadDialog.current?.showModal();
  };
  const downloadPrompt = (
    <dialog ref={bossDownloadDialog} className="boss-download-dialog"
      aria-labelledby="boss-download-title" aria-describedby="boss-download-description">
      <h2 id="boss-download-title">未检测到 BOSS 直聘桌面版</h2>
      <p id="boss-download-description">托管需要使用 BOSS 直聘桌面版。是否打开官方下载页？</p>
      <div className="boss-download-actions">
        <button type="button" className="btn btn-secondary" onClick={() => bossDownloadDialog.current?.close()}>
          暂不下载
        </button>
        <button type="button" className="btn btn-primary" onClick={() => {
          bossDownloadDialog.current?.close();
          void ipc.openExternalUrl(BOSS_DESKTOP_DOWNLOAD_URL).catch(() => {
            setErrorMsg('无法打开浏览器，请手动访问 ' + BOSS_DESKTOP_DOWNLOAD_URL);
          });
        }}>
          <ExternalLink size={14} aria-hidden="true" />打开下载页
        </button>
      </div>
    </dialog>
  );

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
        await onAuthenticated(next, { autoLaunchBoss });
        onNotify(
          `权限已升级为「${next.user ? ROLE_LABELS[next.user.role] ?? next.user.role : '正式成员'}」，已解锁全部托管功能`,
          'info',
        );
      }
    } catch (err) {
      handleLoginError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleOpenExternalRegister = async (e: React.MouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    if (formDisabled) return;
    try {
      await ipc.openExternalUrl(registerUrl);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      onNotify(`打开网页注册页失败：${msg}`, 'error');
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (formDisabled) return;
    setErrorMsg(null);
    const trimmedUrl = baseUrl.trim() || (advancedOpen ? '' : defaultUrl);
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

    setBusy(true);
    try {
      const submitted = performance.now();
      await preferenceWrite.current;
      const rpcStarted = performance.now();
      const next = await ipc.platformLogin({
        base_url: trimmedUrl,
        username: trimmedUser,
        password,
        remember_password: rememberPassword,
        auto_launch_boss: autoLaunchBoss,
        use_saved_password: savedCredReadyForCurrentUser,
      });
      await onAuthenticated(next, { autoLaunchBoss, login: { submitted, rpcStarted } });
      setPassword('');
    } catch (err) {
      handleLoginError(err);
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
          <BrandCloudIcon size={20} className="auth-titlebar__mark-svg" />
          <span className="auth-titlebar__name">{STANDALONE_LOGIN_WINDOW_TITLE}</span>
          <span
            className={`ver-pill ${releaseChannel === 'beta' ? 'ver-pill--beta' : 'ver-pill--stable'}`}
            title={`当前版本 v${appVersion}（${releaseChannel === 'beta' ? '测试版通道 beta' : '正式版通道 stable'}）`}
          >
            {releaseChannel === 'beta' && !appVersion.includes('-beta')
              ? `v${appVersion}-beta`
              : `v${appVersion}`}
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
        {downloadPrompt}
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
      {downloadPrompt}
      <section
        ref={gateRef}
        className={`platform-gate platform-gate--minimal ${
          standalone
            ? `platform-gate--standalone ${needsScroll ? 'platform-gate--scrollable' : ''}`
            : ''
        }`}
        aria-label={STANDALONE_LOGIN_WINDOW_TITLE}
      >
        <div ref={contentRef} className="platform-gate__content">
          <form className="platform-gate__form" onSubmit={(e) => void handleSubmit(e)}>
            <div className="field-group">
              <label className="field-label" htmlFor="platform-username">
                <span className="field-label__text">
                  登录账号
                  <span className="field-req">*</span>
                </span>
              </label>
              <div className="account-picker" ref={pickerRef}
                onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setAccountsOpen(false); }}
                onKeyDown={e => {
                  if (e.key === 'Escape' && accountsOpen) {
                    e.preventDefault();
                    setAccountsOpen(false);
                    pickerButton.current?.focus();
                  } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault();
                    setAccountsOpen(true);
                    const direction = e.key === 'ArrowDown' ? 1 : -1;
                    requestAnimationFrame(() => {
                      const options = Array.from(pickerRef.current?.querySelectorAll<HTMLButtonElement>('.account-picker__option') ?? []);
                      if (!options.length) return;
                      const index = options.findIndex(option => option === document.activeElement);
                      options[index < 0 ? (direction > 0 ? 0 : options.length - 1)
                        : (index + direction + options.length) % options.length].focus();
                    });
                  }
                }}>
              <FocusSafeInput
                id="platform-username"
                type="text"
                className="text-input text-input--auth"
                placeholder="请输入平台用户名"
                value={username}
                disabled={formDisabled}
                autoComplete="username"
                onChange={(e) => selectAccount(e.target.value)}
              />
              <button type="button" ref={pickerButton} className="account-picker__arrow"
                aria-label="切换登录账号" title="切换登录账号" disabled={formDisabled}
                aria-expanded={accountsOpen} aria-controls={accountsOpen ? 'recent-accounts' : undefined}
                onClick={() => setAccountsOpen(open => !open)}>
                <ChevronDown size={17} aria-hidden />
              </button>
              {accountsOpen && !formDisabled && (
                <div id="recent-accounts" className="account-picker__menu" role="group" aria-label="最近登录账号">
                  {recentAccounts.map(a => (
                    <button type="button" className="account-picker__option" key={a.username}
                      aria-current={a.username === username} onClick={() => selectAccount(a.username, true)}>
                      <span title={a.username}>{a.username}</span>
                      {a.username === username && <Check size={15} aria-hidden />}
                    </button>
                  ))}
                  <button type="button" className="account-picker__option account-picker__other"
                    onClick={() => selectAccount('', true)}>使用其他账号</button>
                </div>
              )}
              </div>
            </div>

            <div className="field-group">
              <label className="field-label" htmlFor="platform-password">
                <span className="field-label__text">
                  登录密码
                  <span className="field-req">*</span>
                </span>
                {savedCredReadyForCurrentUser && (
                  <span className="saved-pwd-pill">
                    <KeyRound size={11} />
                    已加密记住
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
                      ? '******'
                      : '请输入密码'
                  }
                  value={password}
                  disabled={formDisabled}
                  autoComplete="current-password"
                  onChange={(e) => setPassword(e.target.value)}
                />
                <button
                  type="button"
                  className="pwd-toggle-btn"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                  title={showPassword ? '隐藏密码' : '显示密码'}
                  tabIndex={-1}
                  disabled={formDisabled}
                  onClick={() => setShowPassword((prev) => !prev)}
                >
                  {showPassword ? <EyeOff size={14} /> : <Eye size={14} />}
                </button>
              </div>
            </div>

            {/* Same-row left/right: Register web hyperlink on left, Remember Password on right */}
            <div className="auth-inline-row">
              <a
                href={formDisabled ? undefined : registerUrl}
                aria-disabled={formDisabled}
                className="auth-register-link"
                title={`在浏览器中打开网页端注册页面（${registerUrl}）`}
                onClick={(e) => void handleOpenExternalRegister(e)}
              >
                <span>注册账号</span>
                <ExternalLink size={12} aria-hidden="true" />
              </a>

              <label
                className="auth-checkbox"
                title="本机加密保存，绝不明文落盘"
              >
                <input
                  type="checkbox"
                  checked={rememberPassword}
                  disabled={formDisabled}
                  onChange={(e) => handleToggleRemember(e.target.checked)}
                />
                <span>记住密码</span>
              </label>
            </div>

            {errorMsg && (
              <div className="platform-gate__error" role="alert">
                <AlertCircle size={13} />
                <span>{errorMsg}</span>
              </div>
            )}

            {connectionPending && <div role="status">正在连接服务…</div>}

            <button
              type="submit"
              className="btn btn-primary btn-auth-submit full-width"
              disabled={formDisabled}
            >
              {busy ? <RefreshCw size={15} className="spin" /> : <LogIn size={15} />}
              <span aria-live="polite">{busy ? '登录中……' : '立即登录'}</span>
            </button>

            {/* Collapsed Advanced Settings disclosure (default collapsed) */}
            <div className={`auth-advanced ${advancedOpen ? 'is-open' : ''}`}>
              <button
                type="button"
                className="auth-advanced-toggle"
                aria-expanded={advancedOpen}
                aria-controls="platform-login-advanced"
                disabled={formDisabled}
                onClick={() => setAdvancedOpen((prev) => !prev)}
              >
                <span>高级设置</span>
                <ChevronDown
                  size={13}
                  className={`platform-server-toggle__chevron ${advancedOpen ? 'is-open' : ''}`}
                />
              </button>

              {advancedOpen && (
                <div id="platform-login-advanced" className="auth-advanced-panel">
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
                  </div>

                  <div className="auth-advanced-options" role="group" aria-label="高级启动选项">
                    <label
                      className="auth-checkbox"
                      title="登录成功后自动启动 BOSS 官方客户端并自动跟随窗口"
                    >
                      <input
                        type="checkbox"
                        checked={autoLaunchBoss}
                        disabled={busy}
                        onChange={(e) => {
                          setAutoLaunchBoss(e.target.checked);
                          persistPrefs({ auto_launch_boss: e.target.checked });
                        }}
                      />
                      <span>登录时打开 BOSS</span>
                    </label>
                  </div>

                  <div className="auth-advanced-footer">
                    <span className="auth-footer__sec">
                      <ShieldCheck size={12} />
                      本机加密保护 · 无明文落盘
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
              )}
            </div>
          </form>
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
 * Account and permission controls for Settings.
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
        {isGuest && (
          <div className="platform-strip__row">游客仅可浏览 · 升级正式角色后可托管</div>
        )}
      </div>

      <div className="btn-inline">
        {onRefreshPermissions && (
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
          className="btn btn-secondary btn-xs"
          title="退出云端登录（保留已记住账号密码，返回登录窗）"
          aria-label="退出登录"
          onClick={onLogout}
        >
          <LogOut size={13} />
          退出登录
        </button>
      </div>
    </div>
  );
}
