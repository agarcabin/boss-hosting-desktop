//! Native Win32 semi-transparent overlay displayed over the BOSS Electron window
//! while Sidecar is fetching published jobs (`event.boss_jobs_fetch_state`).
//!
//! Safety & UX invariants:
//! - Extended window style ALWAYS includes
//!   `WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW`
//!   so mouse clicks pass through, foreground focus is never stolen, the overlay never
//!   appears in Alt+Tab/taskbar, and Sidecar UIA / `PrintWindow` are completely unaffected.
//! - Uses premultiplied 32-bit BGRA DIB + `UpdateLayeredWindow` with DPI scaling.
//! - Three-phase S-shaped adaptive progress bar (`slow -> accelerate -> slow`) driven by
//!   `recommended_duration_ms` (default 4500ms):
//!   - Startup (`0 .. min(1000ms, 25% of est)`): gentle low-speed rise `0% -> 13%` matching the
//!     1.0s "启动自检程序" step.
//!   - Middle acceleration (`startup_end .. 78% of est`): smooth S-curve surge `13% -> 81%` matching
//!     the rapid sequential self-check steps.
//!   - Tail crawl (`78% of est .. ∞`): smooth deceleration `81% -> 91%` at `est`, then gentle
//!     asymptotic crawl toward `95.5%` while waiting for real completion, before sprinting to
//!     `100%` and fading out over ~280ms on `phase: "finished"`.
//! - Guaranteed cleanup on `finished`, 30s safety timeout, Sidecar disconnect, or app exit.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::Value;

pub const DEFAULT_RECOMMENDED_DURATION_MS: u64 = 4_500;
pub const MIN_RECOMMENDED_DURATION_MS: u64 = 1_200;
pub const MAX_RECOMMENDED_DURATION_MS: u64 = 30_000;
pub const OVERLAY_SAFETY_TIMEOUT_MS: u64 = 180_000;
pub const FINISH_ANIMATION_MS: u64 = 280;
pub const OVERLAY_TITLE_ZH: &str = "正在读取数据中，请勿点击";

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
    Start {
        boss_hwnd: isize,
        fallback_rect: Option<PhysicalRect>,
        recommended_duration_ms: u64,
        preserve_progress: bool,
    },
    Finish,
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

    if phase == "finished" || phase == "stopped" || phase == "error" {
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

/// Three-phase S-shaped adaptive progress curve (`slow -> accelerate -> slow`) in `[0.0, 0.955]`:
/// - Phase 1 (Slow startup, `0 .. start_end`, where `start_end = min(1000ms, est * 0.25)`):
///   low-speed smooth rise from `0.00` to `0.13` (matches the 1.0s "启动自检程序" step).
/// - Phase 2 (Accelerated middle, `start_end .. est * 0.78`):
///   smooth accelerated surge from `0.13` to `0.81` (matches rapid sequential check steps).
/// - Phase 3 (Slow tail, `est * 0.78 .. est` then `> est`):
///   gentle deceleration from `0.81` to `0.91`, then soft asymptotic crawl toward `0.955`
///   without ever stalling backwards or reaching `1.0` before real completion.
pub fn compute_adaptive_progress(elapsed_ms: f64, recommended_ms: f64) -> f64 {
    if elapsed_ms <= 0.0 {
        return 0.0;
    }
    let est = recommended_ms.clamp(
        MIN_RECOMMENDED_DURATION_MS as f64,
        MAX_RECOMMENDED_DURATION_MS as f64,
    );
    let start_end = (est * 0.22).max(260.0);
    let mid_end = (est * 0.78).max(start_end + 300.0);

    // Phase 1: Slow startup (0.00 -> 0.13)
    if elapsed_ms <= start_end {
        let u = (elapsed_ms / start_end).clamp(0.0, 1.0);
        // Smooth ease-in blend: visibly moves from frame 1 while staying slow.
        let eased = 0.40 * u + 0.60 * u * u;
        return 0.13 * eased;
    }

    // Phase 2: Accelerated middle (0.13 -> 0.81)
    if elapsed_ms <= mid_end {
        let u = ((elapsed_ms - start_end) / (mid_end - start_end)).clamp(0.0, 1.0);
        let smoothstep = u * u * (3.0 - 2.0 * u);
        let eased = 0.20 * u + 0.80 * smoothstep;
        return 0.13 + 0.68 * eased;
    }

    // Phase 3a: Tail deceleration (0.81 -> 0.91)
    if elapsed_ms <= est {
        let u = ((elapsed_ms - mid_end) / (est - mid_end)).clamp(0.0, 1.0);
        let eased = 1.0 - (1.0 - u) * (1.0 - u);
        return 0.81 + 0.10 * eased;
    }

    // Phase 3b: Overtime asymptotic crawl (0.91 -> 0.955 ceiling)
    let over = (elapsed_ms - est) / est;
    (0.91 + 0.045 * (1.0 - (-over * 0.85).exp())).clamp(0.91, 0.955)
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

#[derive(Debug, Clone)]
struct OverlaySharedState {
    generation: u64,
    active: bool,
    force_close: bool,
    boss_hwnd: isize,
    fallback_rect: Option<PhysicalRect>,
    recommended_duration_ms: u64,
    started_at: Instant,
    finished_at: Option<Instant>,
    finish_start_progress: f64,
    worker_running: bool,
}

impl Default for OverlaySharedState {
    fn default() -> Self {
        Self {
            generation: 0,
            active: false,
            force_close: false,
            boss_hwnd: 0,
            fallback_rect: None,
            recommended_duration_ms: DEFAULT_RECOMMENDED_DURATION_MS,
            started_at: Instant::now(),
            finished_at: None,
            finish_start_progress: 0.0,
            worker_running: false,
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
            FetchOverlayCommand::Start {
                boss_hwnd,
                fallback_rect,
                recommended_duration_ms,
                preserve_progress,
            } => {
                if preserve_progress {
                    self.update_target_if_active(boss_hwnd, fallback_rect);
                } else {
                    self.start_overlay(boss_hwnd, fallback_rect, recommended_duration_ms);
                }
            }
            FetchOverlayCommand::Finish => {
                self.finish_overlay();
            }
        }
    }

    pub fn update_target_if_active(
        &self,
        boss_hwnd: isize,
        fallback_rect: Option<PhysicalRect>,
    ) {
        if let Ok(mut st) = self.shared.lock() {
            if st.active && st.finished_at.is_none() {
                if boss_hwnd != 0 {
                    st.boss_hwnd = boss_hwnd;
                }
                if fallback_rect.is_some() {
                    st.fallback_rect = fallback_rect;
                }
            }
        }
    }

    pub fn start_overlay(
        &self,
        boss_hwnd: isize,
        fallback_rect: Option<PhysicalRect>,
        recommended_duration_ms: u64,
    ) {
        let should_spawn = {
            let Ok(mut st) = self.shared.lock() else {
                return;
            };
            st.generation = st.generation.wrapping_add(1);
            st.active = true;
            st.force_close = false;
            st.boss_hwnd = boss_hwnd;
            st.fallback_rect = fallback_rect;
            st.recommended_duration_ms =
                recommended_duration_ms.clamp(MIN_RECOMMENDED_DURATION_MS, MAX_RECOMMENDED_DURATION_MS);
            st.started_at = Instant::now();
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
                let elapsed = st.started_at.elapsed().as_secs_f64() * 1000.0;
                st.finish_start_progress =
                    compute_adaptive_progress(elapsed, st.recommended_duration_ms as f64);
                st.finished_at = Some(Instant::now());
            }
        }
    }

    /// Immediately tear down the overlay (app exit, sidecar disconnect, error cleanup).
    pub fn force_hide(&self) {
        if let Ok(mut st) = self.shared.lock() {
            st.active = false;
            st.force_close = true;
            st.finished_at = None;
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
    use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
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
        HWND_TOPMOST, MA_NOACTIVATEANDEAT, MSG, PM_REMOVE, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
        SWP_SHOWWINDOW, SW_HIDE, SW_SHOWNOACTIVATE, ULW_ALPHA, WINDOW_EX_STYLE, WM_MOUSEACTIVATE,
        WM_NCHITTEST, WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
        WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
    };

    const OVERLAY_CLASS_NAME: &str = "BossHostingDesktopFetchOverlayWnd";
    static REGISTER_CLASS_ONCE: Once = Once::new();

    /// Mandatory Win32 extended styles: layered, click-through, non-activating, toolwindow (+ topmost).
    pub const REQUIRED_OVERLAY_EX_STYLE: u32 = WS_EX_LAYERED.0
        | WS_EX_NOACTIVATE.0
        | WS_EX_TRANSPARENT.0
        | WS_EX_TOOLWINDOW.0
        | WS_EX_TOPMOST.0;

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

    fn resolve_live_boss_rect(
        boss_hwnd_raw: isize,
        fallback: Option<PhysicalRect>,
    ) -> Option<(PhysicalRect, f64)> {
        unsafe {
            if boss_hwnd_raw != 0 {
                let hwnd = HWND(boss_hwnd_raw as *mut c_void);
                if IsWindow(hwnd).as_bool() {
                    if !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
                        return None;
                    }
                    let mut rect = RECT::default();
                    let got_dwm = DwmGetWindowAttribute(
                        hwnd,
                        DWMWA_EXTENDED_FRAME_BOUNDS,
                        &mut rect as *mut RECT as *mut c_void,
                        std::mem::size_of::<RECT>() as u32,
                    )
                    .is_ok();
                    if !got_dwm && GetWindowRect(hwnd, &mut rect).is_err() {
                        return fallback.map(|r| (r, 1.0));
                    }
                    let phys = PhysicalRect {
                        x: rect.left,
                        y: rect.top,
                        width: rect.right - rect.left,
                        height: rect.bottom - rect.top,
                    };
                    if !phys.is_valid() {
                        return None;
                    }
                    let dpi = GetDpiForWindow(hwnd);
                    let scale = if dpi >= 72 {
                        (dpi as f64) / 96.0
                    } else {
                        1.0
                    };
                    return Some((phys, scale.clamp(1.0, 3.0)));
                }
            }
        }
        fallback.filter(|r| r.is_valid()).map(|r| (r, 1.0))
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
                let p = compute_adaptive_progress(e_ms, snap.recommended_duration_ms as f64);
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

            if let Some((rect, dpi_scale)) =
                resolve_live_boss_rect(snap.boss_hwnd, snap.fallback_rect)
            {
                render_layered_frame(hwnd, rect, dpi_scale, progress, opacity);
                if !shown {
                    unsafe {
                        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                        let _ = SetWindowPos(
                            hwnd,
                            HWND_TOPMOST,
                            0,
                            0,
                            0,
                            0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
                        );
                    }
                    shown = true;
                }
            } else if shown {
                unsafe {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                }
                shown = false;
            }

            std::thread::sleep(Duration::from_millis(16));
        }

        unsafe {
            let _ = ShowWindow(hwnd, SW_HIDE);
            let _ = DestroyWindow(hwnd);
        }
        if let Ok(mut st) = shared.lock() {
            st.worker_running = false;
            if st.force_close {
                st.active = false;
            }
        }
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
    ) {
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
                return;
            };
            if bits.is_null() {
                let _ = DeleteObject(hbmp);
                let _ = DeleteDC(mem_dc);
                let _ = ReleaseDC(HWND::default(), screen_dc);
                return;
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

            // 3) Main prompt text: 「正在读取数据中，请勿点击」
            let title_h = (32.0 * scale).round() as i32;
            let title_y = card_y + (20.0 * scale).round() as i32;
            let title_font_px = (18.0 * scale).round() as i32;
            composite_gdi_text(
                pixels,
                uw,
                uh,
                card_x + (16.0 * scale).round() as i32,
                title_y,
                card_w - (32.0 * scale).round() as i32,
                title_h,
                OVERLAY_TITLE_ZH,
                title_font_px,
                true,
                (248, 250, 252),
                card_bg,
                card_a,
            );

            // 4) Adaptive progress bar track + teal fill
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
            let pct = (progress.clamp(0.0, 1.0) * 100.0).round() as i32;
            let pct_text = format!("正在执行自检并同步 BOSS 数据 · {pct}%");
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
                (148, 163, 184),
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
            let _ = UpdateLayeredWindow(
                hwnd,
                screen_dc,
                Some(&dst_pt),
                Some(&dst_size),
                mem_dc,
                Some(&src_pt),
                COLORREF(0),
                Some(&blend),
                ULW_ALPHA,
            );

            let _ = SelectObject(mem_dc, old_bmp);
            let _ = DeleteObject(hbmp);
            let _ = DeleteDC(mem_dc);
            let _ = ReleaseDC(HWND::default(), screen_dc);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_adaptive_progress_is_slow_accelerate_slow_monotonic_and_capped() {
        for est in [1200.0_f64, 4500.0, 10000.0, 30000.0] {
            let start_end = (est * 0.22).max(260.0);
            let mid_end = (est * 0.78).max(start_end + 300.0);

            let p0 = compute_adaptive_progress(0.0, est);
            let p_start = compute_adaptive_progress(start_end, est);
            let p_mid = compute_adaptive_progress(mid_end, est);
            let p_est = compute_adaptive_progress(est, est);
            let p_over = compute_adaptive_progress(est * 3.0, est);
            let p_long = compute_adaptive_progress(est * 20.0, est);

            assert_eq!(p0, 0.0);
            assert!((p_start - 0.13).abs() < 1e-6, "est={est} p_start={p_start}");
            assert!((p_mid - 0.81).abs() < 1e-6, "est={est} p_mid={p_mid}");
            assert!((p_est - 0.91).abs() < 1e-6, "est={est} p_est={p_est}");
            assert!(p_over > 0.91 && p_over <= 0.955, "est={est} p_over={p_over}");
            assert!(
                p_long <= 0.955,
                "must never exceed 95.5% before finish: est={est} p_long={p_long}"
            );

            // Verify 3-segment velocity profile: Phase 1 (slow) < Phase 2 (fast) > Phase 3 (slow)
            let v_phase1 = (p_start - p0) / start_end;
            let v_phase2 = (p_mid - p_start) / (mid_end - start_end);
            let v_phase3 = (p_est - p_mid) / (est - mid_end);
            assert!(
                v_phase1 < v_phase2,
                "Phase 1 must be slower than Phase 2: est={est} v1={v_phase1} v2={v_phase2}"
            );
            assert!(
                v_phase3 < v_phase2,
                "Phase 3 must be slower than Phase 2: est={est} v3={v_phase3} v2={v_phase2}"
            );

            // Verify strict monotonic non-decreasing across dense samples (0 .. 2.5 * est)
            let mut prev = 0.0;
            for step in 1..=250 {
                let t = est * 2.5 * (step as f64) / 250.0;
                let val = compute_adaptive_progress(t, est);
                assert!(
                    val >= prev,
                    "progress regressed at est={est} t={t}: {val} < {prev}"
                );
                prev = val;
            }
        }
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
        assert_ne!(style & WS_EX_LAYERED.0, 0);
        assert_ne!(style & WS_EX_NOACTIVATE.0, 0);
        assert_ne!(style & WS_EX_TRANSPARENT.0, 0);
        assert_ne!(style & WS_EX_TOOLWINDOW.0, 0);
    }
}
