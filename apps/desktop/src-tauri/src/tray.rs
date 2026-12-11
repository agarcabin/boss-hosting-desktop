//! System tray integration for Boss Hosting Desktop.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Runtime};

use crate::dock_geometry::DockMode;
use crate::{open_desktop_config_directory, perform_safe_exit, AppState};

pub const MENU_WAKE_BOSS: &str = "tray_wake_boss";
pub const MENU_TOGGLE_SIDEBAR: &str = "tray_toggle_sidebar";
pub const MENU_PAUSE_HOSTING: &str = "tray_pause_hosting";
pub const MENU_OPEN_CONFIG_DIR: &str = "tray_open_config_dir";
pub const MENU_SAFE_EXIT: &str = "tray_safe_exit";

pub fn setup_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let wake_boss = MenuItem::with_id(app, MENU_WAKE_BOSS, "唤起 BOSS 客户端", true, None::<&str>)?;
    let toggle_sidebar = MenuItem::with_id(
        app,
        MENU_TOGGLE_SIDEBAR,
        "展开 / 收起侧边栏",
        true,
        None::<&str>,
    )?;
    let pause_hosting = MenuItem::with_id(app, MENU_PAUSE_HOSTING, "暂停托管", true, None::<&str>)?;
    let open_config = MenuItem::with_id(
        app,
        MENU_OPEN_CONFIG_DIR,
        "打开桌面配置目录",
        true,
        None::<&str>,
    )?;
    let sep = PredefinedMenuItem::separator(app)?;
    let safe_exit = MenuItem::with_id(app, MENU_SAFE_EXIT, "安全退出", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &wake_boss,
            &toggle_sidebar,
            &pause_hosting,
            &open_config,
            &sep,
            &safe_exit,
        ],
    )?;

    let mut builder = TrayIconBuilder::<R>::with_id("boss-hosting-tray")
        .menu(&menu)
        .tooltip("招呼托管桌面端")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| {
            let state = app.state::<AppState>();
            match event.id().as_ref() {
                MENU_WAKE_BOSS => {
                    let _ = state.dock.wake_boss_client();
                }
                MENU_TOGGLE_SIDEBAR => {
                    if state.dock.is_standalone_auth() {
                        if let Ok(ev) = state.dock.set_standalone_auth_mode(true) {
                            crate::sync_window_taskbar_visibility(app, true);
                            let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                        }
                        return;
                    }
                    let current = state.dock.current_mode();
                    let next = match current {
                        DockMode::DockedDrawer | DockMode::PinnedSplit => DockMode::DockedStrip,
                        _ => DockMode::DockedDrawer,
                    };
                    if let Ok(ev) = state.dock.set_mode(next) {
                        let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                    }
                }
                MENU_PAUSE_HOSTING => {
                    let sidecar = state.sidecar.clone();
                    let app_handle = app.clone();
                    std::thread::spawn(move || {
                        let res = sidecar.call_rpc("run.pause", serde_json::json!({}));
                        if let Err(err) = res {
                            let _ = app_handle.emit(
                                crate::TAURI_EVENT_HEALTH_ALERT,
                                serde_json::json!({
                                    "level": "warning",
                                    "code": "tray_pause_failed",
                                    "message": format!("暂停托管请求未送达：{err}")
                                }),
                            );
                        }
                    });
                }
                MENU_OPEN_CONFIG_DIR => {
                    let _ = open_desktop_config_directory(Some("02 招呼配置"));
                }
                MENU_SAFE_EXIT => {
                    perform_safe_exit(app);
                }
                _ => {}
            }
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                let app = tray.app_handle();
                let state = app.state::<AppState>();
                if state.dock.is_standalone_auth() {
                    if let Ok(ev) = state.dock.set_standalone_auth_mode(true) {
                        crate::sync_window_taskbar_visibility(app, true);
                        let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                    }
                    return;
                }
                let current = state.dock.current_mode();
                let next = if current == DockMode::DockedDrawer {
                    DockMode::DockedStrip
                } else {
                    DockMode::DockedDrawer
                };
                if let Ok(ev) = state.dock.set_mode(next) {
                    let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                }
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.show();
                }
            }
        });

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
    }

    let _tray = builder.build(app)?;
    Ok(())
}
