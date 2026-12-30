//! Native Win32 semi-transparent overlay displayed over the BOSS Electron window
//! while Sidecar is fetching published jobs (`event.boss_jobs_fetch_state`).
//!
//! Safety & UX invariants:
//! - Extended window style ALWAYS includes
//!   `WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW`
//!   so mouse clicks pass through, foreground focus is never stolen, the overlay never
//!   appears in Alt+Tab/taskbar, and Sidecar UIA / `PrintWindow` are completely unaffected.
//! - Uses premultiplied 32-bit BGRA DIB + `UpdateLayeredWindow` with DPI scaling.
//! - Progress interpolates between backend milestones using recent durations. Only successful completion animates to 100%.
//! - Cleanup on finish, error, RPC safety timeout, sidecar disconnect, or app exit.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::Value;

pub const DEFAULT_RECOMMENDED_DURATION_MS: u64 = 4_500;
pub const MIN_RECOMMENDED_DURATION_MS: u64 = 1_200;
pub const MAX_RECOMMENDED_DURATION_MS: u64 = 300_000;
pub const OVERLAY_SAFETY_TIMEOUT_MS: u64 = 360_000;
pub const FINISH_ANIMATION_MS: u64 = 280;
pub const OVERLAY_TITLE_ZH: &str = "正在读取数据，请勿点击";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PhysicalRect {
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
}

impl PhysicalRect {
    pub fn is_valid(self) -> bool {
        self.width >= 120 && self.height >= 80
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum FetchOverlayCommand {
    Progress {
        fraction: f64,
        label: String,
        remaining_ms: Option<u64>,
    },
    Start {
        boss_hwnd: isize,
        fallback_rect: Option<PhysicalRect>,
        recommended_duration_ms: u64,
        preserve_progress: bool,
    },
    Finish,
    Cancel,
}

/// Parse an `event.boss_jobs_fetch_state` JSON payload into an overlay command.
pub fn parse_fetch_state_event(
    params: &Value,
    fallback_boss_hwnd: isize,
) -> Option<FetchOverlayCommand> {
    let phase = params
        .get("phase")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_ascii_lowercase())?;

    if phase == "progress" {
        let fraction = params["progress"].as_f64()?;
        if !(0.0..1.0).contains(&fraction) {
            return None;
        }
        return Some(FetchOverlayCommand::Progress {
            fraction,
            label: params["stage_label"].as_str()?.chars().take(8).collect(),
            remaining_ms: params["remaining_ms"].as_u64(),
        });
    }
    if phase == "stopped" || phase == "error"
        || (phase == "finished" && params["ok"].as_bool() == Some(false))
    {
        return Some(FetchOverlayCommand::Cancel);
    }
    if phase == "finished" {
        return Some(FetchOverlayCommand::Finish);
    }

    if phase != "started" && phase != "update_target" {
        return None;
    }

    let boss_window = params.get("boss_window");
    let event_hwnd = boss_window
        .and_then(|w| w.get("hwnd"))
        .and_then(|v| v.as_i64())
        .unwrap_or(0) as isize;
    let boss_hwnd = if event_hwnd != 0 {
        event_hwnd
    } else {
        fallback_boss_hwnd
    };

    let fallback_rect = boss_window.and_then(parse_window_rect);

    let raw_duration = params
        .get("timing_baseline")
        .and_then(|t| t.get("recommended_duration_ms"))
        .and_then(|v| v.as_u64())
        .unwrap_or(DEFAULT_RECOMMENDED_DURATION_MS);
    let recommended_duration_ms =
        raw_duration.clamp(MIN_RECOMMENDED_DURATION_MS, MAX_RECOMMENDED_DURATION_MS);
    let preserve_progress = phase == "update_target"
        || params
            .get("preserve_progress")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);

    Some(FetchOverlayCommand::Start {
        boss_hwnd,
        fallback_rect,
        recommended_duration_ms,
        preserve_progress,
    })
}

fn parse_window_rect(win: &Value) -> Option<PhysicalRect> {
    if let (Some(x), Some(y), Some(w), Some(h)) = (
        win.get("x").and_then(|v| v.as_i64()),
        win.get("y").and_then(|v| v.as_i64()),
        win.get("width").and_then(|v| v.as_i64()),
        win.get("height").and_then(|v| v.as_i64()),
    ) {
        let rect = PhysicalRect {
            x: x as i32,
            y: y as i32,
            width: w as i32,
            height: h as i32,
        };
        if rect.is_valid() {
            return Some(rect);
        }
    }
    if let Some(arr) = win.get("rect").and_then(|v| v.as_array()) {
        if arr.len() == 4 {
            let l = arr[0].as_i64()? as i32;
            let t = arr[1].as_i64()? as i32;
            let r = arr[2].as_i64()? as i32;
            let b = arr[3].as_i64()? as i32;
            let rect = PhysicalRect {
                x: l,
                y: t,
                width: r - l,
                height: b - t,
            };
            if rect.is_valid() {
                return Some(rect);
            }
        }
    }
    None
}

// After the estimate expires show elapsed time instead of a frozen countdown.
fn overlay_caption(
    stage: &str,
    progress: f64,
    elapsed_ms: u64,
    estimate_ms: u64,
    finishing: bool,
    compact: bool,
) -> String {
    let pct = (progress.clamp(0.0, 1.0) * 100.0).round() as u32;
    if finishing {
        return format!("正在收尾 · {pct}%");
    }
    let remaining = estimate_ms.saturating_sub(elapsed_ms).div_ceil(1000);
    let prefix = if compact { String::new() } else { format!("{stage} · ") };
    if remaining > 0 {
        format!("{prefix}{pct}% · 预计剩余 {remaining} 秒")
    } else {
        format!("{prefix}{pct}% · 已用 {} 秒", elapsed_ms / 1000)
    }
}

/// Completion sprint & fade-out curve over `FINISH_ANIMATION_MS` (~280ms).
/// Returns `(progress_0_to_1, opacity_0_to_1, completed)`.
pub fn compute_finish_sprint(
    finish_elapsed_ms: f64,
    start_progress: f64,
) -> (f64, f64, bool) {
    let total = FINISH_ANIMATION_MS as f64;
    if finish_elapsed_ms >= total {
        return (1.0, 0.0, true);
    }
    let sprint_window = total * 0.62;
    let p_u = (finish_elapsed_ms / sprint_window).clamp(0.0, 1.0);
    let eased_p = 1.0 - (1.0 - p_u) * (1.0 - p_u);
    let progress = (start_progress + (1.0 - start_progress) * eased_p).clamp(0.0, 1.0);

    let fade_start = total * 0.45;
    let opacity = if finish_elapsed_ms <= fade_start {
        1.0
    } else {
        let f_u = ((finish_elapsed_ms - fade_start) / (total - fade_start)).clamp(0.0, 1.0);
        (1.0 - f_u).clamp(0.0, 1.0)
    };
    (progress, opacity, false)
}

// One summary per self-check. Only relative timings and the random round ID
// are persisted. Count a frame only after both painting and placement succeed.
#[derive(Clone, Debug, Default, serde::Serialize)]
struct MaskTiming {
    id: String,
    armed_ms: u64,
    target_ms: Option<u64>,
    first_frame_ms: Option<u64>,
    last_frame_ms: Option<u64>,
    end_ms: u64,
    frames: u64,
    interruptions: u32,
    visible_at_end: bool,
    #[serde(skip)]
    expected_pid: Option<u32>,
}

impl MaskTiming {
    fn for_check(params: &Value) -> Option<Self> {
        if params["source"] != "self_check" { return None; }
        let id = params["round_id"].as_str()?;
        if id.len() != 32 || !id.bytes().all(|v| v.is_ascii_hexdigit()) { return None; }
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_millis() as u64;
        let armed_ms = now.saturating_sub(params["started_at_ms"].as_u64()?);
        Some(Self {
            id: id.to_owned(), armed_ms,
            expected_pid: params["target_pid"].as_u64().and_then(|n| u32::try_from(n).ok()).filter(|p| *p > 0),
            ..Self::default()
        })
    }

    fn record(&mut self, elapsed: u64, visible: bool) {
        if visible {
            let now = self.armed_ms + elapsed;
            self.first_frame_ms.get_or_insert(now);
            self.last_frame_ms = Some(now);
            self.frames += 1;
        } else if self.visible_at_end {
            self.interruptions += 1;
        }
        self.visible_at_end = visible;
    }

    fn save(self) {
        #[cfg(not(test))]
        if let Some(dir) = std::env::var_os("LOCALAPPDATA") {
            let dir = std::path::PathBuf::from(dir).join("BossHostingDesktop");
            if let Ok(bytes) = serde_json::to_vec(&self) {
                let tmp = dir.join(format!("overlay-{}.tmp", self.id));
                if std::fs::write(&tmp, bytes).and_then(|_| {
                    std::fs::rename(&tmp, dir.join("last_overlay_metrics.json"))
                }).is_err() {
                    let _ = std::fs::remove_file(tmp);
                }
            }
        }
    }
}

#[derive(Debug, Clone)]
struct OverlaySharedState {
    generation: u64,
    active: bool,
    force_close: bool,
    // Updated independently of the task lifetime by the dock window tracker.
    target: Option<(isize, u32)>,
    estimated_end_ms: u64,
    reading_jobs: bool,
    stage: String,
    milestone: f64,
    previous_progress: f64,
    milestone_at: Instant,
    started_at: Instant,
    finished_at: Option<Instant>,
    finish_start_progress: f64,
    worker_running: bool,
    timing: Option<MaskTiming>,
}

impl OverlaySharedState {
    fn take_timing(&mut self) -> Option<MaskTiming> {
        let mut timing = self.timing.take()?;
        timing.end_ms = timing.armed_ms + self.started_at.elapsed().as_millis() as u64;
        Some(timing)
    }

    // Meet real milestones gently, then interpolate into the remaining time budget.
    // A slow preflight cannot consume the room reserved for reading the job list.
    fn progress_at(&self, now: Instant) -> f64 {
        let elapsed = now.saturating_duration_since(self.milestone_at).as_secs_f64();
        let offset = self.milestone_at.saturating_duration_since(self.started_at).as_secs_f64();
        let budget = (self.estimated_end_ms as f64 / 1000.0 - offset).max(1.2);
        let t = elapsed / budget;
        let travel = if t <= 1.0 {
            0.8 * t
        } else {
            1.0 - 0.2 / (1.0 + 4.0 * (t - 1.0))
        };
        let anchor = self.milestone.max(self.previous_progress);
        // Save room for a retry and the final sync even if the first scan overruns.
        let ceiling = if !self.reading_jobs {
            0.48_f64
        } else if self.milestone >= 0.9 || self.stage.starts_with("重试") {
            0.98
        } else {
            0.91
        }.max(anchor);
        let catch_up = 1.0 - (1.0 - (elapsed / 1.4).min(1.0)).powi(2);
        (self.previous_progress + (anchor - self.previous_progress) * catch_up
            + (ceiling - anchor) * travel).min(0.98)
    }

    fn advance(&mut self, fraction: f64, label: String, remaining_ms: Option<u64>, now: Instant) {
        if !self.active || self.finished_at.is_some() || fraction < self.milestone {
            return;
        }
        if fraction > self.milestone || remaining_ms.is_some() || self.stage != label {
            // Sample under the old stage's cap before switching to retry mode.
            self.previous_progress = self.progress_at(now);
            self.milestone = fraction;
            self.milestone_at = now;
        }
        self.stage = label;
        if let Some(ms) = remaining_ms {
            self.reading_jobs = true;
            let elapsed = now.saturating_duration_since(self.started_at).as_millis() as u64;
            self.estimated_end_ms = elapsed + ms.clamp(MIN_RECOMMENDED_DURATION_MS, MAX_RECOMMENDED_DURATION_MS);
        }
    }
}

impl Default for OverlaySharedState {
    fn default() -> Self {
        Self {
            generation: 0,
            active: false,
            force_close: false,
            target: None,
            estimated_end_ms: DEFAULT_RECOMMENDED_DURATION_MS,
            reading_jobs: false,
            stage: "准备读取".to_owned(),
            milestone: 0.0,
            previous_progress: 0.0,
            milestone_at: Instant::now(),
            started_at: Instant::now(),
            finished_at: None,
            finish_start_progress: 0.0,
            worker_running: false,
            timing: None,
        }
    }
}

#[derive(Clone)]
pub struct BossFetchOverlayManager {
    shared: Arc<Mutex<OverlaySharedState>>,
}

impl BossFetchOverlayManager {
    pub fn new() -> Self {
        Self {
            shared: Arc::new(Mutex::new(OverlaySharedState::default())),
        }
    }

    pub fn handle_event(&self, params: &Value, fallback_boss_hwnd: isize) {
        let Some(cmd) = parse_fetch_state_event(params, fallback_boss_hwnd) else {
            return;
        };
        match cmd {
            FetchOverlayCommand::Progress { fraction, label, remaining_ms } => {
                if let Ok(mut st) = self.shared.lock() {
                    st.advance(fraction, label, remaining_ms, Instant::now());
                }
            }
            FetchOverlayCommand::Start {
                boss_hwnd,
                fallback_rect,
                recommended_duration_ms,
                preserve_progress,
            } => {
                if !preserve_progress {
                    let _ = (boss_hwnd, fallback_rect); // Never use hints to select a native target.
                    self.begin(recommended_duration_ms, MaskTiming::for_check(params));
                }
            }
            FetchOverlayCommand::Cancel => self.force_hide(),
            FetchOverlayCommand::Finish => {
                self.finish_overlay();
            }
        }
    }

    /// A hidden or replaced Electron surface must not cancel the underlying job.
    /// Stale sidecar HWND/rect hints never override this live, process-checked target.
    pub fn follow_window(&self, target: Option<(isize, u32)>) {
        if let Ok(mut st) = self.shared.lock() {
            st.target = target;
        }
    }

    pub fn start_overlay(
        &self,
        _boss_hwnd: isize,
        _fallback_rect: Option<PhysicalRect>,
        recommended_duration_ms: u64,
    ) {
        self.begin(recommended_duration_ms, None);
    }

    fn begin(&self, recommended_duration_ms: u64, timing: Option<MaskTiming>) {
        let should_spawn = {
            let Ok(mut st) = self.shared.lock() else {
                return;
            };
            st.generation = st.generation.wrapping_add(1);
            st.active = true;
            st.force_close = false;
            st.estimated_end_ms =
                recommended_duration_ms.clamp(MIN_RECOMMENDED_DURATION_MS, MAX_RECOMMENDED_DURATION_MS);
            st.started_at = Instant::now();
            st.timing = timing;
            st.reading_jobs = false;
            st.stage = "准备读取".to_owned();
            st.milestone_at = st.started_at;
            st.milestone = 0.0;
            st.previous_progress = 0.0;
            st.finished_at = None;
            st.finish_start_progress = 0.0;
            if st.worker_running {
                false
            } else {
                st.worker_running = true;
                true
            }
        };

        if should_spawn {
            #[cfg(windows)]
            {
                let shared = self.shared.clone();
                let _ = std::thread::Builder::new()
                    .name("boss-fetch-overlay".to_string())
                    .spawn(move || {
                        win_overlay::run_overlay_loop(shared);
                    });
            }
            #[cfg(not(windows))]
            {
                if let Ok(mut st) = self.shared.lock() {
                    st.worker_running = false;
                }
            }
        }
    }

    pub fn finish_overlay(&self) {
        if let Ok(mut st) = self.shared.lock() {
            if st.active && st.finished_at.is_none() {
                st.finish_start_progress = st.progress_at(Instant::now());
                st.finished_at = Some(Instant::now());
                let timing = st.take_timing();
                drop(st);
                if let Some(t) = timing { t.save(); }
            }
        }
    }

    /// Immediately tear down the overlay (app exit, sidecar disconnect, error cleanup).
    pub fn force_hide(&self) {
        if let Ok(mut st) = self.shared.lock() {
            st.active = false;
            st.force_close = true;
            st.finished_at = None;
            let timing = st.take_timing();
            drop(st);
            if let Some(t) = timing { t.save(); }
        }
    }
}

#[cfg(windows)]
mod win_overlay {
    use super::*;
    use std::ffi::c_void;
    use std::sync::Once;

    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM};
    use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS};
    use windows::Win32::Graphics::Gdi::{
        CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject, DrawTextW,
        GetDC, ReleaseDC, SelectObject, SetBkMode, SetTextColor, AC_SRC_ALPHA, AC_SRC_OVER,
        ANTIALIASED_QUALITY, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, BLENDFUNCTION,
        CLIP_DEFAULT_PRECIS, DEFAULT_CHARSET, DEFAULT_PITCH, DIB_RGB_COLORS, DT_CENTER,
        DT_SINGLELINE, DT_VCENTER, FF_DONTCARE, FW_BOLD, FW_SEMIBOLD, HFONT, OUT_TT_PRECIS,
        TRANSPARENT,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::HiDpi::GetDpiForWindow;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetWindowRect,
        IsIconic, IsWindow, IsWindowVisible, PeekMessageW, RegisterClassExW, SetWindowPos,
        ShowWindow, TranslateMessage, UpdateLayeredWindow, HTTRANSPARENT,
        GetWindow, GetWindowLongW, GetWindowThreadProcessId, GWL_EXSTYLE, GW_HWNDPREV,
        HWND_TOP, MA_NOACTIVATEANDEAT, MSG, PM_REMOVE, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
        SWP_SHOWWINDOW, SW_HIDE, ULW_ALPHA, WINDOW_EX_STYLE, WM_MOUSEACTIVATE,
        WM_NCHITTEST, WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
        WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
    };

    const OVERLAY_CLASS_NAME: &str = "BossHostingDesktopFetchOverlayWnd";
    static REGISTER_CLASS_ONCE: Once = Once::new();

    /// Mandatory Win32 extended styles: layered, click-through, non-activating, toolwindow.
    pub const REQUIRED_OVERLAY_EX_STYLE: u32 = WS_EX_LAYERED.0
        | WS_EX_NOACTIVATE.0
        | WS_EX_TRANSPARENT.0
        | WS_EX_TOOLWINDOW.0;

    fn to_wide_null(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    unsafe extern "system" fn overlay_wnd_proc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        match msg {
            WM_NCHITTEST => LRESULT(HTTRANSPARENT as isize),
            WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATEANDEAT as isize),
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    fn ensure_window_class() {
        REGISTER_CLASS_ONCE.call_once(|| unsafe {
            let class_w = to_wide_null(OVERLAY_CLASS_NAME);
            let hinst = GetModuleHandleW(PCWSTR::null()).unwrap_or_default();
            let wc = WNDCLASSEXW {
                cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
                lpfnWndProc: Some(overlay_wnd_proc),
                hInstance: hinst.into(),
                lpszClassName: PCWSTR(class_w.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassExW(&wc);
        });
    }

    fn visible_target((raw, pid): (isize, u32)) -> Option<HWND> {
        let hwnd = HWND(raw as *mut c_void);
        let mut actual_pid = 0;
        let mut cloaked = 0u32;
        unsafe {
            if raw == 0 || pid == 0 || !IsWindow(hwnd).as_bool()
                || !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool()
                || GetWindowThreadProcessId(hwnd, Some(&mut actual_pid)) == 0 || actual_pid != pid
            {
                return None;
            }
            // IsWindowVisible remains true on an inactive Windows virtual desktop.
            let _ = DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, (&mut cloaked as *mut u32).cast(),
                std::mem::size_of::<u32>() as u32,
            );
        }
        (cloaked == 0).then_some(hwnd)
    }

    fn live_frame(target: (isize, u32)) -> Option<(PhysicalRect, f64)> {
        let hwnd = visible_target(target)?;
        let mut rect = RECT::default();
        let dpi = unsafe {
            if DwmGetWindowAttribute(
                hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, (&mut rect as *mut RECT).cast(),
                std::mem::size_of::<RECT>() as u32,
            ).is_err() {
                GetWindowRect(hwnd, &mut rect).ok()?;
            }
            GetDpiForWindow(hwnd)
        };
        let frame = PhysicalRect {
            x: rect.left, y: rect.top,
            width: rect.right - rect.left, height: rect.bottom - rect.top,
        };
        frame.is_valid().then_some((frame, (dpi as f64 / 96.0).clamp(1.0, 3.0)))
    }

    // Insert directly above BOSS, leaving any foreground application above the mask.
    // Do not link input queues with the third-party window or activate either window.
    fn place_above_boss(overlay: HWND, boss: HWND, shown: bool) -> bool {
        unsafe {
            let previous = GetWindow(boss, GW_HWNDPREV).unwrap_or_default();
            if previous == overlay && shown {
                return true;
            }
            let after = if previous == overlay || previous.0.is_null()
                || GetWindowLongW(previous, GWL_EXSTYLE) as u32 & WS_EX_TOPMOST.0 != 0
            {
                HWND_TOP
            } else {
                previous
            };
            let mut flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW;
            if previous == overlay {
                flags |= windows::Win32::UI::WindowsAndMessaging::SWP_NOZORDER;
            }
            SetWindowPos(overlay, after, 0, 0, 0, 0, flags).is_ok()
        }
    }

    #[test]
    fn native_mask_follows_visibility_and_stays_below_other_apps() {
        use windows::Win32::UI::WindowsAndMessaging::{
            GetForegroundWindow, SW_SHOWMINNOACTIVE, SW_SHOWNOACTIVATE, SW_SHOWNA,
        };
        struct Window(HWND);
        impl Drop for Window {
            fn drop(&mut self) { unsafe { let _ = DestroyWindow(self.0); } }
        }
        ensure_window_class();
        let create = || unsafe {
            let class = to_wide_null(OVERLAY_CLASS_NAME);
            let module = GetModuleHandleW(PCWSTR::null()).unwrap();
            Window(CreateWindowExW(
                WINDOW_EX_STYLE(REQUIRED_OVERLAY_EX_STYLE), PCWSTR(class.as_ptr()), PCWSTR::null(),
                WS_POPUP, -14000, -14000, 300, 180, HWND::default(), None, module, None,
            ).unwrap())
        };
        let target = create();
        let mask = create();
        let other = create();
        let id = (target.0.0 as isize, std::process::id());
        unsafe {
            assert!(live_frame(id).is_none());
            let _ = ShowWindow(target.0, SW_SHOWNOACTIVATE);
            assert!(live_frame(id).is_some());
            assert!(live_frame((id.0, id.1 + 1)).is_none());
            let _ = ShowWindow(other.0, SW_SHOWNOACTIVATE);
            SetWindowPos(other.0, HWND_TOP, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE).unwrap();
            let _ = ShowWindow(mask.0, SW_SHOWNA);
            SetWindowPos(mask.0, HWND_TOP, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE).unwrap();
            assert!(place_above_boss(mask.0, target.0, true));
            assert_eq!(GetWindow(target.0, GW_HWNDPREV).unwrap(), mask.0);
            assert_ne!(GetForegroundWindow(), mask.0);
            assert_eq!(GetWindowLongW(mask.0, GWL_EXSTYLE) as u32 & WS_EX_TOPMOST.0, 0);
            // The separate popup overlapping BOSS must stay above the mask.
            let mut prev = GetWindow(mask.0, GW_HWNDPREV).unwrap();
            while prev != other.0 {
                prev = GetWindow(prev, GW_HWNDPREV).expect("other app must remain above mask");
            }
            let _ = ShowWindow(target.0, SW_SHOWMINNOACTIVE);
            assert!(live_frame(id).is_none());
            let _ = ShowWindow(target.0, SW_SHOWNOACTIVATE);
            assert!(live_frame(id).is_some());
            let _ = ShowWindow(target.0, SW_HIDE);
            assert!(live_frame(id).is_none());
        }
        drop(target);
        assert!(live_frame(id).is_none());
    }

    pub fn run_overlay_loop(shared: Arc<Mutex<OverlaySharedState>>) {
        ensure_window_class();

        let hwnd = unsafe {
            let class_w = to_wide_null(OVERLAY_CLASS_NAME);
            let title_w = to_wide_null(OVERLAY_TITLE_ZH);
            let hinst = GetModuleHandleW(PCWSTR::null()).unwrap_or_default();
            CreateWindowExW(
                WINDOW_EX_STYLE(REQUIRED_OVERLAY_EX_STYLE),
                PCWSTR(class_w.as_ptr()),
                PCWSTR(title_w.as_ptr()),
                WS_POPUP,
                0,
                0,
                1,
                1,
                HWND::default(),
                None,
                hinst,
                None,
            )
            .ok()
        };

        let Some(hwnd) = hwnd else {
            if let Ok(mut st) = shared.lock() {
                st.worker_running = false;
                st.active = false;
            }
            return;
        };

        let mut shown = false;

        loop {
            // Drain Win32 message queue cleanly without blocking.
            unsafe {
                let mut msg = MSG::default();
                while PeekMessageW(&mut msg, hwnd, 0, 0, PM_REMOVE).as_bool() {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }

            let snap = {
                let Ok(mut st) = shared.lock() else {
                    break;
                };
                if st.force_close || !st.active {
                    st.active = false;
                    st.worker_running = false;
                    break;
                }
                let total_elapsed_ms = st.started_at.elapsed().as_secs_f64() * 1000.0;
                if total_elapsed_ms >= OVERLAY_SAFETY_TIMEOUT_MS as f64 {
                    st.active = false;
                    st.worker_running = false;
                    break;
                }
                st.clone()
            };

            let (progress, opacity, done) = if let Some(finished_at) = snap.finished_at {
                let f_ms = finished_at.elapsed().as_secs_f64() * 1000.0;
                compute_finish_sprint(f_ms, snap.finish_start_progress)
            } else {
                let e_ms = snap.started_at.elapsed().as_secs_f64() * 1000.0;
                let p = snap.progress_at(Instant::now());
                let fade_in = (e_ms / 120.0).clamp(0.0, 1.0);
                (p, fade_in, false)
            };

            if done {
                let mut should_exit = false;
                if let Ok(mut st) = shared.lock() {
                    if st.generation == snap.generation {
                        st.active = false;
                        st.worker_running = false;
                        should_exit = true;
                    }
                }
                if should_exit {
                    break;
                }
                continue;
            }

            let mut visible = false;
            let expected = snap.timing.as_ref().and_then(|t| t.expected_pid);
            if let Some(target) = snap.target.filter(|(_, pid)| {
                (shown || snap.finished_at.is_none()) && expected.is_none_or(|p| p == *pid)
            }) {
                if let Some((rect, dpi_scale)) = live_frame(target) {
                    if let Ok(mut st) = shared.lock() {
                        if st.generation == snap.generation {
                            if let Some(t) = st.timing.as_mut() {
                                t.target_ms.get_or_insert(t.armed_ms + snap.started_at.elapsed().as_millis() as u64);
                            }
                        }
                    }
                    let painted = render_layered_frame(hwnd, rect, dpi_scale, progress, opacity, &snap);
                    // Rendering a large screen can span a minimize, exit or rebind.
                    let current = shared.lock().is_ok_and(|st| st.active && !st.force_close
                        && st.generation == snap.generation && st.target == Some(target));
                    if current && painted {
                        if let Some(boss) = visible_target(target) {
                            visible = place_above_boss(hwnd, boss, shown);
                        }
                    }
                }
            }
            if !visible && shown {
                unsafe { let _ = ShowWindow(hwnd, SW_HIDE); }
            }
            if let Ok(mut st) = shared.lock() {
                if st.generation == snap.generation {
                    if let Some(t) = st.timing.as_mut() {
                        t.record(snap.started_at.elapsed().as_millis() as u64, visible && opacity > 0.0);
                    }
                }
            }
            shown = visible;

            std::thread::sleep(Duration::from_millis(16));
        }

        unsafe {
            let _ = ShowWindow(hwnd, SW_HIDE);
            let _ = DestroyWindow(hwnd);
        }
        // The exit decision already released worker_running under the generation
        // lock. A new task may have started while DestroyWindow was running.
    }

    #[inline]
    fn premul_pixel(r: u8, g: u8, b: u8, a: u8) -> u32 {
        let a32 = a as u32;
        let pr = ((r as u32) * a32 + 127) / 255;
        let pg = ((g as u32) * a32 + 127) / 255;
        let pb = ((b as u32) * a32 + 127) / 255;
        (a32 << 24) | (pr << 16) | (pg << 8) | pb
    }

    fn blend_over(dst: u32, r: u8, g: u8, b: u8, a: u8) -> u32 {
        if a == 0 {
            return dst;
        }
        if a == 255 {
            return premul_pixel(r, g, b, 255);
        }
        let sa = a as u32;
        let inv_sa = 255 - sa;
        let da = (dst >> 24) & 0xFF;
        let dr = (dst >> 16) & 0xFF;
        let dg = (dst >> 8) & 0xFF;
        let db = dst & 0xFF;

        let sr = ((r as u32) * sa + 127) / 255;
        let sg = ((g as u32) * sa + 127) / 255;
        let sb = ((b as u32) * sa + 127) / 255;

        let out_a = (sa + (da * inv_sa + 127) / 255).min(255);
        let out_r = (sr + (dr * inv_sa + 127) / 255).min(255);
        let out_g = (sg + (dg * inv_sa + 127) / 255).min(255);
        let out_b = (sb + (db * inv_sa + 127) / 255).min(255);
        (out_a << 24) | (out_r << 16) | (out_g << 8) | out_b
    }

    fn point_in_rounded_rect(
        px: f32,
        py: f32,
        x0: f32,
        y0: f32,
        x1: f32,
        y1: f32,
        radius: f32,
    ) -> bool {
        if px < x0 || px >= x1 || py < y0 || py >= y1 {
            return false;
        }
        let r = radius.min((x1 - x0) * 0.5).min((y1 - y0) * 0.5);
        let cx = if px < x0 + r {
            x0 + r
        } else if px > x1 - r {
            x1 - r
        } else {
            return true;
        };
        let cy = if py < y0 + r {
            y0 + r
        } else if py > y1 - r {
            y1 - r
        } else {
            return true;
        };
        let dx = px - cx;
        let dy = py - cy;
        dx * dx + dy * dy <= r * r
    }

    fn draw_rounded_rect(
        pixels: &mut [u32],
        buf_w: usize,
        buf_h: usize,
        x0: i32,
        y0: i32,
        w: i32,
        h: i32,
        radius: f32,
        fill: (u8, u8, u8, u8),
        border: Option<(u8, u8, u8, u8)>,
    ) {
        let sx0 = x0.max(0) as usize;
        let sy0 = y0.max(0) as usize;
        let sx1 = (x0 + w).min(buf_w as i32).max(0) as usize;
        let sy1 = (y0 + h).min(buf_h as i32).max(0) as usize;
        let fx0 = x0 as f32;
        let fy0 = y0 as f32;
        let fx1 = (x0 + w) as f32;
        let fy1 = (y0 + h) as f32;

        for y in sy0..sy1 {
            let py = y as f32 + 0.5;
            let row = y * buf_w;
            for x in sx0..sx1 {
                let px = x as f32 + 0.5;
                if !point_in_rounded_rect(px, py, fx0, fy0, fx1, fy1, radius) {
                    continue;
                }
                let is_border = if border.is_some() {
                    !point_in_rounded_rect(
                        px,
                        py,
                        fx0 + 1.5,
                        fy0 + 1.5,
                        fx1 - 1.5,
                        fy1 - 1.5,
                        (radius - 1.5).max(0.0),
                    )
                } else {
                    false
                };
                if is_border {
                    if let Some((br, bg, bb, ba)) = border {
                        pixels[row + x] = blend_over(pixels[row + x], br, bg, bb, ba);
                    }
                } else {
                    pixels[row + x] = blend_over(pixels[row + x], fill.0, fill.1, fill.2, fill.3);
                }
            }
        }
    }

    /// Render anti-aliased text onto a temporary solid-background DIB and composite it into the
    /// layered premultiplied BGRA target buffer (completely avoids GDI zero-alpha text bugs).
    #[allow(clippy::too_many_arguments)]
    unsafe fn composite_gdi_text(
        target_pixels: &mut [u32],
        target_w: usize,
        target_h: usize,
        dest_x: i32,
        dest_y: i32,
        box_w: i32,
        box_h: i32,
        text: &str,
        font_px: i32,
        bold: bool,
        fg_rgb: (u8, u8, u8),
        bg_rgb: (u8, u8, u8),
        alpha_u8: u8,
    ) {
        if box_w <= 2 || box_h <= 2 || alpha_u8 == 0 {
            return;
        }
        let screen_dc = GetDC(HWND::default());
        let mem_dc = CreateCompatibleDC(screen_dc);
        let mut bmi = BITMAPINFO::default();
        bmi.bmiHeader = BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: box_w,
            biHeight: -box_h, // top-down
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        };
        let mut bits: *mut c_void = std::ptr::null_mut();
        let Ok(hbmp) = CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &mut bits, None, 0) else {
            let _ = DeleteDC(mem_dc);
            let _ = ReleaseDC(HWND::default(), screen_dc);
            return;
        };
        if bits.is_null() {
            let _ = DeleteObject(hbmp);
            let _ = DeleteDC(mem_dc);
            let _ = ReleaseDC(HWND::default(), screen_dc);
            return;
        }

        let old_bmp = SelectObject(mem_dc, hbmp);
        let scratch =
            std::slice::from_raw_parts_mut(bits as *mut u32, (box_w as usize) * (box_h as usize));
        let bg_px = ((bg_rgb.0 as u32) << 16) | ((bg_rgb.1 as u32) << 8) | (bg_rgb.2 as u32);
        scratch.fill(bg_px);

        let face = to_wide_null("Microsoft YaHei UI");
        let mut lf_face = [0u16; 32];
        let copy_len = face.len().min(32);
        lf_face[..copy_len].copy_from_slice(&face[..copy_len]);

        let hfont: HFONT = CreateFontW(
            -font_px.max(10),
            0,
            0,
            0,
            if bold { FW_BOLD.0 as i32 } else { FW_SEMIBOLD.0 as i32 },
            0,
            0,
            0,
            DEFAULT_CHARSET.0 as u32,
            OUT_TT_PRECIS.0 as u32,
            CLIP_DEFAULT_PRECIS.0 as u32,
            ANTIALIASED_QUALITY.0 as u32,
            (DEFAULT_PITCH.0 | FF_DONTCARE.0) as u32,
            PCWSTR(lf_face.as_ptr()),
        );
        let old_font = SelectObject(mem_dc, hfont);
        let _ = SetBkMode(mem_dc, TRANSPARENT);
        let colorref = COLORREF(
            (fg_rgb.0 as u32) | ((fg_rgb.1 as u32) << 8) | ((fg_rgb.2 as u32) << 16),
        );
        let _ = SetTextColor(mem_dc, colorref);

        let mut wide_text: Vec<u16> = text.encode_utf16().collect();
        let mut rc = RECT {
            left: 0,
            top: 0,
            right: box_w,
            bottom: box_h,
        };
        let _ = DrawTextW(
            mem_dc,
            &mut wide_text,
            &mut rc,
            DT_CENTER | DT_VCENTER | DT_SINGLELINE,
        );

        // Composite non-background text pixels with exact premultiplied alpha.
        let bw = box_w as usize;
        let bh = box_h as usize;
        for row in 0..bh {
            let ty = dest_y + row as i32;
            if ty < 0 || ty >= target_h as i32 {
                continue;
            }
            let t_row = (ty as usize) * target_w;
            let s_row = row * bw;
            for col in 0..bw {
                let tx = dest_x + col as i32;
                if tx < 0 || tx >= target_w as i32 {
                    continue;
                }
                let px = scratch[s_row + col] & 0x00FF_FFFF;
                if px == bg_px {
                    continue;
                }
                let r = ((px >> 16) & 0xFF) as u8;
                let g = ((px >> 8) & 0xFF) as u8;
                let b = (px & 0xFF) as u8;
                target_pixels[t_row + tx as usize] = premul_pixel(r, g, b, alpha_u8);
            }
        }

        let _ = SelectObject(mem_dc, old_font);
        let _ = DeleteObject(hfont);
        let _ = SelectObject(mem_dc, old_bmp);
        let _ = DeleteObject(hbmp);
        let _ = DeleteDC(mem_dc);
        let _ = ReleaseDC(HWND::default(), screen_dc);
    }

    fn render_layered_frame(
        hwnd: HWND,
        rect: PhysicalRect,
        dpi_scale: f64,
        progress: f64,
        opacity: f64,
        snap: &OverlaySharedState,
    ) -> bool {
        let w = rect.width.clamp(120, 4096);
        let h = rect.height.clamp(80, 2560);
        let scale = dpi_scale.clamp(1.0, 3.0) as f32;
        let op = opacity.clamp(0.0, 1.0);

        unsafe {
            let screen_dc = GetDC(HWND::default());
            let mem_dc = CreateCompatibleDC(screen_dc);
            let mut bmi = BITMAPINFO::default();
            bmi.bmiHeader = BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            };
            let mut bits: *mut c_void = std::ptr::null_mut();
            let Ok(hbmp) = CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &mut bits, None, 0) else {
                let _ = DeleteDC(mem_dc);
                let _ = ReleaseDC(HWND::default(), screen_dc);
                return false;
            };
            if bits.is_null() {
                let _ = DeleteObject(hbmp);
                let _ = DeleteDC(mem_dc);
                let _ = ReleaseDC(HWND::default(), screen_dc);
                return false;
            }
            let old_bmp = SelectObject(mem_dc, hbmp);
            let uw = w as usize;
            let uh = h as usize;
            let pixels = std::slice::from_raw_parts_mut(bits as *mut u32, uw * uh);

            // 1) Semi-transparent dark frosted backdrop covering the BOSS window
            let backdrop_a = (138.0 * op).round().clamp(0.0, 255.0) as u8;
            pixels.fill(premul_pixel(15, 23, 42, backdrop_a));

            // 2) Centered translucent frosted panel
            let card_w = ((370.0 * scale).round() as i32).min(w - 32).max(200);
            let card_h = ((126.0 * scale).round() as i32).min(h - 32).max(88);
            let card_x = (w - card_w) / 2;
            let card_y = (h - card_h) / 2;
            let card_r = 14.0 * scale;
            let card_bg = (15u8, 23u8, 42u8);
            let card_a = (232.0 * op).round().clamp(0.0, 255.0) as u8;
            let border_a = (62.0 * op).round().clamp(0.0, 255.0) as u8;
            draw_rounded_rect(
                pixels,
                uw,
                uh,
                card_x,
                card_y,
                card_w,
                card_h,
                card_r,
                (card_bg.0, card_bg.1, card_bg.2, card_a),
                Some((255, 255, 255, border_a)),
            );

            // 3) Main prompt text: 「正在读取数据，请勿点击」
            let title_h = (32.0 * scale).round() as i32;
            let title_y = card_y + (20.0 * scale).round() as i32;
            let title_font_px = (18.0 * scale).round() as i32;
            let title = if (card_w as f32) < 246.0 * scale {
                "读取中，请勿点击"
            } else {
                OVERLAY_TITLE_ZH
            };
            composite_gdi_text(
                pixels,
                uw,
                uh,
                card_x + (16.0 * scale).round() as i32,
                title_y,
                card_w - (32.0 * scale).round() as i32,
                title_h,
                title,
                title_font_px,
                true,
                (248, 250, 252),
                card_bg,
                card_a,
            );

            // 4) Milestone progress bar track + teal fill
            let bar_margin = (28.0 * scale).round() as i32;
            let bar_w = (card_w - bar_margin * 2).max(80);
            let bar_h = (10.0 * scale).round() as i32;
            let bar_x = card_x + bar_margin;
            let bar_y = title_y + title_h + (14.0 * scale).round() as i32;
            let bar_r = (bar_h as f32) * 0.5;
            let track_a = (56.0 * op).round().clamp(0.0, 255.0) as u8;
            draw_rounded_rect(
                pixels,
                uw,
                uh,
                bar_x,
                bar_y,
                bar_w,
                bar_h,
                bar_r,
                (255, 255, 255, track_a),
                None,
            );

            let fill_w = ((bar_w as f64) * progress.clamp(0.0, 1.0)).round() as i32;
            if fill_w > 0 {
                let fill_a = (245.0 * op).round().clamp(0.0, 255.0) as u8;
                draw_rounded_rect(
                    pixels,
                    uw,
                    uh,
                    bar_x,
                    bar_y,
                    fill_w.max(bar_h.min(bar_w)),
                    bar_h,
                    bar_r,
                    (20, 184, 166, fill_a),
                    None,
                );
            }

            // 5) Percentage label below progress bar
            let pct_text = overlay_caption(
                &snap.stage,
                progress,
                snap.started_at.elapsed().as_millis() as u64,
                snap.estimated_end_ms,
                snap.finished_at.is_some(),
                (card_w as f32) < 320.0 * scale,
            );
            let sub_y = bar_y + bar_h + (8.0 * scale).round() as i32;
            let sub_h = (22.0 * scale).round() as i32;
            let sub_font_px = (12.5 * scale).round() as i32;
            composite_gdi_text(
                pixels,
                uw,
                uh,
                card_x + (16.0 * scale).round() as i32,
                sub_y,
                card_w - (32.0 * scale).round() as i32,
                sub_h,
                &pct_text,
                sub_font_px,
                false,
                (190, 203, 219),
                card_bg,
                card_a,
            );

            let dst_pt = POINT {
                x: rect.x,
                y: rect.y,
            };
            let dst_size = SIZE { cx: w, cy: h };
            let src_pt = POINT { x: 0, y: 0 };
            let blend = BLENDFUNCTION {
                BlendOp: AC_SRC_OVER as u8,
                BlendFlags: 0,
                SourceConstantAlpha: 255,
                AlphaFormat: AC_SRC_ALPHA as u8,
            };
            let painted = UpdateLayeredWindow(
                hwnd,
                screen_dc,
                Some(&dst_pt),
                Some(&dst_size),
                mem_dc,
                Some(&src_pt),
                COLORREF(0),
                Some(&blend),
                ULW_ALPHA,
            ).is_ok();

            let _ = SelectObject(mem_dc, old_bmp);
            let _ = DeleteObject(hbmp);
            let _ = DeleteDC(mem_dc);
            let _ = ReleaseDC(HWND::default(), screen_dc);
            painted
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn count_only_presented_mask_frames_and_flag_interruptions() {
        let mut timing = MaskTiming { armed_ms: 100, ..MaskTiming::default() };
        timing.record(50, false);
        timing.record(60, true);
        timing.record(77, true);
        timing.record(100, false);
        timing.record(116, false);
        timing.record(159, true);
        assert_eq!((timing.first_frame_ms, timing.last_frame_ms), (Some(160), Some(259)));
        assert_eq!((timing.frames, timing.interruptions), (3, 1));
        assert!(timing.visible_at_end);
        assert!(MaskTiming::for_check(&serde_json::json!({"source":"self_check","round_id":"invalid"})).is_none());
    }

    #[test]
    fn tray_and_replacement_keep_progress_but_never_resurrect_a_finished_job() {
        let manager = BossFetchOverlayManager::new();
        // Keep the test deterministic without opening the real worker.
        manager.shared.lock().unwrap().worker_running = true;
        manager.follow_window(Some((41, 12)));
        manager.start_overlay(41, None, 6000);
        let generation = manager.shared.lock().unwrap().generation;
        manager.follow_window(None);
        {
            let mut st = manager.shared.lock().unwrap();
            assert!(st.active && st.target.is_none());
            st.advance(0.65, "读取岗位".to_string(), None, Instant::now());
        }
        manager.follow_window(Some((42, 12)));
        manager.handle_event(&serde_json::json!({"phase":"update_target", "boss_window":{"hwnd":41}}), 41);
        {
            let st = manager.shared.lock().unwrap();
            assert_eq!(st.target, Some((42, 12)));
            assert_eq!(st.generation, generation);
            assert_eq!(st.stage, "读取岗位");
        }
        manager.follow_window(None);
        manager.finish_overlay();
        manager.follow_window(Some((43, 12)));
        assert!(manager.shared.lock().unwrap().finished_at.is_some());
        manager.force_hide();
        manager.follow_window(Some((44, 12)));
        assert!(!manager.shared.lock().unwrap().active);
    }

    #[test]
    fn caption_rounds_up_and_handles_overruns_and_completion() {
        let est = DEFAULT_RECOMMENDED_DURATION_MS;
        let label = |elapsed| overlay_caption("读取岗位", 0.84, elapsed, est, false, false);
        assert!(label(est - 1001).ends_with("84% · 预计剩余 2 秒"));
        assert!(label(est - 1).ends_with("预计剩余 1 秒"));
        assert!(label(est).contains("已用"));
        assert!(!label(est + 3000).contains("剩余"));
        assert_eq!(overlay_caption("读取岗位", 0.9, est - 1, est, false, true), "90% · 预计剩余 1 秒");
        assert_eq!(overlay_caption("读取岗位", 1.0, 0, est, true, true), "正在收尾 · 100%");
    }
    use serde_json::json;

    #[test]
    fn progress_interpolates_without_regressing_on_retry_or_finishing_early() {
        let mut st = OverlaySharedState { active: true, ..Default::default() };
        let start = st.started_at;
        let later = start + Duration::from_secs(90);
        assert!(st.progress_at(later) <= 0.48);
        st.advance(0.36, "读取岗位".into(), Some(15_000), start);
        let at = |seconds| st.progress_at(start + Duration::from_secs(seconds));
        assert!(at(2) > 0.35 && at(2) < 0.5);
        assert!(at(2) < at(8) && at(8) < at(15) && at(15) < 0.9);
        let before = st.progress_at(later);
        assert!(before <= 0.91);
        st.advance(0.36, "重试 1/3".into(), Some(35_000), later);
        assert_eq!(st.estimated_end_ms, 125_000);
        assert_eq!(st.progress_at(later), before);
        st.advance(0.2, "过期事件".into(), None, later);
        assert_eq!(st.stage, "重试 1/3");
        let late = st.progress_at(later + Duration::from_secs(300));
        assert!(late >= before && late <= 0.98);
        assert!(parse_fetch_state_event(&json!({"phase":"progress","progress":1.0,"stage_label":"x"}), 0).is_none());
        assert_eq!(
            parse_fetch_state_event(&json!({"phase":"progress","progress":0.95,
                "stage_label":"核对岗位","remaining_ms":8000}), 0),
            Some(FetchOverlayCommand::Progress { fraction: 0.95, label: "核对岗位".into(), remaining_ms: Some(8000) })
        );
    }

    #[test]
    fn test_finish_sprint_reaches_100_and_fades_out_within_280ms() {
        let (p_start, op_start, done0) = compute_finish_sprint(0.0, 0.78);
        assert!((p_start - 0.78).abs() < 1e-6);
        assert!((op_start - 1.0).abs() < 1e-6);
        assert!(!done0);

        let (p_mid, op_mid, done_mid) = compute_finish_sprint(200.0, 0.78);
        assert!((p_mid - 1.0).abs() < 1e-6);
        assert!(op_mid > 0.0 && op_mid < 1.0, "op_mid={op_mid}");
        assert!(!done_mid);

        let (p_end, op_end, done_end) = compute_finish_sprint(280.0, 0.78);
        assert_eq!(p_end, 1.0);
        assert_eq!(op_end, 0.0);
        assert!(done_end);
    }

    #[test]
    fn test_parse_fetch_state_event_started_and_finished() {
        let started = parse_fetch_state_event(
            &json!({
                "phase": "started",
                "boss_window": { "hwnd": 12345, "x": 100, "y": 50, "width": 1200, "height": 800 },
                "timing_baseline": { "recommended_duration_ms": 5200 }
            }),
            0,
        );
        assert_eq!(
            started,
            Some(FetchOverlayCommand::Start {
                boss_hwnd: 12345,
                fallback_rect: Some(PhysicalRect {
                    x: 100,
                    y: 50,
                    width: 1200,
                    height: 800,
                }),
                recommended_duration_ms: 5200,
                preserve_progress: false,
            })
        );

        let started_default = parse_fetch_state_event(&json!({ "phase": "started" }), 999);
        assert_eq!(
            started_default,
            Some(FetchOverlayCommand::Start {
                boss_hwnd: 999,
                fallback_rect: None,
                recommended_duration_ms: DEFAULT_RECOMMENDED_DURATION_MS,
                preserve_progress: false,
            })
        );

        let updated = parse_fetch_state_event(
            &json!({
                "phase": "update_target",
                "boss_window": { "hwnd": 54321, "x": 10, "y": 20, "width": 1000, "height": 700 }
            }),
            0,
        );
        assert_eq!(
            updated,
            Some(FetchOverlayCommand::Start {
                boss_hwnd: 54321,
                fallback_rect: Some(PhysicalRect {
                    x: 10,
                    y: 20,
                    width: 1000,
                    height: 700,
                }),
                recommended_duration_ms: DEFAULT_RECOMMENDED_DURATION_MS,
                preserve_progress: true,
            })
        );

        assert_eq!(
            parse_fetch_state_event(&json!({ "phase": "finished", "ok": false }), 0),
            Some(FetchOverlayCommand::Cancel)
        );
        assert_eq!(
            parse_fetch_state_event(&json!({ "phase": "finished" }), 0),
            Some(FetchOverlayCommand::Finish)
        );
    }

    #[cfg(windows)]
    #[test]
    fn test_overlay_ex_style_enforces_clickthrough_noactivate_layered_toolwindow() {
        use windows::Win32::UI::WindowsAndMessaging::{
            WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT,
        };
        let style = win_overlay::REQUIRED_OVERLAY_EX_STYLE;
        assert_eq!(style & windows::Win32::UI::WindowsAndMessaging::WS_EX_TOPMOST.0, 0);
        assert_ne!(style & WS_EX_LAYERED.0, 0);
        assert_ne!(style & WS_EX_NOACTIVATE.0, 0);
        assert_ne!(style & WS_EX_TRANSPARENT.0, 0);
        assert_ne!(style & WS_EX_TOOLWINDOW.0, 0);
    }
}
