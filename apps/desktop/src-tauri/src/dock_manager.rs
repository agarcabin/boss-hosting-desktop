//! Win32 companion docking manager: SetWinEventHook + 1Hz health patrol + Z-order sync.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Runtime};

use crate::dock_geometry::{
    BossFirstLaunchGuard, BossWindowSnapshot, DockMode, DockPlacement, DockSide, DockStateMachine,
    SavedBossRestore, STANDALONE_AUTH_LOGICAL_HEIGHT, STANDALONE_AUTH_MAX_LOGICAL_HEIGHT,
    STANDALONE_AUTH_MIN_LOGICAL_HEIGHT,
};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BossWindowEvent {
    pub attached: bool,
    pub hwnd: isize,
    pub pid: u32,
    pub title: String,
    pub mode: DockMode,
    pub folded_inward: bool,
    pub is_zoomed: bool,
    pub is_foreground: bool,
    pub dpi_scale: f64,
    pub boss_running: bool,
    pub boss_visible: bool,
    pub focus_input_mode: bool,
    pub is_pinned: bool,
    pub is_fullscreen_embedded: bool,
    pub dock_side: DockSide,
    #[serde(default)]
    pub standalone_auth: bool,
}

impl Default for BossWindowEvent {
    fn default() -> Self {
        Self {
            attached: false,
            hwnd: 0,
            pid: 0,
            title: String::new(),
            mode: DockMode::DetachedHidden,
            folded_inward: false,
            is_zoomed: false,
            is_foreground: false,
            dpi_scale: 1.0,
            boss_running: false,
            boss_visible: false,
            focus_input_mode: false,
            is_pinned: false,
            is_fullscreen_embedded: false,
            dock_side: DockSide::RightExternal,
            standalone_auth: false,
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum MinimizeAction {
    Minimize,
    Hold,
    Restore,
    Proceed,
}

fn minimize_action(boss_iconic: bool, sidebar_iconic: bool, linked: bool) -> MinimizeAction {
    match (boss_iconic, sidebar_iconic, linked) {
        (true, false, _) => MinimizeAction::Minimize,
        (true, true, _) | (false, true, false) => MinimizeAction::Hold,
        (false, true, true) => MinimizeAction::Restore,
        _ => MinimizeAction::Proceed,
    }
}

// WebView2 can miss mouseleave when the 10px strip is replaced during a
// window resize. Only arm the native fallback for a drawer opened by hover.
#[derive(Default)]
struct HoverLeave {
    outside_since: Option<std::time::Instant>,
}

impl HoverLeave {
    fn due(&mut self, now: std::time::Instant, outside: bool) -> bool {
        if !outside {
            self.outside_since = None;
            return false;
        }
        let since = self.outside_since.get_or_insert(now);
        now.duration_since(*since) >= std::time::Duration::from_millis(350)
    }
}

// A short renewable lease keeps a lost WebView from overriding normal docking.
// The state machine, pin choice and Windows extended styles remain untouched.
#[derive(Default)]
struct RestartWait {
    id: String,
    detached: bool,
    until: Option<std::time::Instant>,
    shown_for: Option<isize>,
}

impl RestartWait {
    fn active(&self, now: std::time::Instant) -> bool {
        self.until.is_some_and(|end| now < end)
    }

    fn set(&mut self, id: String, visible: bool, now: std::time::Instant) {
        if visible {
            if self.id != id || !self.active(now) {
                self.shown_for = None;
            }
            self.id = id;
            self.until = Some(now + std::time::Duration::from_secs(12));
        } else if self.id == id {
            *self = Self::default();
        }
    }

    // Show once per replacement HWND. Never raise over unrelated applications on a timer.
    fn needs_show(&mut self, boss: isize) -> bool {
        self.shown_for.replace(boss) != Some(boss)
    }
}

#[cfg(windows)]
#[derive(Debug, PartialEq, Eq)]
enum ReopenAction {
    Panel,
    AlreadyRequested,
    Restore,
    Wake(u32),
    Background,
}

struct DockInner {
    // An explicit second launch takes precedence over passive tray/minimize following.
    // Keep the independent drawer accessible even if Electron cannot be awakened.
    reopen_requested: Option<std::time::Instant>,
    restart_wait: RestartWait,
    hover_leave: Option<HoverLeave>,
    sm: DockStateMachine,
    first_launch: BossFirstLaunchGuard,
    #[cfg(windows)]
    boss_focus_until: Option<std::time::Instant>,
    minimized_by_boss: bool,
    #[cfg(windows)]
    tray_hidden: bool,
    #[cfg(windows)]
    restore_hud: bool,
    #[cfg(windows)]
    missing_since: Option<std::time::Instant>,
    sidebar_hwnd: isize,
    last_snapshot: Option<BossWindowSnapshot>,
    #[cfg(windows)]
    last_normal_position: Option<crate::dock_geometry::Rect>,
    last_event: BossWindowEvent,
    focus_input_mode: bool,
    standalone_auth: bool,
    standalone_positioned: bool,
    standalone_logical_height: u32,
    bootstrap_hold: bool,
    bootstrap_shown: bool,
    floating_visible: bool,
    user_hidden: bool,
    hook_thread_id: u32,
}

impl DockInner {
    #[cfg(windows)]
    fn take_launch_focus(
        &mut self,
        snapshot: Option<&BossWindowSnapshot>,
        now: std::time::Instant,
    ) -> Option<isize> {
        let deadline = self.boss_focus_until?;
        if now >= deadline {
            self.boss_focus_until = None;
            return None;
        }
        let snap = snapshot.filter(|s| s.is_visible && !s.is_iconic)?;
        // Consume even if Electron already activated itself. Later focus changes
        // belong to the user, including the login-to-workbench window swap.
        self.boss_focus_until = None;
        (!snap.is_foreground).then_some(snap.hwnd)
    }


    #[cfg(windows)]
    fn apply_placement(&mut self, sidebar: isize, boss: Option<&BossWindowSnapshot>, placement: DockPlacement) {
        if let (Some(snap), Some((before, after))) =
            (boss, win_imp::apply_placement(sidebar, boss, placement, self.last_normal_position))
        {
            self.sm.observe_host_normal_write(snap, before, after);
            self.last_normal_position = Some(after);
        }
    }

    #[cfg(windows)]
    fn plan_reopen(
        &mut self,
        live: Option<&BossWindowSnapshot>,
        masked: bool,
        now: std::time::Instant,
    ) -> ReopenAction {
        if self.standalone_auth || self.bootstrap_hold || self.restart_wait.active(now) {
            return ReopenAction::Panel;
        }
        if masked {
            return ReopenAction::Background;
        }
        if let Some(snap) = live.filter(|s| s.is_visible && !s.is_iconic) {
            self.last_snapshot = Some(snap.clone());
            self.reopen_requested = None;
            return ReopenAction::Panel;
        }
        self.user_hidden = false;
        self.hover_leave = None;
        if self.reopen_requested.is_some_and(|at| now.saturating_duration_since(at)
            < std::time::Duration::from_secs(3))
        {
            return ReopenAction::AlreadyRequested;
        }
        self.reopen_requested = Some(now);
        if live.is_some_and(|s| s.is_visible && s.is_iconic) {
            return ReopenAction::Restore;
        }
        // A tray close may destroy the HWND. Never start a different BOSS client.
        self.last_snapshot.as_ref().map_or(ReopenAction::Panel, |s| ReopenAction::Wake(s.pid))
    }

    #[cfg(windows)]
    fn keep_reopened_panel(&mut self, live: Option<&BossWindowSnapshot>) -> bool {
        if self.reopen_requested.is_none() {
            return false;
        }
        if self.user_hidden || self.standalone_auth || self.bootstrap_hold {
            self.reopen_requested = None;
            return false;
        }
        let Some(snap) = live.filter(|s| s.is_visible && !s.is_iconic) else {
            return true;
        };
        self.reopen_requested = None;
        if self.sm.mode() == DockMode::DockedStrip || self.sm.mode() == DockMode::DetachedHidden {
            self.sm.expand_drawer(Some(snap));
        }
        false
    }

    // Separate tray linkage from the user's hide flag and from taskbar minimization.
    // A brief absence is normal when Electron swaps its login and workbench HWNDs.
    #[cfg(windows)]
    fn follow_tray(&mut self, missing: bool, process_alive: bool, now: std::time::Instant) -> bool {
        self.tray_hidden = missing && process_alive && self.last_snapshot.is_some()
            && !self.standalone_auth && !self.bootstrap_hold
            && self.missing_since.is_some_and(|t| now.duration_since(t) >= std::time::Duration::from_millis(150));
        self.tray_hidden
    }

    // Avoid popping the drawer back onto the desktop while the exit watcher
    // confirms absence, or while Electron replaces its login window.
    #[cfg(windows)]
    fn hold_missing_window(&mut self, missing: bool, now: std::time::Instant) -> bool {
        if !missing || self.last_snapshot.is_none() || self.standalone_auth || self.bootstrap_hold {
            self.missing_since = None;
            return false;
        }
        now.duration_since(*self.missing_since.get_or_insert(now)) < std::time::Duration::from_millis(750)
    }

    fn new() -> Self {
        Self {
            reopen_requested: None,
            restart_wait: RestartWait::default(),
            sm: DockStateMachine::new(),
            first_launch: BossFirstLaunchGuard::new(),
            hover_leave: None,
            #[cfg(windows)]
            boss_focus_until: None,
            minimized_by_boss: false,
            #[cfg(windows)]
            tray_hidden: false,
            #[cfg(windows)]
            restore_hud: false,
            #[cfg(windows)]
            missing_since: None,
            sidebar_hwnd: 0,
            last_snapshot: None,
            #[cfg(windows)]
            last_normal_position: None,
            last_event: BossWindowEvent::default(),
            focus_input_mode: false,
            standalone_auth: false,
            standalone_positioned: false,
            standalone_logical_height: STANDALONE_AUTH_LOGICAL_HEIGHT,
            bootstrap_hold: false,
            bootstrap_shown: false,
            floating_visible: false,
            user_hidden: false,
            hook_thread_id: 0,
        }
    }
}

pub struct DockManager {
    inner: Arc<Mutex<DockInner>>,
    running: Arc<AtomicBool>,
}

/// Only a drawer that covers the bottom-right chat area, or a split that
/// constrains the width of BOSS, should give up space for a reply.
fn chat_needs_space(
    boss: crate::dock_geometry::Rect,
    drawer: crate::dock_geometry::Rect,
    embedded: bool,
    scale: f64,
) -> bool {
    if !boss.is_valid() || !drawer.is_valid() {
        return false;
    }
    let overlap = boss.right.min(drawer.right) - (boss.left + boss.width() / 2).max(drawer.left);
    let lower = boss.bottom.min(drawer.bottom) - (boss.top + boss.height() / 2).max(drawer.top);
    let scale = scale.max(1.);
    (overlap > (4. * scale) as i32 && lower > 0)
        || (embedded && (boss.width() as f64) < 960. * scale)
}

impl DockManager {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(Mutex::new(DockInner::new())),
            running: Arc::new(AtomicBool::new(false)),
        }
    }

    // An explicit close while BOSS is in the tray must survive the next restore.
    pub fn cancel_hud_restore(&self) {
        if let Ok(mut inner) = self.inner.lock() {
            inner.restore_hud = false;
        }
    }

    pub fn current_mode(&self) -> DockMode {
        self.inner
            .lock()
            .map(|g| g.sm.mode())
            .unwrap_or(DockMode::DetachedHidden)
    }

    pub fn current_status(&self) -> BossWindowEvent {
        self.inner
            .lock()
            .map(|g| g.last_event.clone())
            .unwrap_or_default()
    }

    pub fn current_boss_hwnd(&self) -> isize {
        self.inner
            .lock()
            .map(|g| {
                if let Some(snap) = g.last_snapshot.as_ref() {
                    if snap.hwnd != 0 {
                        return snap.hwnd;
                    }
                }
                g.last_event.hwnd
            })
            .unwrap_or(0)
    }

    pub fn is_standalone_auth(&self) -> bool {
        self.inner
            .lock()
            .map(|g| g.standalone_auth)
            .unwrap_or(false)
    }

    pub fn is_bootstrap_hold(&self) -> bool {
        self.inner
            .lock()
            .map(|g| g.bootstrap_hold)
            .unwrap_or(false)
    }

    pub fn is_floating_visible(&self) -> bool {
        self.inner
            .lock()
            .map(|g| g.floating_visible)
            .unwrap_or(false)
    }

    pub fn is_main_window_visible_on_screen(&self) -> bool {
        let hwnd = self
            .inner
            .lock()
            .map(|g| g.sidebar_hwnd)
            .unwrap_or(0);
        #[cfg(windows)]
        {
            win_imp::is_hwnd_visibly_on_screen(hwnd)
        }
        #[cfg(not(windows))]
        {
            let _ = hwnd;
            false
        }
    }

    /// Hold window placement during initial app bootstrap until the frontend confirms
    /// whether to show the centered standalone login window or dock alongside BOSS.
    pub fn set_bootstrap_hold(&self, hold: bool) {
        if let Ok(mut g) = self.inner.lock() {
            g.bootstrap_hold = hold;
            if !hold {
                g.bootstrap_shown = false;
            }
        }
    }

    /// Watchdog & early-splash helper: if initial bootstrap has not resolved yet,
    /// ensure the main window is visibly centered inside the primary monitor work area
    /// so the user never sees only a silent tray icon.
    pub fn ensure_visible_if_bootstrapping(&self) -> bool {
        let (sidebar_hwnd, logical_h) = {
            let Ok(mut g) = self.inner.lock() else {
                return false;
            };
            if !g.bootstrap_hold {
                return false;
            }
            g.bootstrap_shown = true;
            (g.sidebar_hwnd, g.standalone_logical_height)
        };
        #[cfg(windows)]
        {
            win_imp::apply_standalone_auth_window(sidebar_hwnd, true, logical_h);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, logical_h);
        }
        true
    }

    /// Unconditionally unhide, unminimize, clamp back into an active monitor work area,
    /// expand if collapsed to a 10px edge strip, and bring the main/login window to foreground.
    /// Returns `(latest_event, show_in_taskbar)`.
    pub fn show_and_focus_main_window(&self) -> Result<(BossWindowEvent, bool), String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        g.user_hidden = false;
        let sidebar_hwnd = g.sidebar_hwnd;

        if g.standalone_auth || g.bootstrap_hold {
            if g.bootstrap_hold {
                g.bootstrap_shown = true;
            }
            let logical_h = g.standalone_logical_height;
            #[cfg(windows)]
            {
                win_imp::apply_standalone_auth_window(sidebar_hwnd, false, logical_h);
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, logical_h);
            }
            return Ok((g.last_event.clone(), true));
        }

        let boss_snap = g
            .last_snapshot
            .clone()
            .filter(|s| g.reopen_requested.is_none() && s.is_visible && !s.is_iconic);
        if let Some(ref snap) = boss_snap {
            g.floating_visible = false;
            let (placement, restore_opt) = g.sm.expand_drawer(Some(snap));
            #[cfg(windows)]
            {
                if let Some(restore) = restore_opt {
                    win_imp::restore_boss_window(restore);
                }
                win_imp::apply_sidebar_ex_style(sidebar_hwnd, g.focus_input_mode);
                g.apply_placement(sidebar_hwnd, Some(snap), placement);
                win_imp::bring_window_to_foreground_raw(sidebar_hwnd);
                win_imp::signal_reconcile_now();
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, restore_opt);
            }
            g.last_event.attached = placement.visible;
            g.last_event.mode = placement.mode;
            g.last_event.folded_inward = placement.folded_inward;
            g.last_event.is_pinned = placement.is_pinned;
            g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
            g.last_event.dock_side = placement.dock_side;
            return Ok((g.last_event.clone(), false));
        }

        // Logged-in state with BOSS closed or minimized: show as a visible floating drawer
        // safely inside the primary monitor work area so the user can always access the app.
        g.floating_visible = true;
        g.last_event.attached = false;
        g.last_event.mode = DockMode::DockedDrawer;
        g.last_event.folded_inward = false;
        g.last_event.is_pinned = false;
        g.last_event.is_fullscreen_embedded = false;
        g.last_event.dock_side = DockSide::RightExternal;
        g.last_event.standalone_auth = false;

        #[cfg(windows)]
        {
            win_imp::apply_floating_sidebar_window(sidebar_hwnd, true);
        }
        #[cfg(not(windows))]
        {
            let _ = sidebar_hwnd;
        }
        Ok((g.last_event.clone(), true))
    }

    /// Switch between the centered standalone login window (`enabled = true`) and
    /// BOSS companion docking (`enabled = false`).
    pub fn set_standalone_auth_mode(&self, enabled: bool) -> Result<BossWindowEvent, String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        g.bootstrap_hold = false;
        g.bootstrap_shown = false;
        g.reopen_requested = None;
        g.user_hidden = false;
        let sidebar_hwnd = g.sidebar_hwnd;
        let boss_snap = g.last_snapshot.clone();

        if enabled {
            let was_positioned = g.standalone_positioned && g.standalone_auth;
            let logical_h = g.standalone_logical_height;
            g.standalone_auth = true;
            g.standalone_positioned = true;
            g.floating_visible = false;
            g.focus_input_mode = true;
            g.first_launch.reset();
            let restore_opt = g.sm.unpin();
            g.last_event.attached = false;
            g.last_event.mode = DockMode::DetachedHidden;
            g.last_event.standalone_auth = true;
            g.last_event.focus_input_mode = true;
            g.last_event.is_pinned = false;
            g.last_event.is_fullscreen_embedded = false;

            #[cfg(windows)]
            {
                if let Some(restore) = restore_opt {
                    win_imp::restore_boss_window(restore);
                }
                win_imp::apply_standalone_auth_window(sidebar_hwnd, !was_positioned, logical_h);
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, restore_opt, was_positioned, logical_h);
            }
            return Ok(g.last_event.clone());
        }

        // Leave a minimized BOSS alone. The reconcile thread follows its state.
        g.standalone_auth = false;
        g.standalone_positioned = false;
        g.standalone_logical_height = STANDALONE_AUTH_LOGICAL_HEIGHT;
        g.focus_input_mode = false;
        g.last_event.standalone_auth = false;
        g.last_event.focus_input_mode = false;

        let mut boss_snap = boss_snap;
        let boss_present = boss_snap.is_some();
        let directive = g.first_launch.evaluate(
            true,
            boss_present,
            boss_snap.as_ref().filter(|snap| !snap.is_iconic),
            std::time::Instant::now(),
            false,
        );
        if directive.force_pin_expanded {
            g.user_hidden = false;
            g.sm.force_pin_expanded_for_first_launch();
        }
        #[cfg(windows)]
        if directive.maximize_boss {
            if let Some(ref snap) = boss_snap {
                if win_imp::can_move_boss(snap) && win_imp::maximize_boss_window_on_current_monitor(
                    snap.hwnd,
                    directive.restore_first,
                ) {
                    let (_, refreshed) = win_imp::find_boss_main_window();
                    if refreshed.is_some() {
                        boss_snap = refreshed;
                        g.last_snapshot = boss_snap.clone();
                    }
                }
            }
        }

        let placement = g.sm.reconcile(boss_snap.as_ref());
        if let Some(ref snap) = boss_snap {
            g.last_event.hwnd = snap.hwnd;
            g.last_event.pid = snap.pid;
            g.last_event.is_zoomed = snap.is_zoomed;
            g.last_event.boss_running = true;
            g.last_event.boss_visible = snap.is_visible && !snap.is_iconic;
        }
        if placement.visible {
            g.floating_visible = false;
            g.last_event.attached = true;
            g.last_event.mode = placement.mode;
            g.last_event.folded_inward = placement.folded_inward;
            g.last_event.is_pinned = placement.is_pinned;
            g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
            g.last_event.dock_side = placement.dock_side;

            #[cfg(windows)]
            {
                win_imp::apply_sidebar_ex_style(sidebar_hwnd, false);
                g.apply_placement(sidebar_hwnd, boss_snap.as_ref(), placement);
                win_imp::signal_reconcile_now();
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, boss_snap, placement);
            }
        } else {
            g.floating_visible = true;
            g.last_event.attached = false;
            g.last_event.mode = DockMode::DockedDrawer;
            g.last_event.folded_inward = false;
            g.last_event.is_pinned = false;
            g.last_event.is_fullscreen_embedded = false;
            g.last_event.dock_side = DockSide::RightExternal;

            #[cfg(windows)]
            {
                if !boss_snap.as_ref().is_some_and(|snap| snap.is_iconic) {
                    win_imp::apply_floating_sidebar_window(sidebar_hwnd, true);
                }
                win_imp::signal_reconcile_now();
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, boss_snap, placement);
            }
        }

        Ok(g.last_event.clone())
    }

    /// Dynamically adjust the standalone login window height to fit its rendered content tightly.
    pub fn resize_standalone_auth_window(
        &self,
        logical_height: u32,
        recenter: bool,
    ) -> Result<(), String> {
        let clamped = logical_height
            .clamp(STANDALONE_AUTH_MIN_LOGICAL_HEIGHT, STANDALONE_AUTH_MAX_LOGICAL_HEIGHT);
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        g.standalone_logical_height = clamped;
        if !g.standalone_auth {
            return Ok(());
        }
        let sidebar_hwnd = g.sidebar_hwnd;
        #[cfg(windows)]
        {
            win_imp::resize_standalone_auth_window(sidebar_hwnd, clamped, recenter);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, recenter);
        }
        Ok(())
    }

    pub fn set_restart_wait_visible(&self, id: String, visible: bool, detached: bool) {
        if let Ok(mut g) = self.inner.lock() {
            g.restart_wait.set(id, visible, std::time::Instant::now());
            if visible {
                g.restart_wait.detached = detached;
            }
        }
        self.signal_reconcile();
    }

    pub fn startup_workbench_ready(&self, pid: u32, hwnd: isize) {
        if let Ok(mut g) = self.inner.lock() {
            if g.standalone_auth || g.bootstrap_hold || g.user_hidden {
                return;
            }
            g.first_launch.workbench_ready(pid, hwnd, std::time::Instant::now());
        }
        self.signal_reconcile();
    }

    /// Wake the background dock reconciler immediately (e.g. after BOSS launch or sidecar event).
    pub fn signal_reconcile(&self) {
        #[cfg(windows)]
        win_imp::signal_reconcile_now();
    }

    pub fn start<R: Runtime>(&self, app: AppHandle<R>, sidebar_hwnd: isize) {
        let should_apply_sidebar_style = if let Ok(mut g) = self.inner.lock() {
            g.sidebar_hwnd = sidebar_hwnd;
            !g.bootstrap_hold && !g.standalone_auth
        } else {
            false
        };
        if self.running.swap(true, Ordering::SeqCst) {
            return;
        }
        #[cfg(windows)]
        {
            if should_apply_sidebar_style {
                win_imp::apply_sidebar_ex_style(sidebar_hwnd, false);
            }
            win_imp::spawn_hook_and_patrol(
                app,
                self.inner.clone(),
                self.running.clone(),
            );
        }
        #[cfg(not(windows))]
        {
            let _ = (app, should_apply_sidebar_style);
        }
    }

    #[cfg(windows)]
    pub fn give_chat_space(&self) -> Result<BossWindowEvent, String> {
        self.set_mode_inner(DockMode::DockedStrip, true)
    }

    pub fn set_mode(&self, mode: DockMode) -> Result<BossWindowEvent, String> {
        self.set_mode_inner(mode, false)
    }

    fn set_mode_inner(&self, mode: DockMode, for_reply: bool) -> Result<BossWindowEvent, String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        if g.standalone_auth || g.restart_wait.active(std::time::Instant::now()) {
            return Ok(g.last_event.clone());
        }
        let boss_snap = g.last_snapshot.clone();
        let sidebar_hwnd = g.sidebar_hwnd;

        #[cfg(windows)]
        if for_reply {
            let Some(snap) = boss_snap.as_ref() else { return Ok(g.last_event.clone()) };
            if g.user_hidden || g.bootstrap_hold || !g.last_event.attached
                || !matches!(g.last_event.mode, DockMode::DockedDrawer | DockMode::PinnedSplit)
                || snap.is_iconic || !snap.is_visible || snap.is_moving_or_sizing
                || !win_imp::drawer_blocks_chat(sidebar_hwnd, snap, g.last_event.is_fullscreen_embedded)
            {
                return Ok(g.last_event.clone());
            }
        }
        #[cfg(not(windows))]
        let _ = for_reply;
        g.hover_leave = None;
        let (placement, restore_opt) = match mode {
            DockMode::DockedDrawer => g.sm.expand_drawer(boss_snap.as_ref()),
            DockMode::DockedStrip => g.sm.collapse_to_strip(boss_snap.as_ref()),
            DockMode::PinnedSplit => {
                if let Some(ref boss) = boss_snap {
                    (g.sm.pin(boss), None)
                } else {
                    (g.sm.reconcile(None), None)
                }
            }
            DockMode::DetachedHidden => {
                let restore = g.sm.unpin();
                (
                    DockPlacement {
                        mode: DockMode::DetachedHidden,
                        visible: false,
                        sidebar_rect: None,
                        boss_target_rect: None,
                        boss_adjust_rect: None,
                        folded_inward: false,
                        dock_side: DockSide::RightExternal,
                        is_pinned: false,
                        is_fullscreen_embedded: false,
                    },
                    restore,
                )
            }
        };

        if matches!(mode, DockMode::DockedDrawer | DockMode::PinnedSplit) {
            g.user_hidden = false;
        } else if mode == DockMode::DockedStrip {
            g.first_launch.mark_user_override();
        } else if mode == DockMode::DetachedHidden {
            g.user_hidden = true;
            g.reopen_requested = None;
            g.floating_visible = false;
            g.first_launch.mark_user_override();
        }

        if mode == DockMode::DockedDrawer && !placement.visible {
            g.floating_visible = true;
            #[cfg(windows)]
            {
                if let Some(restore) = restore_opt {
                    win_imp::restore_boss_window(restore);
                }
                win_imp::apply_floating_sidebar_window(sidebar_hwnd, true);
            }
            #[cfg(not(windows))]
            {
                let _ = (sidebar_hwnd, restore_opt);
            }
            g.last_event.attached = false;
            g.last_event.mode = DockMode::DockedDrawer;
            g.last_event.folded_inward = false;
            g.last_event.focus_input_mode = g.focus_input_mode;
            g.last_event.is_pinned = false;
            g.last_event.is_fullscreen_embedded = false;
            g.last_event.dock_side = DockSide::RightExternal;
            return Ok(g.last_event.clone());
        }

        // Leaving drawer/pinned automatically restores NOACTIVATE focus safety.
        if matches!(mode, DockMode::DockedStrip | DockMode::DetachedHidden) && g.focus_input_mode {
            g.focus_input_mode = false;
            #[cfg(windows)]
            win_imp::apply_sidebar_ex_style(sidebar_hwnd, false);
        }

        #[cfg(windows)]
        {
            if let Some(restore) = restore_opt {
                win_imp::restore_boss_window(restore);
            }
            g.apply_placement(sidebar_hwnd, boss_snap.as_ref(), placement);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, restore_opt, placement);
        }

        g.last_event.mode = placement.mode;
        g.last_event.folded_inward = placement.folded_inward;
        g.last_event.focus_input_mode = g.focus_input_mode;
        g.last_event.is_pinned = placement.is_pinned;
        g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        g.last_event.dock_side = placement.dock_side;
        Ok(g.last_event.clone())
    }

    /// Toggle pin state cleanly: in windowed mode keeps the external drawer open (no auto-collapse);
    /// in fullscreen/maximized mode toggles the embedded pin state.
    pub fn set_pinned(&self, pinned: bool) -> Result<BossWindowEvent, String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        if g.standalone_auth {
            return Ok(g.last_event.clone());
        }
        g.hover_leave = None;
        if !pinned {
            g.first_launch.mark_user_override();
        }
        let boss_snap = g.last_snapshot.clone();
        let sidebar_hwnd = g.sidebar_hwnd;
        let (placement, restore_opt) = g.sm.set_pinned(pinned, boss_snap.as_ref());

        #[cfg(windows)]
        {
            if let Some(restore) = restore_opt {
                win_imp::restore_boss_window(restore);
            }
            g.apply_placement(sidebar_hwnd, boss_snap.as_ref(), placement);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, restore_opt, placement);
        }

        g.last_event.mode = placement.mode;
        g.last_event.folded_inward = placement.folded_inward;
        g.last_event.focus_input_mode = g.focus_input_mode;
        g.last_event.is_pinned = placement.is_pinned;
        g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        g.last_event.dock_side = placement.dock_side;
        Ok(g.last_event.clone())
    }

    /// Expand the collapsed 10px edge strip outward on pointer proximity/hover while preserving
    /// `WS_EX_NOACTIVATE` so BOSS never loses focus.
    pub fn handle_pointer_enter(&self) -> Result<Option<BossWindowEvent>, String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        if g.standalone_auth || g.restart_wait.active(std::time::Instant::now()) {
            return Ok(None);
        }
        let boss_snap = g.last_snapshot.clone();
        let sidebar_hwnd = g.sidebar_hwnd;
        let Some(placement) = g.sm.on_pointer_enter(boss_snap.as_ref()) else {
            return Ok(None);
        };

        g.hover_leave = Some(HoverLeave::default());
        #[cfg(windows)]
        {
            g.apply_placement(sidebar_hwnd, boss_snap.as_ref(), placement);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, placement);
        }

        g.last_event.mode = placement.mode;
        g.last_event.folded_inward = placement.folded_inward;
        g.last_event.focus_input_mode = g.focus_input_mode;
        g.last_event.is_pinned = placement.is_pinned;
        g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        g.last_event.dock_side = placement.dock_side;
        Ok(Some(g.last_event.clone()))
    }

    /// Auto-collapse an unpinned external drawer back to the 10px edge strip after pointer leave.
    /// No-op when pinned, in fullscreen embedded mode, or while user is typing in an input field.
    pub fn handle_pointer_leave(&self) -> Result<Option<BossWindowEvent>, String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        if g.standalone_auth || g.focus_input_mode || g.restart_wait.active(std::time::Instant::now()) {
            return Ok(None);
        }
        let boss_snap = g.last_snapshot.clone();
        let sidebar_hwnd = g.sidebar_hwnd;
        let Some(placement) = g.sm.on_pointer_leave(boss_snap.as_ref()) else {
            return Ok(None);
        };

        g.hover_leave = None;
        #[cfg(windows)]
        {
            g.apply_placement(sidebar_hwnd, boss_snap.as_ref(), placement);
        }
        #[cfg(not(windows))]
        {
            let _ = (sidebar_hwnd, placement);
        }

        g.last_event.mode = placement.mode;
        g.last_event.folded_inward = placement.folded_inward;
        g.last_event.focus_input_mode = g.focus_input_mode;
        g.last_event.is_pinned = placement.is_pinned;
        g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        g.last_event.dock_side = placement.dock_side;
        Ok(Some(g.last_event.clone()))
    }

    /// Auto-expand from collapsed `DockedStrip` to `DockedDrawer` on critical alerts,
    /// keeping `WS_EX_NOACTIVATE` active so the user's current foreground work is not stolen.
    /// Returns `Ok(None)` when already expanded (`DockedDrawer`/`PinnedSplit`) or hidden.
    pub fn expand_from_strip_if_collapsed(&self) -> Result<Option<BossWindowEvent>, String> {
        if self.is_standalone_auth() || self.current_mode() != DockMode::DockedStrip {
            return Ok(None);
        }
        let ev = self.set_mode(DockMode::DockedDrawer)?;
        Ok(Some(ev))
    }

    /// Toggle `WS_EX_NOACTIVATE` so normal clicks never steal BOSS focus, while active
    /// `<input>` / `<textarea>` editing temporarily enables keyboard/IME focus.
    pub fn set_input_focus_mode(&self, enabled: bool) -> Result<(), String> {
        let mut g = self
            .inner
            .lock()
            .map_err(|_| "dock manager lock poisoned".to_string())?;
        if g.standalone_auth {
            g.focus_input_mode = true;
            g.last_event.focus_input_mode = true;
            return Ok(());
        }
        g.focus_input_mode = enabled;
        g.last_event.focus_input_mode = enabled;
        let sidebar_hwnd = g.sidebar_hwnd;
        #[cfg(windows)]
        {
            win_imp::apply_sidebar_ex_style(sidebar_hwnd, enabled);
        }
        #[cfg(not(windows))]
        {
            let _ = sidebar_hwnd;
        }
        Ok(())
    }

    // Called on the existing single-instance listener, never on the WebView thread.
    #[cfg(windows)]
    pub fn prepare_second_launch(&self) -> &'static str {
        let (_, live) = win_imp::find_boss_main_window();
        let action = {
            let Ok(mut g) = self.inner.lock() else { return "unavailable" };
            let masked = live.as_ref().or(g.last_snapshot.as_ref())
                .is_some_and(win_imp::background_masked);
            g.plan_reopen(live.as_ref(), masked, std::time::Instant::now())
        };
        // activate_existing_client requests focus through this manager. Release the
        // mutex before doing process checks, dispatching Electron or sending messages.
        match action {
            ReopenAction::Background => "background",
            ReopenAction::Panel => "panel",
            ReopenAction::AlreadyRequested => "pending",
            ReopenAction::Restore => {
                if live.as_ref().is_some_and(win_imp::restore_minimized_boss) {
                    self.request_boss_launch_focus();
                    "restore"
                } else {
                    "panel_only"
                }
            }
            ReopenAction::Wake(pid) => {
                if win_imp::activate_existing_client(self, Some(pid), None).is_ok() {
                    "tray_wake"
                } else {
                    "panel_only"
                }
            }
        }
    }

    pub fn request_boss_launch_focus(&self) {
        #[cfg(windows)]
        if let Ok(mut g) = self.inner.lock() {
            g.boss_focus_until = Some(std::time::Instant::now() + std::time::Duration::from_secs(15));
        }
        self.signal_reconcile();
    }

    #[cfg(windows)]
    pub fn launch_verified_boss(&self, path: &Path, startup: bool) -> Result<String, String> {
        // The user or the client daemon may have reopened it while the event was in transit.
        win_imp::launch_or_wake_boss_client(self, Some(path), startup)
    }

    #[cfg(windows)]
    pub fn wake_verified_tray(&self, pid: u32, birth: u64, path: &Path) -> Result<(), String> {
        win_imp::activate_existing_client(self, Some(pid), Some((birth, path)))
    }

    /// Wake or launch the BOSS official desktop client using Electron single-instance protocol.
    /// Reuses an existing visible/iconic BOSS window when present to avoid duplicate-instance dialogs.
    pub fn wake_boss_client(&self, startup: bool) -> Result<String, String> {
        #[cfg(windows)]
        {
            win_imp::launch_or_wake_boss_client(self, None, startup)
        }
        #[cfg(not(windows))]
        {
            Err("wake_boss_client is only supported on Windows".to_string())
        }
    }

    /// Restore any pinned BOSS window, ensure BOSS and this app window are safely on the
    /// primary monitor work area, and stop WinEvent hook / patrol threads cleanly before exit.
    pub fn prepare_exit_to_primary(&self) {
        self.running.store(false, Ordering::SeqCst);
        let (restore, hook_tid, sidebar_hwnd): (Option<SavedBossRestore>, u32, isize) =
            match self.inner.lock() {
                Ok(mut g) => (g.sm.take_restore_on_exit(), g.hook_thread_id, g.sidebar_hwnd),
                Err(_) => (None, 0, 0),
            };
        #[cfg(windows)]
        {
            if let Some(r) = restore {
                win_imp::restore_boss_window(r);
            }
            win_imp::ensure_boss_and_sidebar_on_primary(sidebar_hwnd);
            if hook_tid != 0 {
                win_imp::stop_hook_loop(hook_tid);
            }
        }
        #[cfg(not(windows))]
        {
            let _ = (restore, hook_tid, sidebar_hwnd);
        }
    }

    /// Fallback helper to bring BOSS onto the primary monitor directly via Win32.
    pub fn move_boss_to_primary_fallback(&self) -> Result<String, String> {
        #[cfg(windows)]
        {
            if win_imp::ensure_boss_and_focus_on_primary() {
                win_imp::signal_reconcile_now();
                Ok("已将 BOSS 窗口切换至主屏并前置".to_string())
            } else {
                Err("未检测到可见的 BOSS 客户端窗口，请先唤起 BOSS".to_string())
            }
        }
        #[cfg(not(windows))]
        {
            Err("display switching is only supported on Windows".to_string())
        }
    }

    /// Ensure BOSS is on primary, heal Chromium D3D black-border offsets, foreground BOSS,
    /// and immediately reconcile the companion sidebar beside BOSS on the primary screen.
    pub fn focus_boss_on_primary_and_sync_sidebar(&self) -> BossWindowEvent {
        #[cfg(windows)]
        {
            let _ = win_imp::ensure_boss_and_focus_on_primary();
            win_imp::signal_reconcile_now();
        }
        self.current_status()
    }

    /// Restore any pinned BOSS window and stop WinEvent hook / patrol threads cleanly.
    pub fn shutdown_and_restore(&self) {
        self.prepare_exit_to_primary();
    }
}

/// Resolve the BOSS Electron executable from explicit candidate paths or installation directories.
pub fn discover_boss_exe_in_paths(
    direct_candidates: &[PathBuf],
    search_dirs: &[PathBuf],
) -> Option<PathBuf> {
    for path in direct_candidates {
        if path.is_file() {
            return Some(path.clone());
        }
    }
    for dir in search_dirs {
        if let Some(found) = scan_boss_exe_in_dir(dir) {
            return Some(found);
        }
    }
    None
}

fn scan_boss_exe_in_dir(dir: &Path) -> Option<PathBuf> {
    let entries = std::fs::read_dir(dir).ok()?;
    let mut subdirs: Vec<PathBuf> = Vec::new();
    for entry in entries.flatten() {
        let p = entry.path();
        if p.is_file() {
            if let Some(name) = p.file_name().and_then(|n| n.to_str()) {
                if name.eq_ignore_ascii_case("boss-zhipin.exe") {
                    return Some(p);
                }
            }
        } else if p.is_dir() {
            subdirs.push(p);
        }
    }
    for sub in subdirs {
        if let Ok(sub_entries) = std::fs::read_dir(&sub) {
            for entry in sub_entries.flatten() {
                let p = entry.path();
                if p.is_file() {
                    if let Some(name) = p.file_name().and_then(|n| n.to_str()) {
                        if name.eq_ignore_ascii_case("boss-zhipin.exe") {
                            return Some(p);
                        }
                    }
                }
            }
        }
    }
    None
}

/// Position the top floating HUD bar window using exact Win32 physical DPI coordinates.
pub fn position_hud_bar_window(hud_hwnd_raw: isize) {
    let _ = position_hud_bar_window_for_mode(hud_hwnd_raw, false, true);
}

/// Pure geometry decision for realigning negative-shifted Chromium `Intermediate D3D Window`,
/// `Chrome_RenderWidgetHostHWND`, and `OimeTsfNotifyWindow` direct children back to client `(0, 0)`.
/// Returns `Some((new_x, new_y, new_w, new_h, nosize))` when a child surface is misaligned.
pub fn compute_chromium_child_realign(
    class_name: &str,
    client_w: i32,
    client_h: i32,
    rel_x: i32,
    rel_y: i32,
    child_w: i32,
    child_h: i32,
) -> Option<(i32, i32, i32, i32, bool)> {
    if client_w <= 0 || client_h <= 0 {
        return None;
    }
    match class_name {
        "Intermediate D3D Window" => {
            if rel_x != 0 || rel_y != 0 || child_w != client_w || child_h != client_h {
                Some((0, 0, client_w, client_h, false))
            } else {
                None
            }
        }
        "Chrome_RenderWidgetHostHWND" => {
            if child_w < client_w - 64 || child_h < client_h - 64 {
                return None;
            }
            if rel_x != 0 || rel_y != 0 || child_w < client_w || child_h < client_h {
                Some((0, 0, child_w.max(client_w), child_h.max(client_h), false))
            } else {
                None
            }
        }
        "OimeTsfNotifyWindow" => {
            if rel_x < 0 || rel_y < 0 {
                Some((0, 0, child_w, child_h, true))
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Position and resize the top floating HUD bar window for either expanded capsule mode or
/// collapsed top-edge hairline mode (`y = monitor_top`, ~6-10px height).
pub fn position_hud_bar_window_for_mode(
    hud_hwnd_raw: isize,
    expanded: bool,
    prefer_primary: bool,
) -> Option<crate::dock_geometry::Rect> {
    #[cfg(windows)]
    {
        return win_imp::position_hud_bar_window_for_mode(hud_hwnd_raw, expanded, prefer_primary);
    }
    #[cfg(not(windows))]
    {
        let _ = (hud_hwnd_raw, expanded, prefer_primary);
        None
    }
}

/// Read the current Win32 cursor position and the monitor hosting the HUD bar window.
#[cfg(windows)]
pub fn read_hud_cursor_and_monitor(
    hud_hwnd_raw: isize,
) -> Option<((i32, i32), crate::dock_geometry::MonitorWorkArea, crate::dock_geometry::Rect)> {
    win_imp::read_hud_cursor_and_monitor(hud_hwnd_raw)
}

#[cfg(windows)]
mod win_imp {
    use super::*;
    use std::collections::HashMap;
    use std::ffi::c_void;
    use std::sync::{mpsc, OnceLock};
    use std::time::Duration;

    use windows::core::{s, w, PWSTR};
    use windows::Win32::Foundation::{
        CloseHandle, BOOL, HMODULE, HWND, LPARAM, MAX_PATH, POINT, RECT, TRUE, WPARAM,
    };
    use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
    use windows::Win32::Graphics::Gdi::{
        ClientToScreen, GetMonitorInfoW, MonitorFromPoint, MonitorFromWindow, RedrawWindow, HRGN,
        HMONITOR, MONITORINFO, MONITOR_DEFAULTTONEAREST, MONITOR_DEFAULTTOPRIMARY, RDW_ALLCHILDREN,
        RDW_ERASE, RDW_FRAME, RDW_INVALIDATE, RDW_UPDATENOW,
    };
    use windows::Win32::System::Threading::{
        AttachThreadInput, GetCurrentThreadId, OpenProcess, QueryFullProcessImageNameW,
        PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress};
    use windows::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent, HWINEVENTHOOK};
    use windows::Win32::UI::HiDpi::{GetDpiForMonitor, GetDpiForWindow, MDT_EFFECTIVE_DPI};
    use windows::Win32::UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, BringWindowToTop, DispatchMessageW, EnumChildWindows,
        EnumWindows, GetClassNameW, GetClientRect, GetCursorPos, GetForegroundWindow,
        GetGUIThreadInfo, GetMessageW, GetParent, GetWindow, GetWindowLongW, GetWindowPlacement,
        GetWindowRect, GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindow,
        IsWindowVisible, IsZoomed, PostThreadMessageW, SetForegroundWindow, SetWindowLongW,
        SetWindowPos, ShowWindow, ShowWindowAsync, TranslateMessage, CHILDID_SELF, EVENT_OBJECT_DESTROY,
        EVENT_OBJECT_HIDE, EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND,
        EVENT_SYSTEM_MINIMIZEEND, EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MOVESIZEEND,
        EVENT_SYSTEM_MOVESIZESTART, GUITHREADINFO, GWL_EXSTYLE, GW_HWNDPREV, GW_OWNER, HWND_TOP,
        HWND_TOPMOST, MSG, OBJID_WINDOW, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE,
        SWP_NOOWNERZORDER, SWP_NOSENDCHANGING, SWP_NOSIZE, SWP_NOZORDER, SWP_SHOWWINDOW, SW_HIDE,
        SW_MAXIMIZE, SW_RESTORE, SW_SHOW, SW_SHOWMINNOACTIVE, SW_SHOWNOACTIVATE, WINDOWPLACEMENT, WINEVENT_OUTOFCONTEXT,
        WINEVENT_SKIPOWNPROCESS, WM_QUIT, WS_EX_APPWINDOW, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };

    use crate::dock_geometry::{
        compute_floating_sidebar_rect, compute_hud_bar_rect_for_mode,
        compute_offscreen_recovery_rect, enforce_hud_collapsed_size_needs_retry,
        compute_standalone_auth_rect_anchored, compute_standalone_auth_rect_for_height,
        enforce_strip_width_needs_retry, ensure_sidebar_rect_visible, is_eligible_boss_window,
        is_rect_visibly_on_monitor, FrameInsets, MonitorWorkArea, MoveSizeEvent, Rect,
        SavedBossRestore,
    };


    static HOOK_SIGNAL_TX: OnceLock<Mutex<Option<mpsc::SyncSender<()>>>> = OnceLock::new();
    // Retain the gesture for the selected (HWND, PID) even if the wake channel is full.
    static MOVE_SIZE: Mutex<MoveSizeEvents> = Mutex::new(MoveSizeEvents {
        target: None, pending: None,
    });

    #[derive(Default)]
    struct MoveSizeEvents {
        target: Option<(isize, u32)>,
        pending: Option<MoveSizeEvent>,
    }

    impl MoveSizeEvents {
        fn record(&mut self, target: (isize, u32), event: MoveSizeEvent) {
            if self.target == Some(target) {
                // Out-of-context WinEvents are delivered in order, including same-tick START/END.
                self.pending = Some(event);
            }
        }

        fn pending(&self) -> bool {
            self.pending.is_some_and(|event| event.at().elapsed() < crate::dock_geometry::MOVE_SIZE_GRACE)
        }

        fn take(&mut self) -> Option<((isize, u32), MoveSizeEvent)> {
            if !self.pending() {
                self.pending = None;
                return None;
            }
            let event = self.pending?;
            // GUI-thread sampling can momentarily miss a move. Keep START until END or
            // the original grace deadline, without renewing the gesture timestamp.
            if matches!(event, MoveSizeEvent::End(_)) {
                self.pending = None;
            }
            Some((self.target?, event))
        }

        fn track(&mut self, target: Option<(isize, u32)>) {
            if self.target != target {
                self.target = target;
                self.pending = None;
            }
        }
    }

    #[cfg(test)]
    #[test]
    fn coalesced_move_size_survives_release_and_is_scoped_to_the_selected_window() {
        let mut events = MoveSizeEvents::default();
        let target = (1, 100);
        let now = std::time::Instant::now();
        events.track(Some(target));
        let start = MoveSizeEvent::Start(now);
        let end = MoveSizeEvent::End(now);
        events.record((2, 100), end);
        events.record((1, 200), end);
        assert_eq!(events.take(), None);
        events.record(target, start); // start and end before one reconcile
        events.record(target, end);
        events.track(Some(target));
        assert_eq!(events.take(), Some((target, end)));
        assert_eq!(events.take(), None);
        events.record(target, start); // new gesture during a snapshot
        assert!(events.pending());
        assert_eq!(events.take(), Some((target, start)));
        assert_eq!(events.take(), Some((target, start)));
        events.track(Some((1, 200)));
        assert_eq!(events.take(), None);
        events.track(Some(target));
        events.record(target, MoveSizeEvent::End(now - crate::dock_geometry::MOVE_SIZE_GRACE));
        assert!(!events.pending());
        assert_eq!(events.take(), None);
    }

    unsafe extern "system" fn win_event_proc(
        _hook: HWINEVENTHOOK,
        event: u32,
        hwnd: HWND,
        id_object: i32,
        id_child: i32,
        _event_thread: u32,
        event_time: u32,
    ) {
        if id_object != OBJID_WINDOW.0 || id_child != CHILDID_SELF as i32 || hwnd.is_invalid() {
            return;
        }
        if matches!(event, EVENT_SYSTEM_MOVESIZESTART | EVENT_SYSTEM_MOVESIZEEND) {
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            let tick = windows::Win32::System::SystemInformation::GetTickCount();
            let age = std::time::Duration::from_millis(tick.wrapping_sub(event_time) as u64);
            if age < crate::dock_geometry::MOVE_SIZE_GRACE {
                if let Ok(mut events) = MOVE_SIZE.lock() {
                    let at = std::time::Instant::now() - age;
                    let gesture = if event == EVENT_SYSTEM_MOVESIZESTART {
                        MoveSizeEvent::Start(at)
                    } else {
                        MoveSizeEvent::End(at)
                    };
                    events.record((hwnd.0 as isize, pid), gesture);
                }
            }
        }
        if let Some(slot) = HOOK_SIGNAL_TX.get() {
            if let Ok(guard) = slot.try_lock() {
                if let Some(ref tx) = *guard {
                    let _ = tx.try_send(());
                }
            }
        }
    }

    // A display hot-plug can make Electron restore a maximized window a few
    // frames after Windows has updated the desktop. Arm only from a confirmed
    // maximized observation of the same main window, never from its dimensions.
    #[derive(Default)]
    struct DisplayZoomWatch {
        previous: Option<((isize, u32), [i32; 5], bool, u32)>,
        armed: Option<std::time::Instant>,
        candidate: Option<(Rect, MonitorWorkArea, std::time::Instant)>,
        last_attempt: Option<std::time::Instant>,
    }

    #[derive(Debug, PartialEq, Eq)]
    enum DisplayAction { Normal, Settle, Maximize }

    impl DisplayZoomWatch {
        fn observe(
            &mut self, snap: &BossWindowSnapshot, layout: [i32; 5], input: u32,
            interactive: bool, now: std::time::Instant,
        ) -> DisplayAction {
            let id = (snap.hwnd, snap.pid);
            let prev = self.previous.replace((id, layout, snap.is_zoomed, input));
            if interactive || snap.is_iconic || !snap.is_visible || snap.is_moving_or_sizing
                || !snap.monitor.has_valid_work_area() || layout[0] < 1
            {
                self.previous = None;
            }
            let Some((_, old, was_max, _)) = prev.filter(|(old_id, _, _, last_input)| {
                self.previous.is_some() && id == *old_id && input == *last_input
            }) else {
                self.armed = None;
                self.candidate = None;
                return DisplayAction::Normal;
            };
            if old != layout && was_max {
                self.armed = Some(now);
                self.candidate = None;
            }
            if self.armed.is_none_or(|at| now.duration_since(at) > Duration::from_secs(4)) {
                self.armed = None;
                self.candidate = None;
                return DisplayAction::Normal;
            }
            if snap.is_zoomed {
                self.candidate = None;
                return DisplayAction::Normal;
            }
            if self.last_attempt.is_some_and(|at| now.duration_since(at) < Duration::from_secs(3)) {
                self.armed = None;
                return DisplayAction::Normal;
            }
            if let Some((frame, monitor, since)) = self.candidate {
                if (frame, monitor) == (snap.frame_rect, snap.monitor) && old == layout {
                    if now.duration_since(since) < Duration::from_millis(220) {
                        return DisplayAction::Settle;
                    }
                    self.last_attempt = Some(now);
                    self.candidate = None;
                    self.armed = None;
                    return DisplayAction::Maximize;
                }
            }
            self.candidate = Some((snap.frame_rect, snap.monitor, now));
            DisplayAction::Settle
        }
    }

    #[cfg(test)]
    fn topology_snapshot() -> BossWindowSnapshot {
        let monitor = MonitorWorkArea::default();
        BossWindowSnapshot {
            hwnd: 1, pid: 2, class_name: "Chrome_WidgetWin_1".into(), title: "test".into(),
            frame_rect: monitor.work_rect, monitor, dwm_insets: FrameInsets::default(),
            is_visible: true, is_iconic: false, is_zoomed: true,
            is_moving_or_sizing: false, is_foreground: false,
        }
    }

    #[test]
    fn display_change_recovers_an_immediate_or_delayed_restore_only_once() {
        use DisplayAction::*;
        let single = [1, 0, 0, 1920, 1080];
        let dual = [2, -4096, 0, 6016, 2160];
        for (before, after, delay) in [(single, dual, 0), (dual, single, 2000)] {
            let mut s = topology_snapshot();
            let mut watch = DisplayZoomWatch::default();
            let t = std::time::Instant::now();
            assert_eq!(watch.observe(&s, before, 7, false, t), Normal);
            if delay > 0 {
                assert_eq!(watch.observe(&s, after, 7, false, t), Normal);
            }
            s.is_zoomed = false;
            let t = t + Duration::from_millis(delay);
            assert_eq!(watch.observe(&s, after, 7, false, t), Settle);
            s.frame_rect.right -= 2;
            let t = t + Duration::from_millis(250);
            assert_eq!(watch.observe(&s, after, 7, false, t), Settle);
            assert_eq!(watch.observe(&s, after, 7, false, t + Duration::from_millis(100)), Settle);
            assert_eq!(watch.observe(&s, after, 7, false, t + Duration::from_millis(250)), Maximize);
            assert_eq!(watch.observe(&s, after, 7, false, t + Duration::from_millis(500)), Normal);
        }
    }

    #[test]
    fn display_change_does_not_override_manual_or_unrelated_windows() {
        use DisplayAction::*;
        let single = [1, 0, 0, 1920, 1080];
        let dual = [2, 0, 0, 3200, 1080];
        for case in ["windowed", "caption", "drag", "minimize", "snap", "other", "expired", "same"] {
            let mut s = topology_snapshot();
            s.is_zoomed = case != "windowed";
            let mut watch = DisplayZoomWatch::default();
            let t = std::time::Instant::now();
            assert_eq!(watch.observe(&s, single, 6, false, t), Normal);
            let layout = if case == "same" { single } else { dual };
            assert_eq!(watch.observe(&s, layout, 6, false, t), Normal);
            s.is_zoomed = false;
            s.is_iconic = case == "minimize";
            s.is_moving_or_sizing = case == "drag";
            if case == "other" { s.pid += 1; }
            let input = if case == "caption" { 7 } else { 6 };
            let t = t + Duration::from_secs(if case == "expired" { 5 } else { 1 });
            assert_eq!(watch.observe(&s, layout, input, case == "snap", t), Normal, "{case}");
            s.is_iconic = false;
            s.is_moving_or_sizing = false;
            assert_eq!(watch.observe(&s, layout, input, false, t + Duration::from_secs(1)), Normal);
        }
    }

    fn desktop_layout() -> [i32; 5] {
        use windows::Win32::UI::WindowsAndMessaging::{
            GetSystemMetrics, SM_CMONITORS, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
            SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
        };
        [SM_CMONITORS, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN]
            .map(|metric| unsafe { GetSystemMetrics(metric) })
    }

    fn last_input_tick() -> Option<u32> {
        #[repr(C)]
        struct LastInput { size: u32, tick: u32 }
        #[link(name = "user32")]
        extern "system" {
            fn GetLastInputInfo(info: *mut LastInput) -> BOOL;
        }
        let mut info = LastInput { size: std::mem::size_of::<LastInput>() as u32, tick: 0 };
        unsafe { GetLastInputInfo(&mut info) }.as_bool().then_some(info.tick)
    }

    fn maximize_after_display_change(snap: &BossWindowSnapshot, layout: [i32; 5], input: u32) {
        use windows::Win32::UI::WindowsAndMessaging::{
            GWL_STYLE, SC_MAXIMIZE, SendMessageTimeoutW, SMTO_ABORTIFHUNG, SMTO_ERRORONEXIT,
            WM_SYSCOMMAND, WS_DISABLED, WS_MAXIMIZEBOX,
        };
        let hwnd = HWND(snap.hwnd as *mut c_void);
        unsafe {
            let mask = WS_EX_NOACTIVATE.0 as i32;
            let style = GetWindowLongW(hwnd, GWL_EXSTYLE);
            if style & mask != 0 || !can_move_boss(snap) || GetWindow(hwnd, GW_OWNER).is_ok()
                || GetWindowLongW(hwnd, GWL_STYLE) as u32 & (WS_DISABLED.0 | WS_MAXIMIZEBOX.0) != WS_MAXIMIZEBOX.0
            {
                return;
            }
            // Hold a nonactivating style through synchronous delivery. A normal
            // ShowWindow(SW_MAXIMIZE) would activate the background application.
            SetWindowLongW(hwnd, GWL_EXSTYLE, style | mask);
            if GetWindowLongW(hwnd, GWL_EXSTYLE) & mask != 0 && can_move_boss(snap)
                && read_window_frame_and_insets(hwnd).map(|p| p.0) == Some(snap.frame_rect)
                && desktop_layout() == layout && last_input_tick() == Some(input)
            {
                let _ = SendMessageTimeoutW(hwnd, WM_SYSCOMMAND, WPARAM(SC_MAXIMIZE as usize),
                    LPARAM(0), SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT, 180, None);
            }
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            if pid == snap.pid {
                let current = GetWindowLongW(hwnd, GWL_EXSTYLE);
                if current & mask != 0 {
                    SetWindowLongW(hwnd, GWL_EXSTYLE, current & !mask);
                }
            }
        }
    }

    pub fn spawn_hook_and_patrol<R: Runtime>(
        app: AppHandle<R>,
        inner: Arc<Mutex<DockInner>>,
        running: Arc<AtomicBool>,
    ) {
        let (tx, rx) = mpsc::sync_channel::<()>(1);
        let slot = HOOK_SIGNAL_TX.get_or_init(|| Mutex::new(None));
        if let Ok(mut guard) = slot.lock() {
            *guard = Some(tx);
        }

        // Thread 1: Win32 message pump hosting out-of-context SetWinEventHook subscriptions.
        let inner_hook = inner.clone();
        let running_hook = running.clone();
        std::thread::Builder::new()
            .name("boss-win-event-hook".to_string())
            .spawn(move || unsafe {
                let tid = GetCurrentThreadId();
                if let Ok(mut g) = inner_hook.lock() {
                    g.hook_thread_id = tid;
                }

                let flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS;
                let hook_ranges = [
                    (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND),
                    (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND),
                    (EVENT_SYSTEM_MOVESIZESTART, EVENT_SYSTEM_MOVESIZEEND),
                    (EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE),
                    (EVENT_OBJECT_SHOW, EVENT_OBJECT_HIDE),
                    (EVENT_OBJECT_DESTROY, EVENT_OBJECT_DESTROY),
                ];

                let mut hooks: Vec<HWINEVENTHOOK> = Vec::with_capacity(hook_ranges.len());
                for (min_ev, max_ev) in hook_ranges {
                    let h = SetWinEventHook(
                        min_ev,
                        max_ev,
                        HMODULE::default(),
                        Some(win_event_proc),
                        0,
                        0,
                        flags,
                    );
                    if !h.is_invalid() {
                        hooks.push(h);
                    }
                }

                let mut msg = MSG::default();
                while running_hook.load(Ordering::SeqCst) {
                    let ret = GetMessageW(&mut msg, HWND::default(), 0, 0);
                    if ret.0 <= 0 {
                        break;
                    }
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }

                for h in hooks {
                    let _ = UnhookWinEvent(h);
                }
            })
            .ok();

        // Thread 2: Reconciler woken immediately by hook signals OR by health patrol fallback
        // (250ms cadence during bounded first-launch anti-rebound watch, 1000ms steady-state).
        std::thread::Builder::new()
            .name("boss-dock-reconciler".to_string())
            .spawn(move || {
                let mut display_watch = DisplayZoomWatch::default();
                while running.load(Ordering::SeqCst) {
                    let patrol_ms = reconcile_once(&app, &inner, &mut display_watch);
                    let _ = rx.recv_timeout(Duration::from_millis(patrol_ms));
                    // Small coalescing pause on rapid move bursts.
                    while rx.try_recv().is_ok() {}
                }
            })
            .ok();
    }

    pub fn signal_reconcile_now() {
        if let Some(slot) = HOOK_SIGNAL_TX.get() {
            if let Ok(guard) = slot.try_lock() {
                if let Some(ref tx) = *guard {
                    let _ = tx.try_send(());
                }
            }
        }
    }

    pub fn stop_hook_loop(thread_id: u32) {
        unsafe {
            let _ = PostThreadMessageW(thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
        }
    }

    fn reconcile_once<R: Runtime>(
        app: &AppHandle<R>, inner: &Arc<Mutex<DockInner>>, display_watch: &mut DisplayZoomWatch,
    ) -> u64 {
        // Consume before taking the snapshot. A gesture arriving during the Win32
        // reads must still invalidate the write and be observed on the next pass.
        let gesture = MOVE_SIZE.lock().ok().and_then(|mut events| events.take());
        let (mut boss_running, mut snapshot) = find_boss_main_window();
        // The self-check temporarily expands the report viewport on compact displays.
        // Keep the sidebar where it is until the original BOSS frame is restored.
        if snapshot.as_ref().is_some_and(monthly_viewport_active) {
            return 150;
        }
        let attached = inner.lock().is_ok_and(|g| g.last_event.attached && !g.user_hidden
            && !g.standalone_auth && !g.bootstrap_hold && !g.restart_wait.active(std::time::Instant::now()));
        if let Some((snap, input)) = snapshot.as_ref().filter(|s| attached && !background_masked(s))
            .zip(last_input_tick())
        {
            let layout = desktop_layout();
            let interactive = gesture.is_some()
                || window_arranged(HWND(snap.hwnd as *mut c_void)) == Some(true);
            match display_watch.observe(snap, layout, input, interactive, std::time::Instant::now()) {
                DisplayAction::Normal => {}
                DisplayAction::Settle => return 120,
                DisplayAction::Maximize => {
                    if !tauri::Manager::state::<crate::AppState>(app).exit_cleanup_started.load(Ordering::SeqCst) {
                        maximize_after_display_change(snap, layout, input);
                    }
                    return 120;
                }
            }
        } else {
            *display_watch = DisplayZoomWatch::default();
        }
        // The sidecar keeps the BOSS HWND rendered for UIA and PrintWindow.
        // Suppress the dock without unpinning or resizing the capture surface.
        if let Some(snap) = &snapshot {
            if background_masked(snap) {
                let Ok(g) = inner.lock() else { return 150 };
                let sidebar = HWND(g.sidebar_hwnd as *mut c_void);
                let hide = !g.standalone_auth && !g.bootstrap_hold;
                drop(g);
                if hide {
                    if unsafe { IsWindowVisible(sidebar).as_bool() } {
                        unsafe { let _ = ShowWindow(sidebar, SW_HIDE); }
                    }
                    return 150;
                }
            }
        }
        let focus = inner.lock().ok().and_then(|mut g| {
            g.take_launch_focus(snapshot.as_ref(), std::time::Instant::now())
        });
        if let Some(hwnd) = focus {
            bring_window_to_foreground_raw(hwnd);
        }
        // Publish before the tray, minimization and standalone sidebar early returns.
        tauri::Manager::state::<crate::AppState>(app).fetch_overlay.follow_window(
            snapshot.as_ref().map(|window| (window.hwnd, window.pid)),
        );

        // The independent restart window owns interaction until the login or
        // workbench arrives. Preserve the dock mode and user's pin preference.
        {
            let Ok(mut g) = inner.lock() else { return 150 };
            if !g.standalone_auth && !g.bootstrap_hold && !g.user_hidden
                && g.restart_wait.active(std::time::Instant::now())
            {
                let sidebar = g.sidebar_hwnd;
                if g.restart_wait.detached {
                    drop(g);
                    let hwnd = HWND(sidebar as *mut c_void);
                    unsafe {
                        if IsWindowVisible(hwnd).as_bool() {
                            let _ = ShowWindow(hwnd, SW_HIDE);
                        }
                    }
                    return 150;
                }
                let boss = snapshot.as_ref().map_or(0, |snap| snap.hwnd);
                let show = g.restart_wait.needs_show(boss);
                drop(g);
                if show && !tauri::Manager::state::<crate::AppState>(app).exit_cleanup_started.load(Ordering::SeqCst) {
                    show_restart_wait_sidebar(sidebar);
                }
                return 250;
            }
        }

        // Run before first-launch maximization and floating fallback. Keep the
        // dock geometry intact while iconic, including the user's pin choice.
        let (sidebar, sync, changed) = {
            let Ok(mut g) = inner.lock() else { return 1000 };
            let now = std::time::Instant::now();
            let sidebar = HWND(g.sidebar_hwnd as *mut c_void);
            if g.keep_reopened_panel(snapshot.as_ref()) {
                // Do not consume the old dock geometry or re-hide the floating drawer.
                // A delayed BOSS window will rejoin the ordinary placement path.
                return 500;
            }
            let waiting = g.hold_missing_window(snapshot.is_none(), now);
            let was_hidden = g.tray_hidden;
            // A tray-only Electron process may have destroyed its last top-level window.
            let alive = snapshot.is_none() && g.last_snapshot.as_ref().is_some_and(|old| {
                is_boss_process(old.pid, &mut HashMap::new())
            });
            if g.follow_tray(snapshot.is_none(), alive, now) {
                let state = tauri::Manager::state::<crate::AppState>(app);
                let changed = if !was_hidden {
                    g.restore_hud = state.hud_visible.load(Ordering::SeqCst);
                    g.last_event.boss_visible = false;
                    g.last_event.attached = false;
                    g.last_event.boss_running = true;
                    Some(g.last_event.clone())
                } else {
                    None
                };
                let hide_hud = g.restore_hud;
                drop(g);
                if unsafe { IsWindowVisible(sidebar).as_bool() } {
                    unsafe { let _ = ShowWindow(sidebar, SW_HIDE); }
                }
                if let Some(ev) = changed {
                    if hide_hud {
                        let _ = crate::set_hud_bar_visible_inner(app, false);
                    }
                    let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                }
                // Keep the last snapshot and dock geometry. A visible replacement
                // will follow the ordinary SWP_SHOWWINDOW path without taking focus.
                return 500;
            }
            if waiting {
                return 150;
            }
            if g.restore_hud && !snapshot.as_ref().is_some_and(|s| s.is_iconic) {
                g.restore_hud = false;
                if snapshot.is_some() && !g.user_hidden && !g.standalone_auth && !g.bootstrap_hold
                    && !tauri::Manager::state::<crate::AppState>(app).exit_cleanup_started.load(Ordering::SeqCst)
                {
                    drop(g);
                    let _ = crate::set_hud_bar_visible_inner(app, true);
                    return 1;
                }
            }
            if g.standalone_auth || g.bootstrap_hold || g.user_hidden
                || !unsafe { IsWindow(sidebar).as_bool() }
            {
                g.minimized_by_boss = false;
                (sidebar, MinimizeAction::Proceed, None)
            } else {
                let iconic = snapshot.as_ref().is_some_and(|s| s.is_iconic);
                let sync = minimize_action(
                    iconic,
                    unsafe { IsIconic(sidebar).as_bool() },
                    g.minimized_by_boss,
                );
                let mut changed = None;
                if iconic {
                    g.first_launch.mark_user_override();
                    g.last_snapshot = snapshot.clone();
                    if g.last_event.boss_visible {
                        g.last_event.boss_visible = false;
                        g.last_event.attached = false;
                        changed = Some(g.last_event.clone());
                    }
                }
                if sync == MinimizeAction::Minimize {
                    g.minimized_by_boss = true;
                } else if !iconic {
                    g.minimized_by_boss = false;
                }
                (sidebar, sync, changed)
            }
        };
        if let Some(ev) = changed {
            let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
        }
        match sync {
            MinimizeAction::Minimize => {
                unsafe { let _ = ShowWindow(sidebar, SW_SHOWMINNOACTIVE); }
                return 250;
            }
            MinimizeAction::Hold => return 1000,
            MinimizeAction::Restore => unsafe {
                let _ = ShowWindow(sidebar, SW_SHOWNOACTIVATE);
            },
            MinimizeAction::Proceed => {}
        }

        // Startup & runtime off-screen recovery: if BOSS is visible & non-iconic yet stranded
        // outside all active monitors (e.g. coordinates left behind on a disconnected virtual
        // secondary display), safely pull it back onto the primary monitor work area.
        if let Some(ref snap) = snapshot {
            if snap.is_visible && !snap.is_iconic && !snap.is_moving_or_sizing
                && gesture.map(|(id, _)| id) != Some((snap.hwnd, snap.pid))
            {
                if let Some(recovery_rect) =
                    compute_offscreen_recovery_rect(snap.frame_rect, snap.monitor)
                {
                    if !can_move_boss(snap) {
                        return 250;
                    }
                    move_hwnd_visible_rect(
                        HWND(snap.hwnd as *mut c_void),
                        recovery_rect,
                        snap.dwm_insets,
                        snap.is_zoomed,
                    );
                    let refreshed = find_boss_main_window();
                    boss_running = refreshed.0;
                    snapshot = refreshed.1;
                }
            }
        }

        // First-launch onboarding check: when logged in and a new BOSS process attaches (or within
        // its bounded anti-rebound window), enforce Win32 maximize on BOSS's current monitor before
        // reconciling dock geometry so the companion sidebar attaches directly in pinned fullscreen.
        let now = std::time::Instant::now();
        let pre_arranged = snapshot
            .as_ref()
            .and_then(|snap| window_arranged(HWND(snap.hwnd as *mut c_void)));
        let pre_hook_gesture = gesture.and_then(|(id, event)| {
            snapshot
                .as_ref()
                .filter(|s| (s.hwnd, s.pid) == id)
                .map(|_| event)
        });
        let user_interactive = snapshot.as_ref().is_some_and(|snap| {
            snap.is_moving_or_sizing
                || pre_hook_gesture.is_some()
                || pre_arranged == Some(true)
        });
        let first_launch_directive = {
            let Ok(mut g) = inner.lock() else {
                return 1000;
            };
            let logged_in = !g.standalone_auth && !g.bootstrap_hold;
            // Also handle a delayed login after startup checks have timed out.
            // Do not follow popups while the previous main window is still visible.
            if let (Some(old), Some(new)) = (&g.last_snapshot, &snapshot) {
                if logged_in && !g.user_hidden && old.pid == new.pid && old.hwnd != new.hwnd
                    && !new.is_iconic && new.title.contains("BOSS直聘")
                    && !unsafe { IsWindowVisible(HWND(old.hwnd as *mut c_void)).as_bool() }
                {
                    g.first_launch.workbench_ready(new.pid, new.hwnd, now);
                }
            }
            g.first_launch.evaluate(
                logged_in,
                boss_running,
                snapshot.as_ref().filter(|snap| !snap.is_iconic),
                now,
                user_interactive,
            )
        };
        if first_launch_directive.maximize_boss {
            if let Some(ref snap) = snapshot {
                if can_move_boss(snap) && maximize_boss_window_on_current_monitor(
                    snap.hwnd,
                    first_launch_directive.restore_first,
                ) {
                    let refreshed = find_boss_main_window();
                    boss_running = refreshed.0;
                    snapshot = refreshed.1;
                }
            }
        }

        enum ReconcileAction {
            None,
            EnsureStandaloneOnScreen {
                logical_h: u32,
            },
            ApplyDocked {
                placement: DockPlacement,
                normal: Option<Rect>,
                exited_floating: bool,
                allow_focus: bool,
            },
            ApplyFloating {
                entering_floating: bool,
            },
        }

        let (sidebar_hwnd, action, event_to_emit) = {
            let Ok(mut g) = inner.lock() else {
                return 1000;
            };
            if let Ok(mut events) = MOVE_SIZE.lock() {
                events.track(snapshot.as_ref().map(|s| (s.hwnd, s.pid)));
            }
            g.last_snapshot = snapshot.clone();
            g.last_normal_position = None;

            if g.standalone_auth || g.bootstrap_hold {
                let next_event = BossWindowEvent {
                    attached: false,
                    hwnd: snapshot.as_ref().map(|s| s.hwnd).unwrap_or(0),
                    pid: snapshot.as_ref().map(|s| s.pid).unwrap_or(0),
                    title: snapshot
                        .as_ref()
                        .map(|s| s.title.clone())
                        .unwrap_or_default(),
                    mode: DockMode::DetachedHidden,
                    folded_inward: false,
                    is_zoomed: snapshot.as_ref().map(|s| s.is_zoomed).unwrap_or(false),
                    is_foreground: snapshot.as_ref().map(|s| s.is_foreground).unwrap_or(false),
                    dpi_scale: snapshot
                        .as_ref()
                        .map(|s| s.monitor.scale_factor())
                        .unwrap_or(1.0),
                    boss_running,
                    boss_visible: snapshot
                        .as_ref()
                        .map(|s| s.is_visible && !s.is_iconic)
                        .unwrap_or(false),
                    focus_input_mode: g.focus_input_mode,
                    is_pinned: false,
                    is_fullscreen_embedded: false,
                    dock_side: DockSide::RightExternal,
                    standalone_auth: g.standalone_auth,
                };
                let changed = serde_json::to_string(&g.last_event).ok()
                    != serde_json::to_string(&next_event).ok();
                g.last_event = next_event.clone();
                let act = if g.standalone_auth || g.bootstrap_shown {
                    ReconcileAction::EnsureStandaloneOnScreen {
                        logical_h: g.standalone_logical_height,
                    }
                } else {
                    ReconcileAction::None
                };
                (g.sidebar_hwnd, act, if changed { Some(next_event) } else { None })
            } else {
                if first_launch_directive.force_pin_expanded {
                    g.user_hidden = false;
                    g.sm.force_pin_expanded_for_first_launch();
                }
                let (normal, arranged) = snapshot.as_ref().map_or((None, None), |snap| {
                    let hwnd = HWND(snap.hwnd as *mut c_void);
                    (normal_position(hwnd), window_arranged(hwnd))
                });
                g.last_normal_position = normal;
                let hook_gesture = gesture.and_then(|(id, event)| {
                    snapshot.as_ref().filter(|s| (s.hwnd, s.pid) == id).map(|_| event)
                });
                let now = std::time::Instant::now();
                let mut placement = g.sm.reconcile_at(
                    snapshot.as_ref(), normal, arranged, now, hook_gesture,
                );
                if placement.mode != DockMode::DockedDrawer || placement.is_pinned || !placement.visible {
                    g.hover_leave = None;
                } else if g.hover_leave.is_some() {
                    let outside = !g.focus_input_mode && cursor_outside_sidebar(g.sidebar_hwnd);
                    if g.hover_leave.as_mut().is_some_and(|watch| watch.due(now, outside)) {
                        g.hover_leave = None;
                        if let Some(strip) = g.sm.on_pointer_leave(snapshot.as_ref()) {
                            placement = strip;
                        }
                    }
                }
                if let Some(snap) = snapshot.as_mut() {
                    snap.is_moving_or_sizing |= matches!(hook_gesture, Some(MoveSizeEvent::Start(_)));
                }

                let show_floating = !placement.visible && !g.user_hidden;
                let (act, effective_mode, effective_attached) = if placement.visible {
                    let exited_floating = g.floating_visible;
                    g.floating_visible = false;
                    (
                        ReconcileAction::ApplyDocked {
                            placement,
                            normal,
                            exited_floating,
                            allow_focus: g.focus_input_mode,
                        },
                        placement.mode,
                        true,
                    )
                } else if show_floating {
                    let entering_floating = !g.floating_visible;
                    g.floating_visible = true;
                    (
                        ReconcileAction::ApplyFloating { entering_floating },
                        DockMode::DockedDrawer,
                        false,
                    )
                } else {
                    g.floating_visible = false;
                    (
                        ReconcileAction::ApplyDocked {
                            placement,
                            normal,
                            exited_floating: false,
                            allow_focus: g.focus_input_mode,
                        },
                        placement.mode,
                        false,
                    )
                };

                let next_event = if let Some(ref snap) = snapshot {
                    BossWindowEvent {
                        attached: effective_attached,
                        hwnd: snap.hwnd,
                        pid: snap.pid,
                        title: snap.title.clone(),
                        mode: effective_mode,
                        folded_inward: placement.folded_inward,
                        is_zoomed: snap.is_zoomed,
                        is_foreground: snap.is_foreground,
                        dpi_scale: snap.monitor.scale_factor(),
                        boss_running,
                        boss_visible: snap.is_visible && !snap.is_iconic,
                        focus_input_mode: g.focus_input_mode,
                        is_pinned: if show_floating { false } else { placement.is_pinned },
                        is_fullscreen_embedded: if show_floating {
                            false
                        } else {
                            placement.is_fullscreen_embedded
                        },
                        dock_side: if show_floating {
                            DockSide::RightExternal
                        } else {
                            placement.dock_side
                        },
                        standalone_auth: false,
                    }
                } else {
                    BossWindowEvent {
                        attached: false,
                        hwnd: 0,
                        pid: 0,
                        title: String::new(),
                        mode: effective_mode,
                        folded_inward: false,
                        is_zoomed: false,
                        is_foreground: false,
                        dpi_scale: 1.0,
                        boss_running,
                        boss_visible: false,
                        focus_input_mode: g.focus_input_mode,
                        is_pinned: false,
                        is_fullscreen_embedded: false,
                        dock_side: DockSide::RightExternal,
                        standalone_auth: false,
                    }
                };

                let changed = serde_json::to_string(&g.last_event).ok()
                    != serde_json::to_string(&next_event).ok();
                g.last_event = next_event.clone();
                (
                    g.sidebar_hwnd,
                    act,
                    if changed { Some(next_event) } else { None },
                )
            }
        };

        // A reconciliation that was already in flight must not show a closing window.
        if tauri::Manager::state::<crate::AppState>(app).exit_cleanup_started.load(Ordering::SeqCst) {
            return 1000;
        }
        match action {
            ReconcileAction::None => {}
            ReconcileAction::EnsureStandaloneOnScreen { logical_h } => {
                recover_standalone_window_if_offscreen(sidebar_hwnd, logical_h);
            }
            ReconcileAction::ApplyFloating { entering_floating } => {
                apply_floating_sidebar_window(sidebar_hwnd, entering_floating);
                if entering_floating {
                    crate::sync_window_taskbar_visibility(app, true);
                }
            }
            ReconcileAction::ApplyDocked {
                placement,
                normal,
                exited_floating,
                allow_focus,
            } => {
                if exited_floating {
                    apply_sidebar_ex_style(sidebar_hwnd, allow_focus);
                    crate::sync_window_taskbar_visibility(app, false);
                }
                if let (Some(snap), Some((before, after))) = (
                    snapshot.as_ref(),
                    apply_placement(sidebar_hwnd, snapshot.as_ref(), placement, normal),
                ) {
                    if let Ok(mut g) = inner.lock() {
                        g.sm.observe_host_normal_write(snap, before, after);
                        if g.last_normal_position == Some(before)
                            && g.last_snapshot
                                .as_ref()
                                .is_some_and(|s| (s.hwnd, s.pid) == (snap.hwnd, snap.pid))
                        {
                            g.last_normal_position = Some(after);
                        }
                    }
                }
            }
        }

        if let Some(ev) = event_to_emit {
            let _ = app.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
        }
        if first_launch_directive.keep_watching {
            250
        } else {
            1000
        }
    }

    fn cursor_outside_sidebar(raw: isize) -> bool {
        let mut pt = POINT::default();
        let mut rect = RECT::default();
        let hwnd = HWND(raw as *mut c_void);
        unsafe {
            raw != 0 && GetCursorPos(&mut pt).is_ok() && GetWindowRect(hwnd, &mut rect).is_ok()
                && rect.right > rect.left && rect.bottom > rect.top
                && (pt.x < rect.left || pt.x >= rect.right || pt.y < rect.top || pt.y >= rect.bottom)
        }
    }

    fn query_monitor_work_area(hmon: HMONITOR, window_dpi: u32) -> Option<MonitorWorkArea> {
        unsafe {
            let mut info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if !GetMonitorInfoW(hmon, &mut info).as_bool() {
                return None;
            }
            let mut dx = window_dpi;
            let mut dy = window_dpi;
            if window_dpi < 96 {
                let _ = GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
            }
            let work = info.rcWork;
            let screen = info.rcMonitor;
            let area = MonitorWorkArea {
                work_rect: Rect::new(work.left, work.top, work.right, work.bottom),
                monitor_rect: Rect::new(screen.left, screen.top, screen.right, screen.bottom),
                dpi_x: dx.max(96),
                dpi_y: dy.max(96),
            };
            area.has_valid_work_area().then_some(area)
        }
    }

    fn try_primary_monitor() -> Option<MonitorWorkArea> {
        let hmon = unsafe { MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY) };
        query_monitor_work_area(hmon, 0)
    }

    fn try_window_monitor(hwnd: HWND) -> Option<MonitorWorkArea> {
        unsafe {
            query_monitor_work_area(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), GetDpiForWindow(hwnd))
        }
    }

    // Only the host's own UI may use fallback bounds during a display change.
    // BOSS geometry always requires a successful read from the current display.
    fn read_primary_monitor_work_area() -> MonitorWorkArea {
        try_primary_monitor().unwrap_or_default()
    }

    fn read_monitor_work_area(hwnd: HWND) -> MonitorWorkArea {
        try_window_monitor(hwnd).unwrap_or_default()
    }

    fn standalone_non_client_extra(hwnd: HWND) -> (i32, i32) {
        unsafe {
            let mut win_rect = RECT::default();
            let mut client_rect = RECT::default();
            if GetWindowRect(hwnd, &mut win_rect).is_ok()
                && GetClientRect(hwnd, &mut client_rect).is_ok()
            {
                let win_w = win_rect.right - win_rect.left;
                let win_h = win_rect.bottom - win_rect.top;
                let cli_w = client_rect.right - client_rect.left;
                let cli_h = client_rect.bottom - client_rect.top;
                if win_w > 0 && win_h > 0 && cli_w > 0 && cli_h > 0 {
                    return ((win_w - cli_w).clamp(0, 64), (win_h - cli_h).clamp(0, 96));
                }
            }
            (0, 0)
        }
    }

    fn expand_rect_for_non_client(
        rect: Rect,
        mon: MonitorWorkArea,
        extra_w: i32,
        extra_h: i32,
        recenter: bool,
    ) -> Rect {
        if extra_w <= 0 && extra_h <= 0 {
            return rect;
        }
        let work = mon.work_rect;
        let w = (rect.width() + extra_w).min(work.width().max(1));
        let h = (rect.height() + extra_h).min(work.height().max(1));
        if recenter {
            let left = work.left + (work.width() - w) / 2;
            let top = work.top + (work.height() - h) / 2;
            return Rect::new(left, top, left + w, top + h);
        }
        let left = rect.left.clamp(work.left, (work.right - w).max(work.left));
        let top = rect.top.clamp(work.top, (work.bottom - h).max(work.top));
        Rect::new(left, top, left + w, top + h)
    }

    fn sync_monitor_dpi_with_window(mut mon: MonitorWorkArea, hwnd: HWND) -> MonitorWorkArea {
        unsafe {
            let win_dpi = GetDpiForWindow(hwnd);
            if win_dpi >= 96 {
                mon.dpi_x = win_dpi;
                mon.dpi_y = win_dpi;
            }
        }
        mon
    }

    fn read_hud_target_monitor(hwnd: HWND, prefer_primary: bool) -> MonitorWorkArea {
        unsafe {
            if prefer_primary || hwnd.is_invalid() || !IsWindow(hwnd).as_bool() {
                let primary = read_primary_monitor_work_area();
                if !hwnd.is_invalid() && IsWindow(hwnd).as_bool() {
                    let h_primary =
                        MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY);
                    let h_win = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
                    if h_win == h_primary {
                        return sync_monitor_dpi_with_window(primary, hwnd);
                    }
                }
                return primary;
            }
            let mon = read_monitor_work_area(hwnd);
            if mon.work_rect.is_valid() || mon.monitor_rect.is_valid() {
                sync_monitor_dpi_with_window(mon, hwnd)
            } else {
                read_primary_monitor_work_area()
            }
        }
    }

    pub fn read_hud_cursor_and_monitor(hud_hwnd_raw: isize) -> Option<((i32, i32), MonitorWorkArea, Rect)> {
        unsafe {
            let mut pt = POINT::default();
            if GetCursorPos(&mut pt).is_err() {
                return None;
            }
            let hwnd = if hud_hwnd_raw != 0 {
                HWND(hud_hwnd_raw as *mut c_void)
            } else {
                HWND::default()
            };
            let mon = read_hud_target_monitor(hwnd, hud_hwnd_raw == 0);
            let mut bounds = RECT::default();
            GetWindowRect(hwnd, &mut bounds).ok()?;
            Some(((pt.x, pt.y), mon, Rect::new(bounds.left, bounds.top, bounds.right, bounds.bottom)))
        }
    }

    pub fn position_hud_bar_window_for_mode(
        hud_hwnd_raw: isize,
        expanded: bool,
        prefer_primary: bool,
    ) -> Option<Rect> {
        if hud_hwnd_raw == 0 {
            return None;
        }
        let hwnd = HWND(hud_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() {
                return None;
            }
            let current = GetWindowLongW(hwnd, GWL_EXSTYLE);
            let tool_flag = WS_EX_TOOLWINDOW.0 as i32;
            let app_flag = WS_EX_APPWINDOW.0 as i32;
            let updated = (current | tool_flag) & !app_flag;
            if updated != current {
                SetWindowLongW(hwnd, GWL_EXSTYLE, updated);
            }
            let mon = read_hud_target_monitor(hwnd, prefer_primary);
            let rect = compute_hud_bar_rect_for_mode(mon, expanded);
            let _ = SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                rect.left,
                rect.top,
                rect.width(),
                rect.height(),
                SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
            );
            // Verify actual HWND bounds when collapsed: if Windows WM_GETMINMAXINFO /
            // SM_CYMINTRACK clamped the height taller than our hairline strip (leaving an
            // invisible transparent blocker over browser/Orca tabs), retry with SWP_NOSENDCHANGING.
            if !expanded {
                let mut actual = RECT::default();
                if GetWindowRect(hwnd, &mut actual).is_ok() {
                    let actual_w = actual.right - actual.left;
                    let actual_h = actual.bottom - actual.top;
                    if enforce_hud_collapsed_size_needs_retry(actual_w, actual_h, rect) {
                        let _ = SetWindowPos(
                            hwnd,
                            HWND_TOPMOST,
                            rect.left,
                            rect.top,
                            rect.width(),
                            rect.height(),
                            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOSENDCHANGING,
                        );
                    }
                }
            }
            Some(rect)
        }
    }

    /// Maximize BOSS on its current monitor (SW_RESTORE first if iconic, then SW_MAXIMIZE).
    /// Never moves BOSS to another monitor (preserves secondary-display placement).
    pub fn maximize_boss_window_on_current_monitor(
        boss_hwnd_raw: isize,
        restore_first: bool,
    ) -> bool {
        if boss_hwnd_raw == 0 {
            return false;
        }
        let hwnd = HWND(boss_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindowVisible(hwnd).as_bool() || is_moving_or_sizing(hwnd) {
                return false;
            }
            if IsIconic(hwnd).as_bool() {
                if !restore_first {
                    // Minimized by the user after the original window observation.
                    return false;
                }
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            if !IsZoomed(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_MAXIMIZE);
            }
            true
        }
    }

    pub fn bring_window_to_foreground_raw(hwnd_raw: isize) {
        if hwnd_raw == 0 {
            return;
        }
        bring_window_to_foreground(HWND(hwnd_raw as *mut c_void));
    }

    fn bring_window_to_foreground(hwnd: HWND) {
        unsafe {
            if hwnd.is_invalid() || !IsWindow(hwnd).as_bool() {
                return;
            }
            if IsIconic(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            } else {
                let _ = ShowWindow(hwnd, SW_SHOW);
            }
            let mut target_pid: u32 = 0;
            let target_tid = GetWindowThreadProcessId(hwnd, Some(&mut target_pid));
            if target_pid != 0 {
                let _ = AllowSetForegroundWindow(target_pid);
            }
            let fg = GetForegroundWindow();
            let cur_tid = GetCurrentThreadId();
            let fg_tid = if !fg.is_invalid() {
                GetWindowThreadProcessId(fg, None)
            } else {
                0
            };
            let attached_fg = fg_tid != 0
                && fg_tid != cur_tid
                && AttachThreadInput(cur_tid, fg_tid, true).as_bool();
            let attached_target = target_tid != 0
                && target_tid != cur_tid
                && target_tid != fg_tid
                && AttachThreadInput(cur_tid, target_tid, true).as_bool();
            let _ = BringWindowToTop(hwnd);
            let _ = SetForegroundWindow(hwnd);
            if attached_target {
                let _ = AttachThreadInput(cur_tid, target_tid, false);
            }
            if attached_fg {
                let _ = AttachThreadInput(cur_tid, fg_tid, false);
            }
        }
    }

    pub fn is_hwnd_visibly_on_screen(hwnd_raw: isize) -> bool {
        if hwnd_raw == 0 {
            return false;
        }
        let hwnd = HWND(hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool()
                || !IsWindowVisible(hwnd).as_bool()
                || IsIconic(hwnd).as_bool()
            {
                return false;
            }
            let mut win_rect = RECT::default();
            if GetWindowRect(hwnd, &mut win_rect).is_err() {
                return false;
            }
            let rect = Rect::new(win_rect.left, win_rect.top, win_rect.right, win_rect.bottom);
            let mon = read_monitor_work_area(hwnd);
            is_rect_visibly_on_monitor(rect, mon, 8, 40)
        }
    }

    fn recover_standalone_window_if_offscreen(sidebar_hwnd_raw: isize, logical_h: u32) {
        if sidebar_hwnd_raw == 0 {
            return;
        }
        let hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
                return;
            }
            if !IsWindowVisible(hwnd).as_bool() {
                apply_standalone_auth_window(sidebar_hwnd_raw, true, logical_h);
                return;
            }
            let mut win_rect = RECT::default();
            if GetWindowRect(hwnd, &mut win_rect).is_ok() {
                let rect = Rect::new(win_rect.left, win_rect.top, win_rect.right, win_rect.bottom);
                let mon = read_monitor_work_area(hwnd);
                if !is_rect_visibly_on_monitor(rect, mon, 80, 80) {
                    apply_standalone_auth_window(sidebar_hwnd_raw, true, logical_h);
                }
            }
        }
    }

    fn show_restart_wait_sidebar(raw: isize) {
        let hwnd = HWND(raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() {
                return;
            }
            if IsIconic(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            }
            // WebView creation failed. Keep the same controls available in a
            // centered host instead of squeezing them into a docked strip.
            let monitor = sync_monitor_dpi_with_window(read_primary_monitor_work_area(), hwnd);
            let rect = compute_standalone_auth_rect_for_height(monitor, 420);
            let _ = SetWindowPos(
                hwnd, HWND_TOP, rect.left, rect.top, rect.width(), rect.height(),
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            );
        }
    }

    pub fn apply_floating_sidebar_window(sidebar_hwnd_raw: isize, force_show_and_focus: bool) {
        if sidebar_hwnd_raw == 0 {
            return;
        }
        let hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() {
                return;
            }
            let was_visible = IsWindowVisible(hwnd).as_bool();
            let was_iconic = IsIconic(hwnd).as_bool();
            if was_iconic && !force_show_and_focus {
                return;
            }
            let current = GetWindowLongW(hwnd, GWL_EXSTYLE);
            let tool_flag = WS_EX_TOOLWINDOW.0 as i32;
            let noact_flag = WS_EX_NOACTIVATE.0 as i32;
            let app_flag = WS_EX_APPWINDOW.0 as i32;
            let updated = (current | app_flag) & !tool_flag & !noact_flag;
            if updated != current {
                if was_visible {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                }
                SetWindowLongW(hwnd, GWL_EXSTYLE, updated);
            }
            if was_iconic {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            let cur_rect = {
                let mut r = RECT::default();
                if GetWindowRect(hwnd, &mut r).is_ok() {
                    Some(Rect::new(r.left, r.top, r.right, r.bottom))
                } else {
                    None
                }
            };
            let on_screen = cur_rect.is_some_and(|r| {
                let mon = read_monitor_work_area(hwnd);
                is_rect_visibly_on_monitor(r, mon, 80, 80)
                    && r.width() >= 240
                    && r.height() >= 240
            });
            if !was_visible || !on_screen || force_show_and_focus {
                let mon = sync_monitor_dpi_with_window(read_primary_monitor_work_area(), hwnd);
                let rect = if on_screen && was_visible && !was_iconic {
                    cur_rect.unwrap_or_else(|| compute_floating_sidebar_rect(mon))
                } else {
                    compute_floating_sidebar_rect(mon)
                };
                let flags = if force_show_and_focus {
                    SWP_FRAMECHANGED | SWP_SHOWWINDOW
                } else {
                    SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW
                };
                let _ = SetWindowPos(
                    hwnd,
                    HWND_TOP,
                    rect.left,
                    rect.top,
                    rect.width(),
                    rect.height(),
                    flags,
                );
                let _ = ShowWindow(hwnd, SW_SHOW);
            }
            if force_show_and_focus {
                bring_window_to_foreground(hwnd);
            }
        }
    }

    pub fn apply_standalone_auth_window(
        sidebar_hwnd_raw: isize,
        recenter: bool,
        logical_height: u32,
    ) {
        if sidebar_hwnd_raw == 0 {
            return;
        }
        let hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() {
                return;
            }
            let was_visible = IsWindowVisible(hwnd).as_bool();
            let current = GetWindowLongW(hwnd, GWL_EXSTYLE);
            let tool_flag = WS_EX_TOOLWINDOW.0 as i32;
            let noact_flag = WS_EX_NOACTIVATE.0 as i32;
            let app_flag = WS_EX_APPWINDOW.0 as i32;
            let updated = (current | app_flag) & !tool_flag & !noact_flag;
            if updated != current {
                // Windows only reliably refreshes taskbar button membership after toggling
                // WS_EX_TOOLWINDOW -> WS_EX_APPWINDOW when the window transitions through SW_HIDE.
                if was_visible {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                }
                SetWindowLongW(hwnd, GWL_EXSTYLE, updated);
            }
            if IsIconic(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            let cur_visibly_on_screen = if was_visible {
                let mut r = RECT::default();
                if GetWindowRect(hwnd, &mut r).is_ok() {
                    let rect = Rect::new(r.left, r.top, r.right, r.bottom);
                    let mon = read_monitor_work_area(hwnd);
                    is_rect_visibly_on_monitor(rect, mon, 80, 80)
                } else {
                    false
                }
            } else {
                false
            };
            if recenter || !was_visible || !cur_visibly_on_screen {
                let mon = sync_monitor_dpi_with_window(read_primary_monitor_work_area(), hwnd);
                let (extra_w, extra_h) = standalone_non_client_extra(hwnd);
                let base_rect = compute_standalone_auth_rect_for_height(mon, logical_height);
                let rect = expand_rect_for_non_client(base_rect, mon, extra_w, extra_h, true);
                let _ = SetWindowPos(
                    hwnd,
                    HWND_TOP,
                    rect.left,
                    rect.top,
                    rect.width(),
                    rect.height(),
                    SWP_FRAMECHANGED | SWP_SHOWWINDOW,
                );
            } else {
                let _ = SetWindowPos(
                    hwnd,
                    HWND_TOP,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
                );
            }
            bring_window_to_foreground(hwnd);
        }
    }

    pub fn resize_standalone_auth_window(
        sidebar_hwnd_raw: isize,
        logical_height: u32,
        recenter: bool,
    ) {
        if sidebar_hwnd_raw == 0 {
            return;
        }
        let hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
                return;
            }
            let mut win_rect = RECT::default();
            let cur_rect = if GetWindowRect(hwnd, &mut win_rect).is_ok() {
                let r = Rect::new(win_rect.left, win_rect.top, win_rect.right, win_rect.bottom);
                if r.is_valid() {
                    Some(r)
                } else {
                    None
                }
            } else {
                None
            };
            let base_mon = if cur_rect.is_some() {
                read_monitor_work_area(hwnd)
            } else {
                read_primary_monitor_work_area()
            };
            let mon = sync_monitor_dpi_with_window(base_mon, hwnd);
            let (extra_w, extra_h) = standalone_non_client_extra(hwnd);
            let base_target =
                compute_standalone_auth_rect_anchored(mon, cur_rect, logical_height, recenter);
            let target =
                expand_rect_for_non_client(base_target, mon, extra_w, extra_h, recenter);
            if cur_rect != Some(target) {
                let _ = SetWindowPos(
                    hwnd,
                    HWND::default(),
                    target.left,
                    target.top,
                    target.width(),
                    target.height(),
                    SWP_NOZORDER | SWP_NOACTIVATE,
                );
            }
        }
    }

    pub fn apply_sidebar_ex_style(sidebar_hwnd_raw: isize, allow_focus: bool) {
        if sidebar_hwnd_raw == 0 {
            return;
        }
        let hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(hwnd).as_bool() {
                return;
            }
            let current = GetWindowLongW(hwnd, GWL_EXSTYLE);
            let tool_flag = WS_EX_TOOLWINDOW.0 as i32;
            let noact_flag = WS_EX_NOACTIVATE.0 as i32;
            let app_flag = WS_EX_APPWINDOW.0 as i32;
            let updated = if allow_focus {
                ((current | tool_flag) & !noact_flag) & !app_flag
            } else {
                (current | tool_flag | noact_flag) & !app_flag
            };
            if updated != current {
                SetWindowLongW(hwnd, GWL_EXSTYLE, updated);
                let _ = SetWindowPos(
                    hwnd,
                    HWND::default(),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                );
            }
            if allow_focus {
                let _ = SetForegroundWindow(hwnd);
            }
        }
    }

    /// Discard stale geometry and yield to a user drag or shell arrangement.
    pub(super) fn can_move_boss(snap: &BossWindowSnapshot) -> bool {
        let hwnd = HWND(snap.hwnd as *mut c_void);
        unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            pid != 0 && pid == snap.pid && IsWindowVisible(hwnd).as_bool()
                && !IsIconic(hwnd).as_bool() && IsZoomed(hwnd).as_bool() == snap.is_zoomed
                && !snap.is_moving_or_sizing && !is_moving_or_sizing(hwnd)
                && window_arranged(hwnd) != Some(true) && !background_masked(snap)
                && !monthly_viewport_active(snap)
                && try_window_monitor(hwnd) == Some(snap.monitor)
                && !MOVE_SIZE.lock().is_ok_and(|events| {
                    events.target == Some((snap.hwnd, snap.pid)) && events.pending()
                })
        }
    }

    /// Position the sidebar and synchronize Z-order strictly relative to BOSS (never HWND_TOPMOST).
    pub fn apply_placement(
        sidebar_hwnd_raw: isize,
        boss: Option<&BossWindowSnapshot>,
        placement: DockPlacement,
        observed_normal: Option<Rect>,
    ) -> Option<(Rect, Rect)> {
        let mut normal_write = None;
        if sidebar_hwnd_raw == 0 {
            return None;
        }
        let sidebar_hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
        unsafe {
            if !IsWindow(sidebar_hwnd).as_bool() {
                return None;
            }

            if !placement.visible {
                let _ = ShowWindow(sidebar_hwnd, SW_HIDE);
                return None;
            }

            let Some(boss_snap) = boss else {
                let _ = ShowWindow(sidebar_hwnd, SW_HIDE);
                return None;
            };
            let boss_hwnd = HWND(boss_snap.hwnd as *mut c_void);
            if !IsWindow(boss_hwnd).as_bool() {
                let _ = ShowWindow(sidebar_hwnd, SW_HIDE);
                return None;
            }

            let effective_sb_rect = placement.sidebar_rect;

            // Keep the native maximized state so the caption and drag-to-restore still work.
            // For a normal-window restore, position BOSS before attaching the sidebar.
            if let Some(boss_visible_target) = placement.boss_target_rect {
                let Some((current_frame, insets)) = read_window_frame_and_insets(boss_hwnd) else {
                    return None;
                };
                let before = normal_position(boss_hwnd);
                if (observed_normal.is_some() && before != observed_normal)
                    || (current_frame != boss_snap.frame_rect && current_frame != boss_visible_target)
                {
                    signal_reconcile_now();
                    return None;
                }
                // The next hook wake or patrol reconciles a user placement. Don't
                // resignal in a tight loop while an interactive gesture is active.
                if !can_move_boss(boss_snap) {
                    return None;
                }
                if current_frame != boss_visible_target {
                    let boss_outer = insets.expand_visible_rect(boss_visible_target);
                    if SetWindowPos(
                        boss_hwnd,
                        HWND::default(),
                        boss_outer.left,
                        boss_outer.top,
                        boss_outer.width(),
                        boss_outer.height(),
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSENDCHANGING,
                    ).is_err() {
                        return None;
                    }
                    // Only acknowledge a normal-rectangle change observed across our
                    // successful write to the same HWND in the same maximize state.
                    if let Some((old, new)) = before.zip(normal_position(boss_hwnd)) {
                        if old != new && IsZoomed(boss_hwnd).as_bool() == boss_snap.is_zoomed
                            && read_window_frame_and_insets(boss_hwnd).map(|p| p.0) == Some(boss_visible_target)
                        {
                            normal_write = Some((old, new));
                        }
                    }
                }
            }
            // Self-heal any shifted Chromium Intermediate D3D Window / RenderWidgetHostHWND
            // (-36,-20 right/bottom black border) whenever BOSS is docked.
            sync_boss_chromium_render_surfaces(boss_hwnd);

            if let Some(raw_sb_rect) = effective_sb_rect {
                let sb_rect = ensure_sidebar_rect_visible(
                    raw_sb_rect,
                    boss_snap.monitor,
                    placement.mode == DockMode::DockedStrip,
                );
                if IsIconic(sidebar_hwnd).as_bool() {
                    let _ = ShowWindow(sidebar_hwnd, SW_RESTORE);
                }
                // An edge-clamped or floating panel must be above BOSS, but never
                // topmost or ahead of an unrelated foreground application.
                let frame = placement.boss_target_rect.unwrap_or(boss_snap.frame_rect);
                let overlap = sb_rect.left < frame.right && sb_rect.right > frame.left
                    && sb_rect.top < frame.bottom && sb_rect.bottom > frame.top;
                let insert_after = if placement.is_fullscreen_embedded || overlap {
                    GetWindow(boss_hwnd, GW_HWNDPREV).unwrap_or(HWND_TOP)
                } else {
                    boss_hwnd
                };
                let mut flags = SWP_NOACTIVATE | SWP_SHOWWINDOW;
                if insert_after == sidebar_hwnd {
                    flags |= SWP_NOZORDER;
                }
                let _ = SetWindowPos(
                    sidebar_hwnd,
                    insert_after,
                    sb_rect.left,
                    sb_rect.top,
                    sb_rect.width(),
                    sb_rect.height(),
                    flags,
                );

                // Verify actual HWND width after SetWindowPos: if Windows WM_GETMINMAXINFO /
                // SM_CXMINTRACK clamped the collapsed strip wider than `10 * scale` (creating a
                // wide dark block), bypass WM_WINDOWPOSCHANGING with SWP_NOSENDCHANGING.
                let mut actual = RECT::default();
                if GetWindowRect(sidebar_hwnd, &mut actual).is_ok() {
                    let actual_w = actual.right - actual.left;
                    if enforce_strip_width_needs_retry(actual_w, sb_rect.width()) {
                        let _ = SetWindowPos(
                            sidebar_hwnd,
                            HWND::default(),
                            sb_rect.left,
                            sb_rect.top,
                            sb_rect.width(),
                            sb_rect.height(),
                            SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOSENDCHANGING,
                        );
                    }
                }
            }
        }
        normal_write
    }

    fn move_hwnd_visible_rect(
        hwnd: HWND,
        target_visible: Rect,
        insets: FrameInsets,
        was_zoomed: bool,
    ) {
        unsafe {
            if !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool()
                || is_moving_or_sizing(hwnd) || IsZoomed(hwnd).as_bool() != was_zoomed
            {
                return;
            }
            if was_zoomed {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            let outer = insets.expand_visible_rect(target_visible);
            let _ = SetWindowPos(
                hwnd,
                HWND::default(),
                outer.left,
                outer.top,
                outer.width().max(1),
                outer.height().max(1),
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
            );
            if was_zoomed {
                let _ = ShowWindow(hwnd, SW_MAXIMIZE);
            }
            sync_boss_chromium_render_surfaces(hwnd);
        }
    }

    fn ensure_hwnd_on_primary(hwnd: HWND, primary: MonitorWorkArea) -> bool {
        unsafe {
            if hwnd.is_invalid() || !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool()
                || is_moving_or_sizing(hwnd)
            {
                return false;
            }
            let Some(current) = try_window_monitor(hwnd) else { return false };
            let Some((frame, insets)) = read_window_frame_and_insets(hwnd) else { return false };
            if current.monitor_rect == primary.monitor_rect
                && compute_offscreen_recovery_rect(frame, primary).is_none()
            {
                return true;
            }
            let was_zoomed = IsZoomed(hwnd).as_bool();
            let work = primary.work_rect;
            let w = frame.width().clamp(320, work.width().max(320)).min(work.width().max(1));
            let h = frame.height().clamp(240, work.height().max(240)).min(work.height().max(1));
            let left = work.left + (work.width() - w) / 2;
            let top = work.top + (work.height() - h) / 2;
            let target = if was_zoomed {
                work
            } else {
                Rect::new(left, top, left + w, top + h)
            };
            move_hwnd_visible_rect(hwnd, target, insets, was_zoomed);
            true
        }
    }

    pub fn ensure_boss_on_primary() -> bool {
        let Some(primary) = try_primary_monitor() else { return false };
        let (_, snap_opt) = find_boss_main_window();
        if let Some(snap) = snap_opt {
            if !can_move_boss(&snap) {
                return false;
            }
            let hwnd = HWND(snap.hwnd as *mut c_void);
            let ok = ensure_hwnd_on_primary(hwnd, primary);
            if ok {
                sync_boss_chromium_render_surfaces(hwnd);
            }
            return ok;
        }
        false
    }

    pub fn ensure_boss_and_focus_on_primary() -> bool {
        let Some(primary) = try_primary_monitor() else { return false };
        let (_, snap_opt) = find_boss_main_window();
        if let Some(snap) = snap_opt {
            let hwnd = HWND(snap.hwnd as *mut c_void);
            let ok = ensure_hwnd_on_primary(hwnd, primary);
            sync_boss_chromium_render_surfaces(hwnd);
            bring_window_to_foreground(hwnd);
            return ok;
        }
        false
    }

    struct ChildSurfaceSyncCtx {
        boss_hwnd: HWND,
        origin_x: i32,
        origin_y: i32,
        client_w: i32,
        client_h: i32,
        realigned: bool,
    }

    unsafe extern "system" fn sync_chromium_child_proc(child: HWND, lparam: LPARAM) -> BOOL {
        let ctx = &mut *(lparam.0 as *mut ChildSurfaceSyncCtx);
        if child.is_invalid() || GetParent(child).ok() != Some(ctx.boss_hwnd) {
            return TRUE;
        }
        let mut cls_buf = [0u16; 128];
        let len = GetClassNameW(child, &mut cls_buf);
        if len <= 0 {
            return TRUE;
        }
        let cls_name = String::from_utf16_lossy(&cls_buf[..len as usize]);
        let visible = IsWindowVisible(child).as_bool();
        if !visible && cls_name != "OimeTsfNotifyWindow" {
            return TRUE;
        }
        let mut rc = RECT::default();
        if GetWindowRect(child, &mut rc).is_err() {
            return TRUE;
        }
        let rel_x = rc.left - ctx.origin_x;
        let rel_y = rc.top - ctx.origin_y;
        let cw = (rc.right - rc.left).max(0);
        let ch = (rc.bottom - rc.top).max(0);
        if let Some((nx, ny, nw, nh, nosize)) = super::compute_chromium_child_realign(
            &cls_name,
            ctx.client_w,
            ctx.client_h,
            rel_x,
            rel_y,
            cw,
            ch,
        ) {
            let flags = if nosize {
                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER
            } else {
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_FRAMECHANGED
            };
            if SetWindowPos(child, HWND::default(), nx, ny, nw, nh, flags).is_ok() {
                ctx.realigned = true;
            }
        }
        TRUE
    }

    /// Snap any negative-shifted Chromium `Intermediate D3D Window` / `Chrome_RenderWidgetHostHWND`
    /// back to `(0, 0, client_w, client_h)` and repaint the frame when realigned.
    pub fn sync_boss_chromium_render_surfaces(boss_hwnd: HWND) {
        unsafe {
            if boss_hwnd.is_invalid()
                || !IsWindow(boss_hwnd).as_bool()
                || IsIconic(boss_hwnd).as_bool()
            {
                return;
            }
            let mut client_rc = RECT::default();
            if GetClientRect(boss_hwnd, &mut client_rc).is_err() {
                return;
            }
            let client_w = client_rc.right - client_rc.left;
            let client_h = client_rc.bottom - client_rc.top;
            if client_w <= 0 || client_h <= 0 {
                return;
            }
            let mut origin = POINT { x: 0, y: 0 };
            if !ClientToScreen(boss_hwnd, &mut origin).as_bool() {
                return;
            }
            let mut ctx = ChildSurfaceSyncCtx {
                boss_hwnd,
                origin_x: origin.x,
                origin_y: origin.y,
                client_w,
                client_h,
                realigned: false,
            };
            let _ = EnumChildWindows(
                boss_hwnd,
                Some(sync_chromium_child_proc),
                LPARAM(&mut ctx as *mut ChildSurfaceSyncCtx as isize),
            );
            if ctx.realigned {
                let _ = RedrawWindow(
                    boss_hwnd,
                    None,
                    HRGN::default(),
                    RDW_INVALIDATE | RDW_ERASE | RDW_FRAME | RDW_ALLCHILDREN | RDW_UPDATENOW,
                );
            }
        }
    }

    pub fn ensure_boss_and_sidebar_on_primary(sidebar_hwnd_raw: isize) {
        let Some(primary) = try_primary_monitor() else { return };
        let _ = ensure_boss_on_primary();
        if sidebar_hwnd_raw != 0 {
            let sidebar_hwnd = HWND(sidebar_hwnd_raw as *mut c_void);
            unsafe {
                if IsWindow(sidebar_hwnd).as_bool() && IsWindowVisible(sidebar_hwnd).as_bool() {
                    let _ = ensure_hwnd_on_primary(sidebar_hwnd, primary);
                }
            }
        }
    }

    pub fn restore_boss_window(restore: SavedBossRestore) {
        let (_, Some(snap)) = find_boss_main_window() else { return };
        let Some(target) = restore.detach_target(&snap) else { return };
        let hwnd = HWND(snap.hwnd as *mut c_void);
        unsafe {
            if !can_move_boss(&snap) || GetWindow(hwnd, GW_OWNER).is_ok()
                || read_window_frame_and_insets(hwnd).map(|pair| pair.0) != Some(snap.frame_rect)
            {
                return;
            }
            // Do not toggle the native maximize flag to reclaim sidebar space.
            let outer = snap.dwm_insets.expand_visible_rect(target);
            if SetWindowPos(
                hwnd, HWND::default(), outer.left, outer.top, outer.width(), outer.height(),
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSENDCHANGING,
            ).is_ok() {
                sync_boss_chromium_render_surfaces(hwnd);
            }
        }
    }

    struct EnumContext {
        for_wake: bool,
        pid_cache: HashMap<u32, bool>,
        boss_running: bool,
        foreground_hwnd: HWND,
        candidates: Vec<BossWindowSnapshot>,
    }

    fn is_boss_process(pid: u32, cache: &mut HashMap<u32, bool>) -> bool {
        if let Some(&cached) = cache.get(&pid) {
            return cached;
        }
        let matched = unsafe {
            let Ok(proc_handle) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
                cache.insert(pid, false);
                return false;
            };
            let mut buf = vec![0u16; MAX_PATH as usize * 2];
            let mut size = buf.len() as u32;
            let ok = QueryFullProcessImageNameW(
                proc_handle,
                PROCESS_NAME_WIN32,
                PWSTR(buf.as_mut_ptr()),
                &mut size,
            )
            .is_ok();
            let _ = CloseHandle(proc_handle);
            if !ok {
                false
            } else {
                let path = String::from_utf16_lossy(&buf[..size as usize]);
                let file_name = path
                    .rsplit(['\\', '/'])
                    .next()
                    .unwrap_or("")
                    .to_ascii_lowercase();
                file_name == "boss-zhipin.exe"
            }
        };
        cache.insert(pid, matched);
        matched
    }

    pub(super) fn drawer_blocks_chat(sidebar: isize, snap: &BossWindowSnapshot, embedded: bool) -> bool {
        let drawer = HWND(sidebar as *mut c_void);
        let boss = HWND(snap.hwnd as *mut c_void);
        if sidebar == 0 || snap.hwnd == 0 || unsafe {
            !IsWindowVisible(drawer).as_bool() || !IsWindowVisible(boss).as_bool() || IsIconic(boss).as_bool()
        } {
            return false;
        }
        let Some((frame, _)) = read_window_frame_and_insets(boss) else { return false };
        let Some((bar, _)) = read_window_frame_and_insets(drawer) else { return false };
        super::chat_needs_space(frame, bar, embedded, snap.monitor.scale_factor())
    }

    fn read_window_frame_and_insets(hwnd: HWND) -> Option<(Rect, FrameInsets)> {
        unsafe {
            let mut win_rect = RECT::default();
            let outer_opt = if GetWindowRect(hwnd, &mut win_rect).is_ok() {
                let r = Rect::new(win_rect.left, win_rect.top, win_rect.right, win_rect.bottom);
                if r.is_valid() {
                    Some(r)
                } else {
                    None
                }
            } else {
                None
            };

            let mut dwm_rect = RECT::default();
            if DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                &mut dwm_rect as *mut RECT as *mut c_void,
                std::mem::size_of::<RECT>() as u32,
            )
            .is_ok()
            {
                let visible = Rect::new(dwm_rect.left, dwm_rect.top, dwm_rect.right, dwm_rect.bottom);
                if visible.is_valid() {
                    let mut visible = visible;
                    if let Some(outer) = outer_opt.filter(|_| IsZoomed(hwnd).as_bool()) {
                        let mut origin = POINT::default();
                        let mut client = RECT::default();
                        if GetClientRect(hwnd, &mut client).is_ok() && ClientToScreen(hwnd, &mut origin).as_bool() {
                            let bounds = Rect::new(origin.x, origin.y, origin.x + client.right, origin.y + client.bottom);
                            let layered = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32
                                & windows::Win32::UI::WindowsAndMessaging::WS_EX_LAYERED.0 != 0;
                            visible = FrameInsets::maximized_content(outer, visible, bounds, GetDpiForWindow(hwnd), layered);
                        }
                    }
                    let insets = outer_opt
                        .map(|outer| FrameInsets::from_window_and_visible(outer, visible))
                        .unwrap_or_default();
                    return Some((visible, insets));
                }
            }
            outer_opt.map(|outer| (outer, FrameInsets::default()))
        }
    }

    fn normal_position(hwnd: HWND) -> Option<Rect> {
        let mut placement = WINDOWPLACEMENT {
            length: std::mem::size_of::<WINDOWPLACEMENT>() as u32,
            ..Default::default()
        };
        unsafe { GetWindowPlacement(hwnd, &mut placement).ok()? };
        let r = placement.rcNormalPosition;
        let rect = Rect::new(r.left, r.top, r.right, r.bottom);
        rect.is_valid().then_some(rect)
    }

    fn window_arranged(hwnd: HWND) -> Option<bool> {
        // IsWindowArranged is optional on older Windows builds. User32 is already
        // loaded by the host; never load an external DLL to answer this query.
        type IsArranged = unsafe extern "system" fn(HWND) -> BOOL;
        static QUERY: OnceLock<Option<IsArranged>> = OnceLock::new();
        let query = QUERY.get_or_init(|| unsafe {
            let user32 = GetModuleHandleW(w!("user32.dll")).ok()?;
            let address = GetProcAddress(user32, s!("IsWindowArranged"))?;
            Some(std::mem::transmute::<unsafe extern "system" fn() -> isize, IsArranged>(address))
        });
        query.map(|read| unsafe { read(hwnd).as_bool() })
    }

    fn is_moving_or_sizing(hwnd: HWND) -> bool {
        unsafe {
            let tid = GetWindowThreadProcessId(hwnd, None);
            let mut info = GUITHREADINFO {
                cbSize: std::mem::size_of::<GUITHREADINFO>() as u32,
                ..Default::default()
            };
            tid != 0 && GetGUIThreadInfo(tid, &mut info).is_ok() && info.hwndMoveSize == hwnd
        }
    }

    unsafe extern "system" fn enum_boss_windows_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let ctx = &mut *(lparam.0 as *mut EnumContext);
        let mut pid: u32 = 0;
        GetWindowThreadProcessId(hwnd, Some(&mut pid as *mut u32));
        if pid == 0 || !is_boss_process(pid, &mut ctx.pid_cache) {
            return TRUE;
        }
        ctx.boss_running = true;

        let visible = IsWindowVisible(hwnd).as_bool();
        if !visible && !ctx.for_wake {
            return TRUE;
        }
        let ex_style = GetWindowLongW(hwnd, GWL_EXSTYLE);
        if (ex_style & (WS_EX_TOOLWINDOW.0 as i32)) != 0 {
            return TRUE;
        }

        let mut class_buf = [0u16; 128];
        let class_len = GetClassNameW(hwnd, &mut class_buf);
        let class_name = if class_len > 0 {
            String::from_utf16_lossy(&class_buf[..class_len as usize])
        } else {
            String::new()
        };

        let is_iconic = IsIconic(hwnd).as_bool();
        let (frame_rect, dwm_insets) = if is_iconic {
            let Some(normal_rect) = normal_position(hwnd) else {
                return TRUE;
            };
            (normal_rect, FrameInsets::default())
        } else {
            let Some(pair) = read_window_frame_and_insets(hwnd) else {
                return TRUE;
            };
            pair
        };
        if !is_eligible_boss_window(&class_name, visible || ctx.for_wake, frame_rect) {
            return TRUE;
        }

        let mut title_buf = [0u16; 256];
        let title_len = GetWindowTextW(hwnd, &mut title_buf);
        let title = if title_len > 0 {
            String::from_utf16_lossy(&title_buf[..title_len as usize])
        } else {
            String::new()
        };

        // Hidden Chromium helpers must never become docking or wake targets.
        if !visible && (!title.contains("BOSS直聘") || GetWindow(hwnd, GW_OWNER).is_ok()) {
            return TRUE;
        }
        let Some(monitor) = try_window_monitor(hwnd) else { return TRUE };
        ctx.candidates.push(BossWindowSnapshot {
            hwnd: hwnd.0 as isize,
            pid,
            class_name,
            title,
            frame_rect,
            dwm_insets,
            is_visible: visible,
            is_iconic,
            is_zoomed: !is_iconic && IsZoomed(hwnd).as_bool(),
            is_moving_or_sizing: !is_iconic && is_moving_or_sizing(hwnd),
            is_foreground: ctx.foreground_hwnd == hwnd,
            monitor,
        });

        TRUE
    }

    pub fn find_boss_main_window() -> (bool, Option<BossWindowSnapshot>) {
        find_boss_window(false)
    }

    pub(super) fn find_boss_window(for_wake: bool) -> (bool, Option<BossWindowSnapshot>) {
        let mut ctx = EnumContext {
            for_wake,
            pid_cache: HashMap::new(),
            boss_running: false,
            foreground_hwnd: unsafe { GetForegroundWindow() },
            candidates: Vec::new(),
        };

        unsafe {
            let _ = EnumWindows(
                Some(enum_boss_windows_proc),
                LPARAM(&mut ctx as *mut EnumContext as isize),
            );
        }

        // Prefer non-iconic genuine BOSS main workbench windows (title contains "BOSS直聘",
        // non-empty title) over minimized or auxiliary Chromium helper windows.
        ctx.candidates.sort_by(|a, b| {
            let a_active = !a.is_iconic;
            let b_active = !b.is_iconic;
            let a_boss = a.title.contains("BOSS直聘");
            let b_boss = b.title.contains("BOSS直聘");
            let a_titled = !a.title.trim().is_empty();
            let b_titled = !b.title.trim().is_empty();
            b_active
                .cmp(&a_active)
                .then_with(|| b_boss.cmp(&a_boss))
                .then_with(|| b_titled.cmp(&a_titled))
                .then_with(|| b.is_foreground.cmp(&a.is_foreground))
                .then_with(|| b.frame_rect.area().cmp(&a.frame_rect.area()))
        });

        (ctx.boss_running, choose_wake_target(ctx.candidates))
    }

    pub(super) fn choose_wake_target(windows: Vec<BossWindowSnapshot>) -> Option<BossWindowSnapshot> {
        if windows.len() == 1 {
            return windows.into_iter().next();
        }
        windows.into_iter().find(|w| w.is_visible)
    }

    fn monthly_viewport_active(snap: &BossWindowSnapshot) -> bool {
        unsafe {
            !windows::Win32::UI::WindowsAndMessaging::GetPropW(
                HWND(snap.hwnd as *mut c_void), w!("BossHostingDesktop.MonthlyViewport.v1"),
            ).is_invalid()
        }
    }

    pub(super) fn background_masked(snap: &BossWindowSnapshot) -> bool {
        unsafe {
            !windows::Win32::UI::WindowsAndMessaging::GetPropW(
                HWND(snap.hwnd as *mut c_void), w!("BossHostingDesktop.Background.v1"),
            ).is_invalid()
        }
    }

    pub(super) fn restore_minimized_boss(snap: &BossWindowSnapshot) -> bool {
        let hwnd = HWND(snap.hwnd as *mut c_void);
        unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            pid == snap.pid && IsWindowVisible(hwnd).as_bool() && IsIconic(hwnd).as_bool()
                && is_boss_process(pid, &mut HashMap::new()) && !background_masked(snap)
                && ShowWindowAsync(hwnd, SW_RESTORE).as_bool()
        }
    }

    pub(super) fn show_boss_async(snap: &BossWindowSnapshot) -> bool {
        let hwnd = HWND(snap.hwnd as *mut c_void);
        unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            if pid != snap.pid || !is_boss_process(pid, &mut HashMap::new())
                || IsWindowVisible(hwnd).as_bool() && !IsIconic(hwnd).as_bool()
            {
                return false;
            }
            let cmd = if IsIconic(hwnd).as_bool() { SW_RESTORE } else { SW_SHOW };
            ShowWindowAsync(hwnd, cmd).as_bool()
        }
    }

    pub(super) fn is_session_boss(session: u32, candidate: u32, name: &str) -> bool {
        candidate == session && name.eq_ignore_ascii_case("boss-zhipin.exe")
    }

    // EnumWindows can see no HWND at all after a tray close. Only inspect processes
    // on an explicit launch request, never on the recurring dock reconciliation path.
    fn session_boss_pids() -> Result<Vec<u32>, String> {
        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::System::RemoteDesktop::{
            WTSEnumerateProcessesW, WTSFreeMemory, WTS_PROCESS_INFOW,
        };

        let mut entries: *mut WTS_PROCESS_INFOW = std::ptr::null_mut();
        let mut count = 0;
        let unavailable = || "无法核对当前会话的 BOSS 进程，请手动打开 BOSS 后重试。".to_owned();
        unsafe {
            WTSEnumerateProcessesW(HANDLE::default(), 0, 1, &mut entries, &mut count)
                .map_err(|_| unavailable())?;
            if entries.is_null() {
                return Err(unavailable());
            }
            let rows = std::slice::from_raw_parts(entries, count as usize);
            let result = rows.iter().find(|p| p.ProcessId == std::process::id()).map(|own| {
                rows.iter().filter(|p| {
                    p.SessionId == own.SessionId && !p.pProcessName.is_null()
                        && p.pProcessName.to_string().is_ok_and(|name| {
                            is_session_boss(own.SessionId, p.SessionId, &name)
                        })
                }).map(|p| p.ProcessId).collect()
            });
            WTSFreeMemory(entries.cast());
            result.ok_or_else(unavailable)
        }
    }

    // A tray activation must target the running image itself, even if the
    // default installation directory now contains a different version.
    pub(super) fn matches_tray_image(path: &Path, birth: u64, expected: Option<(u64, &Path)>) -> bool {
        path.is_absolute()
            && path.file_name().is_some_and(|n| n.eq_ignore_ascii_case("boss-zhipin.exe"))
            && birth != 0
            && expected.is_none_or(|(born, image)| {
                born == birth && image.is_absolute()
                    && path.as_os_str().eq_ignore_ascii_case(image.as_os_str())
            })
    }

    fn live_image(pid: u32) -> Option<(PathBuf, u64)> {
        use windows::Win32::Foundation::FILETIME;
        use windows::Win32::System::Threading::{GetExitCodeProcess, GetProcessTimes};
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
            let mut buf = vec![0u16; 32768];
            let mut len = buf.len() as u32;
            let mut created = FILETIME::default();
            let mut exited = FILETIME::default();
            let mut kernel = FILETIME::default();
            let mut user = FILETIME::default();
            let mut code = 0;
            let live = QueryFullProcessImageNameW(
                handle, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut len,
            ).is_ok() && GetProcessTimes(
                handle, &mut created, &mut exited, &mut kernel, &mut user,
            ).is_ok() && GetExitCodeProcess(handle, &mut code).is_ok() && code == 259; // STILL_ACTIVE
            let _ = CloseHandle(handle);
            if !live {
                return None;
            }
            let path = PathBuf::from(String::from_utf16(&buf[..len as usize]).ok()?);
            let birth = (u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime);
            Some((path, birth))
        }
    }

    pub(super) fn activate_existing_client(
        dock: &super::DockManager, pid: Option<u32>, expected: Option<(u64, &Path)>,
    ) -> Result<(), String> {
        let invalid = || "无法核对当前 BOSS 实例，请手动打开客户端。".to_owned();
        let pids = session_boss_pids()?;
        let pid = match pid {
            Some(id) if pids.contains(&id) => id,
            Some(_) => return Err(invalid()),
            None => {
                // Manual wake with no HWND: only proceed if every Electron process
                // in this session resolves to the same live image.
                let first = *pids.first().ok_or_else(invalid)?;
                let (path, _) = live_image(first).ok_or_else(invalid)?;
                if !pids.iter().all(|&id| live_image(id).is_some_and(|(p, _)| p == path)) {
                    return Err(invalid());
                }
                first
            }
        };
        let (path, birth) = live_image(pid).ok_or_else(invalid)?;
        if !matches_tray_image(&path, birth, expected) || !path.is_file() {
            return Err(invalid());
        }
        // A simultaneous menu action and a self-check should send only one
        // second-instance notification. No render switches or updater arguments.
        static LAST: std::sync::Mutex<Option<(PathBuf, std::time::Instant)>> = std::sync::Mutex::new(None);
        let mut last = LAST.lock().map_err(|_| invalid())?;
        if last.as_ref().is_some_and(|(p, at)| p == &path && at.elapsed() < Duration::from_millis(900)) {
            return Ok(());
        }
        let mut command = std::process::Command::new(&path);
        command.current_dir(path.parent().ok_or_else(invalid)?);
        if live_image(pid).as_ref() != Some(&(path.clone(), birth)) {
            return Err(invalid());
        }
        command.spawn().map_err(|_| "无法唤醒 BOSS，请手动打开客户端。".to_owned())?;
        *last = Some((path, std::time::Instant::now()));
        dock.request_boss_launch_focus();
        Ok(())
    }

    pub fn launch_or_wake_boss_client(
        dock: &super::DockManager,
        verified_path: Option<&Path>,
        startup: bool,
    ) -> Result<String, String> {
        let (running, existing) = find_boss_window(true);
        if let Some(snap) = existing {
            if !snap.is_visible {
                if startup {
                    // Do not SW_SHOW here. The sidecar must see the original tray
                    // state to check the same process and business surface.
                    return Ok("waiting_for_boss_window".into());
                }
                activate_existing_client(dock, Some(snap.pid), None)?;
                return Ok(format!("restoring_boss_hwnd:{}", snap.hwnd));
            }
            if snap.is_iconic {
                let _ = maximize_boss_window_on_current_monitor(snap.hwnd, true);
            }
            if let Ok(mut g) = dock.inner.lock() {
                g.boss_focus_until = None;
            }
            if snap.is_iconic || !snap.is_foreground {
                bring_window_to_foreground_raw(snap.hwnd);
            }
            signal_reconcile_now();
            return Ok(format!("reused_existing_boss_hwnd:{}", snap.hwnd));
        }
        if running || !session_boss_pids()?.is_empty() {
            if !startup {
                activate_existing_client(dock, None, None)?;
            }
            return Ok("waiting_for_boss_window".into());
        }
        let path = match verified_path {
            Some(path) => spawn_boss(path)?,
            None => launch_boss_client()?,
        };
        dock.request_boss_launch_focus();
        Ok(path)
    }

    pub fn launch_boss_client() -> Result<String, String> {
        let mut candidates: Vec<PathBuf> = Vec::new();
        if let Ok(custom) = std::env::var("BOSS_ZHIPIN_EXE") {
            if !custom.trim().is_empty() {
                candidates.push(PathBuf::from(custom));
            }
        }
        candidates.push(PathBuf::from(
            r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe",
        ));
        candidates.push(PathBuf::from(r"C:\APP\BOSS直聘\boss-zhipin.exe"));
        candidates.push(PathBuf::from(
            r"D:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe",
        ));
        if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
            candidates.push(
                PathBuf::from(&local_app)
                    .join("Programs")
                    .join("boss-zhipin")
                    .join("boss-zhipin.exe"),
            );
        }
        if let Ok(pf) = std::env::var("ProgramFiles") {
            candidates.push(
                PathBuf::from(&pf)
                    .join("BOSS直聘")
                    .join("boss-zhipin")
                    .join("boss-zhipin.exe"),
            );
            candidates.push(
                PathBuf::from(&pf)
                    .join("boss-zhipin")
                    .join("boss-zhipin.exe"),
            );
        }
        if let Ok(pf86) = std::env::var("ProgramFiles(x86)") {
            candidates.push(
                PathBuf::from(&pf86)
                    .join("BOSS直聘")
                    .join("boss-zhipin")
                    .join("boss-zhipin.exe"),
            );
        }

        let search_dirs = vec![
            PathBuf::from(r"C:\APP\BOSS直聘\boss-zhipin"),
            PathBuf::from(r"C:\APP\BOSS直聘"),
            PathBuf::from(r"D:\APP\BOSS直聘\boss-zhipin"),
            PathBuf::from(r"D:\APP\BOSS直聘"),
        ];

        let Some(path) = discover_boss_exe_in_paths(&candidates, &search_dirs) else {
            return Err(
                "未找到 BOSS 直聘官方客户端（boss-zhipin.exe），请先安装或手动启动一次"
                    .to_string(),
            );
        };

        spawn_boss(&path)
    }

    // Rendering flags belong to the process, independent of display and fallback settings.
    pub(super) fn boss_command(path: &Path) -> std::process::Command {
        let mut cmd = std::process::Command::new(path);
        cmd.args([
            "--disable-features=CalculateNativeWinOcclusion",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]);
        if let Some(parent) = path.parent() {
            cmd.current_dir(parent);
        }
        cmd
    }

    pub(super) fn spawn_boss(path: &Path) -> Result<String, String> {
        let mut cmd = boss_command(path);
        let mut child = cmd.spawn().map_err(|e| format!("BOSS 启动失败，{e}"))?;

        // Wake the dock reconciler immediately and during Electron warm-up so docking attaches
        // and enforces first-launch maximize+pin promptly as soon as BOSS creates its main window.
        signal_reconcile_now();
        std::thread::spawn(move || {
            let started = std::time::Instant::now();
            for _ in 0..60 {
                std::thread::sleep(Duration::from_millis(400));
                signal_reconcile_now();
                if !matches!(child.try_wait(), Ok(None)) { break; }
                let Some(snap) = find_boss_window(true).1 else { continue };
                if snap.pid != child.id() { break; }
                // Once shown, let the user minimize or close it without interference.
                if snap.is_visible && !snap.is_iconic && !snap.title.trim().is_empty() { break; }
                if started.elapsed() >= Duration::from_secs(2) && snap.title.contains("BOSS直聘") {
                    show_boss_async(&snap);
                    signal_reconcile_now();
                    break;
                }
            }
        });

        Ok(path.to_string_lossy().to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::dock_geometry::{FrameInsets, MonitorWorkArea, Rect};

    #[cfg(windows)]
    #[test]
    fn boss_process_always_receives_all_render_switches() {
        let path = Path::new(r"C:\Program Files\BOSS\boss-zhipin.exe");
        let cmd = win_imp::boss_command(path);
        assert_eq!(cmd.get_program(), path.as_os_str());
        assert_eq!(cmd.get_current_dir(), path.parent());
        let args: Vec<_> = cmd.get_args().map(|arg| arg.to_str().unwrap()).collect();
        assert_eq!(args, [
            "--disable-features=CalculateNativeWinOcclusion",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]);
    }

    #[cfg(windows)]
    #[test]
    fn tray_only_launch_guard_checks_session_and_exact_executable() {
        assert!(win_imp::is_session_boss(4, 4, "BOSS-Zhipin.exe"));
        assert!(!win_imp::is_session_boss(4, 3, "boss-zhipin.exe"));
        assert!(!win_imp::is_session_boss(4, 4, "boss-zhipin-daemon.exe"));
        assert!(!win_imp::is_session_boss(4, 4, "other-boss-zhipin.exe"));
    }

    #[cfg(windows)]
    #[test]
    fn tray_activation_requires_same_image_and_creation_time() {
        let image = Path::new(r"C:\app\BOSS-ZHIPIN.exe");
        let expected = Path::new(r"c:\app\boss-zhipin.exe");
        assert!(win_imp::matches_tray_image(image, 11, Some((11, expected))));
        assert!(!win_imp::matches_tray_image(image, 12, Some((11, expected))));
        assert!(!win_imp::matches_tray_image(image, 11, Some((11, Path::new(r"D:\app\boss-zhipin.exe")))));
        assert!(!win_imp::matches_tray_image(Path::new(r"C:\app\other.exe"), 11, None));
        assert!(!win_imp::matches_tray_image(Path::new("boss-zhipin.exe"), 11, None));
        assert!(!win_imp::matches_tray_image(image, 0, None));
    }

    #[cfg(windows)]
    #[test]
    fn wake_prefers_visible_and_rejects_ambiguous_hidden_windows() {
        let mut hidden = sample_boss_snapshot();
        hidden.is_visible = false;
        let visible = sample_boss_snapshot();
        assert!(!win_imp::choose_wake_target(vec![hidden.clone()]).unwrap().is_visible);
        assert!(win_imp::choose_wake_target(vec![hidden.clone(), hidden.clone()]).is_none());
        assert!(win_imp::choose_wake_target(vec![hidden, visible]).unwrap().is_visible);
    }

    #[cfg(windows)]
    #[test]
    #[ignore = "manual: show one already hidden BOSS window, never launch or terminate"]
    fn restore_existing_boss_window_only() {
        let pid: u32 = std::env::var("TEST_HIDDEN_BOSS_PID").unwrap().parse().unwrap();
        let snap = win_imp::find_boss_window(true).1.unwrap();
        assert_eq!(snap.pid, pid);
        assert!(!snap.is_visible);
        assert!(win_imp::find_boss_main_window().1.is_none());
        assert!(win_imp::show_boss_async(&snap));
        for _ in 0..50 {
            std::thread::sleep(std::time::Duration::from_millis(100));
            if let Some(shown) = win_imp::find_boss_main_window().1 {
                assert_eq!((shown.pid, shown.hwnd), (pid, snap.hwnd));
                assert!(shown.is_visible && !shown.is_iconic);
                return;
            }
        }
        panic!("BOSS window did not become visible");
    }

    #[test]
    fn restart_wait_restores_docking_on_close_or_missing_webview() {
        let mut wait = RestartWait::default();
        let now = std::time::Instant::now();
        let later = now + std::time::Duration::from_secs(8);
        assert!(!wait.active(now));
        wait.set("first".into(), true, now);
        assert!(wait.active(now));
        assert!(wait.needs_show(0));
        wait.set("first".into(), true, later);
        assert!(!wait.needs_show(0));
        assert!(wait.needs_show(137));
        assert!(!wait.needs_show(137));
        assert!(wait.active(now + std::time::Duration::from_secs(16)));
        assert!(!wait.active(now + std::time::Duration::from_secs(20)));
        wait.set("next".into(), true, later);
        wait.set("first".into(), false, later);
        assert!(wait.active(later));
        assert!(wait.needs_show(137));
        wait.set("next".into(), false, later);
        assert!(!wait.active(later));
    }

    #[cfg(windows)]
    #[test]
    fn boss_launch_focus_is_once_only_and_expires() {
        let mut dock = DockInner::new();
        let now = std::time::Instant::now();
        let deadline = now + std::time::Duration::from_secs(15);
        let mut snap = sample_boss_snapshot();
        snap.is_foreground = false;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), None);
        dock.boss_focus_until = Some(deadline);
        assert_eq!(dock.take_launch_focus(None, now), None);
        snap.is_visible = false;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), None);
        snap.is_visible = true;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), Some(snap.hwnd));
        snap.hwnd += 1;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), None);
        dock.boss_focus_until = Some(deadline);
        snap.is_foreground = true;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), None);
        snap.is_foreground = false;
        assert_eq!(dock.take_launch_focus(Some(&snap), now), None);
        dock.boss_focus_until = Some(deadline);
        assert_eq!(dock.take_launch_focus(Some(&snap), deadline), None);
        assert!(dock.boss_focus_until.is_none());
    }

    #[cfg(windows)]
    #[test]
    fn transient_window_loss_does_not_float_or_restore_the_drawer() {
        let mut dock = DockInner::new();
        let now = std::time::Instant::now();
        assert!(!dock.hold_missing_window(true, now));
        dock.last_snapshot = Some(sample_boss_snapshot());
        assert!(dock.hold_missing_window(true, now));
        assert!(dock.hold_missing_window(true, now + std::time::Duration::from_millis(250)));
        assert!(!dock.hold_missing_window(false, now + std::time::Duration::from_millis(300)));
        assert!(dock.hold_missing_window(true, now + std::time::Duration::from_millis(500)));
        assert!(!dock.hold_missing_window(true, now + std::time::Duration::from_millis(1250)));
    }

    #[cfg(windows)]
    #[test]
    fn tray_follow_requires_a_linked_live_process_and_preserves_user_choice() {
        let mut dock = DockInner::new();
        let t = std::time::Instant::now();
        let later = t + std::time::Duration::from_millis(200);
        assert!(!dock.follow_tray(true, true, later));
        dock.last_snapshot = Some(sample_boss_snapshot());
        assert!(dock.hold_missing_window(true, t));
        assert!(!dock.follow_tray(true, true, t));
        assert!(dock.follow_tray(true, true, later));
        assert!(dock.follow_tray(true, true, t + std::time::Duration::from_secs(15)));
        assert!(!dock.follow_tray(false, true, later));
        assert!(!dock.user_hidden);
        assert!(!dock.follow_tray(true, false, later));
        dock.user_hidden = true;
        assert!(dock.follow_tray(true, true, later));
        assert!(!dock.follow_tray(false, true, later));
        assert!(dock.user_hidden);
        dock.standalone_auth = true;
        assert!(!dock.follow_tray(true, true, later));
        dock.standalone_auth = false;
        dock.bootstrap_hold = true;
        assert!(!dock.follow_tray(true, true, later));
    }

    fn sample_boss_snapshot() -> BossWindowSnapshot {
        BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 4242,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(100, 80, 1300, 920),
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: MonitorWorkArea::default(),
        }
    }

    #[cfg(windows)]
    #[test]
    fn second_launch_from_tray_keeps_drawer_until_real_hwnd_and_resumes_following() {
        use std::time::{Duration, Instant};
        let mut g = DockInner::new();
        let old = sample_boss_snapshot();
        g.last_snapshot = Some(old.clone());
        let now = Instant::now();
        // A new launch may precede the first missing-window tick.
        assert_eq!(g.plan_reopen(None, false, now), ReopenAction::Wake(old.pid));
        assert!(g.keep_reopened_panel(None));
        assert_eq!(g.plan_reopen(None, false, now + Duration::from_secs(1)), ReopenAction::AlreadyRequested);
        assert_eq!(g.plan_reopen(None, false, now + Duration::from_secs(4)), ReopenAction::Wake(old.pid));
        let mut new = old.clone();
        new.hwnd += 1;
        new.is_visible = false;
        assert!(g.keep_reopened_panel(Some(&new)));
        new.is_visible = true;
        assert!(!g.keep_reopened_panel(Some(&new)));
        assert!(g.reopen_requested.is_none());
        assert!(!g.keep_reopened_panel(None));
        g.hold_missing_window(true, now);
        assert!(g.follow_tray(true, true, now + Duration::from_secs(1)));
    }

    #[cfg(windows)]
    #[test]
    fn second_launch_preserves_login_restart_and_background() {
        let mut g = DockInner::new();
        let now = std::time::Instant::now();
        g.last_snapshot = Some(sample_boss_snapshot());
        g.bootstrap_hold = true;
        assert_eq!(g.plan_reopen(None, false, now), ReopenAction::Panel);
        g.bootstrap_hold = false;
        g.standalone_auth = true;
        assert_eq!(g.plan_reopen(None, false, now), ReopenAction::Panel);
        g.standalone_auth = false;
        g.restart_wait.set("test".into(), true, now);
        assert_eq!(g.plan_reopen(None, false, now), ReopenAction::Panel);
        g.restart_wait.set("test".into(), false, now);
        assert_eq!(g.plan_reopen(None, true, now), ReopenAction::Background);
        assert!(g.reopen_requested.is_none());
    }

    #[cfg(windows)]
    #[test]
    fn second_launch_restores_minimized_without_a_tray_launch() {
        let mut g = DockInner::new();
        let now = std::time::Instant::now();
        let mut snap = sample_boss_snapshot();
        snap.is_iconic = true;
        assert_eq!(g.plan_reopen(Some(&snap), false, now), ReopenAction::Restore);
        assert!(g.keep_reopened_panel(Some(&snap)));
        snap.is_iconic = false;
        assert!(!g.keep_reopened_panel(Some(&snap)));
        assert_eq!(g.plan_reopen(Some(&snap), false, now), ReopenAction::Panel);
        assert_eq!(g.last_snapshot.as_ref().unwrap().hwnd, snap.hwnd);
        assert!(g.reopen_requested.is_none());
    }

    #[cfg(windows)]
    #[test]
    fn second_launch_without_prior_instance_never_starts_a_new_client() {
        let mut g = DockInner::new();
        assert_eq!(g.plan_reopen(None, false, std::time::Instant::now()), ReopenAction::Panel);
        assert!(g.keep_reopened_panel(None));
        g.user_hidden = true;
        assert!(!g.keep_reopened_panel(None));
        assert!(g.reopen_requested.is_none());
    }

    #[test]
    fn chat_space_checks_actual_overlap_and_scaled_split() {
        let boss = Rect::new(0, 0, 1372, 1042);
        assert!(chat_needs_space(boss, Rect::new(1090, 0, 1600, 1042), false, 1.5));
        assert!(!chat_needs_space(boss, Rect::new(1372, 0, 1800, 1042), false, 1.5));
        assert!(!chat_needs_space(boss, Rect::new(0, 0, 400, 1042), false, 1.5));
        let adjacent = Rect::new(1372, 0, 1942, 1042);
        assert!(chat_needs_space(boss, adjacent, true, 1.5));
        assert!(!chat_needs_space(boss, adjacent, true, 1.0));
        assert!(chat_needs_space(Rect::new(-1400, 80, -100, 900),
                                 Rect::new(-520, 80, -1, 900), false, 1.0));
    }

    #[test]
    fn hover_leave_requires_sustained_exit_and_resets_on_reentry() {
        let mut watch = HoverLeave::default();
        let t = std::time::Instant::now();
        let at = |ms| t + std::time::Duration::from_millis(ms);
        assert!(!watch.due(t, true));
        assert!(!watch.due(at(349), true));
        assert!(!watch.due(at(400), false));
        assert!(!watch.due(at(800), true));
        assert!(watch.due(at(1150), true));
    }

    #[test]
    fn test_expand_from_strip_if_collapsed_transitions_only_from_strip() {
        let dock = DockManager::new();
        // DetachedHidden -> no-op
        assert!(dock.expand_from_strip_if_collapsed().unwrap().is_none());

        // First attach to BOSS -> enters DockedDrawer by default (with NOACTIVATE preserved)
        let snap = sample_boss_snapshot();
        {
            let mut g = dock.inner.lock().unwrap();
            let placement = g.sm.reconcile(Some(&snap));
            assert_eq!(placement.mode, DockMode::DockedDrawer);
            g.last_snapshot = Some(snap.clone());
        }
        assert_eq!(dock.current_mode(), DockMode::DockedDrawer);
        // Already DockedDrawer -> no-op
        assert!(dock.expand_from_strip_if_collapsed().unwrap().is_none());

        // User collapses to DockedStrip
        {
            let mut g = dock.inner.lock().unwrap();
            let (placement, _) = g.sm.collapse_to_strip(Some(&snap));
            assert_eq!(placement.mode, DockMode::DockedStrip);
        }
        assert_eq!(dock.current_mode(), DockMode::DockedStrip);

        // Critical alert auto-expand: DockedStrip -> DockedDrawer with NOACTIVATE preserved
        let expanded = dock
            .expand_from_strip_if_collapsed()
            .unwrap()
            .expect("should auto-expand from DockedStrip");
        assert_eq!(expanded.mode, DockMode::DockedDrawer);
        assert!(!expanded.focus_input_mode);
        assert_eq!(dock.current_mode(), DockMode::DockedDrawer);

        // Already DockedDrawer -> no-op
        assert!(dock.expand_from_strip_if_collapsed().unwrap().is_none());
    }

    #[test]
    fn test_dock_manager_pointer_leave_pin_and_fullscreen_transitions() {
        let dock = DockManager::new();
        let windowed = sample_boss_snapshot();
        {
            let mut g = dock.inner.lock().unwrap();
            let placement = g.sm.reconcile(Some(&windowed));
            g.last_snapshot = Some(windowed.clone());
            g.last_event.mode = placement.mode;
            g.last_event.is_pinned = placement.is_pinned;
            g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
            g.last_event.dock_side = placement.dock_side;
        }
        assert_eq!(dock.current_mode(), DockMode::DockedDrawer);
        assert!(!dock.current_status().is_pinned);
        assert_eq!(dock.current_status().dock_side, DockSide::RightExternal);

        // Pointer leaves unpinned drawer -> auto-collapses to 10px strip
        let left_ev = dock
            .handle_pointer_leave()
            .unwrap()
            .expect("unpinned drawer should collapse on pointer leave");
        assert_eq!(left_ev.mode, DockMode::DockedStrip);
        assert!(!left_ev.is_pinned);

        // Pointer enters strip -> expands outward preserving NOACTIVATE (focus_input_mode=false)
        let enter_ev = dock
            .handle_pointer_enter()
            .unwrap()
            .expect("strip should expand on pointer enter");
        assert_eq!(enter_ev.mode, DockMode::DockedDrawer);
        assert!(!enter_ev.focus_input_mode);

        // Pin -> pointer leave must keep drawer expanded
        let pinned_ev = dock.set_pinned(true).unwrap();
        assert!(pinned_ev.is_pinned);
        assert_eq!(pinned_ev.mode, DockMode::DockedDrawer);
        assert_eq!(pinned_ev.dock_side, DockSide::RightExternal);
        assert!(dock.handle_pointer_leave().unwrap().is_none());

        // Fullscreen BOSS -> auto-switches to embedded right pinned; exiting restores pinned external
        let mut zoomed = windowed.clone();
        zoomed.frame_rect = Rect::new(0, 0, 1920, 1040);
        zoomed.is_zoomed = true;
        {
            let mut g = dock.inner.lock().unwrap();
            let p_full = g.sm.reconcile(Some(&zoomed));
            g.last_snapshot = Some(zoomed.clone());
            g.last_event.mode = p_full.mode;
            g.last_event.is_pinned = p_full.is_pinned;
            g.last_event.is_fullscreen_embedded = p_full.is_fullscreen_embedded;
            g.last_event.dock_side = p_full.dock_side;
        }
        let full_status = dock.current_status();
        assert_eq!(full_status.mode, DockMode::PinnedSplit);
        assert!(full_status.is_pinned);
        assert!(full_status.is_fullscreen_embedded);
        assert_eq!(full_status.dock_side, DockSide::RightEmbedded);
        assert!(dock.handle_pointer_leave().unwrap().is_none());

        // Exit fullscreen -> returns to external dock and preserves user's pinned preference
        {
            let mut g = dock.inner.lock().unwrap();
            let p_win = g.sm.reconcile(Some(&windowed));
            g.last_snapshot = Some(windowed.clone());
            g.last_event.mode = p_win.mode;
            g.last_event.is_pinned = p_win.is_pinned;
            g.last_event.is_fullscreen_embedded = p_win.is_fullscreen_embedded;
            g.last_event.dock_side = p_win.dock_side;
        }
        let restored = dock.current_status();
        assert_eq!(restored.mode, DockMode::DockedDrawer);
        assert!(restored.is_pinned);
        assert!(!restored.is_fullscreen_embedded);
        assert_eq!(restored.dock_side, DockSide::RightExternal);

        // Unpin -> pointer leave collapses again
        let unpinned_ev = dock.set_pinned(false).unwrap();
        assert!(!unpinned_ev.is_pinned);
        let collapsed_ev = dock
            .handle_pointer_leave()
            .unwrap()
            .expect("unpinned drawer should collapse after unpin");
        assert_eq!(collapsed_ev.mode, DockMode::DockedStrip);
    }

    #[test]
    fn test_dock_manager_wide_non_fullscreen_external_dock_and_fullscreen_roundtrip() {
        let dock = DockManager::new();
        let mon_175 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        let wide_boss = BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 4242,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(0, 10, 2358, 1501),
            dwm_insets: FrameInsets {
                left: 12,
                top: 0,
                right: 12,
                bottom: 12,
            },
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: mon_175,
        };

        {
            let mut g = dock.inner.lock().unwrap();
            let placement = g.sm.reconcile(Some(&wide_boss));
            assert_eq!(placement.mode, DockMode::DockedDrawer);
            assert_eq!(placement.dock_side, DockSide::RightExternal);
            assert!(!placement.folded_inward);
            // Windowed mode never resizes BOSS and never clamps leftward onto BOSS.
            assert!(placement.boss_adjust_rect.is_none());
            assert!(placement.boss_target_rect.is_none());
            let sb = placement.sidebar_rect.expect("must place sidebar");
            assert_eq!(sb.left, wide_boss.frame_rect.right);
            assert_eq!(sb, Rect::new(2358, 10, 3023, 1501));

            g.last_snapshot = Some(wide_boss.clone());
            g.last_event.mode = placement.mode;
            g.last_event.folded_inward = placement.folded_inward;
            g.last_event.dock_side = placement.dock_side;
            g.last_event.is_pinned = placement.is_pinned;
            g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        }
        assert_eq!(dock.current_status().dock_side, DockSide::RightExternal);
        assert!(!dock.current_status().folded_inward);

        // Pinning keeps external dock without folding inward
        let pinned_ev = dock.set_pinned(true).unwrap();
        assert!(pinned_ev.is_pinned);
        assert_eq!(pinned_ev.dock_side, DockSide::RightExternal);
        assert!(!pinned_ev.folded_inward);

        // Maximizing enters joint pseudo-fullscreen (BOSS [0..1895] + sidebar [1895..2560])
        let mut zoomed = wide_boss.clone();
        zoomed.frame_rect = Rect::new(0, 0, 2560, 1520);
        zoomed.is_zoomed = true;
        {
            let mut g = dock.inner.lock().unwrap();
            let p_full = g.sm.reconcile(Some(&zoomed));
            assert!(p_full.is_fullscreen_embedded);
            assert!(p_full.is_pinned);
            assert_eq!(p_full.boss_target_rect, Some(Rect::new(0, 0, 1895, 1520)));
            assert_eq!(p_full.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1520)));
            g.last_snapshot = Some(zoomed);
        }
        // Dragging BOSS back to its windowed rect keeps the user-chosen position.
        {
            let mut g = dock.inner.lock().unwrap();
            let p_back = g.sm.reconcile(Some(&wide_boss));
            assert!(!p_back.is_fullscreen_embedded);
            assert_eq!(p_back.dock_side, DockSide::RightExternal);
            assert!(!p_back.folded_inward);
            assert!(p_back.boss_target_rect.is_none());
            assert!(p_back.boss_adjust_rect.is_none());
            assert_eq!(p_back.sidebar_rect, Some(Rect::new(2358, 10, 2560, 1501)));
        }
    }

    #[test]
    fn test_standalone_auth_mode_isolates_docking_and_resumes_on_exit() {
        let dock = DockManager::new();
        let windowed = sample_boss_snapshot();
        {
            let mut g = dock.inner.lock().unwrap();
            g.last_snapshot = Some(windowed.clone());
        }

        // Entering standalone auth mode detaches from BOSS and enables keyboard focus
        let auth_ev = dock.set_standalone_auth_mode(true).unwrap();
        assert!(auth_ev.standalone_auth);
        assert!(!auth_ev.attached);
        assert!(auth_ev.focus_input_mode);
        assert_eq!(auth_ev.mode, DockMode::DetachedHidden);
        assert!(dock.is_standalone_auth());

        // Hover/pin/strip events are ignored while in standalone auth mode
        assert!(dock.handle_pointer_enter().unwrap().is_none());
        assert!(dock.handle_pointer_leave().unwrap().is_none());
        assert!(dock.expand_from_strip_if_collapsed().unwrap().is_none());
        assert!(dock.set_pinned(true).unwrap().standalone_auth);

        // Exiting standalone auth mode seamlessly restores BOSS companion docking
        let docked_ev = dock.set_standalone_auth_mode(false).unwrap();
        assert!(!docked_ev.standalone_auth);
        assert!(docked_ev.attached);
        assert!(!docked_ev.focus_input_mode);
        assert_eq!(docked_ev.mode, DockMode::DockedDrawer);
        assert!(!dock.is_standalone_auth());
    }

    #[test]
    fn test_resize_standalone_auth_window_clamps_and_persists_height() {
        let dock = DockManager::new();
        dock.set_standalone_auth_mode(true).unwrap();
        dock.resize_standalone_auth_window(560, false).unwrap();
        {
            let g = dock.inner.lock().unwrap();
            assert_eq!(g.standalone_logical_height, 560);
        }
        dock.resize_standalone_auth_window(120, true).unwrap();
        {
            let g = dock.inner.lock().unwrap();
            assert_eq!(g.standalone_logical_height, STANDALONE_AUTH_MIN_LOGICAL_HEIGHT);
        }
        dock.resize_standalone_auth_window(2000, false).unwrap();
        {
            let g = dock.inner.lock().unwrap();
            assert_eq!(g.standalone_logical_height, STANDALONE_AUTH_MAX_LOGICAL_HEIGHT);
        }
    }

    #[test]
    fn test_discover_boss_exe_in_paths_scans_directory_tree() {
        let tmp = std::env::temp_dir().join(format!(
            "boss_hosting_discover_test_{}",
            std::process::id()
        ));
        let nested = tmp.join("boss-zhipin");
        let _ = std::fs::create_dir_all(&nested);
        let fake_exe = nested.join("boss-zhipin.exe");
        std::fs::write(&fake_exe, b"stub").unwrap();

        let found = discover_boss_exe_in_paths(&[], &[tmp.clone()]);
        assert_eq!(found, Some(fake_exe));

        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_dock_manager_collapsed_maximize_and_expanded_maximize_then_collapse_175dpi() {
        let dock = DockManager::new();
        let mon_175 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1516),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        let windowed = BossWindowSnapshot {
            hwnd: 0x9100,
            pid: 5150,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(140, 80, 1900, 1380),
            dwm_insets: FrameInsets {
                left: 12,
                top: 0,
                right: 12,
                bottom: 12,
            },
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: mon_175,
        };

        // Scenario A: Collapsed in windowed mode -> maximize BOSS -> stays 18px right-edge strip
        {
            let mut g = dock.inner.lock().unwrap();
            let _ = g.sm.reconcile(Some(&windowed));
            g.last_snapshot = Some(windowed.clone());
        }
        let strip_ev = dock.set_mode(DockMode::DockedStrip).unwrap();
        assert_eq!(strip_ev.mode, DockMode::DockedStrip);

        let mut zoomed = windowed.clone();
        zoomed.frame_rect = Rect::new(0, 0, 2560, 1516);
        zoomed.is_zoomed = true;
        {
            let mut g = dock.inner.lock().unwrap();
            let placement = g.sm.reconcile(Some(&zoomed));
            assert_eq!(placement.mode, DockMode::DockedStrip);
            assert!(placement.is_fullscreen_embedded);
            assert_eq!(placement.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));
            assert_eq!(placement.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
            g.last_snapshot = Some(zoomed.clone());
            g.last_event.mode = placement.mode;
            g.last_event.is_fullscreen_embedded = placement.is_fullscreen_embedded;
        }
        assert_eq!(dock.current_mode(), DockMode::DockedStrip);
        assert!(dock.current_status().is_fullscreen_embedded);

        // Scenario B: Expanded in windowed mode -> maximize BOSS -> then collapse -> 18px strip + wide BOSS
        let dock2 = DockManager::new();
        {
            let mut g = dock2.inner.lock().unwrap();
            let _ = g.sm.reconcile(Some(&windowed));
            let p_full = g.sm.reconcile(Some(&zoomed));
            assert_eq!(p_full.mode, DockMode::PinnedSplit);
            assert_eq!(p_full.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));
            g.last_snapshot = Some(zoomed);
        }
        let collapsed_full = dock2.set_mode(DockMode::DockedStrip).unwrap();
        assert_eq!(collapsed_full.mode, DockMode::DockedStrip);
        assert!(collapsed_full.is_fullscreen_embedded);
        {
            let mut g = dock2.inner.lock().unwrap();
            let widened = BossWindowSnapshot {
                frame_rect: Rect::new(0, 0, 2542, 1516),
                is_zoomed: true,
                ..windowed
            };
            let p_after = g.sm.reconcile(Some(&widened));
            assert_eq!(p_after.mode, DockMode::DockedStrip);
            assert_eq!(p_after.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
            assert_eq!(p_after.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));
        }
    }

    #[test]
    fn test_bootstrap_watchdog_and_logged_in_without_boss_stay_visible() {
        let dock = DockManager::new();
        dock.set_bootstrap_hold(true);
        assert!(dock.is_bootstrap_hold());

        // Watchdog triggers while still bootstrapping
        assert!(dock.ensure_visible_if_bootstrapping());
        assert!(dock.is_bootstrap_hold());

        // Resolving to logged-in mode while BOSS is NOT running must enter visible floating drawer
        let ev = dock.set_standalone_auth_mode(false).unwrap();
        assert!(!dock.is_bootstrap_hold());
        assert!(!dock.is_standalone_auth());
        assert!(dock.is_floating_visible());
        assert!(!ev.attached);
        assert_eq!(ev.mode, DockMode::DockedDrawer);
        // Once bootstrap resolved, watchdog is a no-op
        assert!(!dock.ensure_visible_if_bootstrapping());

        // Explicit show_and_focus_main_window recovers even after user_hidden=true
        let _ = dock.set_mode(DockMode::DetachedHidden).unwrap();
        assert!(!dock.is_floating_visible());
        let (shown_ev, show_in_taskbar) = dock.show_and_focus_main_window().unwrap();
        assert!(show_in_taskbar);
        assert!(dock.is_floating_visible());
        assert_eq!(shown_ev.mode, DockMode::DockedDrawer);
        assert!(!shown_ev.attached);
    }

    #[test]
    fn test_show_and_focus_main_window_expands_collapsed_strip_and_keeps_standalone_auth() {
        let dock = DockManager::new();
        let snap = sample_boss_snapshot();
        {
            let mut g = dock.inner.lock().unwrap();
            let _ = g.sm.reconcile(Some(&snap));
            g.last_snapshot = Some(snap.clone());
        }
        let strip_ev = dock.set_mode(DockMode::DockedStrip).unwrap();
        assert_eq!(strip_ev.mode, DockMode::DockedStrip);

        let (expanded_ev, show_in_taskbar) = dock.show_and_focus_main_window().unwrap();
        assert!(!show_in_taskbar);
        assert!(expanded_ev.attached);
        assert_eq!(expanded_ev.mode, DockMode::DockedDrawer);

        // Standalone auth mode stays in standalone auth with taskbar visible on show/focus
        let _ = dock.set_standalone_auth_mode(true).unwrap();
        let (auth_ev, auth_taskbar) = dock.show_and_focus_main_window().unwrap();
        assert!(auth_taskbar);
        assert!(auth_ev.standalone_auth);
    }

    #[test]
    fn test_dock_manager_first_launch_forces_pin_on_login_exit_and_respects_manual_unpin_until_relogin() {
        let dock = DockManager::new();
        let snap = sample_boss_snapshot();
        {
            let mut g = dock.inner.lock().unwrap();
            g.last_snapshot = Some(snap.clone());
        }

        // Start in standalone auth (unauthenticated login window)
        let auth_ev = dock.set_standalone_auth_mode(true).unwrap();
        assert!(auth_ev.standalone_auth);
        assert!(!auth_ev.attached);
        assert!(!auth_ev.is_pinned);

        // Login succeeds -> exits standalone auth -> first-launch onboarding forces pinned & expanded
        let docked_ev = dock.set_standalone_auth_mode(false).unwrap();
        assert!(!docked_ev.standalone_auth);
        assert!(docked_ev.attached);
        assert!(docked_ev.is_pinned);
        assert_eq!(docked_ev.mode, DockMode::DockedDrawer);

        // Explicit user unpin immediately marks first-launch settled for this PID and stays unpinned
        let unpinned = dock.set_pinned(false).unwrap();
        assert!(!unpinned.is_pinned);
        {
            let g = dock.inner.lock().unwrap();
            assert_eq!(
                g.first_launch.phase(),
                crate::dock_geometry::FirstLaunchPhase::Settled { pid: snap.pid }
            );
        }

        // Re-entering standalone auth (logout) resets first-launch guard so next login re-pins
        let _ = dock.set_standalone_auth_mode(true).unwrap();
        let re_docked = dock.set_standalone_auth_mode(false).unwrap();
        assert!(re_docked.is_pinned);
    }

    #[test]
    fn test_compute_chromium_child_realign_heals_d3d_negative_shift_and_ignores_popups() {
        // Exact live 175%-DPI smoking gun: Intermediate D3D Window shifted to (-36, -20)
        assert_eq!(
            compute_chromium_child_realign("Intermediate D3D Window", 1895, 1516, -36, -20, 1895, 1516),
            Some((0, 0, 1895, 1516, false))
        );
        // Already aligned D3D child produces no redundant SetWindowPos
        assert_eq!(
            compute_chromium_child_realign("Intermediate D3D Window", 1895, 1516, 0, 0, 1895, 1516),
            None
        );
        // Lagging D3D SwapChain size triggers resize back to full client dimensions
        assert_eq!(
            compute_chromium_child_realign("Intermediate D3D Window", 2560, 1516, 0, 0, 1895, 1516),
            Some((0, 0, 2560, 1516, false))
        );
        // Full-window Chrome_RenderWidgetHostHWND shifted negative snaps back to (0, 0)
        assert_eq!(
            compute_chromium_child_realign("Chrome_RenderWidgetHostHWND", 1895, 1516, -12, -12, 1897, 1518),
            Some((0, 0, 1897, 1518, false))
        );
        // Small popup RenderWidgetHostHWND must NOT be stretched to full client size
        assert_eq!(
            compute_chromium_child_realign("Chrome_RenderWidgetHostHWND", 1895, 1516, 120, 80, 260, 180),
            None
        );
        // Negative OimeTsfNotifyWindow origin snaps back with SWP_NOSIZE (nosize = true)
        assert_eq!(
            compute_chromium_child_realign("OimeTsfNotifyWindow", 1895, 1516, -36, -20, 0, 0),
            Some((0, 0, 0, 0, true))
        );
    }
}

#[cfg(test)]
mod minimize_tests {
    use super::{minimize_action, MinimizeAction::*};

    #[test]
    fn follows_minimize_and_restore_without_repeating() {
        assert_eq!(minimize_action(true, false, false), Minimize);
        assert_eq!(minimize_action(true, true, true), Hold);
        assert_eq!(minimize_action(false, true, true), Restore);
        assert_eq!(minimize_action(false, false, false), Proceed);
    }

    #[test]
    fn manual_minimize_is_not_undone_by_boss() {
        assert_eq!(minimize_action(true, true, false), Hold);
        assert_eq!(minimize_action(false, true, false), Hold);
    }
}
