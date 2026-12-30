pub mod alerts;
pub mod dock_geometry;
pub mod dock_manager;
mod engine_digest;
pub mod fetch_overlay;
pub mod hud_bar;
pub mod sidecar;
pub mod single_instance;
mod startup;
pub mod tray;
pub mod updater;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Mutex};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, RunEvent, Runtime, State, WindowEvent};

use crate::alerts::{
    dispatch_deduped_alert_toast, spawn_windows_toast, AlertNotificationDeduper,
};
use crate::dock_geometry::{
    DockMode, MIN_WINDOW_PHYSICAL_HEIGHT, MIN_WINDOW_PHYSICAL_WIDTH,
};
use crate::dock_manager::{BossWindowEvent, DockManager};
use crate::fetch_overlay::BossFetchOverlayManager;
use crate::hud_bar::{HudBarController, HudBarStatePayload};
use crate::sidecar::SidecarManager;
use crate::single_instance::{detect_legacy_conflicts, SingleInstanceGuard};
use crate::updater::{verify_release_artifact, UpdateManifest};

pub const TAURI_EVENT_BOSS_WINDOW: &str = "event:boss_window";
pub const TAURI_EVENT_HEALTH_ALERT: &str = "event:health_alert";
pub const TAURI_EVENT_HUD_STATE: &str = "event:hud_state";
pub const HUD_BAR_WINDOW_LABEL: &str = "hud_bar";

/// Convert a JSON-RPC push method name (e.g. `event.boss_window`) into a valid Tauri 2 event name
/// (`event:boss_window`). Tauri 2 rejects dots `.` and only allows `[A-Za-z0-9\-/:_]`.
pub fn tauri_event_name(rpc_method: &str) -> String {
    rpc_method.replace('.', ":")
}

pub struct AppState {
    pub dock: DockManager,
    pub fetch_overlay: BossFetchOverlayManager,
    pub hud_bar: HudBarController,
    pub sidecar: SidecarManager,
    pub alert_notifier: AlertNotificationDeduper,
    pub legacy_conflicts: Mutex<Vec<String>>,
    pub exit_cleanup_started: AtomicBool,
    pub hud_visible: AtomicBool,
    hud_required: AtomicBool,
    _single_instance: Mutex<Option<SingleInstanceGuard>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HostInfo {
    pub app_version: String,
    pub release_channel: String,
    pub sidecar_connected: bool,
    pub legacy_conflicts: Vec<String>,
    pub updater_pubkey_configured: bool,
}

async fn invoke_sidecar_rpc(
    sidecar: SidecarManager,
    method: String,
    payload: Value,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || sidecar.call_rpc(&method, payload))
        .await
        .map_err(|e| format!("RPC worker join error: {e}"))?
}

#[tauri::command]
async fn rpc_call(
    app: AppHandle,
    state: State<'_, AppState>,
    method: String,
    params: Option<Value>,
) -> Result<Value, String> {
    let payload = params.unwrap_or_else(|| json!({}));
    let background = method == "run.switch_display" && payload["target"] == "background";
    if background && app.get_webview_window(HUD_BAR_WINDOW_LABEL).is_none() {
        return Err("悬浮看板不可用，已保留前台窗口".to_string());
    }
    let result = invoke_sidecar_rpc(state.sidecar.clone(), method, payload).await?;
    if background && result["ok"] == true && result["background_hidden"] == true {
        let _ = set_hud_bar_visible_inner(&app, true);
        if !app.get_webview_window(HUD_BAR_WINDOW_LABEL)
            .is_some_and(|window| window.is_visible().unwrap_or(false))
        {
            let _ = invoke_sidecar_rpc(state.sidecar.clone(), "run.switch_display".to_string(),
                json!({"target":"show_taskbar"})).await;
            return Err("悬浮看板未显示，已取消后台运行".to_string());
        }
    }
    Ok(result)
}

#[tauri::command]
async fn recall_boss(app: AppHandle, state: State<'_, AppState>) -> Result<Value, String> {
    let res = invoke_sidecar_rpc(
        state.sidecar.clone(),
        "system.recall_boss".to_string(),
        json!({}),
    )
    .await;
    let _ = set_hud_bar_visible_inner(&app, false);
    relax_window_min_size_for_docking(&app);
    let ev = state.dock.focus_boss_on_primary_and_sync_sidebar();
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    res
}

#[tauri::command]
fn focus_boss_on_primary(app: AppHandle, state: State<'_, AppState>) -> BossWindowEvent {
    let _ = set_hud_bar_visible_inner(&app, false);
    relax_window_min_size_for_docking(&app);
    if !state.dock.is_standalone_auth() && state.dock.current_mode() == DockMode::DetachedHidden {
        let _ = state.dock.set_mode(DockMode::DockedDrawer);
    }
    let ev = state.dock.focus_boss_on_primary_and_sync_sidebar();
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    ev
}

#[tauri::command]
async fn acknowledge_anomaly(
    state: State<'_, AppState>,
    code: Option<String>,
) -> Result<Value, String> {
    let payload = match code {
        Some(c) if !c.trim().is_empty() => json!({ "code": c.trim() }),
        _ => json!({}),
    };
    invoke_sidecar_rpc(
        state.sidecar.clone(),
        "anomaly.acknowledge".to_string(),
        payload,
    )
    .await
}

#[tauri::command]
async fn get_anomaly_status(
    state: State<'_, AppState>,
    inspect: Option<bool>,
    clear_if_resolved: Option<bool>,
    check_screenshot: Option<bool>,
    check_selectors: Option<bool>,
) -> Result<Value, String> {
    let payload = json!({
        "inspect": inspect.unwrap_or(false),
        "clear_if_resolved": clear_if_resolved.unwrap_or(false),
        "check_screenshot": check_screenshot.unwrap_or(false),
        "check_selectors": check_selectors.unwrap_or(false),
    });
    invoke_sidecar_rpc(state.sidecar.clone(), "anomaly.status".to_string(), payload).await
}

/// Clear any large minimum window width on the Tauri WebviewWindow so Win32 WM_GETMINMAXINFO
/// never blocks `SetWindowPos` from shrinking the collapsed edge strip to `round(10.0 * scale)`.
pub fn relax_window_min_size_for_docking<R: Runtime>(app: &AppHandle<R>) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.set_min_size(Some(tauri::Size::Physical(tauri::PhysicalSize::new(
            MIN_WINDOW_PHYSICAL_WIDTH,
            MIN_WINDOW_PHYSICAL_HEIGHT,
        ))));
    }
}

#[tauri::command]
fn set_dock_mode(
    app: AppHandle,
    state: State<'_, AppState>,
    mode: DockMode,
) -> Result<BossWindowEvent, String> {
    if mode == DockMode::DockedStrip {
        relax_window_min_size_for_docking(&app);
    }
    state.dock.set_mode(mode)
}

#[tauri::command]
fn set_dock_pinned(state: State<'_, AppState>, pinned: bool) -> Result<BossWindowEvent, String> {
    state.dock.set_pinned(pinned)
}

#[tauri::command]
fn dock_pointer_enter(state: State<'_, AppState>) -> Result<Option<BossWindowEvent>, String> {
    state.dock.handle_pointer_enter()
}

#[tauri::command]
fn dock_pointer_leave(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Option<BossWindowEvent>, String> {
    relax_window_min_size_for_docking(&app);
    state.dock.handle_pointer_leave()
}

#[tauri::command]
fn set_input_focus_mode(state: State<'_, AppState>, enabled: bool) -> Result<(), String> {
    state.dock.set_input_focus_mode(enabled)
}

/// Sync Windows taskbar visibility via Tauri's `set_skip_taskbar` (`ITaskbarList`).
/// Standalone login window is always visible in the taskbar; docked companion sidebar skips it.
pub fn sync_window_taskbar_visibility<R: Runtime>(app: &AppHandle<R>, show_in_taskbar: bool) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.set_skip_taskbar(!show_in_taskbar);
    }
}

const RESTART_WINDOW_PREFIX: &str = "boss_restart_";

fn restart_window_label(wait_id: &str) -> Result<String, String> {
    if wait_id.len() != 32 || !wait_id.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err("重启等待编号无效".into());
    }
    Ok(format!("{RESTART_WINDOW_PREFIX}{wait_id}"))
}

/// Like the updater, create this WebView off the main thread. Do not show it
/// until the view has checked the live wait ID, so a slow WebView cannot
/// cover a QR window which arrived while the runtime was starting.
#[tauri::command]
async fn open_restart_window(app: AppHandle, wait_id: String) -> Result<(), String> {
    let label = restart_window_label(&wait_id)?;
    if app.get_webview_window(&label).is_some() {
        return Ok(());
    }
    let url = format!("index.html?view=restart&wait={wait_id}");
    tauri::WebviewWindowBuilder::new(&app, &label, tauri::WebviewUrl::App(url.into()))
        .title("招呼托管平台 · BOSS 重启")
        .inner_size(520.0, 360.0)
        .min_inner_size(360.0, 280.0)
        .center()
        .visible(false)
        .focused(false)
        .always_on_top(false)
        .skip_taskbar(false)
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[tauri::command]
async fn close_restart_window(app: AppHandle, state: State<'_, AppState>, wait_id: String) -> Result<(), String> {
    let label = restart_window_label(&wait_id)?;
    state.dock.set_restart_wait_visible(wait_id, false, true);
    if let Some(win) = app.get_webview_window(&label) {
        // Programmatic cleanup is not a user cancellation.
        win.destroy().map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn set_restart_wait_visible(window: tauri::WebviewWindow, state: State<'_, AppState>,
                            wait_id: String, visible: bool) -> Result<(), String> {
    let detached = window.label() == restart_window_label(&wait_id)?;
    if !detached && window.label() != "main" {
        return Err("重启等待窗口不匹配".into());
    }
    if detached && visible && !window.is_visible().unwrap_or(false) {
        // Never take activation from a BOSS login or challenge which appeared
        // in the short interval between the status query and the first paint.
        #[cfg(windows)]
        {
            use windows::Win32::Foundation::HWND;
            use windows::Win32::UI::WindowsAndMessaging::{ShowWindow, SW_SHOWNOACTIVATE};
            let hwnd = window.hwnd().map_err(|e| e.to_string())?;
            unsafe { let _ = ShowWindow(HWND(hwnd.0 as _), SW_SHOWNOACTIVATE); }
        }
        #[cfg(not(windows))]
        window.show().map_err(|e| e.to_string())?;
    }
    state.dock.set_restart_wait_visible(wait_id, visible, detached);
    Ok(())
}

#[tauri::command]
fn set_standalone_auth_mode(
    app: AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<BossWindowEvent, String> {
    if !enabled {
        relax_window_min_size_for_docking(&app);
    }
    let ev = state.dock.set_standalone_auth_mode(enabled)?;
    sync_window_taskbar_visibility(&app, enabled || !ev.attached);
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    Ok(ev)
}

/// Unconditionally restore, clamp to a valid active monitor work area, unhide, and focus
/// the main/login window (used by tray clicks, tray menu「显示主窗口」, second-instance wake,
/// and frontend ErrorBoundary recovery).
pub fn show_and_focus_main_window<R: Runtime>(
    app: &AppHandle<R>,
) -> Result<BossWindowEvent, String> {
    let state = app.state::<AppState>();
    if !state.dock.is_standalone_auth() && !state.dock.is_bootstrap_hold() {
        relax_window_min_size_for_docking(app);
    }
    let (ev, show_in_taskbar) = state.dock.show_and_focus_main_window()?;
    sync_window_taskbar_visibility(app, show_in_taskbar);
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.unminimize();
        let _ = main_win.show();
        let _ = main_win.set_focus();
    }
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    Ok(ev)
}

#[tauri::command]
fn show_main_window(app: AppHandle) -> Result<BossWindowEvent, String> {
    show_and_focus_main_window(&app)
}

#[tauri::command]
fn ensure_main_window_visible(app: AppHandle, state: State<'_, AppState>) -> Result<bool, String> {
    let revealed = state.dock.ensure_visible_if_bootstrapping();
    if revealed {
        sync_window_taskbar_visibility(&app, true);
        if let Some(main_win) = app.get_webview_window("main") {
            let _ = main_win.unminimize();
            let _ = main_win.show();
            let _ = main_win.set_focus();
        }
    }
    Ok(revealed)
}

#[tauri::command]
fn resize_standalone_auth_window(
    state: State<'_, AppState>,
    logical_height: u32,
    recenter: Option<bool>,
) -> Result<(), String> {
    state
        .dock
        .resize_standalone_auth_window(logical_height, recenter.unwrap_or(false))
}

#[tauri::command]
fn start_window_drag(app: AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("main") {
        win.start_dragging()
            .map_err(|e| format!("窗口拖动失败：{e}"))?;
    }
    Ok(())
}

#[tauri::command]
async fn show_update_window(app: AppHandle) -> Result<(), String> {
    const LABEL: &str = "update_notice";
    if let Some(win) = app.get_webview_window(LABEL) {
        win.show().map_err(|e| e.to_string())?;
        win.unminimize().map_err(|e| e.to_string())?;
        win.set_focus().map_err(|e| e.to_string())?;
        return win.emit("update:refresh", ()).map_err(|e| e.to_string());
    }
    tauri::WebviewWindowBuilder::new(
        &app, LABEL, tauri::WebviewUrl::App("index.html?view=update".into()),
    )
    .title("招呼托管平台 · 版本更新")
    .inner_size(450.0, 390.0)
    .center()
    .resizable(false)
    .always_on_top(true)
    .skip_taskbar(false)
    .build()
    .map(|_| ())
    .map_err(|e| e.to_string())
}

#[tauri::command]
fn minimize_window(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    if state.dock.is_standalone_auth() {
        sync_window_taskbar_visibility(&app, true);
    }
    if let Some(win) = app.get_webview_window("main") {
        win.minimize()
            .map_err(|e| format!("窗口最小化失败：{e}"))?;
    }
    Ok(())
}

#[tauri::command]
fn get_dock_status(state: State<'_, AppState>) -> Result<BossWindowEvent, String> {
    Ok(state.dock.current_status())
}

#[tauri::command]
async fn wake_boss_client(app: AppHandle, startup: Option<bool>) -> Result<String, String> {
    let startup = startup.unwrap_or(false);
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<AppState>();
        state.dock.wake_boss_client(startup).or_else(|original| {
            let info = state.sidecar.call_rpc("system.find_boss", serde_json::json!({}))?;
            let path = std::path::Path::new(info["path"].as_str().unwrap_or(""));
            if !path.is_absolute() || !path.is_file()
                || !path.file_name().and_then(|n| n.to_str()).unwrap_or("").eq_ignore_ascii_case("boss-zhipin.exe")
            {
                return Err(original);
            }
            #[cfg(windows)]
            return state.dock.launch_verified_boss(path, startup);
            #[cfg(not(windows))]
            Err(original)
        })
    })
        .await
        .map_err(|e| format!("BOSS launch worker join error: {e}"))?
}

#[tauri::command]
fn open_desktop_dir(subdir: Option<String>) -> Result<String, String> {
    open_desktop_config_directory(subdir.as_deref())
}

/// Strictly validate an external HTTP/HTTPS URL before opening it in the system default browser.
pub fn validate_external_http_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("外部链接地址不能为空".to_string());
    }
    let lower = trimmed.to_ascii_lowercase();
    if !(lower.starts_with("https://") || lower.starts_with("http://")) {
        return Err("仅允许打开 http:// 或 https:// 网页链接".to_string());
    }
    if trimmed.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("外部链接包含非法空白或控制字符".to_string());
    }
    if trimmed.contains('"') || trimmed.contains('\'') || trimmed.contains('`') {
        return Err("外部链接包含非法引号字符".to_string());
    }
    Ok(trimmed.to_string())
}

#[tauri::command]
fn open_external_url(url: String) -> Result<String, String> {
    let validated = validate_external_http_url(&url)?;
    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::Foundation::HWND;
        use windows::Win32::UI::Shell::ShellExecuteW;
        use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

        let verb: Vec<u16> = "open\0".encode_utf16().collect();
        let target: Vec<u16> = validated.encode_utf16().chain(std::iter::once(0)).collect();
        let ret = unsafe {
            ShellExecuteW(
                HWND::default(),
                PCWSTR(verb.as_ptr()),
                PCWSTR(target.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            )
        };
        if (ret.0 as isize) <= 32 {
            return Err(format!(
                "无法调用系统默认浏览器打开页面（错误码 {}）",
                ret.0 as isize
            ));
        }
    }
    Ok(validated)
}

#[tauri::command]
fn check_legacy_conflicts(state: State<'_, AppState>) -> Vec<String> {
    let conflicts = detect_legacy_conflicts();
    if let Ok(mut slot) = state.legacy_conflicts.lock() {
        *slot = conflicts.clone();
    }
    conflicts
}

#[tauri::command]
fn get_host_info(app: AppHandle, state: State<'_, AppState>) -> HostInfo {
    let conflicts = state
        .legacy_conflicts
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default();
    let pubkey_configured = app
        .config()
        .plugins
        .0
        .get("updater")
        .and_then(|v| v.get("pubkey"))
        .and_then(|v| v.as_str())
        .map(|s| !s.trim().is_empty())
        .unwrap_or(false);

    let default_channel = if env!("CARGO_PKG_VERSION").contains('-') {
        "beta"
    } else {
        "stable"
    };
    let release_channel = std::env::var("BOSS_HOSTING_RELEASE_CHANNEL")
        .ok()
        .filter(|s| s.eq_ignore_ascii_case("beta") || s.eq_ignore_ascii_case("stable"))
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_else(|| {
            option_env!("BOSS_HOSTING_RELEASE_CHANNEL")
                .map(|s| s.trim().to_ascii_lowercase())
                .filter(|s| s == "beta" || s == "stable")
                .unwrap_or_else(|| default_channel.to_string())
        });

    HostInfo {
        app_version: env!("CARGO_PKG_VERSION").to_string(),
        release_channel,
        sidecar_connected: state.sidecar.is_connected(),
        legacy_conflicts: conflicts,
        updater_pubkey_configured: pubkey_configured,
    }
}

#[tauri::command]
fn verify_update_manifest(
    pubkey_hex: String,
    manifest: UpdateManifest,
    payload_hex: String,
) -> Result<bool, String> {
    let bytes = hex::decode(payload_hex.trim())
        .map_err(|e| format!("invalid artifact payload hex: {e}"))?;
    verify_release_artifact(&pubkey_hex, &manifest, &bytes)
        .map(|_| true)
        .map_err(|e| e.to_string())
}

/// Show or hide the primary-monitor top floating HUD bar window and broadcast `event:hud_state`.
pub fn set_hud_bar_visible_inner<R: Runtime>(
    app: &AppHandle<R>,
    visible: bool,
) -> Result<bool, String> {
    let state = app.state::<AppState>();
    // Recall, docking and the HUD close button must not hide an active session.
    if !visible && state.hud_required.load(Ordering::SeqCst)
        && !state.exit_cleanup_started.load(Ordering::SeqCst)
    {
        return Ok(true);
    }
    let payload = state.hud_bar.set_visible(app, visible)?;
    state.hud_visible.store(payload.visible, Ordering::SeqCst);
    Ok(payload.visible)
}

#[tauri::command]
fn set_hud_bar_visible(app: AppHandle, visible: bool, hosting: Option<bool>) -> Result<bool, String> {
    if let Some(active) = hosting {
        app.state::<AppState>().hud_required.store(active, Ordering::SeqCst);
    }
    if !visible {
        app.state::<AppState>().dock.cancel_hud_restore();
    }
    set_hud_bar_visible_inner(&app, visible)
}

#[tauri::command]
fn get_hud_bar_visible(state: State<'_, AppState>) -> bool {
    state.hud_visible.load(Ordering::SeqCst)
}

#[tauri::command]
fn get_hud_bar_state(state: State<'_, AppState>) -> HudBarStatePayload {
    state.hud_bar.current_state()
}

#[tauri::command]
fn hud_bar_pointer_enter(app: AppHandle, state: State<'_, AppState>) -> HudBarStatePayload {
    state.hud_bar.handle_pointer_enter(&app)
}

#[tauri::command]
fn hud_bar_pointer_leave(state: State<'_, AppState>) -> HudBarStatePayload {
    state.hud_bar.handle_pointer_leave()
}

#[tauri::command]
fn hud_bar_alert_peek(
    app: AppHandle,
    state: State<'_, AppState>,
    duration_ms: Option<u64>,
) -> HudBarStatePayload {
    state.hud_bar.trigger_alert_peek(&app, duration_ms)
}

#[tauri::command]
async fn restore_from_hud(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Value, String> {
    let sidecar = state.sidecar.clone();
    let rpc_res = if sidecar.is_connected() {
        invoke_sidecar_rpc(
            sidecar,
            "run.switch_display".to_string(),
            json!({ "target": "primary", "source": "hud" }),
        )
        .await
    } else {
        Ok(json!({ "ok": true, "display_target": "primary", "on_secondary_display": false }))
    };
    if rpc_res.is_err() {
        let _ = state.dock.move_boss_to_primary_fallback();
    }
    relax_window_min_size_for_docking(&app);
    if !state.dock.is_standalone_auth() {
        if let Ok(ev) = state.dock.set_mode(DockMode::DockedDrawer) {
            let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
        }
    }
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.show();
    }
    let ev = state.dock.focus_boss_on_primary_and_sync_sidebar();
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    // The sidebar can be suspended while hidden. Replay the confirmed display
    // after showing it without overwriting the current hosting counters.
    if let Ok(result) = &rpc_res {
        if result["ok"] == true && result["display_target"] == "primary" {
            let _ = app.emit("event:display_sync", json!({
                "display_target": "primary", "on_secondary_display": false,
                "display_revision": result["display_revision"], "background_hidden": false
            }));
        }
    }
    rpc_res
}

#[tauri::command]
fn notify_system_alert(
    state: State<'_, AppState>,
    code: String,
    title: String,
    detail: String,
    event_key: Option<String>,
) -> bool {
    let _ = event_key;
    dispatch_deduped_alert_toast(
        &state.alert_notifier,
        &code,
        &title,
        &detail,
        |t, d| spawn_windows_toast(t, d),
    )
}

#[tauri::command]
fn clear_system_alert_state(state: State<'_, AppState>, code: String) {
    let _ = state.alert_notifier.clear_episode(&code);
}

#[tauri::command]
fn safe_exit(app: AppHandle) {
    perform_safe_exit(&app);
}

/// Resolve and open `Desktop\自动招呼\<subdir>` in Windows Explorer.
pub fn open_desktop_config_directory(subdir: Option<&str>) -> Result<String, String> {
    let base = resolve_desktop_base_dir()
        .ok_or_else(|| "无法定位桌面路径".to_string())?
        .join("自动招呼");
    let target = match subdir {
        Some(sub) if !sub.trim().is_empty() => base.join(sub.trim()),
        _ => base,
    };

    if !target.exists() {
        let _ = std::fs::create_dir_all(&target);
    }

    #[cfg(windows)]
    {
        std::process::Command::new("explorer.exe")
            .arg(&target)
            .spawn()
            .map_err(|e| format!("打开目录失败：{e}"))?;
    }

    Ok(target.to_string_lossy().to_string())
}

fn resolve_desktop_base_dir() -> Option<PathBuf> {
    if let Ok(profile) = std::env::var("USERPROFILE") {
        let p = PathBuf::from(profile).join("Desktop");
        if p.exists() {
            return Some(p);
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        let p = PathBuf::from(home).join("Desktop");
        if p.exists() {
            return Some(p);
        }
    }
    None
}

/// Execute the idempotent 3-stage exit cleanup sequence:
/// 1) Move BOSS & desktop app window safely onto the primary monitor work area.
/// 2) Close/disable ONLY the virtual secondary display (never physical monitors).
/// 3) Gracefully shut down the Sidecar process.
pub fn execute_exit_sequence<F1, F2, F3>(
    flag: &AtomicBool,
    move_to_primary: F1,
    close_virtual_display: F2,
    shutdown_sidecar: F3,
) -> bool
where
    F1: FnOnce(),
    F2: FnOnce(),
    F3: FnOnce(),
{
    if flag.swap(true, Ordering::SeqCst) {
        return false;
    }
    move_to_primary();
    close_virtual_display();
    shutdown_sidecar();
    true
}

/// Run the idempotent, timeout-guarded exit cleanup before terminating the host process.
pub fn run_exit_cleanup<R: Runtime>(app: &AppHandle<R>) {
    let state = app.state::<AppState>();
    if state.exit_cleanup_started.swap(true, Ordering::SeqCst) {
        return;
    }

    // Keep potentially slow display restoration and sidecar shutdown off screen.
    if let Some(main) = app.get_webview_window("main") {
        let _ = main.hide();
    }
    // Step 0: Hide any active BOSS fetch overlay and top floating HUD bar cleanly.
    state.fetch_overlay.force_hide();
    let _ = set_hud_bar_visible_inner(app, false);
    state.hud_bar.shutdown();

    // Step 1: Restore pinned BOSS geometry and pull BOSS + app window safely onto primary work area.
    state.dock.prepare_exit_to_primary();

    // Step 2: Ask Sidecar (with bounded timeout) to stop any active loop, confirm BOSS is on
    // primary, and close ONLY the virtual secondary display before shutting down Sidecar.
    if state.sidecar.is_connected() {
        let sidecar_clone = state.sidecar.clone();
        let (done_tx, done_rx) = mpsc::channel::<()>();
        let _ = std::thread::Builder::new()
            .name("boss-exit-cleanup".to_string())
            .spawn(move || {
                let _ = sidecar_clone.call_rpc_with_timeout(
                    "system.prepare_exit",
                    json!({ "timeout_seconds": 1.8 }),
                    Duration::from_secs(9),
                );
                let _ = done_tx.send(());
            });
        let _ = done_rx.recv_timeout(Duration::from_secs(10));
    }

    // Step 3: Gracefully terminate the Sidecar pipe & child process.
    state.sidecar.shutdown();
}

/// Gracefully return BOSS to primary, disable virtual display if active, stop sidecar, and exit.
pub fn perform_safe_exit<R: Runtime>(app: &AppHandle<R>) {
    run_exit_cleanup(app);
    app.exit(0);
}

#[cfg(windows)]
fn enable_per_monitor_dpi_v2() {
    use windows::Win32::UI::HiDpi::{
        SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    };
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
}

#[cfg(not(windows))]
fn enable_per_monitor_dpi_v2() {}

pub fn run() {
    let verify_only = std::env::args_os().skip(1).any(|arg| arg == "--verify-installed-pair");
    if let Err(message) = startup::launch(verify_only, run_application) {
        if verify_only {
            eprintln!("{message}");
        } else {
            startup::show_recovery(message);
        }
        std::process::exit(1);
    }
}

fn run_application() {
    enable_per_monitor_dpi_v2();

    let single_guard = match SingleInstanceGuard::acquire() {
        Ok(Some(guard)) => guard,
        Ok(None) => {
            // Another Boss Hosting Desktop instance is already running.
            return;
        }
        Err(_) => return,
    };

    let initial_conflicts = detect_legacy_conflicts();

    let app_state = AppState {
        dock: DockManager::new(),
        fetch_overlay: BossFetchOverlayManager::new(),
        hud_bar: HudBarController::new(),
        sidecar: SidecarManager::new(),
        alert_notifier: AlertNotificationDeduper::new(),
        legacy_conflicts: Mutex::new(initial_conflicts.clone()),
        exit_cleanup_started: AtomicBool::new(false),
        hud_visible: AtomicBool::new(false),
        hud_required: AtomicBool::new(false),
        _single_instance: Mutex::new(Some(single_guard)),
    };

    let app = tauri::Builder::default()
        .manage(app_state)
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == HUD_BAR_WINDOW_LABEL {
                    api.prevent_close();
                    let _ = set_hud_bar_visible_inner(window.app_handle(), false);
                } else if let Some(id) = window.label().strip_prefix(RESTART_WINDOW_PREFIX) {
                    // The title bar's close button only cancels this restart.
                    let state = window.state::<AppState>();
                    state.dock.set_restart_wait_visible(id.into(), false, true);
                    let sidecar = state.sidecar.clone();
                    let params = json!({"wait_id": id, "action": "cancel"});
                    tauri::async_runtime::spawn(async move {
                        let _ = invoke_sidecar_rpc(sidecar, "system.restart_wait_action".into(), params).await;
                    });
                } else if window.label() == "main" {
                    // The hidden HUD and tray can keep the runtime and instance
                    // lock alive after the main WebView disappears.
                    api.prevent_close();
                    perform_safe_exit(window.app_handle());
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            rpc_call,
            recall_boss,
            focus_boss_on_primary,
            acknowledge_anomaly,
            get_anomaly_status,
            set_dock_mode,
            set_dock_pinned,
            dock_pointer_enter,
            dock_pointer_leave,
            set_input_focus_mode,
            set_restart_wait_visible,
            open_restart_window,
            close_restart_window,
            set_standalone_auth_mode,
            show_main_window,
            ensure_main_window_visible,
            resize_standalone_auth_window,
            start_window_drag,
            show_update_window,
            minimize_window,
            get_dock_status,
            wake_boss_client,
            open_desktop_dir,
            open_external_url,
            check_legacy_conflicts,
            get_host_info,
            verify_update_manifest,
            set_hud_bar_visible,
            get_hud_bar_visible,
            get_hud_bar_state,
            hud_bar_pointer_enter,
            hud_bar_pointer_leave,
            hud_bar_alert_peek,
            restore_from_hud,
            notify_system_alert,
            clear_system_alert_state,
            safe_exit,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            if let Err(error) = tray::setup_tray(&handle) {
                eprintln!("System tray icon registration failed: {error}");
            }

            let state = app.state::<AppState>();

            // Wake and foreground the existing main/login window whenever a second instance launches.
            if let Ok(guard_slot) = state._single_instance.lock() {
                if let Some(ref guard) = *guard_slot {
                    let app_for_wake = handle.clone();
                    guard.start_activation_listener(move || {
                        let state = app_for_wake.state::<AppState>();
                        if state.exit_cleanup_started.load(Ordering::SeqCst) {
                            return;
                        }
                        #[cfg(windows)]
                        let action = state.dock.prepare_second_launch();
                        #[cfg(not(windows))]
                        let action = "panel";
                        let _ = app_for_wake.emit("event:second_launch", action);
                        if action == "background" {
                            return;
                        }
                        let app_inner = app_for_wake.clone();
                        let _ = app_for_wake.run_on_main_thread(move || {
                            let state = app_inner.state::<AppState>();
                            if !state.exit_cleanup_started.load(Ordering::SeqCst) {
                                let _ = show_and_focus_main_window(&app_inner);
                                state.dock.signal_reconcile();
                            }
                        });
                    });
                }
            }

            #[cfg(windows)]
            if let Some(main_win) = app.get_webview_window("main") {
                let _ = main_win.set_skip_taskbar(false);
                let _ = main_win.set_min_size(Some(tauri::Size::Physical(
                    tauri::PhysicalSize::new(MIN_WINDOW_PHYSICAL_WIDTH, MIN_WINDOW_PHYSICAL_HEIGHT),
                )));
                if let Ok(hwnd) = main_win.hwnd() {
                    #[allow(clippy::unnecessary_cast)]
                    let raw_hwnd = hwnd.0 as isize;
                    // Hold initial placement until frontend resolves standalone login vs docked mode.
                    state.dock.set_bootstrap_hold(true);
                    state.dock.start(handle.clone(), raw_hwnd);

                    // Startup visibility watchdog: if frontend has not resolved auth/dock mode
                    // within 1.5s, reveal the centered window on the primary work area so startup
                    // can never silently vanish into only a tray icon.
                    let watchdog_handle = handle.clone();
                    let _ = std::thread::Builder::new()
                        .name("boss-bootstrap-visibility-watchdog".to_string())
                        .spawn(move || {
                            std::thread::sleep(Duration::from_millis(1500));
                            let app_inner = watchdog_handle.clone();
                            let _ = watchdog_handle.run_on_main_thread(move || {
                                let st = app_inner.state::<AppState>();
                                if st.dock.ensure_visible_if_bootstrapping() {
                                    sync_window_taskbar_visibility(&app_inner, true);
                                    if let Some(win) = app_inner.get_webview_window("main") {
                                        let _ = win.unminimize();
                                        let _ = win.show();
                                        let _ = win.set_focus();
                                    }
                                }
                            });
                        });
                }
            }

            HudBarController::relax_hud_min_size(&handle);
            state.hud_bar.start(handle.clone());
            state.sidecar.start(handle.clone());

            if !initial_conflicts.is_empty() {
                let _ = handle.emit(
                    TAURI_EVENT_HEALTH_ALERT,
                    json!({
                        "level": "warning",
                        "code": "legacy_instance_conflict",
                        "message": format!(
                            "检测到旧版托管进程互斥锁仍在运行（{}），请先关闭旧版工具以免并发操作同一 BOSS 窗口",
                            initial_conflicts.join(", ")
                        )
                    }),
                );
            }

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Boss Hosting Desktop");

    app.run(|app_handle, event| match event {
        RunEvent::ExitRequested { .. } => {
            run_exit_cleanup(app_handle);
        }
        RunEvent::Exit => {
            tray::remove_tray();
            run_exit_cleanup(app_handle);
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restart_window_names_are_per_wait_and_cannot_target_main_or_hud() {
        let first = restart_window_label(&"1".repeat(32)).unwrap();
        let second = restart_window_label(&"b".repeat(32)).unwrap();
        assert_ne!(first, second);
        assert_eq!(first.strip_prefix(RESTART_WINDOW_PREFIX), Some("1".repeat(32).as_str()));
        for invalid in ["main", "hud_bar", "", "0&view=update", "aabbccddeeff0011aabbccddeeff00zz"] {
            assert!(restart_window_label(invalid).is_err());
        }
    }

    #[test]
    fn test_validate_external_http_url_accepts_register_url_and_blocks_unsafe_schemes() {
        assert_eq!(
            validate_external_http_url("https://platform.example.com/platform/?tab=register").unwrap(),
            "https://platform.example.com/platform/?tab=register"
        );
        assert_eq!(
            validate_external_http_url("http://127.0.0.1:8080/platform/?tab=register").unwrap(),
            "http://127.0.0.1:8080/platform/?tab=register"
        );
        assert!(validate_external_http_url("").is_err());
        assert!(validate_external_http_url("javascript:alert(1)").is_err());
        assert!(validate_external_http_url("file:///C:/Windows/System32/cmd.exe").is_err());
        assert!(validate_external_http_url("https://example.com/?a=1\"&b=2").is_err());
        assert!(validate_external_http_url("https://example.com/a b").is_err());
    }

    #[test]
    fn test_execute_exit_sequence_runs_in_strict_order_and_is_idempotent() {
        use std::cell::RefCell;

        let flag = AtomicBool::new(false);
        let steps: RefCell<Vec<&'static str>> = RefCell::new(Vec::new());
        let ran1 = execute_exit_sequence(
            &flag,
            || steps.borrow_mut().push("move_to_primary"),
            || steps.borrow_mut().push("close_virtual_display"),
            || steps.borrow_mut().push("shutdown_sidecar"),
        );
        assert!(ran1);
        assert_eq!(
            *steps.borrow(),
            vec!["move_to_primary", "close_virtual_display", "shutdown_sidecar"]
        );

        let ran2 = execute_exit_sequence(
            &flag,
            || steps.borrow_mut().push("duplicate_1"),
            || steps.borrow_mut().push("duplicate_2"),
            || steps.borrow_mut().push("duplicate_3"),
        );
        assert!(!ran2);
        assert_eq!(steps.borrow().len(), 3);
    }
}
