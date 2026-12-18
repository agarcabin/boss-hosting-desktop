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
    HUD_BAR_ALERT_PEEK_MS, HUD_BAR_MIN_PHYSICAL_HEIGHT, HUD_BAR_MIN_PHYSICAL_WIDTH,
    HUD_BAR_POLL_INTERVAL_MS,
};
use crate::{HUD_BAR_WINDOW_LABEL, TAURI_EVENT_HUD_STATE};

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
        if let Some(hud_win) = app.get_webview_window(HUD_BAR_WINDOW_LABEL) {
            if visible {
                Self::relax_hud_min_size(app);
                let _ = hud_win.set_skip_taskbar(true);
                let _ = hud_win.set_always_on_top(true);
                #[cfg(windows)]
                if let Ok(hwnd) = hud_win.hwnd() {
                    #[allow(clippy::unnecessary_cast)]
                    crate::dock_manager::position_hud_bar_window_for_mode(
                        hwnd.0 as isize,
                        expanded,
                        prefer_primary,
                    );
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
            let exp = g.sm.set_visible(visible);
            self.inner.wake.notify_all();
            exp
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
                            if let Some(((cx, cy), mon)) =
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

                                if transition.is_some() || geometry_drifted {
                                    last_applied_rect = Some(desired_rect);
                                    let app_for_ui = app.clone();
                                    let _ = app.run_on_main_thread(move || {
                                        let still_visible = app_for_ui
                                            .state::<crate::AppState>()
                                            .hud_bar
                                            .current_state()
                                            .visible;
                                        if still_visible {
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
