//! Top floating HUD bar auto-collapse controller & Win32 cursor/geometry coordinator.
//!
//! Keeps the native `hud_bar` window shrunk to a sleek top-edge hairline (`y = monitor_top`,
//! ~7px logical height) whenever the mouse is away so zero invisible hit-area blocks browser
//! or Orca tab bars underneath, and smoothly expands to the full interactive capsule on hover.

use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::json;
use tauri::{AppHandle, Emitter, Manager, Runtime};

use crate::dock_geometry::{
    compute_hud_bar_collapsed_rect, compute_hud_bar_rect, compute_hud_bar_rect_for_mode,
    is_cursor_in_hud_expand_zone, is_cursor_in_hud_keep_expanded_zone, HudBarAutoCollapseState,
    HUD_BAR_ALERT_PEEK_MS, HUD_BAR_COLLAPSED_LOGICAL_HEIGHT, HUD_BAR_COLLAPSED_LOGICAL_WIDTH,
    HUD_BAR_LOGICAL_HEIGHT, HUD_BAR_LOGICAL_WIDTH, HUD_BAR_MIN_PHYSICAL_HEIGHT,
    HUD_BAR_MIN_PHYSICAL_WIDTH, HUD_BAR_POLL_INTERVAL_MS,
};
use crate::{HUD_BAR_WINDOW_LABEL, TAURI_EVENT_HUD_STATE};

/// Convert HUD logical dimensions to exact ceiling-rounded physical pixels for a monitor `scale_factor`
/// (1.0 / 1.25 / 1.5 / 1.75 / 2.0) so WebView2 client bounds stay aligned with Win32 HWND bounds.
pub fn compute_hud_bar_physical_size(scale_factor: f64, expanded: bool) -> (u32, u32) {
    let scale = if scale_factor.is_finite() && scale_factor >= 1.0 {
        scale_factor
    } else {
        1.0
    };
    if expanded {
        let w = ((HUD_BAR_LOGICAL_WIDTH as f64) * scale).ceil().max(1.0) as u32;
        let h = ((HUD_BAR_LOGICAL_HEIGHT as f64) * scale).ceil().max(1.0) as u32;
        (w, h)
    } else {
        let w = ((HUD_BAR_COLLAPSED_LOGICAL_WIDTH as f64) * scale).ceil().max(1.0) as u32;
        let h = (((HUD_BAR_COLLAPSED_LOGICAL_HEIGHT as f64) * scale).ceil() as u32).clamp(6, 20);
        (w, h)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct HudBarStatePayload {
    pub visible: bool,
    pub expanded: bool,
}

struct HudBarRuntime {
    sm: HudBarAutoCollapseState,
    started: bool,
    shutdown: bool,
}

struct HudBarInner {
    state: Mutex<HudBarRuntime>,
    wake: Condvar,
}

#[derive(Clone)]
pub struct HudBarController {
    inner: Arc<HudBarInner>,
}

impl Default for HudBarController {
    fn default() -> Self {
        Self::new()
    }
}

impl HudBarController {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(HudBarInner {
                state: Mutex::new(HudBarRuntime {
                    sm: HudBarAutoCollapseState::default(),
                    started: false,
                    shutdown: false,
                }),
                wake: Condvar::new(),
            }),
        }
    }

    pub fn current_state(&self) -> HudBarStatePayload {
        let g = self
            .inner
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        HudBarStatePayload {
            visible: g.sm.is_visible(),
            expanded: g.sm.is_expanded(),
        }
    }

    /// Relax Tauri's `min_size` on `hud_bar` so Win32 WM_GETMINMAXINFO never prevents
    /// collapsing the window down to the top-edge hairline height.
    pub fn relax_hud_min_size<R: Runtime>(app: &AppHandle<R>) {
        if let Some(hud_win) = app.get_webview_window(HUD_BAR_WINDOW_LABEL) {
            let _ = hud_win.set_min_size(Some(tauri::Size::Physical(
                tauri::PhysicalSize::new(HUD_BAR_MIN_PHYSICAL_WIDTH, HUD_BAR_MIN_PHYSICAL_HEIGHT),
            )));
        }
    }

    fn apply_window_mode<R: Runtime>(
        app: &AppHandle<R>,
        visible: bool,
        expanded: bool,
        prefer_primary: bool,
    ) {
        // When collapsing, notify the HUD WebView first so React unmounts expanded text
        // before the native window shrinks to the top-edge hairline strip.
        if !visible || !expanded {
            let _ = app.emit(
                TAURI_EVENT_HUD_STATE,
                json!({ "visible": visible, "expanded": expanded }),
            );
        }
        if let Some(hud_win) = app.get_webview_window(HUD_BAR_WINDOW_LABEL) {
            if visible {
                Self::relax_hud_min_size(app);
                let _ = hud_win.set_skip_taskbar(true);
                let _ = hud_win.set_always_on_top(true);
                #[cfg(windows)]
                if let Ok(hwnd) = hud_win.hwnd() {
                    #[allow(clippy::unnecessary_cast)]
                    if let Some(rect) = crate::dock_manager::position_hud_bar_window_for_mode(
                        hwnd.0 as isize,
                        expanded,
                        prefer_primary,
                    ) {
                        // Explicitly synchronize Tauri/WebView2 client bounds to exact physical pixels
                        // so 125%–200% DPI scaling never leaves WebView2 stale relative to the HWND.
                        if rect.is_valid() {
                            let _ = hud_win.set_size(tauri::Size::Physical(
                                tauri::PhysicalSize::new(rect.width() as u32, rect.height() as u32),
                            ));
                            let _ = hud_win.set_position(tauri::Position::Physical(
                                tauri::PhysicalPosition::new(rect.left, rect.top),
                            ));
                            // Re-apply Win32 topmost + collapsed-height enforcement after Tauri resize
                            let _ = crate::dock_manager::position_hud_bar_window_for_mode(
                                hwnd.0 as isize,
                                expanded,
                                prefer_primary,
                            );
                        }
                    }
                }
                let _ = hud_win.show();
            } else {
                let _ = hud_win.hide();
            }
        }
        let _ = app.emit(
            TAURI_EVENT_HUD_STATE,
            json!({ "visible": visible, "expanded": expanded }),
        );
    }

    pub fn set_visible<R: Runtime>(
        &self,
        app: &AppHandle<R>,
        visible: bool,
    ) -> Result<HudBarStatePayload, String> {
        let expanded = {
            let mut g = self
                .inner
                .state
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            g.sm.set_visible(visible);
            if visible {
                // Size the very first visible frame as a capsule, not a stretched strip.
                g.sm.trigger_alert_peek(Instant::now(), Duration::from_millis(3500));
            }
            self.inner.wake.notify_all();
            g.sm.is_expanded()
        };
        Self::apply_window_mode(app, visible, expanded, true);
        Ok(HudBarStatePayload { visible, expanded })
    }

    pub fn handle_pointer_enter<R: Runtime>(&self, app: &AppHandle<R>) -> HudBarStatePayload {
        let (visible, expanded, transitioned) = {
            let mut g = self
                .inner
                .state
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let changed = g.sm.on_pointer_enter();
            let v = g.sm.is_visible();
            let e = g.sm.is_expanded();
            if changed.is_some() {
                self.inner.wake.notify_all();
            }
            (v, e, changed.is_some())
        };
        if transitioned && visible {
            Self::apply_window_mode(app, true, expanded, false);
        }
        HudBarStatePayload { visible, expanded }
    }

    pub fn handle_pointer_leave(&self) -> HudBarStatePayload {
        let mut g = self
            .inner
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        g.sm.on_pointer_leave(Instant::now());
        self.inner.wake.notify_all();
        HudBarStatePayload {
            visible: g.sm.is_visible(),
            expanded: g.sm.is_expanded(),
        }
    }

    pub fn trigger_alert_peek<R: Runtime>(
        &self,
        app: &AppHandle<R>,
        duration_ms: Option<u64>,
    ) -> HudBarStatePayload {
        let clamped_ms = duration_ms
            .unwrap_or(HUD_BAR_ALERT_PEEK_MS)
            .clamp(800, 8000);
        let (visible, expanded, transitioned) = {
            let mut g = self
                .inner
                .state
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let changed = g
                .sm
                .trigger_alert_peek(Instant::now(), Duration::from_millis(clamped_ms));
            let v = g.sm.is_visible();
            let e = g.sm.is_expanded();
            self.inner.wake.notify_all();
            (v, e, changed.is_some())
        };
        if transitioned && visible {
            Self::apply_window_mode(app, true, expanded, false);
        }
        HudBarStatePayload { visible, expanded }
    }

    pub fn shutdown(&self) {
        let mut g = self
            .inner
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        g.shutdown = true;
        g.sm.set_visible(false);
        self.inner.wake.notify_all();
    }

    /// Start the lightweight Win32 cursor monitor thread (sleeps via Condvar whenever HUD is hidden).
    pub fn start<R: Runtime>(&self, app: AppHandle<R>) {
        let should_spawn = {
            let mut g = self
                .inner
                .state
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if g.started || g.shutdown {
                false
            } else {
                g.started = true;
                true
            }
        };
        if !should_spawn {
            return;
        }

        let inner = self.inner.clone();
        let _ = std::thread::Builder::new()
            .name("boss-hud-hover-poller".to_string())
            .spawn(move || {
                let poll_interval = Duration::from_millis(HUD_BAR_POLL_INTERVAL_MS);
                let mut last_applied_rect = None;
                #[cfg(windows)]
                let mut last_repair = Instant::now();
                loop {
                    let (visible, expanded) = {
                        let mut g = inner.state.lock().unwrap_or_else(|e| e.into_inner());
                        while !g.shutdown && !g.sm.is_visible() {
                            last_applied_rect = None;
                            g = inner.wake.wait(g).unwrap_or_else(|e| e.into_inner());
                        }
                        if g.shutdown {
                            return;
                        }
                        (g.sm.is_visible(), g.sm.is_expanded())
                    };

                    if visible {
                        #[cfg(windows)]
                        {
                            let hud_hwnd_raw = app
                                .get_webview_window(HUD_BAR_WINDOW_LABEL)
                                .and_then(|w| w.hwnd().ok())
                                .map(|h| h.0 as isize)
                                .unwrap_or(0);
                            if let Some(((cx, cy), mon, actual)) =
                                crate::dock_manager::read_hud_cursor_and_monitor(hud_hwnd_raw)
                            {
                                let collapsed_rect = compute_hud_bar_collapsed_rect(mon);
                                let expanded_rect = compute_hud_bar_rect(mon);
                                let in_expand =
                                    is_cursor_in_hud_expand_zone(cx, cy, collapsed_rect, mon);
                                let in_keep = is_cursor_in_hud_keep_expanded_zone(
                                    cx,
                                    cy,
                                    expanded_rect,
                                    mon,
                                );

                                let transition = {
                                    let mut g =
                                        inner.state.lock().unwrap_or_else(|e| e.into_inner());
                                    if !g.sm.is_visible() {
                                        None
                                    } else {
                                        g.sm.tick(Instant::now(), in_expand, in_keep)
                                    }
                                };

                                let target_expanded = transition.unwrap_or(expanded);
                                let desired_rect =
                                    compute_hud_bar_rect_for_mode(mon, target_expanded);
                                let geometry_drifted = last_applied_rect != Some(desired_rect);

                                // WebView2 or a DPI change may move the HWND after the last resize.
                                // Compare the actual top edge and centre, not just two requested rectangles.
                                let repair = !target_expanded && actual != desired_rect
                                    && last_repair.elapsed() >= Duration::from_millis(500);
                                if transition.is_some() || geometry_drifted || repair {
                                    last_repair = Instant::now();
                                    last_applied_rect = Some(desired_rect);
                                    let app_for_ui = app.clone();
                                    let _ = app.run_on_main_thread(move || {
                                        let current = app_for_ui
                                            .state::<crate::AppState>()
                                            .hud_bar
                                            .current_state();
                                        if current.visible && current.expanded == target_expanded {
                                            Self::apply_window_mode(
                                                &app_for_ui,
                                                true,
                                                target_expanded,
                                                false,
                                            );
                                        }
                                    });
                                }
                            }
                        }
                        #[cfg(not(windows))]
                        {
                            let _ = (&app, expanded, &mut last_applied_rect);
                        }
                    }

                    let g = inner.state.lock().unwrap_or_else(|e| e.into_inner());
                    if g.shutdown {
                        return;
                    }
                    let _ = inner
                        .wake
                        .wait_timeout(g, poll_interval)
                        .unwrap_or_else(|e| e.into_inner());
                }
            });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::dock_geometry::{MonitorWorkArea, Rect};

    #[test]
    fn test_hud_bar_physical_size_across_high_dpis() {
        let cases = [
            // (scale, dpi, exp_w, exp_h, col_w, col_h)
            (1.0_f64, 96_u32, 760_u32, 66_u32, 240_u32, 7_u32),
            (1.25_f64, 120_u32, 950_u32, 83_u32, 300_u32, 9_u32),
            (1.5_f64, 144_u32, 1140_u32, 99_u32, 360_u32, 11_u32),
            (1.75_f64, 168_u32, 1330_u32, 116_u32, 420_u32, 13_u32),
            (2.0_f64, 192_u32, 1520_u32, 132_u32, 480_u32, 14_u32),
        ];
        for (scale, dpi, exp_w, exp_h, col_w, col_h) in cases {
            assert_eq!(
                compute_hud_bar_physical_size(scale, true),
                (exp_w, exp_h),
                "expanded physical size mismatch at scale={scale}"
            );
            assert_eq!(
                compute_hud_bar_physical_size(scale, false),
                (col_w, col_h),
                "collapsed physical size mismatch at scale={scale}"
            );

            // Cross-check against full MonitorWorkArea rect calculations on a 2560x1600 / 4K display
            let work_w = (2560.0_f64 * scale / 1.75).ceil() as i32;
            let work_h = (1520.0_f64 * scale / 1.75).ceil() as i32;
            let mon = MonitorWorkArea {
                work_rect: Rect::new(0, 0, work_w.max(exp_w as i32 + 120), work_h.max(600)),
                monitor_rect: Rect::new(0, 0, work_w.max(exp_w as i32 + 120), work_h.max(600) + 40),
                dpi_x: dpi,
                dpi_y: dpi,
            };
            let exp_rect = compute_hud_bar_rect(mon);
            let col_rect = compute_hud_bar_collapsed_rect(mon);
            assert_eq!((exp_rect.width() as u32, exp_rect.height() as u32), (exp_w, exp_h));
            assert_eq!((col_rect.width() as u32, col_rect.height() as u32), (col_w, col_h));
            assert!(col_rect.height() <= 20);
            assert!(col_rect.height() < exp_rect.height() / 3);
        }

        // Invalid / sub-1.0 scales fall back safely to 1.0x
        assert_eq!(compute_hud_bar_physical_size(0.0, true), (760, 66));
        assert_eq!(compute_hud_bar_physical_size(f64::NAN, false), (240, 7));
    }
}
