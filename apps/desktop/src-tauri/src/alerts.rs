//! Native Windows health-alert handler: Win32 alert sound, async toast notification,
//! and NOACTIVATE sidebar auto-expand for critical anomalies (e.g. human verification).

use std::collections::HashSet;
use std::sync::Mutex;

use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager, Runtime};

pub const WINDOW_LOST_TOAST_TITLE: &str = "招呼托管提醒：BOSS 窗口失联";
pub const WINDOW_LOST_TOAST_DETAIL: &str =
    "BOSS 客户端窗口已关闭或失联，已自动暂停托管，请唤起后继续";

/// Episode-level deduplicator for host-side Windows system notifications (especially `window_lost`).
/// Ensures each normal -> `window_lost` transition notifies exactly once across both Sidecar events
/// and frontend fallback triggers, and re-arms immediately once the outage clears.
#[derive(Debug, Default)]
pub struct AlertNotificationDeduper {
    active_codes: Mutex<HashSet<String>>,
}

impl AlertNotificationDeduper {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record an active alert episode and return `true` only on the first transition into `code`.
    pub fn try_begin_episode(&self, code: &str) -> bool {
        let normalized = code.trim().to_ascii_lowercase();
        if normalized.is_empty() {
            return true;
        }
        if let Ok(mut guard) = self.active_codes.lock() {
            guard.insert(normalized)
        } else {
            true
        }
    }

    /// Clear an alert episode so a subsequent occurrence will trigger a fresh notification.
    pub fn clear_episode(&self, code: &str) -> bool {
        let normalized = code.trim().to_ascii_lowercase();
        if normalized.is_empty() {
            return false;
        }
        if let Ok(mut guard) = self.active_codes.lock() {
            guard.remove(&normalized)
        } else {
            false
        }
    }

    pub fn is_episode_active(&self, code: &str) -> bool {
        let normalized = code.trim().to_ascii_lowercase();
        self.active_codes
            .lock()
            .map(|guard| guard.contains(&normalized))
            .unwrap_or(false)
    }
}

/// Evaluated host-side action plan for an incoming `event.health_alert` notification.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HealthAlertAction {
    pub cleared: bool,
    pub cleared_codes: Vec<String>,
    pub severity: String,
    pub code: String,
    pub title: String,
    pub detail: String,
    pub play_sound: bool,
    pub send_toast: bool,
    pub auto_expand_drawer: bool,
}

fn fallback_title_for_code(code: &str) -> &'static str {
    match code {
        "human_verification_required" => "检测到人机验证，已自动暂停托管",
        "login_expired" => "BOSS 登录态已失效，已自动暂停托管",
        "rate_limited" => "触发 BOSS 频控或上限限制，已自动暂停托管",
        "window_lost" => WINDOW_LOST_TOAST_TITLE,
        "capture_black_frame" => "检测到 BOSS 页面画面异常，已自动暂停托管",
        "selector_mismatch" => "BOSS 页面核心控件失配，已自动暂停托管",
        _ => "招呼托管异常提醒",
    }
}

/// Evaluate pure host-side alerting policy from a JSON-RPC `event.health_alert` payload.
///
/// Supports both structured Phase 2-A `AnomalyAlert` payloads (`severity`, `title`, `detail`,
/// `play_sound`, `send_toast`) and legacy host alerts (`level`, `message`).
pub fn evaluate_health_alert(params: &Value) -> HealthAlertAction {
    if params
        .get("cleared")
        .and_then(|v| v.as_bool())
        .unwrap_or(false)
    {
        let mut cleared_codes: Vec<String> = Vec::new();
        if let Some(c) = params
            .get("cleared_code")
            .and_then(|v| v.as_str())
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
        {
            cleared_codes.push(c.to_string());
        }
        if let Some(arr) = params.get("cleared_codes").and_then(|v| v.as_array()) {
            for item in arr {
                if let Some(s) = item.as_str().map(|v| v.trim()).filter(|v| !v.is_empty()) {
                    if !cleared_codes.iter().any(|existing| existing == s) {
                        cleared_codes.push(s.to_string());
                    }
                }
            }
        }
        if let Some(c) = params
            .get("code")
            .and_then(|v| v.as_str())
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
        {
            if !cleared_codes.iter().any(|existing| existing == c) {
                cleared_codes.push(c.to_string());
            }
        }
        let code = cleared_codes.first().cloned().unwrap_or_default();
        return HealthAlertAction {
            cleared: true,
            cleared_codes,
            severity: "info".to_string(),
            code,
            title: String::new(),
            detail: String::new(),
            play_sound: false,
            send_toast: false,
            auto_expand_drawer: false,
        };
    }

    let severity = params
        .get("severity")
        .or_else(|| params.get("level"))
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "info".to_string());

    let code = params
        .get("code")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .unwrap_or_default();

    let raw_title = params
        .get("title")
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| fallback_title_for_code(&code).to_string());

    let raw_detail = params
        .get("detail")
        .or_else(|| params.get("message"))
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            params
                .get("issues")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|item| item.as_str())
                        .collect::<Vec<_>>()
                        .join("；")
                })
                .unwrap_or_default()
        });

    let is_critical = severity == "critical";
    let requires_manual_resume = params
        .get("requires_manual_resume")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let wants_sound = params
        .get("play_sound")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let wants_toast = params
        .get("send_toast")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);

    let is_blocking_window_lost =
        code == "window_lost" && (is_critical || severity == "error" || requires_manual_resume);
    let title = if code == "window_lost" {
        WINDOW_LOST_TOAST_TITLE.to_string()
    } else {
        raw_title
    };
    let detail = if code == "window_lost" && (raw_detail.is_empty() || raw_detail.contains("boss-zhipin.exe")) {
        WINDOW_LOST_TOAST_DETAIL.to_string()
    } else {
        raw_detail
    };

    let play_sound = is_critical && wants_sound;
    let send_toast = wants_toast || is_blocking_window_lost;
    let auto_expand_drawer = is_critical || code == "human_verification_required";

    HealthAlertAction {
        cleared: false,
        cleared_codes: Vec::new(),
        severity,
        code,
        title,
        detail,
        play_sound,
        send_toast,
        auto_expand_drawer,
    }
}

/// Strip control characters and clamp toast text safely on UTF-8 character boundaries.
pub fn sanitize_toast_text(raw: &str, max_chars: usize) -> String {
    let mut cleaned = String::new();
    let mut last_was_space = false;
    for ch in raw.chars() {
        let mapped = if ch == '\r' || ch == '\n' || ch == '\t' {
            ' '
        } else if ch.is_control() {
            continue;
        } else {
            ch
        };
        if mapped == ' ' {
            if cleaned.is_empty() || last_was_space {
                continue;
            }
            last_was_space = true;
            cleaned.push(' ');
        } else {
            last_was_space = false;
            cleaned.push(mapped);
        }
        if cleaned.chars().count() >= max_chars {
            break;
        }
    }
    cleaned.trim().to_string()
}

/// Play native Win32 exclamation alert beep asynchronously without blocking UI.
#[cfg(windows)]
pub fn play_critical_beep() {
    use windows::Win32::System::Diagnostics::Debug::MessageBeep;
    use windows::Win32::UI::WindowsAndMessaging::MB_ICONEXCLAMATION;
    unsafe {
        let _ = MessageBeep(MB_ICONEXCLAMATION);
    }
}

#[cfg(not(windows))]
pub fn play_critical_beep() {}

/// Copy a UTF-8 string into a fixed-size UTF-16 Win32 buffer with guaranteed NUL termination.
#[cfg(windows)]
fn write_wide_fixed<const N: usize>(buf: &mut [u16; N], text: &str) {
    if N == 0 {
        return;
    }
    let mut idx = 0usize;
    for unit in text.encode_utf16() {
        if idx + 1 >= N {
            break;
        }
        buf[idx] = unit;
        idx += 1;
    }
    buf[idx] = 0;
}

/// Trigger a native Win32 notification directly from `boss-hosting-desktop.exe` using
/// `Shell_NotifyIconW` (`NIF_INFO` balloon -> Windows 10/11 system toast) — works reliably
/// for non-MSIX / overwrite-installed executables without Start Menu AUMID registration,
/// NEVER spawns `powershell.exe`, and NEVER drops urgent notices under quiet-time flags.
#[cfg(windows)]
pub fn spawn_windows_toast(title: &str, detail: &str) {
    use std::sync::atomic::{AtomicU32, Ordering};
    use windows::Win32::Foundation::{HINSTANCE, HWND};
    use windows::Win32::UI::Shell::{
        Shell_NotifyIconW, NIF_ICON, NIF_INFO, NIF_TIP, NIIF_WARNING, NIM_ADD, NIM_DELETE,
        NIM_MODIFY, NOTIFYICONDATAW,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DestroyWindow, LoadIconW, HMENU, IDI_WARNING, WINDOW_EX_STYLE,
        WINDOW_STYLE, WS_OVERLAPPED,
    };

    static NEXT_UID: AtomicU32 = AtomicU32::new(7100);

    let safe_title = {
        let s = sanitize_toast_text(title, 60);
        if s.is_empty() {
            "招呼托管平台桌面端".to_string()
        } else {
            s
        }
    };
    let safe_body = {
        let s = sanitize_toast_text(detail, 220);
        if s.is_empty() {
            "系统已自动暂停托管，请尽快查看并人工处理。".to_string()
        } else {
            s
        }
    };
    let uid = NEXT_UID.fetch_add(1, Ordering::Relaxed);

    let _ = std::thread::Builder::new()
        .name("boss-win-notify".to_string())
        .spawn(move || unsafe {
            let class_name: Vec<u16> = "STATIC\0".encode_utf16().collect();
            let win_title: Vec<u16> = "招呼托管平台桌面端\0".encode_utf16().collect();
            let hwnd = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                windows::core::PCWSTR(class_name.as_ptr()),
                windows::core::PCWSTR(win_title.as_ptr()),
                WINDOW_STYLE(WS_OVERLAPPED.0),
                0,
                0,
                0,
                0,
                HWND::default(),
                HMENU::default(),
                HINSTANCE::default(),
                None,
            )
            .unwrap_or(HWND::default());

            let mut nid = NOTIFYICONDATAW::default();
            nid.cbSize = std::mem::size_of::<NOTIFYICONDATAW>() as u32;
            nid.hWnd = hwnd;
            nid.uID = uid;
            nid.uFlags = NIF_ICON | NIF_TIP;
            if let Ok(icon) = LoadIconW(HINSTANCE::default(), IDI_WARNING) {
                nid.hIcon = icon;
            }
            write_wide_fixed(&mut nid.szTip, "招呼托管平台桌面端");

            let mut added = Shell_NotifyIconW(NIM_ADD, &nid).as_bool();
            if added {
                nid.uFlags = NIF_INFO;
                nid.dwInfoFlags = NIIF_WARNING;
                nid.Anonymous.uTimeout = 10_000;
                write_wide_fixed(&mut nid.szInfoTitle, &safe_title);
                write_wide_fixed(&mut nid.szInfo, &safe_body);
                if !Shell_NotifyIconW(NIM_MODIFY, &nid).as_bool() {
                    let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
                    nid.uFlags = NIF_ICON | NIF_TIP | NIF_INFO;
                    added = Shell_NotifyIconW(NIM_ADD, &nid).as_bool();
                }
            } else {
                nid.uFlags = NIF_ICON | NIF_TIP | NIF_INFO;
                nid.dwInfoFlags = NIIF_WARNING;
                nid.Anonymous.uTimeout = 10_000;
                write_wide_fixed(&mut nid.szInfoTitle, &safe_title);
                write_wide_fixed(&mut nid.szInfo, &safe_body);
                added = Shell_NotifyIconW(NIM_ADD, &nid).as_bool();
            }

            if added {
                std::thread::sleep(std::time::Duration::from_millis(8000));
                let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
            }
            if !hwnd.0.is_null() {
                let _ = DestroyWindow(hwnd);
            }
        });
}

#[cfg(not(windows))]
pub fn spawn_windows_toast(title: &str, detail: &str) {
    let _ = (title, detail);
}

/// Dispatch a deduplicated native Windows notification via a caller-supplied dispatcher
/// (unit-testable without invoking Win32 shell APIs).
pub fn dispatch_deduped_alert_toast<F>(
    deduper: &AlertNotificationDeduper,
    code: &str,
    title: &str,
    detail: &str,
    mut emit_fn: F,
) -> bool
where
    F: FnMut(&str, &str),
{
    let effective_title = if code.trim().eq_ignore_ascii_case("window_lost") && title.trim().is_empty() {
        WINDOW_LOST_TOAST_TITLE
    } else {
        title
    };
    let effective_detail = if code.trim().eq_ignore_ascii_case("window_lost") && detail.trim().is_empty() {
        WINDOW_LOST_TOAST_DETAIL
    } else {
        detail
    };
    if code.trim().eq_ignore_ascii_case("window_lost") && !deduper.try_begin_episode("window_lost") {
        return false;
    }
    emit_fn(effective_title, effective_detail);
    true
}

/// Handle an incoming `event.health_alert` notification from the Python Sidecar:
/// 1. Reset episode dedup state on `cleared: true`.
/// 2. Play Win32 exclamation sound when `severity == "critical"` and `play_sound == true`.
/// 3. Trigger native Windows toast notification when `send_toast == true` (episode-deduped for `window_lost`).
/// 4. Expand collapsed `DockedStrip` to `DockedDrawer` (with NOACTIVATE) on critical alerts.
pub fn handle_incoming_health_alert<R: Runtime>(
    app: &AppHandle<R>,
    params: &Value,
) -> HealthAlertAction {
    let action = evaluate_health_alert(params);

    if action.cleared {
        if let Some(state) = app.try_state::<crate::AppState>() {
            for code in &action.cleared_codes {
                state.alert_notifier.clear_episode(code);
            }
            if action.cleared_codes.is_empty() && !action.code.is_empty() {
                state.alert_notifier.clear_episode(&action.code);
            }
        }
        return action;
    }

    if action.play_sound {
        play_critical_beep();
    }
    if action.send_toast {
        if let Some(state) = app.try_state::<crate::AppState>() {
            let _ = dispatch_deduped_alert_toast(
                &state.alert_notifier,
                &action.code,
                &action.title,
                &action.detail,
                |t, d| spawn_windows_toast(t, d),
            );
        } else {
            spawn_windows_toast(&action.title, &action.detail);
        }
    }
    if action.auto_expand_drawer {
        if let Some(state) = app.try_state::<crate::AppState>() {
            if let Ok(Some(ev)) = state.dock.expand_from_strip_if_collapsed() {
                let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
            }
        }
    }

    action
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_critical_human_verification_triggers_sound_toast_and_expand() {
        let payload = json!({
            "severity": "critical",
            "code": "human_verification_required",
            "title": "检测到人机验证，已自动暂停托管",
            "detail": "检测到安全验证滑块，请人工完成后再恢复",
            "requires_manual_resume": true,
            "play_sound": true,
            "send_toast": true,
            "boss_on_secondary_display": true,
            "detected_at": "2026-12-10T09:30:00Z"
        });

        let action = evaluate_health_alert(&payload);
        assert_eq!(action.severity, "critical");
        assert_eq!(action.code, "human_verification_required");
        assert_eq!(action.title, "检测到人机验证，已自动暂停托管");
        assert!(action.play_sound);
        assert!(action.send_toast);
        assert!(action.auto_expand_drawer);
    }

    #[test]
    fn test_error_severity_suppresses_sound_and_auto_expand_but_keeps_toast() {
        let payload = json!({
            "severity": "error",
            "code": "capture_black_frame",
            "title": "检测到 BOSS 截图全黑或低熵异常，已自动暂停托管",
            "detail": "PrintWindow 帧健康检查未通过",
            "play_sound": true,
            "send_toast": true
        });

        let action = evaluate_health_alert(&payload);
        assert_eq!(action.severity, "error");
        assert!(!action.play_sound);
        assert!(action.send_toast);
        assert!(!action.auto_expand_drawer);
    }

    #[test]
    fn test_critical_without_play_sound_still_expands_and_toasts() {
        let payload = json!({
            "severity": "critical",
            "code": "rate_limited",
            "title": "触发 BOSS 频控或上限限制，已自动暂停托管",
            "detail": "今日打招呼已达上限",
            "play_sound": false,
            "send_toast": true
        });

        let action = evaluate_health_alert(&payload);
        assert!(!action.play_sound);
        assert!(action.send_toast);
        assert!(action.auto_expand_drawer);
    }

    #[test]
    fn test_legacy_warning_alert_uses_level_and_message_without_urgent_actions() {
        let payload = json!({
            "level": "warning",
            "code": "sidecar_restarting",
            "message": "Python 托管内核连接中断，正在自动重启"
        });

        let action = evaluate_health_alert(&payload);
        assert_eq!(action.severity, "warning");
        assert_eq!(action.code, "sidecar_restarting");
        assert_eq!(action.title, "招呼托管异常提醒");
        assert_eq!(action.detail, "Python 托管内核连接中断，正在自动重启");
        assert!(!action.play_sound);
        assert!(!action.send_toast);
        assert!(!action.auto_expand_drawer);
    }

    #[test]
    fn test_sanitize_toast_text_strips_controls_and_respects_utf8_boundaries() {
        let raw = "  检测到人机验证\r\n\t请人工处理\x00<script>&\"'  ";
        let sanitized = sanitize_toast_text(raw, 200);
        assert_eq!(sanitized, "检测到人机验证 请人工处理<script>&\"'");

        let truncated = sanitize_toast_text("一二三四五六七八九十", 5);
        assert_eq!(truncated, "一二三四五");
    }

    #[test]
    fn test_cleared_health_alert_payload_produces_silent_noop_action() {
        let payload = json!({
            "cleared": true,
            "cleared_code": "window_lost",
            "active_alert": null
        });
        let action = evaluate_health_alert(&payload);
        assert_eq!(action.code, "window_lost");
        assert!(!action.play_sound);
        assert!(!action.send_toast);
        assert!(!action.auto_expand_drawer);

        let plural_payload = json!({
            "cleared": true,
            "cleared_codes": ["window_lost", "selector_mismatch"],
            "active_alert": null
        });
        let plural_action = evaluate_health_alert(&plural_payload);
        assert_eq!(plural_action.code, "window_lost");
        assert!(!plural_action.play_sound);
        assert!(!plural_action.send_toast);
    }

    #[test]
    fn test_idle_window_lost_alert_suppresses_toast_sound_and_expand() {
        let payload = json!({
            "severity": "info",
            "code": "window_lost",
            "title": "BOSS 客户端窗口已关闭或失联，已自动暂停托管",
            "detail": "BOSS 客户端窗口当前处于隐藏/托盘状态",
            "play_sound": false,
            "send_toast": false
        });
        let action = evaluate_health_alert(&payload);
        assert_eq!(action.code, "window_lost");
        assert!(!action.play_sound);
        assert!(!action.send_toast);
        assert!(!action.auto_expand_drawer);
    }

    #[test]
    fn test_blocking_window_lost_triggers_toast_with_friendly_title_and_clean_detail() {
        let payload = json!({
            "severity": "error",
            "code": "window_lost",
            "title": "BOSS 客户端窗口已关闭或失联，已自动暂停托管",
            "detail": "未检测到 boss-zhipin.exe 进程，BOSS 客户端可能已关闭。",
            "requires_manual_resume": true,
            "send_toast": false
        });
        let action = evaluate_health_alert(&payload);
        assert_eq!(action.code, "window_lost");
        assert!(action.send_toast);
        assert_eq!(action.title, WINDOW_LOST_TOAST_TITLE);
        assert_eq!(action.detail, WINDOW_LOST_TOAST_DETAIL);
        assert!(!action.detail.contains("boss-zhipin.exe"));
    }

    #[test]
    fn test_window_lost_deduper_notifies_once_per_outage_and_retriggers_after_recovery() {
        let deduper = AlertNotificationDeduper::new();
        let mut dispatched: Vec<(String, String)> = Vec::new();

        // 1) First transition into window_lost -> dispatches once
        let first = dispatch_deduped_alert_toast(
            &deduper,
            "window_lost",
            WINDOW_LOST_TOAST_TITLE,
            WINDOW_LOST_TOAST_DETAIL,
            |t, d| dispatched.push((t.to_string(), d.to_string())),
        );
        assert!(first);
        assert_eq!(dispatched.len(), 1);
        assert!(deduper.is_episode_active("window_lost"));

        // 2) Repeated polls or frontend fallback during same outage -> suppressed
        let second = dispatch_deduped_alert_toast(
            &deduper,
            "window_lost",
            WINDOW_LOST_TOAST_TITLE,
            WINDOW_LOST_TOAST_DETAIL,
            |t, d| dispatched.push((t.to_string(), d.to_string())),
        );
        assert!(!second);
        assert_eq!(dispatched.len(), 1);

        // 3) Outage clears -> episode resets
        assert!(deduper.clear_episode("window_lost"));
        assert!(!deduper.is_episode_active("window_lost"));

        // 4) Future window_lost outage -> dispatches again!
        let third = dispatch_deduped_alert_toast(
            &deduper,
            "window_lost",
            "",
            "",
            |t, d| dispatched.push((t.to_string(), d.to_string())),
        );
        assert!(third);
        assert_eq!(dispatched.len(), 2);
        assert_eq!(dispatched[1].0, WINDOW_LOST_TOAST_TITLE);
        assert_eq!(dispatched[1].1, WINDOW_LOST_TOAST_DETAIL);
    }
}
