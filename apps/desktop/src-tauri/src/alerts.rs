//! Native Windows health-alert handler: Win32 alert sound, async toast notification,
//! and NOACTIVATE sidebar auto-expand for critical anomalies (e.g. human verification).

use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager, Runtime};

/// Evaluated host-side action plan for an incoming `event.health_alert` notification.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HealthAlertAction {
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
        "window_lost" => "BOSS 客户端窗口已关闭或失联，已自动暂停托管",
        "capture_black_frame" => "检测到 BOSS 截图异常，已自动暂停托管",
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
        let code = params
            .get("cleared_code")
            .or_else(|| params.get("code"))
            .and_then(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .unwrap_or_default();
        return HealthAlertAction {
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

    let title = params
        .get("title")
        .and_then(|v| v.as_str())
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| fallback_title_for_code(&code).to_string());

    let detail = params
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
    let wants_sound = params
        .get("play_sound")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let wants_toast = params
        .get("send_toast")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);

    let play_sound = is_critical && wants_sound;
    let send_toast = wants_toast;
    let auto_expand_drawer = is_critical || code == "human_verification_required";

    HealthAlertAction {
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

/// Trigger a non-blocking Windows desktop notification using a hidden PowerShell subprocess.
/// Passes title/body exclusively via environment variables to avoid any script injection.
#[cfg(windows)]
pub fn spawn_windows_toast(title: &str, detail: &str) {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let safe_title = {
        let s = sanitize_toast_text(title, 96);
        if s.is_empty() {
            "招呼托管异常提醒".to_string()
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

    const PS_TOAST_SCRIPT: &str = concat!(
        "$ErrorActionPreference = 'Stop'; ",
        "try { ",
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; ",
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; ",
        "$t = [System.Security.SecurityElement]::Escape($env:BOSS_TOAST_TITLE); ",
        "$b = [System.Security.SecurityElement]::Escape($env:BOSS_TOAST_BODY); ",
        "$xml = \"<toast duration='short'><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>\"; ",
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; ",
        "$doc.LoadXml($xml); ",
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($doc); ",
        "$aumid = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'; ",
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($aumid).Show($toast); ",
        "} catch { ",
        "try { ",
        "Add-Type -AssemblyName System.Windows.Forms; ",
        "$n = New-Object System.Windows.Forms.NotifyIcon; ",
        "$n.Icon = [System.Drawing.SystemIcons]::Warning; ",
        "$n.Visible = $true; ",
        "$n.ShowBalloonTip(5000, $env:BOSS_TOAST_TITLE, $env:BOSS_TOAST_BODY, [System.Windows.Forms.ToolTipIcon]::Warning); ",
        "Start-Sleep -Milliseconds 1200; ",
        "$n.Dispose(); ",
        "} catch {} ",
        "}"
    );

    let _ = std::thread::Builder::new()
        .name("boss-win-toast".to_string())
        .spawn(move || {
            let _ = Command::new("powershell.exe")
                .args([
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    PS_TOAST_SCRIPT,
                ])
                .env("BOSS_TOAST_TITLE", safe_title)
                .env("BOSS_TOAST_BODY", safe_body)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .creation_flags(CREATE_NO_WINDOW)
                .spawn();
        });
}

#[cfg(not(windows))]
pub fn spawn_windows_toast(title: &str, detail: &str) {
    let _ = (title, detail);
}

/// Handle an incoming `event.health_alert` notification from the Python Sidecar:
/// 1. Play Win32 exclamation sound when `severity == "critical"` and `play_sound == true`.
/// 2. Trigger native Windows toast notification when `send_toast == true`.
/// 3. Expand collapsed `DockedStrip` to `DockedDrawer` (with NOACTIVATE) on critical alerts.
pub fn handle_incoming_health_alert<R: Runtime>(
    app: &AppHandle<R>,
    params: &Value,
) -> HealthAlertAction {
    let action = evaluate_health_alert(params);

    if action.play_sound {
        play_critical_beep();
    }
    if action.send_toast {
        spawn_windows_toast(&action.title, &action.detail);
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
    }
}
