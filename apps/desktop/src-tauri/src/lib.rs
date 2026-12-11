pub mod alerts;
pub mod dock_geometry;
pub mod dock_manager;
pub mod sidecar;
pub mod single_instance;
pub mod tray;
pub mod updater;

use std::path::PathBuf;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, RunEvent, Runtime, State};

use crate::dock_geometry::{
    DockMode, MIN_WINDOW_PHYSICAL_HEIGHT, MIN_WINDOW_PHYSICAL_WIDTH,
};
use crate::dock_manager::{BossWindowEvent, DockManager};
use crate::sidecar::SidecarManager;
use crate::single_instance::{detect_legacy_conflicts, SingleInstanceGuard};
use crate::updater::{verify_release_artifact, UpdateManifest};

pub const TAURI_EVENT_BOSS_WINDOW: &str = "event:boss_window";
pub const TAURI_EVENT_HEALTH_ALERT: &str = "event:health_alert";

/// Convert a JSON-RPC push method name (e.g. `event.boss_window`) into a valid Tauri 2 event name
/// (`event:boss_window`). Tauri 2 rejects dots `.` and only allows `[A-Za-z0-9\-/:_]`.
pub fn tauri_event_name(rpc_method: &str) -> String {
    rpc_method.replace('.', ":")
}

pub struct AppState {
    pub dock: DockManager,
    pub sidecar: SidecarManager,
    pub legacy_conflicts: Mutex<Vec<String>>,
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
    state: State<'_, AppState>,
    method: String,
    params: Option<Value>,
) -> Result<Value, String> {
    let payload = params.unwrap_or_else(|| json!({}));
    invoke_sidecar_rpc(state.sidecar.clone(), method, payload).await
}

#[tauri::command]
async fn recall_boss(state: State<'_, AppState>) -> Result<Value, String> {
    invoke_sidecar_rpc(
        state.sidecar.clone(),
        "system.recall_boss".to_string(),
        json!({}),
    )
    .await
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
    check_screenshot: Option<bool>,
    check_selectors: Option<bool>,
) -> Result<Value, String> {
    let payload = json!({
        "inspect": inspect.unwrap_or(false),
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
    sync_window_taskbar_visibility(&app, enabled);
    let _ = app.emit(TAURI_EVENT_BOSS_WINDOW, &ev);
    Ok(ev)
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
fn wake_boss_client(state: State<'_, AppState>) -> Result<String, String> {
    state.dock.wake_boss_client()
}

#[tauri::command]
fn open_desktop_dir(subdir: Option<String>) -> Result<String, String> {
    open_desktop_config_directory(subdir.as_deref())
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

    let release_channel = std::env::var("BOSS_HOSTING_RELEASE_CHANNEL")
        .ok()
        .filter(|s| s.eq_ignore_ascii_case("beta") || s.eq_ignore_ascii_case("stable"))
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_else(|| {
            option_env!("BOSS_HOSTING_RELEASE_CHANNEL")
                .map(|s| s.trim().to_ascii_lowercase())
                .filter(|s| s == "beta" || s == "stable")
                .unwrap_or_else(|| "stable".to_string())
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

/// Gracefully stop the sidecar runner, restore any pinned BOSS window, and exit the host.
pub fn perform_safe_exit<R: Runtime>(app: &AppHandle<R>) {
    let state = app.state::<AppState>();
    if state.sidecar.is_connected() {
        let _ = state.sidecar.call_rpc("run.stop", json!({}));
    }
    state.dock.shutdown_and_restore();
    state.sidecar.shutdown();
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
        sidecar: SidecarManager::new(),
        legacy_conflicts: Mutex::new(initial_conflicts.clone()),
        _single_instance: Mutex::new(Some(single_guard)),
    };

    let app = tauri::Builder::default()
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            rpc_call,
            recall_boss,
            acknowledge_anomaly,
            get_anomaly_status,
            set_dock_mode,
            set_dock_pinned,
            dock_pointer_enter,
            dock_pointer_leave,
            set_input_focus_mode,
            set_standalone_auth_mode,
            resize_standalone_auth_window,
            start_window_drag,
            minimize_window,
            get_dock_status,
            wake_boss_client,
            open_desktop_dir,
            check_legacy_conflicts,
            get_host_info,
            verify_update_manifest,
            safe_exit,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            tray::setup_tray(&handle)?;

            let state = app.state::<AppState>();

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
                }
            }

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

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            let state = app_handle.state::<AppState>();
            state.dock.shutdown_and_restore();
            state.sidecar.shutdown();
        }
    });
}
