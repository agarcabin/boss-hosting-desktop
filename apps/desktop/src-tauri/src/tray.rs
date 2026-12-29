//! System tray integration for Boss Hosting Desktop.

use std::cell::RefCell;

use tauri::{AppHandle, Emitter, Manager, Runtime};
use tray_icon::menu::{Menu, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};

use crate::dock_geometry::DockMode;
use crate::{open_desktop_config_directory, perform_safe_exit, AppState};

pub const MENU_SHOW_MAIN_WINDOW: &str = "tray_show_main_window";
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
        (MENU_SHOW_MAIN_WINDOW, "显示主窗口"),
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

const TRAY_ID: &str = "boss-hosting-tray";

thread_local! {
    // The icon and its menu belong to the Tauri UI thread.
    static TRAY: RefCell<Option<TrayIcon>> = const { RefCell::new(None) };
}

#[cfg(windows)]
fn tray_guid(executable_path: &str) -> u128 {
    use sha2::{Digest, Sha256};

    // Explorer binds a GUID to its executable path. Keep one stable identity per installation
    // so replacing a binary preserves promotion while separate portable locations can register.
    let mut hash = Sha256::new();
    hash.update(b"com.agarcabin.boss-hosting-desktop/tray/v1\0");
    hash.update(executable_path.to_lowercase());
    let digest = hash.finalize();
    u128::from_be_bytes(digest[..16].try_into().expect("SHA-256 contains 16 bytes"))
}

pub fn setup_tray<R: Runtime>(app: &AppHandle<R>) -> Result<(), Box<dyn std::error::Error>> {
    let menu = Menu::new();
    for (id, label) in tray_menu_spec() {
        if matches!(id, MENU_SWITCH_PRIMARY | MENU_SAFE_EXIT) {
            menu.append(&PredefinedMenuItem::separator())?;
        }
        menu.append(&MenuItem::with_id(id, label, true, None))?;
    }

    let image = tauri::include_image!("icons/32x32.png");
    let icon = Icon::from_rgba(image.rgba().to_vec(), image.width(), image.height())?;
    let builder = TrayIconBuilder::new()
        .with_id(TRAY_ID)
        .with_menu(Box::new(menu))
        .with_tooltip("招呼托管平台桌面端")
        .with_menu_on_left_click(false)
        .with_icon(icon);
    #[cfg(windows)]
    let builder = builder.with_guid(tray_guid(&std::env::current_exe()?.to_string_lossy()));

    let tray = builder.build()?;
    TRAY.with(|slot| slot.replace(Some(tray)));

    app.on_menu_event(|app, event| handle_menu_event(app, event.id().as_ref()));
    let handle = app.clone();
    TrayIconEvent::set_event_handler(Some(move |event| {
        let should_show = matches!(
            event,
            TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } | TrayIconEvent::DoubleClick {
                button: MouseButton::Left,
                ..
            }
        );
        if should_show {
            let app = handle.clone();
            let _ = handle.run_on_main_thread(move || handle_menu_event(&app, MENU_SHOW_MAIN_WINDOW));
        }
    }));
    Ok(())
}

pub fn remove_tray() {
    TRAY.with(|slot| slot.borrow_mut().take());
}

fn handle_menu_event<R: Runtime>(app: &AppHandle<R>, menu_id: &str) {
    let state = app.state::<AppState>();
    match menu_id {
        MENU_SHOW_MAIN_WINDOW => {
            let _ = crate::show_and_focus_main_window(app);
        }
        MENU_WAKE_BOSS => {
            let app = app.clone();
            tauri::async_runtime::spawn_blocking(move || {
                let state = app.state::<AppState>();
                let _ = state.dock.wake_boss_client(crate::smart_boss_launch(&state));
            });
        }
        MENU_TOGGLE_SIDEBAR => {
            if state.dock.is_standalone_auth()
                || state.dock.is_bootstrap_hold()
                || !state.dock.is_main_window_visible_on_screen()
                || !state.dock.current_status().attached
            {
                let _ = crate::show_and_focus_main_window(app);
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
            if let Some(target) = resolve_display_switch_target(menu_id) {
                let sidecar = state.sidecar.clone();
                let app_handle = app.clone();
                std::thread::spawn(move || {
                    let res = sidecar.call_rpc(
                        "run.switch_display",
                        serde_json::json!({ "target": target, "source": "tray" }),
                    );
                    match res {
                        Ok(val) => {
                            let ok = val
                                .get("ok")
                                .and_then(|v| v.as_bool())
                                .unwrap_or(false);
                            if ok {
                                let on_sec = val
                                    .get("on_secondary_display")
                                    .and_then(|v| v.as_bool())
                                    .unwrap_or(target == "secondary");
                                let st = app_handle.state::<AppState>();
                                if !on_sec {
                                    crate::relax_window_min_size_for_docking(&app_handle);
                                    if !st.dock.is_standalone_auth()
                                        && st.dock.current_mode() == DockMode::DetachedHidden
                                    {
                                        let _ = st.dock.set_mode(DockMode::DockedDrawer);
                                    }
                                    let ev = st.dock.focus_boss_on_primary_and_sync_sidebar();
                                    let _ = app_handle.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                                } else {
                                    st.dock.signal_reconcile();
                                }
                                std::thread::sleep(std::time::Duration::from_millis(160));
                                if !on_sec {
                                    let ev = st.dock.focus_boss_on_primary_and_sync_sidebar();
                                    let _ = app_handle.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                                } else {
                                    st.dock.signal_reconcile();
                                }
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
                        Err(_err) => {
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
                                if target == "secondary" {
                                    "切到副屏暂未完成，请稍后重试"
                                } else {
                                    "切到主屏暂未完成，请稍后重试"
                                },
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
                if res.is_err() {
                    let _ = app_handle.emit(
                        crate::TAURI_EVENT_HEALTH_ALERT,
                        serde_json::json!({
                            "level": "warning",
                            "code": "tray_pause_failed",
                            "message": "暂停托管暂未完成，请稍后重试"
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
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    #[test]
    fn tray_identity_is_stable_per_installation_path() {
        let installed = tray_guid(r"C:\DesktopApp\desktop.exe");
        assert_eq!(installed, tray_guid(r"c:\desktopapp\DESKTOP.EXE"));
        assert_ne!(installed, tray_guid(r"C:\Portable\desktop.exe"));
    }

    #[test]
    fn test_tray_menu_contains_primary_and_secondary_display_switch_items() {
        let spec = tray_menu_spec();
        assert_eq!(spec.first().copied(), Some((MENU_SHOW_MAIN_WINDOW, "显示主窗口")));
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
