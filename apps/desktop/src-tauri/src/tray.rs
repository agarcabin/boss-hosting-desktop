//! System tray integration for Boss Hosting Desktop.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Runtime};

use crate::dock_geometry::DockMode;
use crate::{open_desktop_config_directory, perform_safe_exit, AppState};

pub const MENU_WAKE_BOSS: &str = "tray_wake_boss";
pub const MENU_TOGGLE_SIDEBAR: &str = "tray_toggle_sidebar";
pub const MENU_SWITCH_PRIMARY: &str = "tray_switch_primary";
pub const MENU_SWITCH_SECONDARY: &str = "tray_switch_secondary";
pub const MENU_PAUSE_HOSTING: &str = "tray_pause_hosting";
pub const MENU_OPEN_CONFIG_DIR: &str = "tray_open_config_dir";
pub const MENU_SAFE_EXIT: &str = "tray_safe_exit";

/// Static specification of tray menu items (id, Chinese label) for UI consistency and unit tests.
pub fn tray_menu_spec() -> Vec<(&'static str, &'static str)> {
    vec![
        (MENU_WAKE_BOSS, "唤起 BOSS 客户端"),
        (MENU_TOGGLE_SIDEBAR, "展开 / 收起侧边栏"),
        (MENU_SWITCH_PRIMARY, "切到主屏"),
        (MENU_SWITCH_SECONDARY, "切到副屏"),
        (MENU_PAUSE_HOSTING, "暂停托管"),
        (MENU_OPEN_CONFIG_DIR, "打开桌面配置目录"),
        (MENU_SAFE_EXIT, "安全退出"),
    ]
}

/// Map a tray display-switch menu item ID to its RPC target (`"primary"` or `"secondary"`).
pub fn resolve_display_switch_target(menu_id: &str) -> Option<&'static str> {
    match menu_id {
        MENU_SWITCH_PRIMARY => Some("primary"),
        MENU_SWITCH_SECONDARY => Some("secondary"),
        _ => None,
    }
}

/// Format a clear, friendly Chinese notice when tray display switching cannot complete.
pub fn format_tray_switch_failure(target: &str, code: &str, detail: &str) -> String {
    let trimmed = detail.trim();
    if !trimmed.is_empty() {
        return trimmed.to_string();
    }
    if target == "secondary" || code == "no_secondary_display" {
        return "当前仅检测到 1 块主显示器，无法切到副屏，请先在托管页「一键自检」中安装/启用虚拟副屏"
            .to_string();
    }
    "切换主屏暂未完成，请确认 BOSS 客户端已启动后重试".to_string()
}

pub fn setup_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let wake_boss = MenuItem::with_id(app, MENU_WAKE_BOSS, "唤起 BOSS 客户端", true, None::<&str>)?;
    let toggle_sidebar = MenuItem::with_id(
        app,
        MENU_TOGGLE_SIDEBAR,
        "展开 / 收起侧边栏",
        true,
        None::<&str>,
    )?;
    let switch_primary = MenuItem::with_id(app, MENU_SWITCH_PRIMARY, "切到主屏", true, None::<&str>)?;
    let switch_secondary =
        MenuItem::with_id(app, MENU_SWITCH_SECONDARY, "切到副屏", true, None::<&str>)?;
    let pause_hosting = MenuItem::with_id(app, MENU_PAUSE_HOSTING, "暂停托管", true, None::<&str>)?;
    let open_config = MenuItem::with_id(
        app,
        MENU_OPEN_CONFIG_DIR,
        "打开桌面配置目录",
        true,
        None::<&str>,
    )?;
    let sep_display = PredefinedMenuItem::separator(app)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let safe_exit = MenuItem::with_id(app, MENU_SAFE_EXIT, "安全退出", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &wake_boss,
            &toggle_sidebar,
            &sep_display,
            &switch_primary,
            &switch_secondary,
            &pause_hosting,
            &open_config,
            &sep,
            &safe_exit,
        ],
    )?;

    let mut builder = TrayIconBuilder::<R>::with_id("boss-hosting-tray")
        .menu(&menu)
        .tooltip("招呼托管平台桌面端")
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
                MENU_SWITCH_PRIMARY | MENU_SWITCH_SECONDARY => {
                    if let Some(target) = resolve_display_switch_target(event.id().as_ref()) {
                        let sidecar = state.sidecar.clone();
                        let app_handle = app.clone();
                        std::thread::spawn(move || {
                            let res = sidecar.call_rpc(
                                "run.switch_display",
                                serde_json::json!({ "target": target }),
                            );
                            match res {
                                Ok(val) => {
                                    let ok = val
                                        .get("ok")
                                        .and_then(|v| v.as_bool())
                                        .unwrap_or(false);
                                    if ok {
                                        let on_sec = target == "secondary"
                                            || val
                                                .get("on_secondary_display")
                                                .and_then(|v| v.as_bool())
                                                .unwrap_or(false);
                                        let _ = crate::set_hud_bar_visible_inner(&app_handle, on_sec);
                                        let st = app_handle.state::<AppState>();
                                        st.dock.signal_reconcile();
                                        std::thread::sleep(std::time::Duration::from_millis(160));
                                        st.dock.signal_reconcile();
                                    } else {
                                        let code = val
                                            .get("code")
                                            .and_then(|v| v.as_str())
                                            .unwrap_or("tray_switch_display_failed");
                                        let raw_msg = val
                                            .get("message")
                                            .and_then(|v| v.as_str())
                                            .unwrap_or("");
                                        let friendly =
                                            format_tray_switch_failure(target, code, raw_msg);
                                        let title = if target == "secondary" {
                                            "切到副屏提示"
                                        } else {
                                            "切到主屏提示"
                                        };
                                        crate::alerts::spawn_windows_toast(title, &friendly);
                                        let _ = app_handle.emit(
                                            crate::TAURI_EVENT_HEALTH_ALERT,
                                            serde_json::json!({
                                                "level": "warning",
                                                "severity": "warning",
                                                "code": code,
                                                "title": title,
                                                "detail": friendly,
                                                "message": friendly,
                                                "requires_manual_resume": false
                                            }),
                                        );
                                    }
                                }
                                Err(err) => {
                                    if target == "primary" {
                                        let st = app_handle.state::<AppState>();
                                        if st.dock.move_boss_to_primary_fallback().is_ok() {
                                            return;
                                        }
                                    }
                                    let title = if target == "secondary" {
                                        "切到副屏提示"
                                    } else {
                                        "切到主屏提示"
                                    };
                                    let friendly = format_tray_switch_failure(
                                        target,
                                        "sidecar_unavailable",
                                        &format!("切屏请求未送达：{err}"),
                                    );
                                    crate::alerts::spawn_windows_toast(title, &friendly);
                                    let _ = app_handle.emit(
                                        crate::TAURI_EVENT_HEALTH_ALERT,
                                        serde_json::json!({
                                            "level": "warning",
                                            "severity": "warning",
                                            "code": "tray_switch_display_failed",
                                            "title": title,
                                            "detail": friendly,
                                            "message": friendly,
                                            "requires_manual_resume": false
                                        }),
                                    );
                                }
                            }
                        });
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_tray_menu_contains_primary_and_secondary_display_switch_items() {
        let spec = tray_menu_spec();
        assert!(spec.contains(&(MENU_SWITCH_PRIMARY, "切到主屏")));
        assert!(spec.contains(&(MENU_SWITCH_SECONDARY, "切到副屏")));
        assert!(spec.contains(&(MENU_SAFE_EXIT, "安全退出")));
        assert_eq!(resolve_display_switch_target(MENU_SWITCH_PRIMARY), Some("primary"));
        assert_eq!(resolve_display_switch_target(MENU_SWITCH_SECONDARY), Some("secondary"));
        assert_eq!(resolve_display_switch_target(MENU_PAUSE_HOSTING), None);
    }

    #[test]
    fn test_format_tray_switch_failure_gives_friendly_guidance_for_missing_secondary() {
        let msg = format_tray_switch_failure("secondary", "no_secondary_display", "");
        assert!(msg.contains("虚拟副屏"));
        assert!(msg.contains("1 块主显示器"));

        let custom = format_tray_switch_failure("secondary", "no_secondary_display", "自定义提示");
        assert_eq!(custom, "自定义提示");
    }
}
