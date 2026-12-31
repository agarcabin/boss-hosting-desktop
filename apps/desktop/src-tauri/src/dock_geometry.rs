use serde::{Deserialize, Serialize};
use std::time::{Duration, Instant};

// Bridge a coalesced gesture across the next 1 Hz patrol. Passive samples do not renew it.
pub(crate) const MOVE_SIZE_GRACE: Duration = Duration::from_secs(2);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum MoveSizeEvent {
    Start(Instant),
    End(Instant),
}

impl MoveSizeEvent {
    pub(crate) fn at(self) -> Instant {
        match self {
            Self::Start(at) | Self::End(at) => at,
        }
    }
}

/// Minimum physical window width/height configured on the Tauri host so Windows WM_GETMINMAXINFO
/// never blocks SetWindowPos from shrinking the collapsed edge strip to `round(10.0 * scale)`.
pub const MIN_WINDOW_PHYSICAL_WIDTH: u32 = 8;
pub const MIN_WINDOW_PHYSICAL_HEIGHT: u32 = 80;
/// Logical width (in 96-DPI DIPs) of the collapsed companion edge strip.
pub const STRIP_LOGICAL_WIDTH: u32 = 10;
/// Logical width (in 96-DPI DIPs) of the expanded companion drawer / pinned sidebar.
pub const DRAWER_LOGICAL_WIDTH: u32 = 380;
/// Minimum logical sidebar width when narrowing on compact displays during PinnedSplit.
pub const MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH: u32 = 280;
/// Minimum logical width preserved for the BOSS main window during PinnedSplit.
pub const MIN_PINNED_BOSS_LOGICAL_WIDTH: u32 = 640;
/// Minimum physical dimensions for an eligible BOSS top-level window (Gate 0 contract).
pub const MIN_BOSS_WINDOW_WIDTH: i32 = 400;
pub const MIN_BOSS_WINDOW_HEIGHT: i32 = 300;
/// Bounded anti-rebound window after first-launch maximize to counter Electron window-state restore.
pub const FIRST_LAUNCH_STABILIZE_WINDOW: Duration = Duration::from_millis(3200);
/// Minimum observation time before consecutive stable maximized frames can settle early.
pub const FIRST_LAUNCH_MIN_STABLE_DURATION: Duration = Duration::from_millis(1600);
/// Consecutive maximized observations required after MIN_STABLE_DURATION to settle early.
pub const FIRST_LAUNCH_STABLE_FRAMES_REQUIRED: u8 = 3;
/// Hard upper bound on SW_MAXIMIZE attempts per BOSS onboarding episode (initial + bounce retries).
pub const FIRST_LAUNCH_MAX_ATTEMPTS: u8 = 4;
/// Minimum interval between consecutive maximize retries so WinEvent bursts don't exhaust budget.
pub const FIRST_LAUNCH_RETRY_COOLDOWN: Duration = Duration::from_millis(250);
/// Minimum logical height for the companion sidebar.
pub const MIN_SIDEBAR_LOGICAL_HEIGHT: u32 = 320;
/// Pixel tolerance when checking whether BOSS fills the monitor work area (fullscreen/borderless).
pub const FULLSCREEN_WORK_AREA_TOLERANCE_PX: i32 = 16;
/// Logical pixel tolerance when checking whether BOSS still aligns with joint pseudo-fullscreen geometry.
pub const PSEUDO_FULLSCREEN_DETACH_LOGICAL_TOLERANCE: u32 = 36;
/// Default hover-leave delay (ms) before an unpinned external drawer auto-collapses to the 10px strip.
pub const AUTO_COLLAPSE_LEAVE_DELAY_MS: u64 = 350;
/// Logical width (in 96-DPI DIPs) of the centered standalone login/registration window.
pub const STANDALONE_AUTH_LOGICAL_WIDTH: u32 = 436 + 2 * 18; // card + transparent shadow gutters
/// Default compact logical height (in 96-DPI DIPs) of the minimal standalone login window.
pub const STANDALONE_AUTH_LOGICAL_HEIGHT: u32 = 340 + 14 + 22;
/// Minimum dynamic logical height (in 96-DPI DIPs) of the standalone login/guest window.
pub const STANDALONE_AUTH_MIN_LOGICAL_HEIGHT: u32 = 240;
/// Maximum dynamic logical height (in 96-DPI DIPs) of the standalone login/registration window.
pub const STANDALONE_AUTH_MAX_LOGICAL_HEIGHT: u32 = 960;
/// Logical width (in 96-DPI DIPs) of the primary-display top floating HUD bar.
pub const HUD_BAR_LOGICAL_WIDTH: u32 = 760;
/// Minimum logical width of the HUD bar on compact screens.
pub const HUD_BAR_MIN_LOGICAL_WIDTH: u32 = 560;
/// Logical height (in 96-DPI DIPs) of the primary-display top floating HUD bar.
pub const HUD_BAR_LOGICAL_HEIGHT: u32 = 66;
/// Logical top offset below primary monitor work area top edge when expanded.
pub const HUD_BAR_TOP_MARGIN_LOGICAL: u32 = 8;
/// Minimum physical width/height configured on the Tauri `hud_bar` window so Windows
/// WM_GETMINMAXINFO never blocks shrinking the collapsed top-edge hairline strip.
pub const HUD_BAR_MIN_PHYSICAL_WIDTH: u32 = 64;
pub const HUD_BAR_MIN_PHYSICAL_HEIGHT: u32 = 4;
/// Logical width (in 96-DPI DIPs) of the collapsed top-edge HUD hairline strip.
pub const HUD_BAR_COLLAPSED_LOGICAL_WIDTH: u32 = 240;
/// Minimum logical width of the collapsed top-edge HUD hairline strip on narrow displays.
pub const HUD_BAR_COLLAPSED_MIN_LOGICAL_WIDTH: u32 = 140;
/// Logical height (in 96-DPI DIPs) of the collapsed top-edge HUD hairline strip (6-8px range).
pub const HUD_BAR_COLLAPSED_LOGICAL_HEIGHT: u32 = 7;
/// Default hover-leave delay (ms) before the expanded HUD bar auto-collapses to the top-edge strip.
pub const HUD_BAR_COLLAPSE_DELAY_MS: u64 = 300;
/// Lightweight cursor polling interval (ms) while the HUD bar is visible.
pub const HUD_BAR_POLL_INTERVAL_MS: u64 = 80;
/// Vertical top-edge tolerance (logical px) when detecting hover onto the collapsed hairline strip.
pub const HUD_BAR_EXPAND_TOP_TOLERANCE_LOGICAL: u32 = 2;
/// Buffer padding (logical px) around the expanded HUD bar to avoid boundary collapse flicker.
pub const HUD_BAR_LEAVE_BUFFER_LOGICAL: u32 = 6;
/// Brief auto-expand duration (ms) when a critical red alert triggers before auto-collapsing.
pub const HUD_BAR_ALERT_PEEK_MS: u64 = 3500;

/// Visual presentation mode of the top floating HUD bar.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HudBarMode {
    Collapsed,
    Expanded,
}

/// Compute the DPI-aware physical-pixel rectangle for the expanded top floating HUD bar,
/// horizontally centered near the top edge of the monitor work area.
/// Uses ceiling DPI scaling so 100%~200% DPI never clips capsule content.
pub fn compute_hud_bar_rect(primary_monitor: MonitorWorkArea) -> Rect {
    let work = primary_monitor.work_rect;
    let margin_x = primary_monitor.logical_to_physical_ceil(24);
    let margin_top = primary_monitor.logical_height_to_physical_ceil(HUD_BAR_TOP_MARGIN_LOGICAL);
    let max_w = (work.width() - margin_x * 2).max(280).min(work.width().max(1));
    let min_w = primary_monitor
        .logical_to_physical_ceil(HUD_BAR_MIN_LOGICAL_WIDTH)
        .min(max_w);
    let w = primary_monitor
        .logical_to_physical_ceil(HUD_BAR_LOGICAL_WIDTH)
        .clamp(min_w, max_w);
    let h = primary_monitor
        .logical_height_to_physical_ceil(HUD_BAR_LOGICAL_HEIGHT)
        .min(work.height().max(1));
    let left = work.left + (work.width() - w) / 2;
    let top = (work.top + margin_top).min((work.bottom - h).max(work.top));
    Rect::new(left, top, left + w, top + h)
}

/// Compute the DPI-aware physical-pixel rectangle for the collapsed top-edge HUD hairline strip,
/// flush against the monitor's very top edge (`y = monitor_top`) and horizontally centered so it
/// never blocks browser/Orca tab text or clicks underneath.
pub fn compute_hud_bar_collapsed_rect(monitor: MonitorWorkArea) -> Rect {
    let ref_x = if monitor.work_rect.is_valid() {
        monitor.work_rect
    } else {
        monitor.monitor_rect
    };
    let monitor_top = if monitor.monitor_rect.is_valid() {
        monitor.monitor_rect.top
    } else {
        ref_x.top
    };
    let max_w = ref_x.width().max(1);
    let min_w = monitor
        .logical_to_physical_ceil(HUD_BAR_COLLAPSED_MIN_LOGICAL_WIDTH)
        .min(max_w);
    let w = monitor
        .logical_to_physical_ceil(HUD_BAR_COLLAPSED_LOGICAL_WIDTH)
        .clamp(min_w, max_w);
    let h = monitor
        .logical_height_to_physical_ceil(HUD_BAR_COLLAPSED_LOGICAL_HEIGHT)
        .clamp(6, 20)
        .min(ref_x.height().max(1));
    let left = ref_x.left + (ref_x.width() - w) / 2;
    let top = monitor_top;
    Rect::new(left, top, left + w, top + h)
}

/// Compute the target physical-pixel rectangle for the HUD bar in either expanded or collapsed mode.
pub fn compute_hud_bar_rect_for_mode(monitor: MonitorWorkArea, expanded: bool) -> Rect {
    if expanded {
        compute_hud_bar_rect(monitor)
    } else {
        compute_hud_bar_collapsed_rect(monitor)
    }
}

/// Check whether a screen cursor point enters the collapsed top-edge hairline strip trigger zone
/// (including 1-2 logical px top-edge tolerance so hitting `y = monitor_top` reliably expands).
pub fn is_cursor_in_hud_expand_zone(
    cursor_x: i32,
    cursor_y: i32,
    collapsed_rect: Rect,
    monitor: MonitorWorkArea,
) -> bool {
    if !collapsed_rect.is_valid() {
        return false;
    }
    let tol_x = monitor.logical_to_physical_ceil(2).max(1);
    let tol_y = monitor
        .logical_height_to_physical_ceil(HUD_BAR_EXPAND_TOP_TOLERANCE_LOGICAL)
        .max(1);
    cursor_x >= collapsed_rect.left - tol_x
        && cursor_x <= collapsed_rect.right + tol_x
        && cursor_y >= collapsed_rect.top - 1
        && cursor_y <= collapsed_rect.bottom + tol_y
}

/// Check whether a screen cursor point remains inside the expanded HUD bar hover zone.
/// Extends upward to `monitor_top` (bridging the top margin gap) and adds a small leave buffer
/// around left/right/bottom edges to prevent boundary flicker.
pub fn is_cursor_in_hud_keep_expanded_zone(
    cursor_x: i32,
    cursor_y: i32,
    expanded_rect: Rect,
    monitor: MonitorWorkArea,
) -> bool {
    if !expanded_rect.is_valid() {
        return false;
    }
    let buf_x = monitor
        .logical_to_physical_ceil(HUD_BAR_LEAVE_BUFFER_LOGICAL)
        .max(4);
    let buf_y = monitor
        .logical_height_to_physical_ceil(HUD_BAR_LEAVE_BUFFER_LOGICAL)
        .max(4);
    let monitor_top = if monitor.monitor_rect.is_valid() {
        monitor.monitor_rect.top
    } else {
        monitor.work_rect.top
    };
    let top_bound = monitor_top.min(expanded_rect.top) - 1;
    cursor_x >= expanded_rect.left - buf_x
        && cursor_x <= expanded_rect.right + buf_x
        && cursor_y >= top_bound
        && cursor_y <= expanded_rect.bottom + buf_y
}

/// Return true if Windows WM_GETMINMAXINFO / SM_CYMINTRACK clamped the collapsed HUD bar larger
/// than the intended hairline rect and requires a `SWP_NOSENDCHANGING` retry.
pub fn enforce_hud_collapsed_size_needs_retry(
    actual_width: i32,
    actual_height: i32,
    target: Rect,
) -> bool {
    target.is_valid() && (actual_height > target.height() + 1 || actual_width > target.width() + 2)
}

/// Pure, deterministic state machine governing HUD bar hover-expand, leave-debounce collapse,
/// and temporary critical-alert peek expansion.
#[derive(Debug, Clone)]
pub struct HudBarAutoCollapseState {
    visible: bool,
    expanded: bool,
    leave_since: Option<Instant>,
    alert_peek_until: Option<Instant>,
    collapse_delay: Duration,
}

impl Default for HudBarAutoCollapseState {
    fn default() -> Self {
        Self::new(Duration::from_millis(HUD_BAR_COLLAPSE_DELAY_MS))
    }
}

impl HudBarAutoCollapseState {
    pub fn new(collapse_delay: Duration) -> Self {
        Self {
            visible: false,
            expanded: false,
            leave_since: None,
            alert_peek_until: None,
            collapse_delay,
        }
    }

    pub fn is_visible(&self) -> bool {
        self.visible
    }

    pub fn is_expanded(&self) -> bool {
        self.expanded
    }

    pub fn mode(&self) -> HudBarMode {
        if self.expanded {
            HudBarMode::Expanded
        } else {
            HudBarMode::Collapsed
        }
    }

    /// Update HUD bar visibility. Always starts in the collapsed top-edge hairline mode (`false`)
    /// so showing the HUD bar never blocks tabs underneath until hovered or peeked.
    pub fn set_visible(&mut self, visible: bool) -> bool {
        self.visible = visible;
        self.expanded = false;
        self.leave_since = None;
        self.alert_peek_until = None;
        self.expanded
    }

    /// Immediately expand when the frontend reports pointer entry.
    pub fn on_pointer_enter(&mut self) -> Option<bool> {
        if !self.visible {
            return None;
        }
        self.leave_since = None;
        if !self.expanded {
            self.expanded = true;
            return Some(true);
        }
        None
    }

    /// Record pointer leave from DOM; actual collapse waits for the debounce delay and cursor poll.
    pub fn on_pointer_leave(&mut self, now: Instant) {
        if self.visible && self.expanded && self.leave_since.is_none() {
            self.leave_since = Some(now);
        }
    }

    /// Temporarily expand the HUD bar for critical alerts so the user notices the alert without
    /// permanently blocking the top edge once the peek window expires.
    pub fn trigger_alert_peek(&mut self, now: Instant, duration: Duration) -> Option<bool> {
        if !self.visible {
            return None;
        }
        self.alert_peek_until = Some(now + duration);
        self.leave_since = None;
        if !self.expanded {
            self.expanded = true;
            return Some(true);
        }
        None
    }

    /// Advance the auto-collapse state machine on each lightweight cursor poll tick.
    /// Returns `Some(new_expanded)` only when the expanded/collapsed mode transitions.
    pub fn tick(
        &mut self,
        now: Instant,
        cursor_in_expand_zone: bool,
        cursor_in_keep_zone: bool,
    ) -> Option<bool> {
        if !self.visible {
            return None;
        }
        if !self.expanded {
            let peek_active = self.alert_peek_until.is_some_and(|until| now < until);
            if cursor_in_expand_zone || peek_active {
                self.expanded = true;
                self.leave_since = None;
                return Some(true);
            }
            return None;
        }

        // Currently expanded
        if cursor_in_keep_zone {
            self.leave_since = None;
            // User actively hovered the bar; clear any alert peek timer so leaving collapses promptly.
            self.alert_peek_until = None;
            return None;
        }

        if self.alert_peek_until.is_some_and(|until| now < until) {
            self.leave_since = None;
            return None;
        }
        self.alert_peek_until = None;

        match self.leave_since {
            None => {
                self.leave_since = Some(now);
                None
            }
            Some(since) if now.saturating_duration_since(since) >= self.collapse_delay => {
                self.expanded = false;
                self.leave_since = None;
                Some(false)
            }
            Some(_) => None,
        }
    }
}

/// Compute a centered, DPI-aware physical-pixel rectangle inside `monitor.work_rect`
/// for the standalone authentication window at a requested logical height.
/// Uses ceiling DPI rounding so high-DPI (125%~200%) viewports never under-allocate
/// and clip the bottom footer or trigger vertical scrollbars.
pub fn compute_standalone_auth_rect_for_height(
    monitor: MonitorWorkArea,
    logical_height: u32,
) -> Rect {
    let work = monitor.work_rect;
    let clamped_logical_h = logical_height
        .clamp(STANDALONE_AUTH_MIN_LOGICAL_HEIGHT, STANDALONE_AUTH_MAX_LOGICAL_HEIGHT);
    let margin_w = monitor.logical_to_physical_ceil(32);
    let margin_h = monitor.logical_height_to_physical_ceil(48);
    let max_w = (work.width() - margin_w).max(320).min(work.width().max(1));
    let max_h = (work.height() - margin_h).max(260).min(work.height().max(1));
    let w = monitor
        .logical_to_physical_ceil(STANDALONE_AUTH_LOGICAL_WIDTH)
        .min(max_w);
    let h = monitor
        .logical_height_to_physical_ceil(clamped_logical_h)
        .min(max_h);
    let left = work.left + (work.width() - w) / 2;
    let top = work.top + (work.height() - h) / 2;
    Rect::new(left, top, left + w, top + h)
}

/// Compute a centered, DPI-aware physical-pixel rectangle inside `monitor.work_rect`
/// for the standalone authentication window before the user logs in.
pub fn compute_standalone_auth_rect(monitor: MonitorWorkArea) -> Rect {
    compute_standalone_auth_rect_for_height(monitor, STANDALONE_AUTH_LOGICAL_HEIGHT)
}

/// Compute the standalone login window rectangle when dynamically resizing height to fit content.
/// When `recenter` is true (or `current_rect` is unavailable), centers in `monitor.work_rect`;
/// otherwise preserves the current top-left anchor while clamping cleanly inside the work area.
pub fn compute_standalone_auth_rect_anchored(
    monitor: MonitorWorkArea,
    current_rect: Option<Rect>,
    logical_height: u32,
    recenter: bool,
) -> Rect {
    let centered = compute_standalone_auth_rect_for_height(monitor, logical_height);
    if recenter {
        return centered;
    }
    let Some(cur) = current_rect.filter(|r| r.is_valid()) else {
        return centered;
    };
    let work = monitor.work_rect;
    let w = centered.width();
    let h = centered.height();
    let margin_x = if work.width() >= w + 32 { 16 } else { 0 };
    let margin_y = if work.height() >= h + 32 { 16 } else { 0 };
    let min_left = work.left + margin_x;
    let max_left = (work.right - margin_x - w).max(min_left);
    let min_top = work.top + margin_y;
    let max_top = (work.bottom - margin_y - h).max(min_top);
    let left = cur.left.clamp(min_left, max_left);
    let top = cur.top.clamp(min_top, max_top);
    Rect::new(left, top, left + w, top + h)
}

/// Logical height (in 96-DPI DIPs) of the floating standalone sidebar when BOSS is closed/minimized.
pub const FLOATING_SIDEBAR_LOGICAL_HEIGHT: u32 = 760;

/// Compute a visible, DPI-aware physical-pixel rectangle inside `monitor.work_rect`
/// for the logged-in main sidebar when BOSS is not running, minimized, or unreachable.
/// Anchored cleanly near the right edge of `work_rect` with non-zero dimensions and
/// center strictly inside `work_rect`.
pub fn compute_floating_sidebar_rect(monitor: MonitorWorkArea) -> Rect {
    let work = monitor.work_rect;
    if !work.is_valid() {
        return Rect::new(0, 0, 380, 760);
    }
    let desired_w = monitor.logical_to_physical_ceil(DRAWER_LOGICAL_WIDTH);
    let desired_h = monitor.logical_height_to_physical_ceil(FLOATING_SIDEBAR_LOGICAL_HEIGHT);
    let margin_x = monitor.logical_to_physical_ceil(16);
    let margin_y = monitor.logical_height_to_physical_ceil(24);
    let max_w = if work.width() > 360 + margin_x * 2 {
        work.width() - margin_x * 2
    } else {
        work.width()
    };
    let max_h = if work.height() > 360 + margin_y * 2 {
        work.height() - margin_y * 2
    } else {
        work.height()
    };
    let w = desired_w.min(max_w).max(1).min(work.width());
    let h = desired_h.min(max_h).max(1).min(work.height());
    let right_pad = if work.width() >= w + margin_x { margin_x } else { 0 };
    let right = (work.right - right_pad).min(work.right);
    let left = (right - w).max(work.left);
    let top = work.top + (work.height() - h) / 2;
    Rect::new(left, top, left + w, top + h)
}

/// Check whether `rect` has valid non-zero dimensions and visibly intersects `monitor.work_rect`.
pub fn is_rect_visibly_on_monitor(
    rect: Rect,
    monitor: MonitorWorkArea,
    min_visible_w: i32,
    min_visible_h: i32,
) -> bool {
    let work = monitor.work_rect;
    if !rect.is_valid() || !work.is_valid() {
        return false;
    }
    if rect.width() < MIN_WINDOW_PHYSICAL_WIDTH as i32
        || rect.height() < MIN_WINDOW_PHYSICAL_HEIGHT as i32
    {
        return false;
    }
    let inter_w = (rect.right.min(work.right) - rect.left.max(work.left)).max(0);
    let inter_h = (rect.bottom.min(work.bottom) - rect.top.max(work.top)).max(0);
    let req_w = min_visible_w.min(rect.width()).max(1);
    let req_h = min_visible_h.min(rect.height()).max(1);
    inter_w >= req_w && inter_h >= req_h
}

/// Final HWND bounds, including external drawers partially outside the current monitor.
/// A sliver of the drawer is not usable. Keep the entire control surface reachable.
pub fn ensure_sidebar_rect_visible(rect: Rect, monitor: MonitorWorkArea, is_strip: bool) -> Rect {
    let work = monitor.work_rect;
    if !work.is_valid() {
        return compute_floating_sidebar_rect(monitor);
    }
    if rect.is_valid() {
        let min_drawer = monitor.logical_to_physical(MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH);
        let w = if is_strip {
            compute_pseudo_fullscreen_strip_width(monitor)
        } else if rect.width() < min_drawer {
            monitor.logical_to_physical(DRAWER_LOGICAL_WIDTH)
        } else {
            rect.width()
        }.min(work.width());
        let h = rect.height().max(monitor.logical_to_physical(MIN_SIDEBAR_LOGICAL_HEIGHT))
            .min(work.height());
        let left = rect.left.clamp(work.left, work.right - w);
        let top = rect.top.clamp(work.top, work.bottom - h);
        return Rect::new(left, top, left + w, top + h);
    }
    if is_strip {
        let strip_w = compute_pseudo_fullscreen_strip_width(monitor);
        let h = rect
            .height()
            .clamp(
                monitor.logical_to_physical(MIN_SIDEBAR_LOGICAL_HEIGHT).min(work.height()),
                work.height(),
            );
        let top = if rect.is_valid() {
            rect.top.clamp(work.top, (work.bottom - h).max(work.top))
        } else {
            work.top
        };
        return Rect::new((work.right - strip_w).max(work.left), top, work.right, top + h);
    }
    compute_floating_sidebar_rect(monitor)
}

/// Detect whether a visible non-iconic BOSS window sits stranded off-screen relative to its
/// nearest active monitor (for example, coordinates left behind on a disconnected virtual
/// secondary display). Returns `Some(safe_rect)` centered in `nearest_monitor.work_rect`
/// when recovery is required, or `None` when the window is already visibly on-screen.
pub fn compute_offscreen_recovery_rect(
    frame: Rect,
    nearest_monitor: MonitorWorkArea,
) -> Option<Rect> {
    if !frame.is_valid() {
        return None;
    }
    let mon = nearest_monitor.monitor_rect;
    let work = nearest_monitor.work_rect;
    if !mon.is_valid() || !work.is_valid() {
        return None;
    }
    let inter_w = (frame.right.min(mon.right) - frame.left.max(mon.left)).max(0);
    let inter_h = (frame.bottom.min(mon.bottom) - frame.top.max(mon.top)).max(0);
    let min_visible_w = (frame.width() / 4).clamp(40, 140);
    let min_visible_h = (frame.height() / 4).clamp(40, 100);
    if inter_w >= min_visible_w && inter_h >= min_visible_h {
        return None;
    }
    let target_w = frame.width().clamp(MIN_BOSS_WINDOW_WIDTH, work.width().max(MIN_BOSS_WINDOW_WIDTH));
    let target_h = frame.height().clamp(MIN_BOSS_WINDOW_HEIGHT, work.height().max(MIN_BOSS_WINDOW_HEIGHT));
    let clamped_w = target_w.min(work.width().max(1));
    let clamped_h = target_h.min(work.height().max(1));
    let left = work.left + (work.width() - clamped_w) / 2;
    let top = work.top + (work.height() - clamped_h) / 2;
    Some(Rect::new(left, top, left + clamped_w, top + clamped_h))
}

/// Four-state docking state machine for the companion sidebar.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum DockMode {
    /// BOSS is not running, minimized, or hidden in system tray.
    #[default]
    DetachedHidden,
    /// 10px logical edge status strip snapped to BOSS outer edge.
    DockedStrip,
    /// 360px logical drawer expanded on hover/click or pinned externally.
    DockedDrawer,
    /// Embedded/split pinned sidebar (automatic on fullscreen/maximized BOSS or manual side-by-side split).
    PinnedSplit,
}

/// Which side/edge the companion panel is currently docked to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum DockSide {
    /// Externally attached to BOSS right outer edge (`x = boss.right`).
    #[default]
    RightExternal,
    /// Automatically mirrored to BOSS left outer edge (`x = boss.left - width`) when right margin is insufficient.
    LeftExternal,
    /// Embedded inside the right edge of the monitor work area / BOSS window (fullscreen or narrow fallback).
    RightEmbedded,
}

/// Physical-pixel screen rectangle (`left < right`, `top < bottom`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct Rect {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

impl Rect {
    pub const fn new(left: i32, top: i32, right: i32, bottom: i32) -> Self {
        Self {
            left,
            top,
            right,
            bottom,
        }
    }

    pub const fn width(&self) -> i32 {
        self.right - self.left
    }

    pub const fn height(&self) -> i32 {
        self.bottom - self.top
    }

    pub const fn is_valid(&self) -> bool {
        self.right > self.left && self.bottom > self.top
    }

    pub const fn area(&self) -> i64 {
        if !self.is_valid() {
            return 0;
        }
        (self.width() as i64) * (self.height() as i64)
    }
}

/// Physical monitor geometry and effective DPI.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct MonitorWorkArea {
    pub work_rect: Rect,
    pub monitor_rect: Rect,
    pub dpi_x: u32,
    pub dpi_y: u32,
}

impl Default for MonitorWorkArea {
    fn default() -> Self {
        Self {
            work_rect: Rect::new(0, 0, 1920, 1040),
            monitor_rect: Rect::new(0, 0, 1920, 1080),
            dpi_x: 96,
            dpi_y: 96,
        }
    }
}

impl MonitorWorkArea {
    fn needs_floating_drawer(&self) -> bool {
        self.work_rect.width() < self.logical_to_physical(MIN_PINNED_BOSS_LOGICAL_WIDTH)
            + self.logical_to_physical(MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH)
    }

    pub(crate) fn has_valid_work_area(&self) -> bool {
        let work = self.work_rect;
        let screen = self.monitor_rect;
        work.is_valid() && screen.is_valid()
            && work.left >= screen.left && work.top >= screen.top
            && work.right <= screen.right && work.bottom <= screen.bottom
    }

    pub fn scale_factor(&self) -> f64 {
        (self.dpi_x.max(96) as f64) / 96.0
    }

    pub fn logical_to_physical(&self, logical_px: u32) -> i32 {
        let dpi = self.dpi_x.max(96) as f64;
        ((logical_px as f64) * dpi / 96.0).round() as i32
    }

    pub fn logical_to_physical_ceil(&self, logical_px: u32) -> i32 {
        let dpi = self.dpi_x.max(96) as f64;
        ((logical_px as f64) * dpi / 96.0).ceil() as i32
    }

    pub fn logical_height_to_physical_ceil(&self, logical_px: u32) -> i32 {
        let dpi = self.dpi_y.max(96) as f64;
        ((logical_px as f64) * dpi / 96.0).ceil() as i32
    }
}

/// Physical-pixel invisible DWM shadow/resize borders (`GetWindowRect - DWMWA_EXTENDED_FRAME_BOUNDS`).
/// Compensated when calling `SetWindowPos` on BOSS so visible frames align with 0px gap and 0px overlap.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct FrameInsets {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

impl FrameInsets {
    /// Compute non-negative DWM invisible insets from `GetWindowRect` and `DWMWA_EXTENDED_FRAME_BOUNDS`.
    pub fn from_window_and_visible(window_rect: Rect, visible_rect: Rect) -> Self {
        if !window_rect.is_valid() || !visible_rect.is_valid() {
            return Self::default();
        }
        Self {
            left: (visible_rect.left - window_rect.left).max(0),
            top: (visible_rect.top - window_rect.top).max(0),
            right: (window_rect.right - visible_rect.right).max(0),
            bottom: (window_rect.bottom - visible_rect.bottom).max(0),
        }
    }

    /// Electron can draw the login window inside a transparent, frameless surface.
    /// Prefer measured client bounds. Only infer a 5 DIP gutter for a borderless
    /// layered window when Windows reports no native resize border at all.
    pub fn maximized_content(outer: Rect, visible: Rect, client: Rect, dpi: u32, layered: bool) -> Rect {
        let border = (5 * dpi.clamp(96, 480) as i32 + 48) / 96;
        if layered && client == outer && outer == visible && outer.width() > 2 * border
            && outer.height() > 2 * border
        {
            return Rect::new(visible.left + border, visible.top + border,
                             visible.right - border, visible.bottom - border);
        }
        let gaps = [client.left - visible.left, client.top - visible.top,
                    visible.right - client.right, visible.bottom - client.bottom];
        if client.is_valid() && gaps.iter().all(|&v| (0..=2 * border).contains(&v))
            && gaps.iter().all(|&v| (v - gaps[0]).abs() <= 2)
        {
            client
        } else {
            visible
        }
    }

    /// Expand a desired visible-frame rectangle into the outer `SetWindowPos` rectangle
    /// that compensates for Win11 invisible DWM borders.
    pub fn expand_visible_rect(self, visible_rect: Rect) -> Rect {
        Rect::new(
            visible_rect.left - self.left,
            visible_rect.top - self.top,
            visible_rect.right + self.right,
            visible_rect.bottom + self.bottom,
        )
    }
}

/// Snapshot of the currently bound BOSS Electron top-level window.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BossWindowSnapshot {
    pub hwnd: isize,
    pub pid: u32,
    pub class_name: String,
    pub title: String,
    /// Visible outer frame in Win32 physical pixels (`DWMWA_EXTENDED_FRAME_BOUNDS`).
    pub frame_rect: Rect,
    /// Invisible DWM frame insets (`GetWindowRect - DWMWA_EXTENDED_FRAME_BOUNDS`).
    #[serde(default)]
    pub dwm_insets: FrameInsets,
    pub is_visible: bool,
    pub is_iconic: bool,
    pub is_zoomed: bool,
    #[serde(default)]
    pub is_moving_or_sizing: bool,
    pub is_foreground: bool,
    pub monitor: MonitorWorkArea,
}

/// Saved original BOSS window geometry to restore on `unpin()` or application exit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SavedBossRestore {
    pub hwnd: isize,
    pub pid: u32,
    pub original_rect: Rect,
    pub was_zoomed: bool,
    monitor: MonitorWorkArea,
}

impl SavedBossRestore {
    fn capture(boss: &BossWindowSnapshot) -> Self {
        Self {
            hwnd: boss.hwnd,
            pid: boss.pid,
            original_rect: boss.frame_rect,
            was_zoomed: boss.is_zoomed,
            monitor: boss.monitor,
        }
    }

    fn matches(&self, boss: &BossWindowSnapshot) -> bool {
        (self.hwnd, self.pid) == (boss.hwnd, boss.pid)
    }

    /// Release only space reserved by the dock. A native maximize that happened
    /// after pinning takes precedence over any saved normal-window bounds.
    pub(crate) fn detach_target(&self, boss: &BossWindowSnapshot) -> Option<Rect> {
        if !self.matches(boss) || !is_ready_boss_main_window(boss)
            || boss.is_iconic || boss.is_moving_or_sizing || !boss.monitor.has_valid_work_area()
        {
            return None;
        }
        let target = if boss.is_zoomed {
            boss.monitor.work_rect
        } else if !self.was_zoomed && self.monitor == boss.monitor
            && matches_pseudo_fullscreen_geometry(boss)
        {
            self.original_rect
        } else {
            // The user may have restored, moved or resized after the last hook.
            return None;
        };
        (target.is_valid() && target != boss.frame_rect).then_some(target)
    }
}

/// Computed placement output for both sidebar and (when pinned/adjusted) BOSS window.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct DockPlacement {
    pub mode: DockMode,
    pub visible: bool,
    pub sidebar_rect: Option<Rect>,
    pub boss_target_rect: Option<Rect>,
    /// Non-intrusive left-shift / moderate narrowing rectangle for a wide non-fullscreen BOSS
    /// window so the companion drawer/strip docks cleanly outside `boss_adjust_rect.right`.
    pub boss_adjust_rect: Option<Rect>,
    pub folded_inward: bool,
    pub dock_side: DockSide,
    pub is_pinned: bool,
    pub is_fullscreen_embedded: bool,
}

/// Detect whether the BOSS Electron window is maximized (`IsZoomed`) or virtually filling
/// the entire monitor work area (fullscreen / borderless maximized).
pub fn is_boss_fullscreen_or_maximized(boss: &BossWindowSnapshot) -> bool {
    if boss.is_zoomed {
        return true;
    }
    let work = boss.monitor.work_rect;
    if !work.is_valid() || !boss.frame_rect.is_valid() {
        return false;
    }
    boss.frame_rect.width() >= work.width() - FULLSCREEN_WORK_AREA_TOLERANCE_PX
        && boss.frame_rect.height() >= work.height() - FULLSCREEN_WORK_AREA_TOLERANCE_PX
}

/// Compute the physical-pixel width of the expanded drawer during joint pseudo-fullscreen,
/// preserving a minimum BOSS width floor on very narrow displays.
pub fn compute_pseudo_fullscreen_drawer_width(monitor: MonitorWorkArea) -> i32 {
    let work_w = monitor.work_rect.width().max(1);
    let desired = monitor.logical_to_physical(DRAWER_LOGICAL_WIDTH);
    let min_compact = monitor.logical_to_physical(MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH);
    let min_boss = monitor
        .logical_to_physical(MIN_PINNED_BOSS_LOGICAL_WIDTH)
        .max(MIN_BOSS_WINDOW_WIDTH);
    if work_w >= min_boss + desired {
        desired
    } else if work_w >= min_boss + min_compact {
        work_w - min_boss
    } else {
        desired.min(work_w)
    }
}

/// Return true when Windows WM_GETMINMAXINFO / SM_CXMINTRACK clamped the sidebar HWND wider than
/// requested (e.g. a collapsed 18px strip stuck at 238px/630px), requiring a `SWP_NOSENDCHANGING`
/// retry so the collapsed black strip never expands into a wide dark block.
pub fn enforce_strip_width_needs_retry(actual_width: i32, target_width: i32) -> bool {
    target_width > 0 && actual_width > target_width + 2
}

/// Compute the physical-pixel width of the collapsed 10px edge strip.
pub fn compute_pseudo_fullscreen_strip_width(monitor: MonitorWorkArea) -> i32 {
    let work_w = monitor.work_rect.width().max(1);
    monitor
        .logical_to_physical(STRIP_LOGICAL_WIDTH)
        .max(8)
        .min(work_w)
}

/// Check whether a restored BOSS window's visible frame still aligns with joint pseudo-fullscreen
/// geometry (either expanded side-by-side or collapsed right-edge strip). When the user manually
/// drags BOSS away from the top/left edge or resizes it significantly, returns `false` so the
/// state machine smoothly exits joint pseudo-fullscreen back to windowed right-outer docking.
pub fn matches_pseudo_fullscreen_geometry(boss: &BossWindowSnapshot) -> bool {
    if is_boss_fullscreen_or_maximized(boss) {
        return true;
    }
    let work = boss.monitor.work_rect;
    let frame = boss.frame_rect;
    if !work.is_valid() || !frame.is_valid() {
        return false;
    }
    let tol = boss
        .monitor
        .logical_to_physical(PSEUDO_FULLSCREEN_DETACH_LOGICAL_TOLERANCE)
        .max(36);
    if (frame.left - work.left).abs() > tol
        || (frame.top - work.top).abs() > tol
        || (frame.bottom - work.bottom).abs() > tol
    {
        return false;
    }
    let expanded_right = work.right - compute_pseudo_fullscreen_drawer_width(boss.monitor);
    let collapsed_right = work.right - compute_pseudo_fullscreen_strip_width(boss.monitor);
    (frame.right - expanded_right).abs() <= tol
        || (frame.right - collapsed_right).abs() <= tol
        || (frame.right - work.right).abs() <= tol
}

/// Gate 0 verified eligibility filter for BOSS top-level windows:
/// - `ClassName` must be `Chrome_WidgetWin_0` (observed on BOSS Electron v1.7.5.1078)
///   or `Chrome_WidgetWin_1`
/// - Window must be visible (`IsWindowVisible == true`)
/// - Physical frame dimensions must be at least `400 x 300` (excludes tray popups like 81x65).
pub fn is_eligible_boss_window(class_name: &str, is_visible: bool, frame_rect: Rect) -> bool {
    if !is_visible {
        return false;
    }
    if class_name != "Chrome_WidgetWin_0" && class_name != "Chrome_WidgetWin_1" {
        return false;
    }
    frame_rect.width() >= MIN_BOSS_WINDOW_WIDTH && frame_rect.height() >= MIN_BOSS_WINDOW_HEIGHT
}

/// Strict check for a genuine BOSS main window ready for first-launch maximize & pin onboarding.
/// Filters out untitled Electron helper/splash windows and undersized popups/tool windows, while
/// still recognizing minimized (`is_iconic`) main windows whose normal bounds meet the threshold.
pub fn is_ready_boss_main_window(boss: &BossWindowSnapshot) -> bool {
    if boss.pid == 0 || boss.hwnd == 0 {
        return false;
    }
    if boss.title.trim().is_empty() {
        return false;
    }
    is_eligible_boss_window(&boss.class_name, boss.is_visible, boss.frame_rect)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum FirstLaunchPhase {
    /// No BOSS process has been onboarded yet in this logged-in session (or BOSS exited).
    #[default]
    Idle,
    /// Actively enforcing first-launch maximize + pinned-expanded dock for `pid` with a
    /// bounded anti-rebound window against Electron cold-start window-state restoration.
    Stabilizing {
        pid: u32,
        hwnd: isize,
        started_at: Instant,
        last_attempt_at: Option<Instant>,
        attempts: u8,
        stable_zoomed_frames: u8,
        pinned_enforced: bool,
    },
    /// Onboarding completed for `pid` (stabilized, bounded retries reached, or user took control).
    Settled {
        pid: u32,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct FirstLaunchDirective {
    /// Host should call Win32 SW_MAXIMIZE (on BOSS's current monitor, never pulling to primary).
    pub maximize_boss: bool,
    /// BOSS is currently minimized (`IsIconic`), so host must call SW_RESTORE before SW_MAXIMIZE.
    pub restore_first: bool,
    /// Dock state machine must be forced into pinned & expanded state (overriding any stale unpinned/collapsed state).
    pub force_pin_expanded: bool,
    /// Reconciler should use a short patrol cadence while within the bounded anti-rebound window.
    pub keep_watching: bool,
}

/// Per-session bounded state machine enforcing "first-launch BOSS must be maximized and companion
/// sidebar pinned & expanded", with anti-rebound protection that yields immediately to user control.
#[derive(Debug, Clone, Default)]
pub struct BossFirstLaunchGuard {
    phase: FirstLaunchPhase,
    // A login and its workbench may share both PID and HWND. Only a verified
    // startup workbench can re-arm the guard for an already settled process.
    workbench: Option<(u32, isize, Instant)>,
}

impl BossFirstLaunchGuard {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn workbench_ready(&mut self, pid: u32, hwnd: isize, now: Instant) {
        self.workbench = Some((pid, hwnd, now));
    }

    pub fn phase(&self) -> FirstLaunchPhase {
        self.phase
    }

    /// Reset onboarding memory (e.g. when returning to standalone login screen).
    pub fn reset(&mut self) {
        *self = Self::default();
    }

    /// Immediately yield control for the active PID when the user explicitly unpins, collapses,
    /// or hides the sidebar so we never fight manual user operations.
    pub fn mark_user_override(&mut self) {
        self.workbench = None;
        if let FirstLaunchPhase::Stabilizing { pid, .. } = self.phase {
            self.phase = FirstLaunchPhase::Settled { pid };
        }
    }

    pub fn evaluate(
        &mut self,
        logged_in: bool,
        boss_running: bool,
        boss: Option<&BossWindowSnapshot>,
        now: Instant,
        user_interactive_gesture: bool,
    ) -> FirstLaunchDirective {
        if !boss_running {
            *self = Self::default();
            return FirstLaunchDirective::default();
        }
        if !logged_in {
            // Never trigger docking/maximize while on standalone login window or bootstrap hold.
            return FirstLaunchDirective::default();
        }

        let Some(snap) = boss.filter(|s| is_ready_boss_main_window(s)) else {
            let keep_watching = match self.phase {
                FirstLaunchPhase::Stabilizing { started_at, pid, .. } => {
                    if now.saturating_duration_since(started_at) >= FIRST_LAUNCH_STABILIZE_WINDOW {
                        self.phase = FirstLaunchPhase::Settled { pid };
                        false
                    } else {
                        true
                    }
                }
                _ => false,
            };
            return FirstLaunchDirective {
                keep_watching,
                ..Default::default()
            };
        };

        let is_new_pid = match self.phase {
            FirstLaunchPhase::Idle => true,
            FirstLaunchPhase::Settled { pid } => pid != snap.pid,
            FirstLaunchPhase::Stabilizing { pid, .. } => pid != snap.pid,
        };

        let workbench_ready = self.workbench.is_some_and(|(pid, hwnd, at)| {
            (pid, hwnd) == (snap.pid, snap.hwnd)
                && now.saturating_duration_since(at) < FIRST_LAUNCH_STABILIZE_WINDOW
        });
        if workbench_ready {
            self.workbench = None;
            if snap.is_iconic || user_interactive_gesture {
                self.phase = FirstLaunchPhase::Settled { pid: snap.pid };
                return FirstLaunchDirective::default();
            }
        }
        if is_new_pid || workbench_ready {
            let needs_max = snap.is_iconic || !snap.is_zoomed;
            self.phase = FirstLaunchPhase::Stabilizing {
                pid: snap.pid,
                hwnd: snap.hwnd,
                started_at: now,
                last_attempt_at: if needs_max { Some(now) } else { None },
                attempts: if needs_max { 1 } else { 0 },
                stable_zoomed_frames: if needs_max { 0 } else { 1 },
                pinned_enforced: true,
            };
            return FirstLaunchDirective {
                maximize_boss: needs_max,
                restore_first: snap.is_iconic,
                force_pin_expanded: is_new_pid,
                keep_watching: true,
            };
        }

        let FirstLaunchPhase::Stabilizing {
            pid,
            hwnd,
            started_at,
            last_attempt_at,
            attempts,
            stable_zoomed_frames,
            pinned_enforced,
        } = self.phase
        else {
            // Settled for the same BOSS PID -> never re-maximize or re-pin.
            return FirstLaunchDirective::default();
        };

        if user_interactive_gesture {
            self.phase = FirstLaunchPhase::Settled { pid };
            return FirstLaunchDirective::default();
        }

        let elapsed = now.saturating_duration_since(started_at);
        if snap.is_zoomed && !snap.is_iconic {
            let next_stable = stable_zoomed_frames.saturating_add(1);
            let force_pin = !pinned_enforced;
            let reached_stable = elapsed >= FIRST_LAUNCH_STABILIZE_WINDOW
                || (elapsed >= FIRST_LAUNCH_MIN_STABLE_DURATION
                    && next_stable >= FIRST_LAUNCH_STABLE_FRAMES_REQUIRED);
            if reached_stable {
                self.phase = FirstLaunchPhase::Settled { pid };
                return FirstLaunchDirective {
                    force_pin_expanded: force_pin,
                    ..Default::default()
                };
            }
            self.phase = FirstLaunchPhase::Stabilizing {
                pid,
                hwnd: snap.hwnd,
                started_at,
                last_attempt_at,
                attempts,
                stable_zoomed_frames: next_stable,
                pinned_enforced: true,
            };
            return FirstLaunchDirective {
                force_pin_expanded: force_pin,
                keep_watching: true,
                ..Default::default()
            };
        }

        // Non-maximized or iconic while stabilizing: either initial SW_MAXIMIZE is still painting
        // or Electron's window-state plugin bounced the window back to a smaller size.
        if elapsed >= FIRST_LAUNCH_STABILIZE_WINDOW || attempts >= FIRST_LAUNCH_MAX_ATTEMPTS {
            self.phase = FirstLaunchPhase::Settled { pid };
            return FirstLaunchDirective::default();
        }

        let hwnd_changed = hwnd != snap.hwnd;
        let cooldown_ok = hwnd_changed
            || last_attempt_at
                .is_none_or(|last| now.saturating_duration_since(last) >= FIRST_LAUNCH_RETRY_COOLDOWN);

        if cooldown_ok {
            let next_attempts = attempts.saturating_add(1);
            self.phase = FirstLaunchPhase::Stabilizing {
                pid,
                hwnd: snap.hwnd,
                started_at,
                last_attempt_at: Some(now),
                attempts: next_attempts,
                stable_zoomed_frames: 0,
                pinned_enforced: true,
            };
            FirstLaunchDirective {
                maximize_boss: true,
                restore_first: snap.is_iconic,
                force_pin_expanded: is_new_pid,
                keep_watching: true,
            }
        } else {
            self.phase = FirstLaunchPhase::Stabilizing {
                pid,
                hwnd: snap.hwnd,
                started_at,
                last_attempt_at,
                attempts,
                stable_zoomed_frames: 0,
                pinned_enforced,
            };
            FirstLaunchDirective {
                keep_watching: true,
                ..Default::default()
            }
        }
    }
}

/// Vertical span for windowed mode: strictly matches BOSS visible top and height (never shifted).
fn windowed_vertical_span(boss: &BossWindowSnapshot) -> (i32, i32) {
    let min_h = boss.monitor.logical_to_physical(MIN_SIDEBAR_LOGICAL_HEIGHT);
    let top = boss.frame_rect.top;
    let bottom = boss.frame_rect.bottom.max(top + min_h);
    (top, bottom)
}

/// Pure geometry calculation for windowed `DockedStrip` (10px logical width).
/// Strictly attaches to BOSS's visible right outer edge (`sidebar.left == boss.frame_rect.right`)
/// with zero right-edge screen clamping and zero BOSS overlap (allowed to extend past screen edge).
pub fn compute_strip_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let strip_w = boss
        .monitor
        .logical_to_physical(STRIP_LOGICAL_WIDTH)
        .max(8);
    let (top, bottom) = windowed_vertical_span(boss);
    let left = boss.frame_rect.right;
    let right = left + strip_w;

    DockPlacement {
        mode: DockMode::DockedStrip,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        boss_adjust_rect: None,
        folded_inward: false,
        dock_side: DockSide::RightExternal,
        is_pinned: false,
        is_fullscreen_embedded: false,
    }
}

/// Pure geometry calculation for windowed `DockedDrawer` (380px logical width).
/// Strictly attaches to BOSS's visible right outer edge (`sidebar.left == boss.frame_rect.right`),
/// matching BOSS top and height. Never clamps leftward onto BOSS and never resizes/moves BOSS;
/// explicitly permits extending beyond the monitor's right edge so BOSS content is never occluded.
pub fn compute_drawer_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let drawer_w = boss.monitor.logical_to_physical(DRAWER_LOGICAL_WIDTH);
    let (top, bottom) = windowed_vertical_span(boss);
    let left = boss.frame_rect.right;
    let right = left + drawer_w;

    DockPlacement {
        mode: DockMode::DockedDrawer,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        boss_adjust_rect: None,
        folded_inward: false,
        dock_side: DockSide::RightExternal,
        is_pinned: false,
        is_fullscreen_embedded: false,
    }
}

/// Keep a stationary pinned drawer accessible beside an independently positioned window.
fn fit_external_drawer(frame: Rect, work: Rect, placement: &mut DockPlacement) {
    let Some(drawer) = placement.sidebar_rect else {
        return;
    };
    if !work.is_valid() {
        return;
    }
    let width = drawer.width();
    let right_edge = frame.right.max(work.left);
    let left_edge = frame.left.min(work.right);
    let right_room = (work.right - right_edge).max(0);
    let left_room = (left_edge - work.left).max(0);
    let (left, right) = if right_room >= width || right_room >= left_room {
        (right_edge, right_edge + width.min(right_room))
    } else {
        placement.dock_side = DockSide::LeftExternal;
        (left_edge - width.min(left_room), left_edge)
    };
    // A frame spanning both work-area edges has no disjoint horizontal slot.
    if right > left {
        let height = drawer.height().min(work.height());
        let top = drawer.top.clamp(work.top, work.bottom - height);
        placement.sidebar_rect = Some(Rect::new(left, top, right, top + height));
    }
}

/// Fit a contiguous pair at the preferred position in the current physical work area.
fn fit_restored_pair(
    boss: &BossWindowSnapshot,
    preferred: Rect,
    mut placement: DockPlacement,
) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let Some(sidebar) = placement.sidebar_rect else {
        return placement;
    };
    if work.width() < 2 || !work.is_valid() {
        return placement;
    }
    if boss.monitor.needs_floating_drawer() {
        // On a compact work area, do not resize a manually restored main window
        // just to reserve space for the drawer.
        return placement;
    }

    let min_boss_w = MIN_BOSS_WINDOW_WIDTH.min(work.width() - 1);
    let sidebar_w = sidebar.width().min(work.width() - min_boss_w);
    let boss_w = preferred.width().min(work.width() - sidebar_w);
    let boss_h = preferred.height().min(work.height());
    let pair_h = boss_h
        .max(boss.monitor.logical_to_physical(MIN_SIDEBAR_LOGICAL_HEIGHT))
        .min(work.height());
    let left = preferred.left.clamp(work.left, work.right - boss_w - sidebar_w);
    let top = preferred.top.clamp(work.top, work.bottom - pair_h);
    let split_x = left + boss_w;
    let target = Rect::new(left, top, split_x, top + boss_h);
    placement.sidebar_rect = Some(Rect::new(split_x, top, split_x + sidebar_w, top + pair_h));
    placement.boss_target_rect = (target != boss.frame_rect).then_some(target);
    placement
}

/// Pure geometry calculation for joint pseudo-fullscreen mode (native Win32, zero injection):
/// - Expanded: BOSS visible frame fills `[work.left, work.top, work.right - drawer_w, work.bottom]`
///   and sidebar fills `[work.right - drawer_w, work.top, work.right, work.bottom]`.
/// - Collapsed: BOSS automatically widens to `[work.left, work.top, work.right - strip_w, work.bottom]`
///   and the 10px black strip sits flush at the rightmost edge `[work.right - strip_w, work.top, work.right, work.bottom]`.
pub fn compute_pseudo_fullscreen_placement(
    boss: &BossWindowSnapshot,
    expanded: bool,
    pinned: bool,
) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let sidebar_w = if expanded {
        compute_pseudo_fullscreen_drawer_width(boss.monitor)
    } else {
        compute_pseudo_fullscreen_strip_width(boss.monitor)
    };
    let split_x = (work.right - sidebar_w).max(work.left);
    let overlay = boss.monitor.needs_floating_drawer();
    let boss_rect = if overlay {
        // The drawer and strip share the same edge above BOSS. Do not narrow
        // the main window below the size at which the next poll can find it.
        (boss.is_zoomed && boss.frame_rect != work).then_some(work)
    } else {
        Some(Rect::new(work.left, work.top, split_x, work.bottom))
    };
    let sidebar_rect = Rect::new(split_x, work.top, work.right, work.bottom);
    let mode = if !expanded {
        DockMode::DockedStrip
    } else if pinned {
        DockMode::PinnedSplit
    } else {
        DockMode::DockedDrawer
    };

    DockPlacement {
        mode,
        visible: true,
        sidebar_rect: Some(sidebar_rect),
        boss_target_rect: boss_rect,
        boss_adjust_rect: None,
        folded_inward: overlay,
        dock_side: DockSide::RightEmbedded,
        is_pinned: expanded && pinned,
        is_fullscreen_embedded: true,
    }
}

/// Pure geometry calculation for `PinnedSplit`.
/// Protects a minimum physical width floor for BOSS so compact displays never crush the client.
pub fn compute_pinned_split(boss: &BossWindowSnapshot) -> Result<DockPlacement, String> {
    let work = boss.monitor.work_rect;
    let work_w = work.width();
    let desired_sidebar_w = boss.monitor.logical_to_physical(DRAWER_LOGICAL_WIDTH);
    let min_compact_sidebar_w = boss
        .monitor
        .logical_to_physical(MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH);
    let min_boss_w = boss
        .monitor
        .logical_to_physical(MIN_PINNED_BOSS_LOGICAL_WIDTH)
        .max(MIN_BOSS_WINDOW_WIDTH);

    let sidebar_w = if work_w >= min_boss_w + desired_sidebar_w {
        desired_sidebar_w
    } else if work_w >= min_boss_w + min_compact_sidebar_w {
        work_w - min_boss_w
    } else {
        return Err(format!(
            "monitor_too_narrow_for_pinned_split: work_w={} min_required={}",
            work_w,
            min_boss_w + min_compact_sidebar_w
        ));
    };

    let split_x = work.right - sidebar_w;
    let boss_target_rect = Rect::new(work.left, work.top, split_x, work.bottom);
    let sidebar_rect = Rect::new(split_x, work.top, work.right, work.bottom);

    Ok(DockPlacement {
        mode: DockMode::PinnedSplit,
        visible: true,
        sidebar_rect: Some(sidebar_rect),
        boss_target_rect: Some(boss_target_rect),
        boss_adjust_rect: None,
        folded_inward: false,
        dock_side: DockSide::RightEmbedded,
        is_pinned: true,
        is_fullscreen_embedded: true,
    })
}

/// Stateful 4-mode docking state machine with windowed right-outer attachment and
/// native Win32 joint pseudo-fullscreen side-by-side coordination.
#[derive(Debug, Default)]
pub struct DockStateMachine {
    mode: DockMode,
    saved_restore: Option<SavedBossRestore>,
    last_boss_identity: Option<(isize, u32)>,
    last_windowed_frame: Option<(Rect, MonitorWorkArea)>,
    native_restore: Option<NativeRestore>,
    // Ignore queued WinEvents from an episode that already returned to windowed mode.
    gesture_cutoff: Option<Instant>,
    /// Tracks whether user prefers drawer expanded or strip collapsed in windowed mode.
    desired_attached_mode: Option<DockMode>,
    /// User's explicit pin preference while BOSS is in normal windowed mode.
    windowed_pinned: bool,
    /// True when BOSS entered maximized/fullscreen and is coordinated in joint pseudo-fullscreen.
    pseudo_fullscreen_active: bool,
    /// Tracks whether the sidebar is collapsed to the 10px edge strip during joint pseudo-fullscreen
    /// (preserved across BOSS minimize/restore cycles).
    pseudo_fullscreen_collapsed: bool,
    /// Tracks explicit user unpin during a joint pseudo-fullscreen session.
    fullscreen_user_unpinned: bool,
}

#[derive(Debug, Clone, Copy)]
enum NativeRestore {
    Maximized {
        normal_position: Option<Rect>,
        monitor: MonitorWorkArea,
        last_move_size: Option<Instant>,
    },
    Windowed {
        normal_position: Option<Rect>,
        target: Option<Rect>,
        settled: bool,
        monitor: MonitorWorkArea,
    },
    External { frame: Rect, monitor: MonitorWorkArea, pinned_drag: PinnedDrag },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PinnedDrag {
    None,
    Moving,
    // The writer can reject a stale snapshot. Only retry the same released frame.
    AwaitingWrite,
}

impl DockStateMachine {
    /// Only the HWND writer may advance the saved workspace coordinates. A new
    /// rcNormalPosition observed by the patrol alone belongs to the external window.
    pub(crate) fn observe_host_normal_write(
        &mut self, boss: &BossWindowSnapshot, before: Rect, after: Rect,
    ) {
        if self.last_boss_identity != Some((boss.hwnd, boss.pid)) {
            return;
        }
        let saved = match &mut self.native_restore {
            Some(NativeRestore::Maximized { normal_position, monitor, .. })
                if boss.is_zoomed && *monitor == boss.monitor => normal_position,
            Some(NativeRestore::Windowed { normal_position, monitor, .. })
                if !boss.is_zoomed && *monitor == boss.monitor => normal_position,
            _ => return,
        };
        if *saved == Some(before) {
            *saved = Some(after);
        }
    }

    pub fn new() -> Self {
        Self::default()
    }

    pub fn mode(&self) -> DockMode {
        self.mode
    }

    pub fn is_pinned(&self) -> bool {
        if self.pseudo_fullscreen_active {
            !self.fullscreen_user_unpinned && self.mode != DockMode::DockedStrip
        } else {
            self.windowed_pinned || self.mode == DockMode::PinnedSplit
        }
    }

    pub fn is_fullscreen_embedded(&self) -> bool {
        self.pseudo_fullscreen_active
    }

    pub fn is_pseudo_fullscreen(&self) -> bool {
        self.pseudo_fullscreen_active
    }

    pub fn windowed_pinned(&self) -> bool {
        self.windowed_pinned
    }

    pub fn saved_restore(&self) -> Option<SavedBossRestore> {
        self.saved_restore
    }

    pub fn last_boss_hwnd(&self) -> Option<isize> {
        self.last_boss_identity.map(|(hwnd, _)| hwnd)
    }

    /// Reconcile placement against the latest BOSS window snapshot (including login -> workbench
    /// HWND switches, minimize/hide to tray, joint pseudo-fullscreen transitions, and DPI changes).
    pub fn reconcile(&mut self, boss: Option<&BossWindowSnapshot>) -> DockPlacement {
        self.reconcile_native(boss, None, false)
    }

    /// The native normal position is an opaque WINDOWPLACEMENT workspace rectangle.
    /// Compare two observations only; SetWindowPos always uses visible screen coordinates.
    pub(crate) fn reconcile_native(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
        normal_position: Option<Rect>,
        arranged: bool,
    ) -> DockPlacement {
        self.reconcile_at(boss, normal_position, Some(arranged), Instant::now(), None)
    }

    pub(crate) fn reconcile_at(
        &mut self, boss: Option<&BossWindowSnapshot>, normal_position: Option<Rect>,
        arranged: Option<bool>, now: Instant, hook_gesture: Option<MoveSizeEvent>,
    ) -> DockPlacement {
        let Some(snapshot) = boss else {
            self.native_restore = None;
            self.gesture_cutoff = Some(now);
            self.mode = DockMode::DetachedHidden;
            return DockPlacement {
                mode: DockMode::DetachedHidden,
                visible: false,
                sidebar_rect: None,
                boss_target_rect: None,
                boss_adjust_rect: None,
                folded_inward: false,
                dock_side: DockSide::RightExternal,
                is_pinned: self.is_pinned(),
                is_fullscreen_embedded: self.pseudo_fullscreen_active,
            };
        };

        if !snapshot.is_visible
            || snapshot.is_iconic
            || !is_eligible_boss_window(
                &snapshot.class_name,
                snapshot.is_visible,
                snapshot.frame_rect,
            )
        {
            self.native_restore = None;
            self.gesture_cutoff = Some(now);
            self.mode = DockMode::DetachedHidden;
            return DockPlacement {
                mode: DockMode::DetachedHidden,
                visible: false,
                sidebar_rect: None,
                boss_target_rect: None,
                boss_adjust_rect: None,
                folded_inward: false,
                dock_side: DockSide::RightExternal,
                is_pinned: self.is_pinned(),
                is_fullscreen_embedded: self.pseudo_fullscreen_active,
            };
        }

        let identity = (snapshot.hwnd, snapshot.pid);
        let hwnd_switched = self.last_boss_identity.is_some_and(|prev| prev != identity);
        self.last_boss_identity = Some(identity);
        if hwnd_switched {
            self.last_windowed_frame = None;
            self.native_restore = None;
            self.gesture_cutoff = Some(now);
        }

        let monitor = snapshot.monitor;
        let hook_gesture = hook_gesture.filter(|event| {
            now.duration_since(event.at()) < MOVE_SIZE_GRACE
                && self.gesture_cutoff.is_none_or(|cutoff| event.at() > cutoff)
        });
        let moving = snapshot.is_moving_or_sizing || matches!(hook_gesture, Some(MoveSizeEvent::Start(_)));
        let current_gesture = if snapshot.is_moving_or_sizing {
            Some(now)
        } else {
            hook_gesture.map(MoveSizeEvent::at)
        };
        let last_zoomed_gesture = match self.native_restore {
            Some(NativeRestore::Maximized { last_move_size, monitor: previous, .. })
                if previous == monitor => last_move_size.filter(|at| now.duration_since(*at) < MOVE_SIZE_GRACE),
            _ => None,
        };
        let previous_normal = match self.native_restore {
            Some(NativeRestore::Maximized { normal_position, monitor: previous, .. })
            | Some(NativeRestore::Windowed { normal_position, monitor: previous, .. })
                if previous == monitor => normal_position,
            _ => None,
        };
        let normal_changed = matches!((previous_normal, normal_position), (Some(old), Some(new)) if old != new);
        // An external SetWindowPos can replace the very first frame after native
        // restore. Its visible bounds cannot identify the source of the move.
        let same_external_frame = matches!(self.native_restore, Some(NativeRestore::External { frame, monitor: previous, .. })
            if frame == snapshot.frame_rect && previous == monitor);
        let continuing_drag = match self.native_restore {
            Some(NativeRestore::External { pinned_drag: PinnedDrag::Moving, .. }) => true,
            Some(NativeRestore::External { pinned_drag: PinnedDrag::AwaitingWrite, .. }) => same_external_frame,
            _ => false,
        };
        // A pull-down can start while the maximized pair is pinned and finish on another monitor.
        let pinned_drag = continuing_drag || (self.is_pinned()
            && (current_gesture.is_some() || last_zoomed_gesture.is_some()));
        let interactive = !snapshot.is_zoomed
            && (current_gesture.is_some() || arranged == Some(true) || last_zoomed_gesture.is_some()
                || normal_changed || same_external_frame || continuing_drag);
        let is_full = !interactive && is_boss_fullscreen_or_maximized(snapshot);
        if hwnd_switched && self.pseudo_fullscreen_active {
            if !is_full {
                self.pseudo_fullscreen_active = false;
                self.pseudo_fullscreen_collapsed = false;
                self.fullscreen_user_unpinned = false;
                self.saved_restore = None;
            } else {
                self.saved_restore = Some(SavedBossRestore::capture(snapshot));
            }
        }

        // Enter joint pseudo-fullscreen when BOSS is maximized or fills the monitor work area.
        // Preserve the user's collapsed 10px strip state when maximizing from `DockedStrip` so
        // BOSS expands to `work_area.right - 10*scale` and the sidebar stays a slim edge strip
        // (never leaving a wide dark block on the right).
        let exiting_native = matches!(self.native_restore, Some(NativeRestore::Maximized { .. }))
            && !snapshot.is_zoomed;
        if exiting_native {
            self.gesture_cutoff = Some(now);
        }
        // Native restore can report an intermediate frame. Keep fitting until the
        // correction is observed, then release on the next move or monitor change.
        let fitting_restore = !snapshot.is_zoomed && matches!(
            self.native_restore,
            Some(NativeRestore::Windowed { settled, target, monitor: previous, .. })
                if previous == monitor && (!settled || target == Some(snapshot.frame_rect))
        );
        if snapshot.is_zoomed {
            if let Some(saved) = self.saved_restore.as_mut().filter(|r| r.matches(snapshot)) {
                saved.was_zoomed = true;
            }
            self.native_restore = Some(NativeRestore::Maximized {
                normal_position: if matches!(self.native_restore, Some(NativeRestore::Maximized { .. })) {
                    previous_normal.or(normal_position)
                } else {
                    normal_position
                },
                monitor,
                last_move_size: current_gesture.max(last_zoomed_gesture),
            });
        }
        if is_full && !self.pseudo_fullscreen_active && !fitting_restore && !exiting_native {
            let was_collapsed = self.mode == DockMode::DockedStrip
                || (self.mode == DockMode::DetachedHidden
                    && self.desired_attached_mode == Some(DockMode::DockedStrip));
            self.pseudo_fullscreen_active = true;
            self.pseudo_fullscreen_collapsed = was_collapsed;
            self.fullscreen_user_unpinned = was_collapsed || snapshot.monitor.needs_floating_drawer();
            self.saved_restore = Some(SavedBossRestore::capture(snapshot));
            let expanded = !was_collapsed;
            let pinned = !self.fullscreen_user_unpinned;
            let placement = compute_pseudo_fullscreen_placement(snapshot, expanded, pinned);
            self.mode = placement.mode;
            return placement;
        }

        // Stay in joint pseudo-fullscreen while BOSS matches joint fullscreen geometry;
        // exit smoothly if the user manually drags BOSS away or resizes it to a small window.
        if self.pseudo_fullscreen_active {
            if !interactive && !exiting_native && matches_pseudo_fullscreen_geometry(snapshot) {
                let expanded = !self.pseudo_fullscreen_collapsed;
                let pinned = expanded && !self.fullscreen_user_unpinned;
                let placement = compute_pseudo_fullscreen_placement(snapshot, expanded, pinned);
                self.mode = placement.mode;
                return placement;
            }

            // BOSS restored or moved out of joint pseudo-fullscreen into windowed mode.
            // If the user currently has the drawer expanded, keep it expanded in windowed mode;
            // if collapsed, honor their pre-fullscreen windowed preference (`desired_attached_mode`).
            let was_expanded = !self.pseudo_fullscreen_collapsed;
            self.pseudo_fullscreen_active = false;
            self.pseudo_fullscreen_collapsed = false;
            self.fullscreen_user_unpinned = false;
            self.saved_restore = None;
            self.mode = if was_expanded || self.windowed_pinned {
                DockMode::DockedDrawer
            } else {
                match self.desired_attached_mode {
                    Some(DockMode::DockedStrip) => DockMode::DockedStrip,
                    _ => DockMode::DockedDrawer,
                }
            };
        }

        let target_mode = match self.mode {
            DockMode::DetachedHidden | DockMode::PinnedSplit => {
                if self.windowed_pinned {
                    DockMode::DockedDrawer
                } else {
                    self.desired_attached_mode.unwrap_or(DockMode::DockedDrawer)
                }
            }
            other => other,
        };

        let mut placement = match target_mode {
            DockMode::DockedStrip => {
                self.mode = DockMode::DockedStrip;
                let mut placement = compute_strip_placement(snapshot);
                placement.is_pinned = self.windowed_pinned;
                placement.is_fullscreen_embedded = false;
                placement
            }
            _ => {
                self.mode = DockMode::DockedDrawer;
                let mut placement = compute_drawer_placement(snapshot);
                placement.is_pinned = self.windowed_pinned;
                placement.is_fullscreen_embedded = false;
                placement
            }
        };

        // A cleared maximize flag also occurs after a drag or a shell arrangement.
        // Without positive restore evidence, keep the first ordinary frame the OS chose.
        let frame = snapshot.frame_rect;
        let received_target = matches!(self.native_restore,
            Some(NativeRestore::Windowed { target: Some(target), monitor: previous, .. })
                if target == frame && previous == monitor);
        let joint_frame = !received_target && matches_pseudo_fullscreen_geometry(snapshot);
        let work = monitor.work_rect;
        let previous_frame = self.last_windowed_frame
            .filter(|(_, previous)| {
                previous.monitor_rect == monitor.monitor_rect
                    && previous.dpi_x == monitor.dpi_x && previous.dpi_y == monitor.dpi_y
            })
            .map(|(frame, _)| frame);
        // With no saved normal bounds, recover a window stranded beyond this work
        // area. Drawer overflow alone is normal for an ordinary manually placed window.
        let cold_frame_outside_work = previous_normal.is_none() && previous_frame.is_none()
            && (frame.left < work.left || frame.top < work.top
                || frame.right > work.right || frame.bottom > work.bottom);
        let confirmed_restore = arranged == Some(false)
            && previous_normal.is_some() && previous_normal == normal_position;
        if exiting_native && !interactive && joint_frame && previous_normal.is_some() && normal_position.is_none() {
            // A transient read failure cannot establish ownership of this frame.
            // Keep the saved comparison point for the next native observation.
            return placement;
        }
        let starting_restore = exiting_native
            && (confirmed_restore || (previous_frame.is_none() && joint_frame) || cold_frame_outside_work);
        if !interactive && (fitting_restore || starting_restore) {
            // The joint frame also occurs during a genuine restore. Only move it
            // early when native observations confirm the saved ordinary bounds.
            if !joint_frame || (confirmed_restore && previous_frame.is_some()) {
                placement = fit_restored_pair(snapshot, previous_frame.unwrap_or(frame), placement);
            }
            let settled = !joint_frame && placement.boss_target_rect.is_none();
            self.native_restore = Some(NativeRestore::Windowed {
                normal_position: previous_normal.or(normal_position),
                target: placement.boss_target_rect.or(settled.then_some(frame)),
                settled,
                monitor,
            });
            if !settled {
                return placement;
            }
        } else if !snapshot.is_zoomed && (interactive || exiting_native) {
            let pinned_drawer = pinned_drag && self.mode == DockMode::DockedDrawer;
            if pinned_drawer && !moving && arranged == Some(false) {
                placement = fit_restored_pair(snapshot, frame, placement);
            }
            let drag = if pinned_drawer && moving && arranged != Some(true) {
                PinnedDrag::Moving
            } else if placement.boss_target_rect.is_some() {
                PinnedDrag::AwaitingWrite
            } else {
                PinnedDrag::None
            };
            self.native_restore = Some(NativeRestore::External { frame, monitor, pinned_drag: drag });
        } else {
            self.native_restore = None;
        }
        if placement.is_pinned
            && self.mode == DockMode::DockedDrawer
            && !moving
            && placement.boss_target_rect.is_none()
        {
            fit_external_drawer(frame, work, &mut placement);
        }
        self.last_windowed_frame = Some((snapshot.frame_rect, monitor));
        placement
    }

    /// Toggle pin state cleanly:
    /// - In windowed mode: keeps the external drawer expanded without auto-collapse.
    /// - In joint pseudo-fullscreen: pinned keeps side-by-side expanded; unpinned allows
    ///   pointer-leave to collapse to the right-edge 10px strip and widen BOSS automatically.
    pub fn set_pinned(
        &mut self,
        pinned: bool,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        // An explicit pin choice applies to the next windowed drag after restore.
        self.windowed_pinned = pinned;
        if !pinned {
            if let Some(NativeRestore::External { pinned_drag, .. }) = &mut self.native_restore {
                *pinned_drag = PinnedDrag::None;
            }
        }
        let in_pseudo = self.pseudo_fullscreen_active
            || boss
                .map(is_boss_fullscreen_or_maximized)
                .unwrap_or(false);
        if in_pseudo {
            if !self.pseudo_fullscreen_active {
                if let Some(snap) = boss {
                    self.saved_restore = Some(SavedBossRestore::capture(snap));
                }
            }
            self.pseudo_fullscreen_active = true;
            self.pseudo_fullscreen_collapsed = false;
            self.fullscreen_user_unpinned = !pinned;
            if boss.is_some() {
                self.mode = if pinned {
                    DockMode::PinnedSplit
                } else {
                    DockMode::DockedDrawer
                };
            }
            return (self.reconcile(boss), None);
        }

        self.desired_attached_mode = Some(DockMode::DockedDrawer);
        if boss.is_some() {
            self.mode = DockMode::DockedDrawer;
        }
        (self.reconcile(boss), None)
    }

    /// Hover/click on the collapsed 10px strip -> expand drawer.
    /// In joint pseudo-fullscreen, simultaneously narrows BOSS so drawer + BOSS fill work_area.
    pub fn on_pointer_enter(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> Option<DockPlacement> {
        if self.mode != DockMode::DockedStrip {
            return None;
        }
        if self.pseudo_fullscreen_active {
            self.pseudo_fullscreen_collapsed = false;
            self.mode = if self.fullscreen_user_unpinned {
                DockMode::DockedDrawer
            } else {
                DockMode::PinnedSplit
            };
        } else {
            self.mode = DockMode::DockedDrawer;
            self.desired_attached_mode = Some(DockMode::DockedDrawer);
        }
        Some(self.reconcile(boss))
    }

    /// Pointer left the expanded drawer -> auto-collapse to 10px strip ONLY when unpinned.
    /// In joint pseudo-fullscreen (unpinned), collapses to the rightmost 10px strip and widens BOSS.
    pub fn on_pointer_leave(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> Option<DockPlacement> {
        if self.is_pinned() || self.mode != DockMode::DockedDrawer {
            return None;
        }
        self.mode = DockMode::DockedStrip;
        if self.pseudo_fullscreen_active {
            self.pseudo_fullscreen_collapsed = true;
        } else {
            self.desired_attached_mode = Some(DockMode::DockedStrip);
        }
        Some(self.reconcile(boss))
    }

    /// Expand the sidebar drawer. In joint pseudo-fullscreen, narrows BOSS to side-by-side split.
    pub fn expand_drawer(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        if self.pseudo_fullscreen_active {
            self.pseudo_fullscreen_collapsed = false;
            if boss.is_some() {
                self.mode = if self.fullscreen_user_unpinned {
                    DockMode::DockedDrawer
                } else {
                    DockMode::PinnedSplit
                };
            }
            return (self.reconcile(boss), None);
        }
        self.desired_attached_mode = Some(DockMode::DockedDrawer);
        if boss.is_some() {
            self.mode = DockMode::DockedDrawer;
        }
        (self.reconcile(boss), None)
    }

    /// Collapse back to the 10px edge strip.
    /// In joint pseudo-fullscreen, stays in joint pseudo-fullscreen, pins strip flush to work.right,
    /// and widens BOSS to `work.right - strip_w` (never drops out of joint pseudo-fullscreen!).
    pub fn collapse_to_strip(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        if self.pseudo_fullscreen_active {
            self.fullscreen_user_unpinned = true;
            self.pseudo_fullscreen_collapsed = true;
            if boss.is_some() {
                self.mode = DockMode::DockedStrip;
            }
            return (self.reconcile(boss), None);
        }
        self.windowed_pinned = false;
        self.desired_attached_mode = Some(DockMode::DockedStrip);
        if boss.is_some() {
            self.mode = DockMode::DockedStrip;
        }
        (self.reconcile(boss), None)
    }

    /// Pin side-by-side (`PinnedSplit`), entering joint pseudo-fullscreen and saving restore state.
    /// Falls back gracefully to `DockedDrawer` if the monitor is too narrow.
    pub fn pin(&mut self, boss: &BossWindowSnapshot) -> DockPlacement {
        match compute_pinned_split(boss) {
            Ok(placement) => {
                let should_capture = self
                    .saved_restore
                    .map(|s| !s.matches(boss))
                    .unwrap_or(true);
                if should_capture {
                    self.saved_restore = Some(SavedBossRestore::capture(boss));
                }
                let identity = (boss.hwnd, boss.pid);
                if self.last_boss_identity != Some(identity) {
                    self.last_windowed_frame = None;
                    self.native_restore = None;
                }
                self.last_boss_identity = Some(identity);
                self.pseudo_fullscreen_active = true;
                self.pseudo_fullscreen_collapsed = false;
                self.fullscreen_user_unpinned = false;
                self.mode = DockMode::PinnedSplit;
                placement
            }
            Err(_) => {
                self.mode = DockMode::DockedDrawer;
                self.desired_attached_mode = Some(DockMode::DockedDrawer);
                let mut fallback = compute_drawer_placement(boss);
                fallback.is_pinned = self.windowed_pinned;
                fallback
            }
        }
    }

    /// Unpin / detach (e.g. entering standalone login window) and return saved BOSS restore info.
    pub fn unpin(&mut self) -> Option<SavedBossRestore> {
        self.windowed_pinned = false;
        self.pseudo_fullscreen_active = false;
        self.pseudo_fullscreen_collapsed = false;
        self.fullscreen_user_unpinned = false;
        self.native_restore = None;
        self.gesture_cutoff = Some(Instant::now());
        self.last_windowed_frame = None;
        if self.mode == DockMode::PinnedSplit {
            self.mode = DockMode::DockedDrawer;
            self.desired_attached_mode = Some(DockMode::DockedDrawer);
        }
        self.saved_restore.take()
    }

    /// Force the companion sidebar into pinned & expanded state when a new BOSS process
    /// attaches for the first time in the current logged-in session, overriding any stale
    /// unpinned or collapsed-strip state.
    pub fn force_pin_expanded_for_first_launch(&mut self) {
        self.windowed_pinned = true;
        self.desired_attached_mode = Some(DockMode::DockedDrawer);
        self.pseudo_fullscreen_collapsed = false;
        self.fullscreen_user_unpinned = false;
        if self.pseudo_fullscreen_active {
            self.mode = DockMode::PinnedSplit;
        } else if matches!(self.mode, DockMode::DockedStrip | DockMode::DetachedHidden) {
            self.mode = DockMode::DockedDrawer;
        }
    }

    /// Take saved restore record on graceful shutdown without changing anything else.
    pub fn take_restore_on_exit(&mut self) -> Option<SavedBossRestore> {
        self.mode = DockMode::DetachedHidden;
        self.pseudo_fullscreen_active = false;
        self.pseudo_fullscreen_collapsed = false;
        self.saved_restore.take()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Exact Gate 0 measured display: 2560x1600 physical, rcWork 2560x1516, 175% DPI (168).
    fn gate0_175_monitor() -> MonitorWorkArea {
        MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1516),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        }
    }

    fn make_boss(hwnd: isize, frame: Rect, monitor: MonitorWorkArea) -> BossWindowSnapshot {
        BossWindowSnapshot {
            hwnd,
            pid: 113264,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: frame,
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor,
        }
    }

    #[test]
    fn test_dpi_scaling_factors() {
        for (dpi, expected_strip, expected_drawer) in [
            (96, 10, 380),   // 100%
            (120, 13, 475),  // 125%
            (144, 15, 570),  // 150%
            (168, 18, 665),  // 175% (Gate 0 measured)
        ] {
            let mon = MonitorWorkArea {
                dpi_x: dpi,
                dpi_y: dpi,
                ..Default::default()
            };
            assert_eq!(mon.logical_to_physical(STRIP_LOGICAL_WIDTH), expected_strip);
            assert_eq!(
                mon.logical_to_physical(DRAWER_LOGICAL_WIDTH),
                expected_drawer
            );
        }
    }

    #[test]
    fn test_window_eligibility_gate0_rules() {
        // Eligible login window (627x921, Chrome_WidgetWin_0)
        assert!(is_eligible_boss_window(
            "Chrome_WidgetWin_0",
            true,
            Rect::new(965, 296, 1592, 1217)
        ));
        // Eligible Chrome_WidgetWin_1 fallback
        assert!(is_eligible_boss_window(
            "Chrome_WidgetWin_1",
            true,
            Rect::new(0, 0, 1200, 800)
        ));
        // Hidden pre-allocated workbench window must be rejected while hidden
        assert!(!is_eligible_boss_window(
            "Chrome_WidgetWin_0",
            false,
            Rect::new(100, 100, 2458, 1591)
        ));
        // Small tray/tooltip popup (81x65) must be rejected even if visible
        assert!(!is_eligible_boss_window(
            "Chrome_WidgetWin_0",
            true,
            Rect::new(2400, 1400, 2481, 1465)
        ));
        // NotifyIconHostWindow must be rejected
        assert!(!is_eligible_boss_window(
            "Electron_NotifyIconHostWindow",
            true,
            Rect::new(0, 0, 800, 600)
        ));
    }

    #[test]
    fn test_gate0_175dpi_strip_and_drawer_outer_placement() {
        let mon = gate0_175_monitor();
        // Exact Gate 0 measured BOSS login window rect: (965, 296, 1592, 1217)
        let boss = make_boss(0x3b097e, Rect::new(965, 296, 1592, 1217), mon);

        let strip = compute_strip_placement(&boss);
        assert_eq!(strip.mode, DockMode::DockedStrip);
        assert!(strip.visible);
        assert!(!strip.folded_inward);
        // 10px @ 175% = 18px physical width, snapped flush to right outer edge (1592..1610)
        assert_eq!(strip.sidebar_rect, Some(Rect::new(1592, 296, 1610, 1217)));

        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.mode, DockMode::DockedDrawer);
        assert!(drawer.visible);
        assert!(!drawer.folded_inward);
        // 380px @ 175% = 665px physical width -> 1592 + 665 = 2257 <= 2560
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(1592, 296, 2257, 1217)));
    }

    #[test]
    fn test_windowed_175dpi_allows_offscreen_overflow_with_zero_boss_overlap() {
        let mon = gate0_175_monitor(); // 2560x1516 @ 175% DPI, drawer = 665px, strip = 18px
        // Small/windowed BOSS near right edge: right margin is only 260px (< 665px).
        // Must NEVER clamp leftward onto BOSS and NEVER resize/move BOSS!
        let near_edge = make_boss(0x3102a, Rect::new(300, 100, 2300, 1400), mon);

        let drawer = compute_drawer_placement(&near_edge);
        assert_eq!(drawer.mode, DockMode::DockedDrawer);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(!drawer.folded_inward);
        assert!(drawer.boss_target_rect.is_none());
        assert!(drawer.boss_adjust_rect.is_none());
        // Strictly flush with boss.right = 2300, extending past work.right = 2560 to 2965.
        let sb = drawer.sidebar_rect.expect("drawer must have sidebar_rect");
        assert_eq!(sb, Rect::new(2300, 100, 2965, 1400));
        assert_eq!(sb.left, near_edge.frame_rect.right);
        assert!(sb.right > mon.work_rect.right, "windowed sidebar explicitly allowed to overflow right edge");

        // Collapsed 10px strip also hugs boss.right (2300..2318) with zero overlap.
        let strip = compute_strip_placement(&near_edge);
        assert_eq!(strip.mode, DockMode::DockedStrip);
        assert_eq!(strip.dock_side, DockSide::RightExternal);
        assert!(!strip.folded_inward);
        assert!(strip.boss_adjust_rect.is_none());
        assert_eq!(strip.sidebar_rect, Some(Rect::new(2300, 100, 2318, 1400)));

        // Even when BOSS right edge touches screen edge (2560), windowed mode still attaches outside!
        let at_edge = make_boss(0x3102b, Rect::new(600, 120, 2560, 1380), mon);
        let drawer_at_edge = compute_drawer_placement(&at_edge);
        assert_eq!(drawer_at_edge.sidebar_rect, Some(Rect::new(2560, 120, 3225, 1380)));
        assert_eq!(drawer_at_edge.sidebar_rect.unwrap().left, at_edge.frame_rect.right);
    }

    #[test]
    fn maximized_login_and_workbench_have_different_frame_padding() {
        let target = Rect::new(0, 0, 1895, 1516);
        let login = FrameInsets::maximized_content(target, target, target, 168, true);
        let expanded = FrameInsets::from_window_and_visible(target, login).expand_visible_rect(target);
        assert_eq!(expanded, Rect::new(-9, -9, 1904, 1525));
        assert_eq!(FrameInsets::maximized_content(expanded, expanded, expanded, 168, true), target);
        assert_eq!(FrameInsets::maximized_content(expanded, expanded, target, 168, false), target);
        let workbench = Rect::new(-12, -12, 1907, 1528);
        assert_eq!(FrameInsets::maximized_content(workbench, target, target, 168, true), target);
        assert_eq!(FrameInsets::maximized_content(target, target, target, 168, false), target);
        let caption = Rect::new(0, 56, 1895, 1516);
        assert_eq!(FrameInsets::maximized_content(target, target, caption, 168, false), target);
    }

    #[test]
    fn test_dwm_frame_insets_compensation_175dpi() {
        // Win11 at 175% DPI: invisible shadow border ~12px left/right/bottom, 0px top.
        let win_rect = Rect::new(88, 100, 2312, 1412);
        let visible_rect = Rect::new(100, 100, 2300, 1400);
        let insets = FrameInsets::from_window_and_visible(win_rect, visible_rect);
        assert_eq!(
            insets,
            FrameInsets {
                left: 12,
                top: 0,
                right: 12,
                bottom: 12,
            }
        );

        // Target BOSS visible frame in 175% joint pseudo-fullscreen: [0, 0, 1895, 1516]
        let desired_boss_visible = Rect::new(0, 0, 1895, 1516);
        let set_window_pos_rect = insets.expand_visible_rect(desired_boss_visible);
        assert_eq!(set_window_pos_rect, Rect::new(-12, 0, 1907, 1528));
        // Visible frame rendered by Windows equals desired_boss_visible with 0px gap / 0px overlap:
        assert_eq!(set_window_pos_rect.left + insets.left, 0);
        assert_eq!(set_window_pos_rect.right - insets.right, 1895);
        assert_eq!(set_window_pos_rect.bottom - insets.bottom, 1516);
    }

    #[test]
    fn test_joint_pseudo_fullscreen_175dpi_expand_collapse_and_exit() {
        let mon = gate0_175_monitor(); // 2560x1516 @ 175% DPI (drawer=665px, strip=18px)
        let mut sm = DockStateMachine::new();

        // 1. Maximized BOSS enters joint pseudo-fullscreen expanded & pinned:
        //    BOSS visible = [0, 0, 1895, 1516], Sidebar = [1895, 0, 2560, 1516]
        let mut zoomed = make_boss(0x3102a, Rect::new(0, 0, 2560, 1516), mon);
        zoomed.is_zoomed = true;
        let p_enter = sm.reconcile(Some(&zoomed));
        assert!(sm.is_pseudo_fullscreen());
        assert_eq!(p_enter.mode, DockMode::PinnedSplit);
        assert!(p_enter.is_pinned);
        assert!(p_enter.is_fullscreen_embedded);
        assert_eq!(p_enter.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));
        assert_eq!(p_enter.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));
        assert_eq!(
            p_enter.boss_target_rect.unwrap().width() + p_enter.sidebar_rect.unwrap().width(),
            mon.work_rect.width()
        );

        // 2. Next reconcile after SetWindowPos: BOSS has the visible frame [0, 0, 1895, 1516]
        //    Must STAY in joint pseudo-fullscreen (never falsely exit!).
        let mut boss_expanded = zoomed.clone();
        boss_expanded.frame_rect = Rect::new(0, 0, 1895, 1516);
        assert!(matches_pseudo_fullscreen_geometry(&boss_expanded));
        let p_steady = sm.reconcile(Some(&boss_expanded));
        assert!(sm.is_pseudo_fullscreen());
        assert_eq!(p_steady.mode, DockMode::PinnedSplit);
        assert_eq!(p_steady.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));
        assert_eq!(p_steady.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));

        // 3. Collapse to 10px black strip: strip MUST sit flush at screen right edge [2542..2560]
        //    (NEVER floating at 76% / 1895!), and BOSS widens to [0..2542].
        let (p_strip, restore_opt) = sm.collapse_to_strip(Some(&boss_expanded));
        assert!(restore_opt.is_none(), "collapsing in pseudo-fullscreen must stay in pseudo-fullscreen");
        assert!(sm.is_pseudo_fullscreen());
        assert_eq!(p_strip.mode, DockMode::DockedStrip);
        assert!(!p_strip.is_pinned);
        assert_eq!(p_strip.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));
        assert_eq!(p_strip.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
        assert_eq!(p_strip.sidebar_rect.unwrap().right, mon.work_rect.right);

        // 4. Subsequent reconcile with widened BOSS [0, 0, 2542, 1516] stays collapsed on right edge.
        let mut boss_widened = zoomed.clone();
        boss_widened.frame_rect = Rect::new(0, 0, 2542, 1516);
        assert!(matches_pseudo_fullscreen_geometry(&boss_widened));
        let p_strip_steady = sm.reconcile(Some(&boss_widened));
        assert_eq!(p_strip_steady.mode, DockMode::DockedStrip);
        assert_eq!(p_strip_steady.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
        assert_eq!(p_strip_steady.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));

        // 5. Hover/click black strip -> expands full 665px sidebar & narrows BOSS back to 1895px.
        let p_hover_expand = sm
            .on_pointer_enter(Some(&boss_widened))
            .expect("hovering edge strip in pseudo-fullscreen must expand");
        assert_eq!(p_hover_expand.mode, DockMode::DockedDrawer);
        assert!(!p_hover_expand.is_pinned);
        assert_eq!(p_hover_expand.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));
        assert_eq!(p_hover_expand.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));

        // 6. Pointer leaves unpinned pseudo-fullscreen drawer -> collapses back to right edge & widens BOSS.
        let p_leave = sm
            .on_pointer_leave(Some(&boss_expanded))
            .expect("leaving unpinned drawer in pseudo-fullscreen must collapse");
        assert_eq!(p_leave.mode, DockMode::DockedStrip);
        assert_eq!(p_leave.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));
        assert_eq!(p_leave.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));

        // 7. Minimize BOSS -> hides sidebar while preserving pseudo-fullscreen state; restore resumes it.
        let mut iconic = boss_widened.clone();
        iconic.is_iconic = true;
        let p_min = sm.reconcile(Some(&iconic));
        assert!(!p_min.visible);
        assert!(sm.is_pseudo_fullscreen());
        let p_restored_full = sm.reconcile(Some(&boss_widened));
        assert!(p_restored_full.visible);
        assert_eq!(p_restored_full.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));

        // 8. User manually drags BOSS away from top edge -> smoothly exits pseudo-fullscreen to windowed mode.
        let dragged = make_boss(0x3102a, Rect::new(220, 140, 2100, 1360), mon);
        assert!(!matches_pseudo_fullscreen_geometry(&dragged));
        let p_windowed = sm.reconcile(Some(&dragged));
        assert!(!sm.is_pseudo_fullscreen());
        assert!(!p_windowed.is_fullscreen_embedded);
        assert_eq!(p_windowed.dock_side, DockSide::RightExternal);
        assert!(p_windowed.boss_target_rect.is_none());
        assert_eq!(p_windowed.sidebar_rect, Some(Rect::new(2100, 140, 2765, 1360)));
    }

    #[test]
    fn test_pinned_split_and_unpin_restore_175dpi() {
        let mon = gate0_175_monitor();
        let mut boss = make_boss(0x3102a, Rect::new(100, 60, 2458, 1490), mon);
        boss.is_zoomed = true;

        let mut sm = DockStateMachine::new();
        let placed = sm.pin(&boss);
        assert_eq!(placed.mode, DockMode::PinnedSplit);
        // 2560 - 665 = 1895
        assert_eq!(placed.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));
        assert_eq!(placed.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));

        // Unpin must return exact original geometry + zoomed flag
        let restored = sm.unpin().expect("saved restore must exist");
        assert_eq!(restored.hwnd, 0x3102a);
        assert_eq!(restored.original_rect, Rect::new(100, 60, 2458, 1490));
        assert!(restored.was_zoomed);
        assert_eq!(sm.mode(), DockMode::DockedDrawer);
        assert!(sm.saved_restore().is_none());
    }

    #[test]
    fn detach_after_late_maximize_releases_the_entire_current_work_area() {
        let mut boss = make_boss(42, Rect::new(150, 80, 1600, 950), gate0_175_monitor());
        let mut sm = DockStateMachine::new();
        boss.frame_rect = sm.pin(&boss).boss_target_rect.unwrap();
        let original = sm.saved_restore().unwrap();
        assert!(!original.was_zoomed);
        assert_eq!(original.detach_target(&boss), Some(original.original_rect));

        // The native maximize notification may arrive before or after unpin.
        boss.is_zoomed = true;
        assert_eq!(original.detach_target(&boss), Some(boss.monitor.work_rect));
        sm.reconcile(Some(&boss));
        let saved = sm.take_restore_on_exit().unwrap();
        assert!(saved.was_zoomed);
        assert_eq!(saved.detach_target(&boss), Some(boss.monitor.work_rect));

        boss.monitor = MonitorWorkArea {
            monitor_rect: Rect::new(-3840, 0, 0, 2160),
            work_rect: Rect::new(-3840, 0, 0, 2040),
            dpi_x: 240,
            dpi_y: 240,
        };
        boss.frame_rect = compute_pseudo_fullscreen_placement(&boss, true, true).boss_target_rect.unwrap();
        assert_eq!(saved.detach_target(&boss), Some(boss.monitor.work_rect));
        boss.frame_rect = boss.monitor.work_rect;
        assert_eq!(saved.detach_target(&boss), None);
    }

    #[test]
    fn detach_does_not_undo_an_interactive_restore_or_touch_a_reused_handle() {
        let mon = gate0_175_monitor();
        let mut boss = make_boss(42, mon.work_rect, mon);
        let mut sm = DockStateMachine::new();
        boss.frame_rect = sm.reconcile(Some(&boss)).boss_target_rect.unwrap();
        boss.is_zoomed = true;
        sm.reconcile(Some(&boss));
        let saved = sm.unpin().unwrap();
        for change in [
            BossWindowSnapshot { pid: boss.pid + 1, ..boss.clone() },
            BossWindowSnapshot { hwnd: 43, ..boss.clone() },
            BossWindowSnapshot { is_visible: false, ..boss.clone() },
            BossWindowSnapshot { is_iconic: true, ..boss.clone() },
            BossWindowSnapshot { is_moving_or_sizing: true, ..boss.clone() },
            BossWindowSnapshot { is_zoomed: false, ..boss.clone() },
        ] {
            assert_eq!(saved.detach_target(&change), None);
        }
        boss.monitor.work_rect = Rect::new(0, 0, 0, 0);
        assert_eq!(saved.detach_target(&boss), None);
        boss.monitor.work_rect = Rect::new(-1920, 0, 0, 1040);
        assert_eq!(saved.detach_target(&boss), None);
    }

    #[test]
    fn compact_floating_drawer_keeps_the_main_window_eligible_and_can_reopen() {
        for (width, height, dpi) in [(800, 600, 120), (1280, 720, 144), (1280, 720, 192), (919, 720, 96)] {
            let monitor = MonitorWorkArea {
                work_rect: Rect::new(-width, -height, 0, -48),
                monitor_rect: Rect::new(-width, -height, 0, 0),
                dpi_x: dpi, dpi_y: dpi,
            };
            let mut boss = make_boss(88, monitor.work_rect, monitor);
            boss.is_zoomed = true;
            let mut sm = DockStateMachine::new();
            let opened = sm.reconcile(Some(&boss));
            assert_eq!(opened.mode, DockMode::DockedDrawer);
            assert!(opened.folded_inward && !opened.is_pinned);
            let pinned = sm.set_pinned(true, Some(&boss)).0;
            assert!(pinned.is_pinned);
            let strip = sm.collapse_to_strip(Some(&boss)).0;
            assert_eq!(strip.mode, DockMode::DockedStrip);
            let reopened = sm.on_pointer_enter(Some(&boss)).unwrap();
            assert_eq!(reopened.sidebar_rect, opened.sidebar_rect);
            for panel in [opened, pinned, strip, reopened] {
                assert!(panel.visible);
                assert!(panel.boss_target_rect.is_none());
                let rect = panel.sidebar_rect.unwrap();
                assert_eq!(rect.right, monitor.work_rect.right);
                assert_eq!(rect, ensure_sidebar_rect_visible(rect, monitor, panel.mode == DockMode::DockedStrip));
                assert!(is_ready_boss_main_window(&boss));
            }
            assert!(sm.on_pointer_leave(Some(&boss)).is_some());
        }
    }

    #[test]
    fn floating_threshold_and_clamped_control_surface_respect_display_scaling() {
        for dpi in [96, 120, 144, 168, 192, 240, 384] {
            let mon = MonitorWorkArea { dpi_x: dpi, dpi_y: dpi, ..Default::default() };
            let min = mon.logical_to_physical(MIN_PINNED_BOSS_LOGICAL_WIDTH)
                + mon.logical_to_physical(MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH);
            let screen = Rect::new(2560, -120, 2560 + min, 960);
            let mon = MonitorWorkArea { work_rect: screen, monitor_rect: screen, ..mon };
            let boss = make_boss(1, screen, mon);
            let p = compute_pseudo_fullscreen_placement(&boss, true, true);
            assert!(!p.folded_inward);
            assert_eq!(p.boss_target_rect.unwrap().width(), mon.logical_to_physical(640));
            for proposal in [
                Rect::new(screen.right-80, 0, screen.right, 610),
                Rect::new(screen.right-80, 0, screen.right+460, 1660),
            ] {
                let actual = ensure_sidebar_rect_visible(proposal, mon, false);
                assert!(actual.width() >= mon.logical_to_physical(280));
                assert!(actual.left >= screen.left && actual.right <= screen.right);
                assert!(actual.top >= screen.top && actual.bottom <= screen.bottom);
            }
        }
    }

    #[test]
    fn test_pinned_split_narrow_monitor_protection() {
        // Very narrow 900px screen at 100% DPI: min_boss(640) + min_compact(280) = 920 > 900
        let narrow_mon = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 900, 720),
            monitor_rect: Rect::new(0, 0, 900, 760),
            dpi_x: 96,
            dpi_y: 96,
        };
        let boss = make_boss(0x100, Rect::new(20, 20, 880, 700), narrow_mon);
        assert!(compute_pinned_split(&boss).is_err());

        // State machine gracefully falls back to DockedDrawer instead of crushing BOSS
        let mut sm = DockStateMachine::new();
        let fallback = sm.pin(&boss);
        assert_eq!(fallback.mode, DockMode::DockedDrawer);
        assert!(fallback.boss_target_rect.is_none());

        // Medium 960px screen at 100% DPI: shrinks sidebar to 320px to keep BOSS at 640px floor
        let medium_mon = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 960, 720),
            monitor_rect: Rect::new(0, 0, 960, 760),
            dpi_x: 96,
            dpi_y: 96,
        };
        let boss_med = make_boss(0x101, Rect::new(0, 0, 960, 720), medium_mon);
        let split = compute_pinned_split(&boss_med).expect("medium monitor should compact-split");
        assert_eq!(split.boss_target_rect, Some(Rect::new(0, 0, 640, 720)));
        assert_eq!(split.sidebar_rect, Some(Rect::new(640, 0, 960, 720)));
    }

    #[test]
    fn test_detached_hidden_and_login_to_workbench_hwnd_switch() {
        let mon = gate0_175_monitor();
        let mut sm = DockStateMachine::new();

        // BOSS closed -> DetachedHidden
        let hidden = sm.reconcile(None);
        assert_eq!(hidden.mode, DockMode::DetachedHidden);
        assert!(!hidden.visible);

        // Login window appears -> first attach defaults to DockedDrawer (380px logical = 665px @ 175%)
        let login = make_boss(0x3b097e, Rect::new(965, 296, 1592, 1217), mon);
        let on_login = sm.reconcile(Some(&login));
        assert_eq!(on_login.mode, DockMode::DockedDrawer);
        assert!(on_login.visible);
        assert_eq!(on_login.sidebar_rect, Some(Rect::new(1592, 296, 2257, 1217)));
        assert_eq!(sm.last_boss_hwnd(), Some(0x3b097e));

        // Login window hides, workbench window appears with a new HWND -> stays DockedDrawer
        let workbench = make_boss(0x3102a, Rect::new(100, 40, 2458, 1516), mon);
        let on_wb = sm.reconcile(Some(&workbench));
        assert_eq!(on_wb.mode, DockMode::DockedDrawer);
        assert_eq!(sm.last_boss_hwnd(), Some(0x3102a));

        // User collapses sidebar -> transitions to 10px DockedStrip
        let (collapsed, restore) = sm.collapse_to_strip(Some(&workbench));
        assert!(restore.is_none());
        assert_eq!(collapsed.mode, DockMode::DockedStrip);
        assert_eq!(sm.mode(), DockMode::DockedStrip);

        // Workbench minimized -> DetachedHidden
        let mut minimized = workbench.clone();
        minimized.is_iconic = true;
        let on_min = sm.reconcile(Some(&minimized));
        assert_eq!(on_min.mode, DockMode::DetachedHidden);
        assert!(!on_min.visible);

        // Restoring workbench honors user's previous collapse preference (DockedStrip)
        let on_restore = sm.reconcile(Some(&workbench));
        assert_eq!(on_restore.mode, DockMode::DockedStrip);
    }

    #[test]
    fn test_secondary_monitor_negative_coordinates_mixed_dpi() {
        // Left secondary 1080p monitor at 100% DPI: x in [-1920, 0)
        let left_mon = MonitorWorkArea {
            work_rect: Rect::new(-1920, 0, 0, 1040),
            monitor_rect: Rect::new(-1920, 0, 0, 1080),
            dpi_x: 96,
            dpi_y: 96,
        };
        // Windowed BOSS on negative-coordinate monitor attaches strictly outside boss.right (-100..280)
        let boss = make_boss(0x500, Rect::new(-1800, 40, -100, 980), left_mon);
        let drawer = compute_drawer_placement(&boss);
        assert!(!drawer.folded_inward);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(drawer.boss_adjust_rect.is_none());
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(-100, 40, 280, 980)));

        // Maximized/fullscreen on negative-coordinate monitor enters joint pseudo-fullscreen side-by-side
        let full_boss = make_boss(0x501, Rect::new(-1920, 0, 0, 1040), left_mon);
        let mut sm = DockStateMachine::new();
        let full_drawer = sm.reconcile(Some(&full_boss));
        assert!(sm.is_pseudo_fullscreen());
        assert_eq!(full_drawer.boss_target_rect, Some(Rect::new(-1920, 0, -380, 1040)));
        assert_eq!(full_drawer.sidebar_rect, Some(Rect::new(-380, 0, 0, 1040)));
    }

    #[test]
    fn native_maximize_follows_a_175_dpi_secondary_work_area_and_restores() {
        let mut sm = DockStateMachine::new();
        let primary = MonitorWorkArea::default();
        let windowed = make_boss(0x501, Rect::new(120, 100, 1300, 900), primary);
        sm.reconcile(Some(&windowed));

        let secondary = MonitorWorkArea {
            work_rect: Rect::new(-2560, 40, 0, 1440),
            monitor_rect: Rect::new(-2560, 0, 0, 1440),
            dpi_x: 168,
            dpi_y: 168,
        };
        let mut maximized = make_boss(0x501, secondary.work_rect, secondary);
        maximized.is_zoomed = true;
        let paired = sm.reconcile(Some(&maximized));
        let boss_target = Rect::new(-2560, 40, -665, 1440);
        let sidebar_target = Rect::new(-665, 40, 0, 1440);
        assert_eq!(paired.boss_target_rect, Some(boss_target));
        assert_eq!(paired.sidebar_rect, Some(sidebar_target));

        maximized.frame_rect = boss_target;
        assert_eq!(sm.reconcile(Some(&maximized)), paired);
        let restored = sm.reconcile(Some(&windowed));
        assert_eq!(restored.dock_side, DockSide::RightExternal);
        assert_eq!(restored.boss_target_rect, None);
        assert_eq!(restored.sidebar_rect.unwrap().left, windowed.frame_rect.right);
    }

    #[test]
    fn native_restore_keeps_the_original_pair_position_over_repeated_cycles() {
        let mon = gate0_175_monitor();
        let original = make_boss(0x501, Rect::new(68, 61, 1836, 1301), mon);
        let mut maximized = make_boss(original.hwnd, mon.work_rect, mon);
        maximized.is_zoomed = true;
        let displaced = make_boss(original.hwnd, Rect::new(396, 49, 2164, 1289), mon);
        assert_eq!(compute_drawer_placement(&displaced).sidebar_rect.unwrap().right, 2829);

        let mut sm = DockStateMachine::new();
        sm.reconcile(Some(&original));
        for _ in 0..5 {
            let normal = Some(original.frame_rect);
            let paired = sm.reconcile_native(Some(&maximized), normal, false);
            assert_eq!(paired.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));
            assert_eq!(paired.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));
            // The native flag can clear before the final frame arrives. A stale
            // pre-move snapshot must not consume the pending normal placement.
            let intermediate = make_boss(original.hwnd, paired.boss_target_rect.unwrap(), mon);
            assert_eq!(sm.reconcile_native(Some(&intermediate), None, false).boss_target_rect, None);
            assert_eq!(sm.reconcile_native(Some(&intermediate), normal, false).boss_target_rect, Some(original.frame_rect));
            let restored = sm.reconcile(Some(&displaced));
            assert_eq!(restored.boss_target_rect, Some(original.frame_rect));
            assert_eq!(restored.sidebar_rect, Some(Rect::new(1836, 61, 2501, 1301)));
            assert!(!restored.is_fullscreen_embedded);
            assert_eq!(sm.reconcile(Some(&displaced)), restored);
            let settled = sm.reconcile(Some(&original));
            assert_eq!(settled.boss_target_rect, None);
            assert_eq!(settled.sidebar_rect, restored.sidebar_rect);
        }
    }

    #[test]
    fn half_screen_snap_after_native_maximize_keeps_the_system_position() {
        let mon = gate0_175_monitor();
        let original = make_boss(0x501, Rect::new(68, 61, 1836, 1301), mon);
        let mut maximized = make_boss(original.hwnd, mon.work_rect, mon);
        maximized.is_zoomed = true;
        let snapped = make_boss(original.hwnd, Rect::new(0, 0, 1280, 1516), mon);

        for drag_before_snap in [false, true] {
            let mut sm = DockStateMachine::new();
            sm.reconcile(Some(&original));
            sm.reconcile(Some(&maximized));
            if drag_before_snap {
                let mut dragging = snapped.clone();
                dragging.frame_rect = Rect::new(25, 45, 1305, 1500);
                dragging.is_moving_or_sizing = true;
                assert_eq!(sm.reconcile(Some(&dragging)).boss_target_rect, None);
            }
            let placement = sm.reconcile(Some(&snapped));
            assert_eq!(placement.boss_target_rect, None);
            assert_eq!(placement.sidebar_rect, Some(Rect::new(1280, 0, 1945, 1516)));
            assert!(!placement.is_fullscreen_embedded);
            assert_eq!(sm.reconcile(Some(&snapped)), placement);
        }
    }

    #[test]
    fn cold_native_restore_waits_through_unchanged_joint_frames() {
        let mon = gate0_175_monitor();
        let mut sm = DockStateMachine::new();
        let mut maximized = make_boss(0x501, mon.work_rect, mon);
        maximized.is_zoomed = true;
        let paired = sm.reconcile(Some(&maximized));
        let intermediate = make_boss(maximized.hwnd, paired.boss_target_rect.unwrap(), mon);
        for _ in 0..2 {
            let pending = sm.reconcile(Some(&intermediate));
            assert_eq!(pending.boss_target_rect, None);
            assert_eq!(pending.sidebar_rect, paired.sidebar_rect);
        }

        let displaced = make_boss(maximized.hwnd, Rect::new(396, 49, 2164, 1289), mon);
        let restored = sm.reconcile(Some(&displaced));
        let fitted = Rect::new(127, 49, 1895, 1289);
        assert_eq!(restored.boss_target_rect, Some(fitted));
        assert_eq!(restored.sidebar_rect, Some(Rect::new(1895, 49, 2560, 1289)));
        let applied = make_boss(maximized.hwnd, fitted, mon);
        let settled = sm.reconcile(Some(&applied));
        assert_eq!(settled.boss_target_rect, None);
        assert_eq!(settled.sidebar_rect, restored.sidebar_rect);

        // A normal user move after the correction belongs to windowed docking.
        let moved = make_boss(maximized.hwnd, Rect::new(396, 149, 2164, 1389), mon);
        let placement = sm.reconcile(Some(&moved));
        assert_eq!(placement.boss_target_rect, None);
        assert_eq!(placement.sidebar_rect.unwrap().left, moved.frame_rect.right);
    }

    #[test]
    fn native_restore_fits_both_windows_on_a_negative_high_dpi_work_area() {
        let mon = MonitorWorkArea {
            work_rect: Rect::new(-2560, -1516, 0, 0),
            monitor_rect: Rect::new(-2560, -1600, 0, 0),
            dpi_x: 192,
            dpi_y: 192,
        };
        let mut sm = DockStateMachine::new();
        let mut maximized = make_boss(0x502, mon.work_rect, mon);
        maximized.is_zoomed = true;
        sm.reconcile(Some(&maximized));

        // Startup while maximized leaves no prior normal position. Fit the observed frame,
        // reserving room for the 760px drawer and reducing size only if needed.
        let displaced = make_boss(maximized.hwnd, Rect::new(-2100, -1420, -180, 20), mon);
        let restored = sm.reconcile(Some(&displaced));
        assert_eq!(restored.boss_target_rect, Some(Rect::new(-2560, -1440, -760, 0)));
        assert_eq!(restored.sidebar_rect, Some(Rect::new(-760, -1440, 0, 0)));
    }

    #[test]
    fn interactive_drag_restore_keeps_the_user_chosen_position() {
        let mon = gate0_175_monitor();
        let mut sm = DockStateMachine::new();
        sm.reconcile(Some(&make_boss(0x503, Rect::new(68, 61, 1836, 1301), mon)));
        let mut maximized = make_boss(0x503, mon.work_rect, mon);
        maximized.is_zoomed = true;
        sm.reconcile(Some(&maximized));

        let mut dragged = make_boss(0x503, Rect::new(180, 150, 1948, 1390), mon);
        dragged.is_moving_or_sizing = true;
        let restored = sm.reconcile(Some(&dragged));
        assert_eq!(restored.boss_target_rect, None);
        assert_eq!(restored.sidebar_rect.unwrap().left, dragged.frame_rect.right);
        assert!(!restored.is_fullscreen_embedded);
    }

    #[test]
    fn external_layout_after_native_split_keeps_its_position() {
        let mon = gate0_175_monitor();
        let ordinary = make_boss(1, Rect::new(0, 25, 1895, 1516), mon);
        let mut zoom = make_boss(1, Rect::new(0, 0, 1895, 1516), mon);
        zoom.is_zoomed = true;
        let centered = make_boss(1, Rect::new(331, 11, 2228, 1504), mon);
        let changed = Some(centered.frame_rect);
        let original = Some(ordinary.frame_rect);
        let mut cold = DockStateMachine::new();
        assert_eq!(cold.set_pinned(true, Some(&centered)).0.boss_target_rect, None);
        for (pinned, external_while_zoomed, arranged, moving) in [
            (false, false, Some(false), false),
            (true, true, Some(false), false),
            (true, false, Some(false), false),
            (true, false, Some(true), false),
            (true, false, None, false),
            (true, false, Some(false), true),
        ] {
            let now = Instant::now();
            let mut sm = DockStateMachine::new();
            sm.set_pinned(pinned, Some(&ordinary));
            sm.reconcile_at(Some(&zoom), original, Some(false), now, None);
            let normal = if external_while_zoomed { changed } else { original };
            sm.reconcile_at(Some(&zoom), normal, Some(false), now, None);
            let mut restored = centered.clone();
            restored.is_moving_or_sizing = moving;
            let p = sm.reconcile_at(Some(&restored), changed, arranged, now, None);
            assert_eq!(p.boss_target_rect, None);
            assert_eq!(p.sidebar_rect.unwrap().right, if pinned && !moving { 2560 } else { 2893 });
        }
        for width in [1894, 1895] {
            let mut sm = DockStateMachine::new();
            sm.set_pinned(true, Some(&ordinary));
            sm.reconcile_native(Some(&zoom), original, false);
            let zone = make_boss(1, Rect::new(0, 0, width, 1516), mon);
            for _ in 0..2 {
                let p = sm.reconcile_native(Some(&zone), Some(zone.frame_rect), false);
                assert_eq!(p.boss_target_rect, None);
                assert_eq!(p.sidebar_rect.unwrap().left, width);
            }
            assert_eq!(sm.reconcile_native(Some(&centered), changed, false).boss_target_rect, None);
        }
    }

    #[test]
    fn first_windowed_sample_after_pinned_split_requires_native_restore_evidence() {
        for offset in [0, -2560] {
            let r = |l, t, right, b| Rect::new(offset + l, offset + t, offset + right, offset + b);
            let mon = MonitorWorkArea {
                monitor_rect: r(0, 0, 2560, 1600),
                work_rect: r(0, 0, 2560, 1516),
                dpi_x: 168,
                dpi_y: 168,
            };
            let ordinary = make_boss(1, r(0, 25, 1895, 1516), mon);
            let split = make_boss(1, r(0, 0, 1895, 1516), mon);
            let mut zoomed = split.clone();
            zoomed.is_zoomed = true;

            for centered_rect in [r(331, 11, 2228, 1504), r(332, 12, 2227, 1504)] {
                let centered = make_boss(1, centered_rect, mon);
                for (read_normal, intermediate) in
                    [(true, false), (true, true), (false, false), (false, true)]
                {
                    let mut sm = DockStateMachine::new();
                    sm.set_pinned(true, Some(&ordinary));
                    let saved = read_normal.then_some(ordinary.frame_rect);
                    for _ in 0..2 {
                        sm.reconcile_native(Some(&zoomed), saved, false);
                    }
                    if intermediate {
                        sm.reconcile_native(Some(&split), None, false);
                    }
                    // An external writer can publish the centered frame before the first
                    // poll after restore. Missing bounds also provide no ownership evidence.
                    for _ in 0..3 {
                        let p = sm.reconcile_native(
                            Some(&centered), read_normal.then_some(centered_rect), false,
                        );
                        assert_eq!(p.boss_target_rect, None);
                        assert_eq!(p.sidebar_rect.unwrap().left, centered_rect.right);
                        assert_eq!(p.sidebar_rect.unwrap().right, mon.work_rect.right);
                    }
                }

                // The same visible frame may be corrected when the system still reports
                // the host's saved ordinary placement for a native restore.
                let mut sm = DockStateMachine::new();
                sm.set_pinned(true, Some(&ordinary));
                let saved = Some(ordinary.frame_rect);
                sm.reconcile_native(Some(&zoomed), saved, false);
                let p = sm.reconcile_native(Some(&centered), saved, false);
                assert_eq!(p.boss_target_rect, saved);
                assert_eq!(p.sidebar_rect.unwrap().right, mon.work_rect.right);
            }
        }
    }

    #[test]
    fn stationary_pinned_drawer_uses_the_available_outer_edge_on_a_secondary_monitor() {
        let mon = MonitorWorkArea {
            work_rect: Rect::new(-1920, -1060, 0, -40),
            monitor_rect: Rect::new(-1920, -1080, 0, 0),
            dpi_x: 96,
            dpi_y: 96,
        };
        for (frame, side, sidebar) in [
            // Both sides fit. Keep the default right attachment.
            (Rect::new(-1400, -980, -430, -180), DockSide::RightExternal, Rect::new(-430, -980, -50, -180)),
            // The full drawer fits only on the left.
            (Rect::new(-1400, -980, -80, -180), DockSide::LeftExternal, Rect::new(-1780, -980, -1400, -180)),
            // Neither side fits. Use the wider left margin and fit the vertical span.
            (Rect::new(-1620, -1100, -80, -300), DockSide::LeftExternal, Rect::new(-1920, -1060, -1620, -260)),
        ] {
            let boss = make_boss(1, frame, mon);
            let mut sm = DockStateMachine::new();
            sm.set_pinned(true, Some(&boss));
            for _ in 0..3 {
                let p = sm.reconcile(Some(&boss));
                assert_eq!(p.boss_target_rect, None);
                assert_eq!(p.boss_adjust_rect, None);
                assert_eq!(p.dock_side, side);
                assert_eq!(p.sidebar_rect, Some(sidebar));
                assert!(p.is_pinned);
            }
        }
    }

    #[test]
    fn pinned_move_fits_the_released_pair_on_each_axis() {
        let mon = gate0_175_monitor();
        let original = make_boss(1, Rect::new(55, 60, 1500, 1160), mon);
        for (released, fitted) in [
            // Reported 2630 x 1617 joint lower-right on a 2560 x 1516 work area.
            (Rect::new(70, 126, 1965, 1617), Rect::new(0, 25, 1895, 1516)),
            (Rect::new(312, 75, 2012, 1175), Rect::new(195, 75, 1895, 1175)),
            (Rect::new(83, 800, 1483, 1800), Rect::new(83, 516, 1483, 1516)),
            (Rect::new(150, 140, 1600, 1200), Rect::new(150, 140, 1600, 1200)),
        ] {
            let mut sm = DockStateMachine::new();
            sm.set_pinned(true, Some(&original));
            let mut observed = make_boss(1, released, mon);
            observed.is_moving_or_sizing = true;
            let active = sm.reconcile(Some(&observed));
            assert_eq!(active.boss_target_rect, None);
            assert_eq!(active.sidebar_rect.unwrap().left, released.right);
            observed.is_moving_or_sizing = false; // patrol fallback when END was missed
            for _ in 0..2 {
                let p = sm.reconcile(Some(&observed));
                assert_eq!(p.boss_target_rect, (fitted != released).then_some(fitted));
                assert_eq!(p.sidebar_rect, Some(Rect::new(fitted.right, fitted.top, fitted.right + 665, fitted.bottom)));
            }
            observed.frame_rect = fitted;
            assert_eq!(sm.reconcile(Some(&observed)).boss_target_rect, None);
        }
    }

    #[test]
    fn cold_pinned_pull_down_fits_the_end_frame_without_a_move_sample() {
        let mon = gate0_175_monitor();
        let mut zoom = make_boss(1, mon.work_rect, mon);
        zoom.is_zoomed = true;
        let now = Instant::now();
        let mut sm = DockStateMachine::new();
        sm.reconcile_at(Some(&zoom), None, Some(false), now, None);
        let end = Some(MoveSizeEvent::End(now));
        let pulled = make_boss(1, Rect::new(12, 0, 1907, 1491), mon);
        let p = sm.reconcile_at(Some(&pulled), None, Some(false), now, end);
        assert_eq!(p.boss_target_rect, Some(Rect::new(0, 0, 1895, 1491)));
        assert_eq!(p.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1491)));
        // A different window placement supersedes a rejected or delayed write.
        let zone = make_boss(1, Rect::new(1400, 50, 2500, 1000), mon);
        assert_eq!(sm.reconcile(Some(&zone)).boss_target_rect, None);
    }

    #[test]
    fn move_events_after_caption_restore_respect_the_explicit_pin() {
        let mon = gate0_175_monitor();
        let now = Instant::now();
        let mut zoom = make_boss(1, mon.work_rect, mon);
        zoom.is_zoomed = true;
        let restored = make_boss(1, Rect::new(0, 25, 1895, 1516), mon);
        let moved = make_boss(1, Rect::new(70, 126, 1965, 1617), mon);
        for pinned in [false, true] {
            let mut sm = DockStateMachine::new();
            sm.set_pinned(pinned, Some(&zoom));
            sm.reconcile_at(Some(&restored), None, Some(false), now, None);
            let start = now + Duration::from_millis(10);
            let end = start + Duration::from_millis(50);
            let live = sm.reconcile_at(Some(&moved), None, Some(false), start, Some(MoveSizeEvent::Start(start)));
            assert_eq!(live.boss_target_rect, None);
            assert_eq!(live.sidebar_rect.unwrap().right, 2630);
            let released = sm.reconcile_at(Some(&moved), None, Some(false), end, Some(MoveSizeEvent::End(end)));
            assert_eq!(released.boss_target_rect, pinned.then_some(restored.frame_rect));
        }
    }

    #[test]
    fn pinned_drag_uses_the_destination_work_area_and_yields_to_snap() {
        let primary = gate0_175_monitor();
        let left = MonitorWorkArea {
            monitor_rect: Rect::new(-1920, -1000, 0, 80),
            work_rect: Rect::new(-1920, -960, 0, 80),
            dpi_x: 96,
            dpi_y: 96,
        };
        let mut original = make_boss(1, Rect::new(80, 45, 1350, 1045), primary);
        let mut sm = DockStateMachine::new();
        sm.set_pinned(true, Some(&original));
        original.is_moving_or_sizing = true;
        sm.reconcile(Some(&original));
        let dropped = make_boss(1, Rect::new(-1410, -1000, -110, 0), left);
        let p = sm.reconcile(Some(&dropped));
        assert_eq!(p.boss_target_rect, Some(Rect::new(-1680, -960, -380, 40)));
        assert_eq!(p.sidebar_rect, Some(Rect::new(-380, -960, 0, 40)));

        for right in [1470, 1894, 1895, 2560] {
            let snapped = make_boss(1, Rect::new(right - 1470, 0, right, 1516), primary);
            let now = Instant::now();
            let p = sm.reconcile_at(Some(&snapped), None, Some(true), now, Some(MoveSizeEvent::End(now)));
            assert_eq!(p.boss_target_rect, None);
            if right == primary.work_rect.right {
                assert_eq!(p.dock_side, DockSide::LeftExternal);
                assert_eq!(p.sidebar_rect.unwrap(), Rect::new(425, 0, 1090, 1516));
            } else {
                assert_eq!(p.sidebar_rect.unwrap().left, right);
            }
            assert_eq!(sm.reconcile(Some(&snapped)), p);
        }
    }

    #[test]
    fn released_drag_and_unsignaled_snap_keep_the_first_system_frame() {
        let mon = gate0_175_monitor();
        let original = make_boss(0x501, Rect::new(68, 61, 1836, 1301), mon);
        let mut maximized = make_boss(original.hwnd, mon.work_rect, mon);
        maximized.is_zoomed = true;
        for frame in [
            Rect::new(100, 150, 1868, 1390), // released drag, both windows fit
            Rect::new(180, 150, 1948, 1390), // released drag with external drawer overflow
            Rect::new(0, 0, 853, 1516), Rect::new(853, 0, 2560, 1516),
            Rect::new(0, 0, 1920, 1516), Rect::new(1280, 0, 2560, 758),
        ] {
            let mut sm = DockStateMachine::new();
            sm.reconcile(Some(&original));
            sm.reconcile(Some(&maximized));
            let released = make_boss(original.hwnd, frame, mon);
            for _ in 0..2 {
                let p = sm.reconcile(Some(&released));
                assert_eq!(p.boss_target_rect, None, "system frame {frame:?}");
                assert_eq!(p.sidebar_rect.unwrap().left, frame.right);
            }
            let next_layout = make_boss(original.hwnd, Rect::new(1000, 120, 2050, 1390), mon);
            assert_eq!(sm.reconcile(Some(&next_layout)).boss_target_rect, None);
        }
    }

    #[test]
    fn shell_arrangement_or_gesture_overrides_an_unchanged_native_normal_position() {
        let mon = gate0_175_monitor();
        let original = make_boss(0x501, Rect::new(68, 61, 1836, 1301), mon);
        let mut maximized = make_boss(original.hwnd, mon.work_rect, mon);
        maximized.is_zoomed = true;
        let normal = Some(Rect::new(55, 60, 1848, 1313));
        for (arranged, gesture) in [(true, false), (false, true), (false, false)] {
            let mut sm = DockStateMachine::new();
            sm.reconcile_native(Some(&original), normal, false);
            let paired = sm.reconcile_native(Some(&maximized), normal, false);
            let frame = if arranged { paired.boss_target_rect.unwrap() }
                else { Rect::new(396, 49, 2164, 1289) };
            let mut observed = make_boss(original.hwnd, frame, mon);
            observed.is_moving_or_sizing = gesture;
            let p = sm.reconcile_native(Some(&observed), normal, arranged);
            assert_eq!(p.boss_target_rect, (!(arranged || gesture)).then_some(original.frame_rect));
        }
    }

    #[test]
    fn move_size_wake_can_precede_the_first_windowed_frame() {
        let mon = gate0_175_monitor();
        let original = make_boss(0x501, Rect::new(68, 61, 1836, 1301), mon);
        let mut zoomed = make_boss(original.hwnd, mon.work_rect, mon);
        zoomed.is_zoomed = true;
        zoomed.is_moving_or_sizing = true;
        let release = make_boss(original.hwnd, Rect::new(100, 150, 1868, 1390), mon);
        let normal = Some(original.frame_rect);
        let mut sm = DockStateMachine::new();
        sm.reconcile_native(Some(&original), normal, false);
        sm.reconcile_native(Some(&zoomed), normal, false);
        assert_eq!(sm.reconcile_native(Some(&release), normal, false).boss_target_rect, None);
        // A later independent maximize/restore must not inherit the gesture.
        zoomed.is_moving_or_sizing = false;
        sm.reconcile_native(Some(&zoomed), normal, false);
        assert_eq!(sm.reconcile_native(Some(&original), normal, false).boss_target_rect, Some(release.frame_rect));
    }

    #[test]
    fn external_zone_survives_joint_width_collisions_and_repeated_samples() {
        for dpi in [96, 120, 144, 168, 192] {
            let mut mon = gate0_175_monitor();
            mon.dpi_x = dpi;
            mon.dpi_y = dpi;
            let original = make_boss(1, Rect::new(68, 61, 1836, 1301), mon);
            let mut zoom = make_boss(1, mon.work_rect, mon);
            zoom.is_zoomed = true;
            let joint = compute_pseudo_fullscreen_placement(&zoom, true, false).boss_target_rect.unwrap();
            for right in [joint.right - 1, joint.right, joint.right + 1, mon.work_rect.right - 1] {
                let zone = make_boss(1, Rect::new(joint.left, joint.top, right, joint.bottom), mon);
                for (has_normal, shell) in [(true, Some(false)), (true, None), (false, None)] {
                    let mut sm = DockStateMachine::new();
                    let prior = has_normal.then_some(original.frame_rect);
                    let updated = has_normal.then_some(zone.frame_rect);
                    let now = Instant::now();
                    sm.reconcile_at(Some(&original), prior, shell, now, None);
                    sm.reconcile_at(Some(&zoom), prior, shell, now, None);
                    // An external tool can change rcNormalPosition even while still zoomed.
                    sm.reconcile_at(Some(&zoom), updated, shell, now, None);
                    for _ in 0..3 {
                        let p = sm.reconcile_at(Some(&zone), updated, shell, now, None);
                        assert_eq!(p.boss_target_rect, None, "dpi={dpi} right={right}");
                        assert_eq!(p.sidebar_rect.unwrap().left, right);
                    }
                }
            }
        }
    }

    #[test]
    fn only_a_verified_host_write_advances_the_saved_normal_position() {
        let mon = gate0_175_monitor();
        let original = make_boss(1, Rect::new(68, 61, 1836, 1301), mon);
        let mut zoom = make_boss(1, mon.work_rect, mon);
        zoom.is_zoomed = true;
        let restored = make_boss(1, Rect::new(396, 49, 2164, 1289), mon);
        let old = Rect::new(58, 61, 1846, 1311);
        let new = Rect::new(50, 52, 1840, 1303);
        for valid_write in [true, false] {
            let mut sm = DockStateMachine::new();
            sm.reconcile_native(Some(&original), Some(old), false);
            sm.reconcile_native(Some(&zoom), Some(old), false);
            let mut wrong_pid = zoom.clone();
            wrong_pid.pid += 1;
            sm.observe_host_normal_write(&wrong_pid, old, new);
            sm.observe_host_normal_write(&zoom, new, old);
            if valid_write {
                sm.observe_host_normal_write(&zoom, old, new);
            }
            sm.reconcile_native(Some(&zoom), Some(new), false);
            let p = sm.reconcile_native(Some(&restored), Some(new), false);
            assert_eq!(p.boss_target_rect, valid_write.then_some(original.frame_rect));
            // An external update during a pending write also owns its new frame.
            let next = make_boss(1, Rect::new(55, 55, 1800, 1280), mon);
            assert_eq!(sm.reconcile_native(Some(&next), Some(next.frame_rect), false).boss_target_rect, None);
        }
    }

    #[test]
    fn zoomed_patrols_preserve_a_live_gesture_without_extending_its_deadline() {
        let mon = gate0_175_monitor();
        let original = make_boss(1, Rect::new(68, 61, 1836, 1301), mon);
        let mut zoom = make_boss(1, mon.work_rect, mon);
        zoom.is_zoomed = true;
        let chosen = make_boss(1, Rect::new(100, 150, 1868, 1390), mon);
        let normal = Some(original.frame_rect);
        let start = Instant::now();
        for elapsed in [MOVE_SIZE_GRACE / 2, MOVE_SIZE_GRACE] {
            let mut sm = DockStateMachine::new();
            sm.reconcile_at(Some(&original), normal, Some(false), start, None);
            sm.reconcile_at(Some(&zoom), normal, Some(false), start, Some(MoveSizeEvent::Start(start)));
            for n in 1..=4 {
                sm.reconcile_at(Some(&zoom), normal, Some(false), start + elapsed * n / 5, None);
            }
            let until = start + elapsed;
            let p = sm.reconcile_at(Some(&chosen), normal, Some(false), until, None);
            let expired = elapsed >= MOVE_SIZE_GRACE;
            assert_eq!(p.boss_target_rect, expired.then_some(original.frame_rect));
            let settled = if expired { &original } else { &chosen };
            sm.reconcile_at(Some(settled), normal, Some(false), until, None);
            // Late delivery from the previous episode is still inside the grace
            // period in the first case. It cannot turn the next restore into a drag.
            sm.reconcile_at(Some(&zoom), normal, Some(false), until, Some(MoveSizeEvent::Start(start)));
            let displaced = make_boss(1, Rect::new(396, 49, 2164, 1289), mon);
            assert_eq!(sm.reconcile_at(Some(&displaced), normal, Some(false), until, None).boss_target_rect,
                       Some(settled.frame_rect));
        }
    }

    #[test]
    fn cold_restore_survives_jitter_until_the_fitted_frame_is_observed() {
        for dpi in [96, 168, 192] {
            let mon = MonitorWorkArea {
                monitor_rect: Rect::new(-2560, -1600, 0, 0),
                work_rect: Rect::new(-2560, -1516, 0, 0),
                dpi_x: dpi, dpi_y: dpi,
            };
            let mut sm = DockStateMachine::new();
            let mut maximized = make_boss(0x501, mon.work_rect, mon);
            maximized.is_zoomed = true;
            let joint = sm.reconcile(Some(&maximized)).boss_target_rect.unwrap();
            for offset in [-1, 1, -2, 0] {
                let jitter = Rect::new(joint.left + offset, joint.top, joint.right + offset, joint.bottom);
                let observed = make_boss(maximized.hwnd, jitter, mon);
                assert_eq!(sm.reconcile(Some(&observed)).boss_target_rect, None);
            }
            let displaced = make_boss(maximized.hwnd, Rect::new(-2000, -1440, -100, -160), mon);
            let corrected = sm.reconcile(Some(&displaced));
            let fitted = corrected.boss_target_rect.unwrap();
            let available = mon.work_rect.width() - mon.logical_to_physical(DRAWER_LOGICAL_WIDTH);
            assert_eq!(fitted.width(), displaced.frame_rect.width().min(available));
            assert_eq!(corrected.sidebar_rect.unwrap().right, mon.work_rect.right);
            assert_eq!(sm.reconcile(Some(&make_boss(maximized.hwnd, fitted, mon))).boss_target_rect, None);
            assert_eq!(sm.reconcile(Some(&displaced)).boss_target_rect, None);
        }
    }

    #[test]
    fn test_windowed_right_external_expand_and_collapse_exact_coords() {
        let mon = MonitorWorkArea::default(); // 1920x1040 @ 100% DPI (strip=10, drawer=380)
        let boss = make_boss(0x701, Rect::new(120, 80, 1280, 960), mon);

        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.mode, DockMode::DockedDrawer);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(!drawer.folded_inward);
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(1280, 80, 1660, 960)));

        let strip = compute_strip_placement(&boss);
        assert_eq!(strip.mode, DockMode::DockedStrip);
        assert_eq!(strip.dock_side, DockSide::RightExternal);
        assert!(!strip.folded_inward);
        assert_eq!(strip.sidebar_rect, Some(Rect::new(1280, 80, 1290, 960)));
    }

    #[test]
    fn test_fullscreen_and_maximized_auto_switch_to_joint_pseudo_fullscreen() {
        let mon = MonitorWorkArea::default(); // 1920x1040 @ 100% DPI (drawer=380)
        let mut sm = DockStateMachine::new();

        // Start in normal windowed mode (unpinned)
        let windowed = make_boss(0x703, Rect::new(100, 80, 1260, 920), mon);
        let p_win = sm.reconcile(Some(&windowed));
        assert_eq!(p_win.mode, DockMode::DockedDrawer);
        assert_eq!(p_win.dock_side, DockSide::RightExternal);
        assert!(!p_win.is_pinned);
        assert!(!p_win.is_fullscreen_embedded);

        // Maximized via IsZoomed -> joint pseudo-fullscreen: BOSS [0..1540], sidebar [1540..1920]
        let mut zoomed = make_boss(0x703, Rect::new(0, 0, 1920, 1040), mon);
        zoomed.is_zoomed = true;
        let p_full = sm.reconcile(Some(&zoomed));
        assert_eq!(p_full.mode, DockMode::PinnedSplit);
        assert_eq!(p_full.dock_side, DockSide::RightEmbedded);
        assert!(p_full.is_pinned);
        assert!(p_full.is_fullscreen_embedded);
        assert_eq!(p_full.boss_target_rect, Some(Rect::new(0, 0, 1540, 1040)));
        assert_eq!(p_full.sidebar_rect, Some(Rect::new(1540, 0, 1920, 1040)));
        // Pointer leave must NOT collapse while pinned
        assert!(sm.on_pointer_leave(Some(&zoomed)).is_none());

        // Borderless near-fullscreen (within 16px tolerance, is_zoomed=false) also triggers joint pseudo-fullscreen
        let mut sm2 = DockStateMachine::new();
        let borderless = make_boss(0x704, Rect::new(4, 4, 1916, 1036), mon);
        assert!(is_boss_fullscreen_or_maximized(&borderless));
        let p_borderless = sm2.reconcile(Some(&borderless));
        assert_eq!(p_borderless.mode, DockMode::PinnedSplit);
        assert!(p_borderless.is_pinned);
        assert!(p_borderless.is_fullscreen_embedded);
        assert_eq!(p_borderless.boss_target_rect, Some(Rect::new(0, 0, 1540, 1040)));
        assert_eq!(p_borderless.sidebar_rect, Some(Rect::new(1540, 0, 1920, 1040)));
    }

    #[test]
    fn test_exit_fullscreen_restores_external_dock_and_prior_pin_preference() {
        let mon = MonitorWorkArea::default();
        let windowed = make_boss(0x705, Rect::new(100, 80, 1260, 920), mon);
        let mut zoomed = make_boss(0x705, Rect::new(0, 0, 1920, 1040), mon);
        zoomed.is_zoomed = true;

        // Case A: Unpinned in windowed -> enter fullscreen (auto-pinned) -> exit fullscreen -> back to unpinned external
        let mut sm_unpinned = DockStateMachine::new();
        let _ = sm_unpinned.reconcile(Some(&windowed));
        assert!(!sm_unpinned.is_pinned());
        let p_full = sm_unpinned.reconcile(Some(&zoomed));
        assert!(p_full.is_pinned);
        assert!(p_full.is_fullscreen_embedded);
        let p_back = sm_unpinned.reconcile(Some(&windowed));
        assert_eq!(p_back.mode, DockMode::DockedDrawer);
        assert_eq!(p_back.dock_side, DockSide::RightExternal);
        assert!(!p_back.is_pinned);
        assert!(!p_back.is_fullscreen_embedded);
        assert_eq!(p_back.sidebar_rect, Some(Rect::new(1260, 80, 1640, 920)));

        // Case B: User pinned in windowed -> enter fullscreen -> exit fullscreen -> preserves pinned external state
        let mut sm_pinned = DockStateMachine::new();
        let _ = sm_pinned.reconcile(Some(&windowed));
        let (p_pin, _) = sm_pinned.set_pinned(true, Some(&windowed));
        assert!(p_pin.is_pinned);
        assert_eq!(p_pin.dock_side, DockSide::RightExternal);
        let _ = sm_pinned.reconcile(Some(&zoomed));
        let p_restored = sm_pinned.reconcile(Some(&windowed));
        assert_eq!(p_restored.mode, DockMode::DockedDrawer);
        assert_eq!(p_restored.dock_side, DockSide::RightExternal);
        assert!(p_restored.is_pinned);
        assert!(!p_restored.is_fullscreen_embedded);
    }

    #[test]
    fn test_pointer_leave_collapses_unpinned_drawer_and_pin_keeps_expanded() {
        let mon = MonitorWorkArea::default();
        let boss = make_boss(0x706, Rect::new(100, 80, 1260, 920), mon);
        let mut sm = DockStateMachine::new();

        // Initially attached in unpinned external drawer
        let p0 = sm.reconcile(Some(&boss));
        assert_eq!(p0.mode, DockMode::DockedDrawer);
        assert!(!p0.is_pinned);

        // Pointer leaves unpinned drawer -> collapses to 10px external strip
        let collapsed = sm
            .on_pointer_leave(Some(&boss))
            .expect("unpinned drawer should auto-collapse on pointer leave");
        assert_eq!(collapsed.mode, DockMode::DockedStrip);
        assert_eq!(collapsed.sidebar_rect, Some(Rect::new(1260, 80, 1270, 920)));

        // Pointer hovers strip -> expands back outward to 380px drawer
        let expanded = sm
            .on_pointer_enter(Some(&boss))
            .expect("strip should expand on pointer enter");
        assert_eq!(expanded.mode, DockMode::DockedDrawer);
        assert_eq!(expanded.sidebar_rect, Some(Rect::new(1260, 80, 1640, 920)));

        // User clicks Pin -> external drawer stays expanded and pointer leave becomes a no-op
        let (pinned, _) = sm.set_pinned(true, Some(&boss));
        assert!(pinned.is_pinned);
        assert_eq!(pinned.mode, DockMode::DockedDrawer);
        assert!(sm.on_pointer_leave(Some(&boss)).is_none());
        assert_eq!(sm.mode(), DockMode::DockedDrawer);

        // User clicks Unpin -> pointer leave auto-collapses again
        let (unpinned, _) = sm.set_pinned(false, Some(&boss));
        assert!(!unpinned.is_pinned);
        let collapsed_again = sm
            .on_pointer_leave(Some(&boss))
            .expect("unpinned drawer should collapse again after unpin");
        assert_eq!(collapsed_again.mode, DockMode::DockedStrip);
    }

    #[test]
    fn test_compute_standalone_auth_rect_centered_across_dpis() {
        let mon_100 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 1920, 1040),
            monitor_rect: Rect::new(0, 0, 1920, 1080),
            dpi_x: 96,
            dpi_y: 96,
        };
        let r100 = compute_standalone_auth_rect(mon_100);
        assert_eq!(r100.width(), STANDALONE_AUTH_LOGICAL_WIDTH as i32);
        assert_eq!(r100.height(), STANDALONE_AUTH_LOGICAL_HEIGHT as i32);
        assert_eq!(r100.left, (1920 - STANDALONE_AUTH_LOGICAL_WIDTH as i32) / 2);
        assert_eq!(r100.top, (1040 - STANDALONE_AUTH_LOGICAL_HEIGHT as i32) / 2);

        let mon_175 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        let r175 = compute_standalone_auth_rect(mon_175);
        assert_eq!(
            r175.width(),
            mon_175.logical_to_physical_ceil(STANDALONE_AUTH_LOGICAL_WIDTH)
        );
        assert_eq!(
            r175.height(),
            mon_175.logical_height_to_physical_ceil(STANDALONE_AUTH_LOGICAL_HEIGHT)
        );
        assert!(r175.left > mon_175.work_rect.left);
        assert!(r175.right < mon_175.work_rect.right);
        assert!(r175.top > mon_175.work_rect.top);
        assert!(r175.bottom < mon_175.work_rect.bottom);

        // Fractional DPI (175%) with odd logical height must ceiling-round so footer never clips.
        let r175_odd = compute_standalone_auth_rect_for_height(mon_175, 577);
        assert_eq!(r175_odd.height(), 1010); // ceil(577 * 1.75) = ceil(1009.75) = 1010

        // Compact 1366x728 work area clamps cleanly within work_area.height - 48*scale margin.
        let mon_compact = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 1366, 728),
            monitor_rect: Rect::new(0, 0, 1366, 768),
            dpi_x: 144,
            dpi_y: 144,
        };
        let rc = compute_standalone_auth_rect(mon_compact);
        assert!(rc.height() <= mon_compact.work_rect.height() - mon_compact.logical_height_to_physical_ceil(48));
        assert!(rc.top >= mon_compact.work_rect.top);
        assert!(rc.bottom <= mon_compact.work_rect.bottom);
    }

    #[test]
    fn test_compute_standalone_auth_rect_anchored_preserves_top_left_and_clamps() {
        let mon_100 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 1920, 1040),
            monitor_rect: Rect::new(0, 0, 1920, 1080),
            dpi_x: 96,
            dpi_y: 96,
        };
        let initial = compute_standalone_auth_rect_for_height(mon_100, 480);
        assert_eq!(initial.height(), 480);
        assert_eq!(initial.top, (1040 - 480) / 2);

        // Expanding to register mode keeps top-left anchor stable.
        let expanded = compute_standalone_auth_rect_anchored(mon_100, Some(initial), 580, false);
        assert_eq!(expanded.left, initial.left);
        assert_eq!(expanded.top, initial.top);
        assert_eq!(expanded.height(), 580);

        // Near bottom edge, expanding nudges top up to stay inside work_rect margin.
        let low_anchor = Rect::new(300, 600, 300 + 436, 600 + 420);
        let clamped = compute_standalone_auth_rect_anchored(mon_100, Some(low_anchor), 680, false);
        assert_eq!(clamped.left, 300);
        assert_eq!(clamped.height(), 680);
        assert!(clamped.bottom <= mon_100.work_rect.bottom - 16);
        assert!(clamped.top >= mon_100.work_rect.top + 16);
    }

    #[test]
    fn test_collapsed_strip_maximize_boss_preserves_slim_strip_without_black_bar_175dpi() {
        let mon = gate0_175_monitor(); // 2560x1516 @ 175% DPI -> strip = 18px, drawer = 665px
        let mut sm = DockStateMachine::new();

        // 1. Start windowed and collapse to the 10px (18px physical) edge strip.
        let windowed = make_boss(0x8810, Rect::new(120, 80, 1800, 1380), mon);
        let _ = sm.reconcile(Some(&windowed));
        let (collapsed_win, _) = sm.collapse_to_strip(Some(&windowed));
        assert_eq!(collapsed_win.mode, DockMode::DockedStrip);
        assert_eq!(collapsed_win.sidebar_rect, Some(Rect::new(1800, 80, 1818, 1380)));

        // 2. While collapsed, user clicks Maximize on BOSS (`is_zoomed = true`).
        //    Must enter joint pseudo-fullscreen in COLLAPSED state:
        //    BOSS gets [0, 0, 2542, 1516] (99.3% width) and sidebar gets [2542, 0, 2560, 1516] (18px).
        let mut zoomed = make_boss(0x8810, Rect::new(0, 0, 2560, 1516), mon);
        zoomed.is_zoomed = true;
        let p_max = sm.reconcile(Some(&zoomed));
        assert!(sm.is_pseudo_fullscreen());
        assert_eq!(p_max.mode, DockMode::DockedStrip);
        assert!(p_max.is_fullscreen_embedded);
        assert_eq!(p_max.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));
        assert_eq!(p_max.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
        let sb = p_max.sidebar_rect.unwrap();
        assert_eq!(sb.width(), 18, "collapsed strip at 175% DPI must be 18px, never 630px+ black bar");
        assert!(sb.width() >= MIN_WINDOW_PHYSICAL_WIDTH as i32);

        // 3. Steady-state reconcile after positioning keeps the slim 18px strip.
        let mut boss_widened = zoomed.clone();
        boss_widened.frame_rect = Rect::new(0, 0, 2542, 1516);
        let p_steady = sm.reconcile(Some(&boss_widened));
        assert_eq!(p_steady.mode, DockMode::DockedStrip);
        assert_eq!(p_steady.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
        assert_eq!(p_steady.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));

        // 4. Hovering the 18px strip expands to side-by-side drawer, and leaving re-collapses to 18px.
        let p_expand = sm.on_pointer_enter(Some(&boss_widened)).expect("hover must expand");
        assert_eq!(p_expand.mode, DockMode::DockedDrawer);
        assert_eq!(p_expand.sidebar_rect, Some(Rect::new(1895, 0, 2560, 1516)));
        assert_eq!(p_expand.boss_target_rect, Some(Rect::new(0, 0, 1895, 1516)));

        let mut boss_narrowed = zoomed.clone();
        boss_narrowed.frame_rect = Rect::new(0, 0, 1895, 1516);
        let p_recollapse = sm.on_pointer_leave(Some(&boss_narrowed)).expect("leave must re-collapse");
        assert_eq!(p_recollapse.mode, DockMode::DockedStrip);
        assert_eq!(p_recollapse.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));
        assert_eq!(p_recollapse.boss_target_rect, Some(Rect::new(0, 0, 2542, 1516)));

        // 5. Dragging BOSS back out to windowed mode honors user's collapsed preference.
        let p_windowed = sm.reconcile(Some(&windowed));
        assert!(!sm.is_pseudo_fullscreen());
        assert_eq!(p_windowed.mode, DockMode::DockedStrip);
        assert_eq!(p_windowed.sidebar_rect, Some(Rect::new(1800, 80, 1818, 1380)));

        // 6. If user maximizes while collapsed, expands inside joint pseudo-fullscreen, and then
        //    restores/drags BOSS to windowed mode, sidebar stays EXPANDED in windowed docking.
        let _ = sm.reconcile(Some(&zoomed));
        assert!(sm.is_pseudo_fullscreen());
        let p_exp = sm.on_pointer_enter(Some(&boss_widened)).expect("expand in pseudo-fullscreen");
        assert_eq!(p_exp.mode, DockMode::DockedDrawer);
        let p_exit_expanded = sm.reconcile(Some(&windowed));
        assert!(!sm.is_pseudo_fullscreen());
        assert!(!p_exit_expanded.is_fullscreen_embedded);
        assert_eq!(p_exit_expanded.mode, DockMode::DockedDrawer);
        assert_eq!(p_exit_expanded.sidebar_rect, Some(Rect::new(1800, 80, 2465, 1380)));
    }

    #[test]
    fn test_min_window_constraints_never_truncate_collapsed_strip_across_dpis() {
        // Verify tauri.conf.json has no large minWidth blocking 10*scale strip shrinking.
        let conf_text = include_str!("../tauri.conf.json");
        let conf: serde_json::Value = serde_json::from_str(conf_text).expect("valid tauri.conf.json");
        let win = &conf["app"]["windows"][0];
        if let Some(min_w) = win.get("minWidth").and_then(|v| v.as_u64()) {
            assert!(
                min_w <= 10,
                "tauri.conf.json minWidth ({min_w}) must be <= 10 so collapsed strip never becomes a wide black bar"
            );
        }
        assert!(MIN_WINDOW_PHYSICAL_WIDTH <= 10);

        for (dpi, expected_strip) in [(96u32, 10i32), (120, 13), (144, 15), (168, 18), (192, 20)] {
            let mon = MonitorWorkArea {
                work_rect: Rect::new(0, 0, 2560, 1516),
                monitor_rect: Rect::new(0, 0, 2560, 1600),
                dpi_x: dpi,
                dpi_y: dpi,
            };
            let strip_w = compute_pseudo_fullscreen_strip_width(mon);
            assert_eq!(strip_w, expected_strip);
            assert!(strip_w >= MIN_WINDOW_PHYSICAL_WIDTH as i32);
            assert!(!enforce_strip_width_needs_retry(strip_w, strip_w));
            assert!(enforce_strip_width_needs_retry(630, strip_w));
            assert!(enforce_strip_width_needs_retry(238, strip_w));
        }
    }

    #[test]
    fn test_compute_offscreen_recovery_rect_pulls_disconnected_secondary_window_to_primary() {
        let primary = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        // Normal window on primary -> no recovery needed
        let on_primary = Rect::new(120, 80, 1600, 1080);
        assert!(compute_offscreen_recovery_rect(on_primary, primary).is_none());

        // Normal window on a connected secondary monitor -> nearest monitor IS the secondary
        let secondary = MonitorWorkArea {
            work_rect: Rect::new(2560, 0, 4480, 1040),
            monitor_rect: Rect::new(2560, 0, 4480, 1080),
            dpi_x: 96,
            dpi_y: 96,
        };
        let on_secondary = Rect::new(2600, 40, 4200, 980);
        assert!(compute_offscreen_recovery_rect(on_secondary, secondary).is_none());

        // Disconnected secondary -> MonitorFromWindow falls back to primary while rect is at x>=2600
        let recovered = compute_offscreen_recovery_rect(on_secondary, primary)
            .expect("off-screen BOSS window must be recovered onto primary work area");
        assert!(recovered.left >= primary.work_rect.left);
        assert!(recovered.right <= primary.work_rect.right);
        assert!(recovered.top >= primary.work_rect.top);
        assert!(recovered.bottom <= primary.work_rect.bottom);
        assert_eq!(recovered.width(), on_secondary.width());
        assert_eq!(recovered.height(), on_secondary.height());
    }

    #[test]
    fn test_compute_hud_bar_rect_top_centered_across_dpis_and_narrow_screens() {
        let cases = [
            // (work_w, work_h, dpi)
            (1920, 1040, 96u32),
            (2560, 1400, 144u32),
            (2560, 1520, 168u32), // 175% DPI
            (3840, 2080, 192u32), // 200% DPI
            (1024, 728, 96u32),   // compact display
        ];
        for (work_w, work_h, dpi) in cases {
            let mon = MonitorWorkArea {
                work_rect: Rect::new(0, 0, work_w, work_h),
                monitor_rect: Rect::new(0, 0, work_w, work_h + 40),
                dpi_x: dpi,
                dpi_y: dpi,
            };
            let rect = compute_hud_bar_rect(mon);
            assert!(rect.is_valid(), "HUD rect invalid for {work_w}x{work_h}@{dpi}");
            assert!(rect.left >= mon.work_rect.left);
            assert!(rect.right <= mon.work_rect.right);
            assert!(rect.top >= mon.work_rect.top);
            assert!(rect.bottom <= mon.work_rect.bottom);

            // Horizontally centered within 1px rounding tolerance
            let left_gap = rect.left - mon.work_rect.left;
            let right_gap = mon.work_rect.right - rect.right;
            assert!(
                (left_gap - right_gap).abs() <= 1,
                "HUD bar must be top-centered: left_gap={left_gap}, right_gap={right_gap}"
            );
            // Height strictly scaled via ceiling DPI (never clipped below logical height)
            let expected_h = mon.logical_height_to_physical_ceil(HUD_BAR_LOGICAL_HEIGHT);
            assert_eq!(rect.height(), expected_h);
            // Anchored near top of primary work area
            assert_eq!(rect.top, mon.logical_height_to_physical_ceil(HUD_BAR_TOP_MARGIN_LOGICAL));
        }

        // Verify tauri.conf.json declares the hud_bar window with alwaysOnTop & skipTaskbar
        let conf_text = include_str!("../tauri.conf.json");
        let conf: serde_json::Value = serde_json::from_str(conf_text).expect("valid tauri.conf.json");
        let wins = conf["app"]["windows"].as_array().expect("windows array");
        let hud = wins
            .iter()
            .find(|w| w.get("label").and_then(|v| v.as_str()) == Some("hud_bar"))
            .expect("hud_bar window must exist in tauri.conf.json");
        assert_eq!(hud.get("alwaysOnTop").and_then(|v| v.as_bool()), Some(true));
        assert_eq!(hud.get("skipTaskbar").and_then(|v| v.as_bool()), Some(true));
        assert_eq!(hud.get("decorations").and_then(|v| v.as_bool()), Some(false));
        assert_eq!(hud.get("resizable").and_then(|v| v.as_bool()), Some(false));
    }

    #[test]
    fn test_compute_hud_bar_collapsed_rect_flush_top_and_thin_across_dpis_and_multi_monitor() {
        let cases = [
            // (left, top, work_w, work_h, dpi, expected_h)
            (0, 0, 1920, 1040, 96u32, 7),
            (0, 0, 1920, 1040, 120u32, 9),
            (0, 0, 2560, 1400, 144u32, 11),
            (0, 0, 2560, 1520, 168u32, 13),
            (0, 0, 3840, 2080, 192u32, 14),
            (1920, -240, 1920, 1040, 96u32, 7), // secondary display with negative top offset
            (0, 0, 1024, 728, 96u32, 7),        // compact screen
        ];
        for (left, top, work_w, work_h, dpi, expected_h) in cases {
            let mon = MonitorWorkArea {
                work_rect: Rect::new(left, top, left + work_w, top + work_h),
                monitor_rect: Rect::new(left, top, left + work_w, top + work_h + 40),
                dpi_x: dpi,
                dpi_y: dpi,
            };
            let collapsed = compute_hud_bar_collapsed_rect(mon);
            let expanded = compute_hud_bar_rect(mon);

            assert!(collapsed.is_valid());
            assert_eq!(
                collapsed.top, mon.monitor_rect.top,
                "collapsed strip must sit flush against y = monitor_top"
            );
            assert_eq!(
                collapsed.height(),
                expected_h,
                "collapsed hairline height mismatch at {work_w}x{work_h}@{dpi}"
            );
            assert!(
                collapsed.height() < expanded.height() / 3,
                "collapsed height {} must be drastically thinner than expanded {}",
                collapsed.height(),
                expanded.height()
            );
            assert!(collapsed.width() < expanded.width());
            let left_gap = collapsed.left - mon.work_rect.left;
            let right_gap = mon.work_rect.right - collapsed.right;
            assert!((left_gap - right_gap).abs() <= 1);
            assert_eq!(compute_hud_bar_rect_for_mode(mon, false), collapsed);
            assert_eq!(compute_hud_bar_rect_for_mode(mon, true), expanded);

            // Verify retry detector catches Win32 minHeight=40 clamping
            assert!(enforce_hud_collapsed_size_needs_retry(collapsed.width(), 40, collapsed));
            assert!(!enforce_hud_collapsed_size_needs_retry(
                collapsed.width(),
                collapsed.height(),
                collapsed
            ));
        }
    }

    #[test]
    fn test_hud_bar_cursor_zones_and_auto_collapse_state_machine() {
        let mon = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 1920, 1040),
            monitor_rect: Rect::new(0, 0, 1920, 1080),
            dpi_x: 96,
            dpi_y: 96,
        };
        let collapsed = compute_hud_bar_collapsed_rect(mon);
        let expanded = compute_hud_bar_rect(mon);
        let cx = collapsed.left + collapsed.width() / 2;

        // Top-edge 0px and inside thin strip trigger expand; below tab bar does not
        assert!(is_cursor_in_hud_expand_zone(cx, 0, collapsed, mon));
        assert!(is_cursor_in_hud_expand_zone(cx, collapsed.bottom + 1, collapsed, mon));
        assert!(!is_cursor_in_hud_expand_zone(cx, 24, collapsed, mon));
        assert!(!is_cursor_in_hud_expand_zone(collapsed.left - 40, 2, collapsed, mon));

        // Keep-expanded zone bridges top gap [0..expanded.top] and includes 6px bottom buffer
        assert!(is_cursor_in_hud_keep_expanded_zone(cx, 0, expanded, mon));
        assert!(is_cursor_in_hud_keep_expanded_zone(cx, expanded.bottom + 5, expanded, mon));
        assert!(!is_cursor_in_hud_keep_expanded_zone(cx, expanded.bottom + 20, expanded, mon));

        let t0 = Instant::now();
        let mut sm = HudBarAutoCollapseState::new(Duration::from_millis(300));
        assert!(!sm.is_visible());
        assert!(!sm.is_expanded());

        // Showing starts in collapsed top-edge hairline mode
        assert!(!sm.set_visible(true));
        assert_eq!(sm.mode(), HudBarMode::Collapsed);

        // Cursor enters top hairline -> expands immediately
        assert_eq!(sm.tick(t0, true, true), Some(true));
        assert_eq!(sm.mode(), HudBarMode::Expanded);

        // Cursor leaves expanded zone -> waits full 300ms debounce before collapsing
        assert_eq!(sm.tick(t0 + Duration::from_millis(80), false, false), None);
        assert_eq!(sm.tick(t0 + Duration::from_millis(300), false, false), None);
        // Re-entering before 300ms cancels collapse
        assert_eq!(sm.tick(t0 + Duration::from_millis(320), false, true), None);
        assert!(sm.is_expanded());

        // Leave again and hold outside for >= 300ms -> collapses cleanly
        assert_eq!(sm.tick(t0 + Duration::from_millis(400), false, false), None);
        assert_eq!(sm.tick(t0 + Duration::from_millis(699), false, false), None);
        assert_eq!(
            sm.tick(t0 + Duration::from_millis(700), false, false),
            Some(false)
        );
        assert_eq!(sm.mode(), HudBarMode::Collapsed);

        // Critical red alert peek expands briefly, then auto-collapses after peek + leave delay
        let t_alert = t0 + Duration::from_secs(2);
        assert_eq!(
            sm.trigger_alert_peek(t_alert, Duration::from_millis(2000)),
            Some(true)
        );
        assert_eq!(
            sm.tick(t_alert + Duration::from_millis(1500), false, false),
            None
        );
        // Peek expired at +2000ms -> starts 300ms leave debounce
        assert_eq!(
            sm.tick(t_alert + Duration::from_millis(2000), false, false),
            None
        );
        assert_eq!(
            sm.tick(t_alert + Duration::from_millis(2300), false, false),
            Some(false)
        );
        assert_eq!(sm.mode(), HudBarMode::Collapsed);
    }

    #[test]
    fn test_compute_floating_sidebar_rect_always_valid_and_inside_work_area() {
        for (work_w, work_h, dpi) in [
            (1920, 1040, 96u32),
            (2560, 1516, 168u32), // 175% DPI
            (1463, 866, 96u32),
            (1024, 728, 96u32),
            (800, 600, 120u32),
        ] {
            let mon = MonitorWorkArea {
                work_rect: Rect::new(0, 0, work_w, work_h),
                monitor_rect: Rect::new(0, 0, work_w, work_h + 40),
                dpi_x: dpi,
                dpi_y: dpi,
            };
            let rect = compute_floating_sidebar_rect(mon);
            assert!(rect.is_valid(), "floating rect invalid for {work_w}x{work_h}@{dpi}");
            assert!(rect.width() > 0 && rect.height() > 0);
            assert!(rect.left >= mon.work_rect.left);
            assert!(rect.right <= mon.work_rect.right);
            assert!(rect.top >= mon.work_rect.top);
            assert!(rect.bottom <= mon.work_rect.bottom);
            let cx = rect.left + rect.width() / 2;
            let cy = rect.top + rect.height() / 2;
            assert!(cx > mon.work_rect.left && cx < mon.work_rect.right);
            assert!(cy > mon.work_rect.top && cy < mon.work_rect.bottom);
            assert!(is_rect_visibly_on_monitor(rect, mon, 80, 80));
        }
    }

    #[test]
    fn test_ensure_sidebar_rect_visible_recovers_offscreen_and_zero_width_rects() {
        let mon = gate0_175_monitor(); // 0..2560 x 0..1516

        // The raw windowed proposal may overflow. The final HWND must fit.
        let partial = Rect::new(2358, 10, 3023, 1501);
        assert_eq!(ensure_sidebar_rect_visible(partial, mon, false), Rect::new(1895, 10, 2560, 1501));

        // Completely off-screen drawer (e.g. BOSS at right edge or disconnected secondary monitor)
        let offscreen = Rect::new(2560, 10, 3225, 1501);
        let recovered = ensure_sidebar_rect_visible(offscreen, mon, false);
        assert!(is_rect_visibly_on_monitor(recovered, mon, 80, 80));
        assert!(recovered.right <= mon.work_rect.right);

        // Zero-width degenerate rect must recover to valid visible sidebar
        let zero = Rect::new(100, 100, 100, 100);
        let recovered_zero = ensure_sidebar_rect_visible(zero, mon, false);
        assert!(recovered_zero.width() >= 300);
        assert!(recovered_zero.height() >= 300);
        assert!(is_rect_visibly_on_monitor(recovered_zero, mon, 80, 80));

        // Completely off-screen strip must recover to monitor right edge
        let offscreen_strip = Rect::new(3000, 40, 3018, 900);
        let recovered_strip = ensure_sidebar_rect_visible(offscreen_strip, mon, true);
        assert_eq!(recovered_strip.right, mon.work_rect.right);
        assert!(recovered_strip.width() >= 8);
        assert!(is_rect_visibly_on_monitor(recovered_strip, mon, 8, 40));
    }

    #[test]
    fn test_first_launch_guard_maximizes_and_forces_pin_overriding_stale_unpinned_strip() {
        let mut guard = BossFirstLaunchGuard::new();
        let mut sm = DockStateMachine::new();
        let mon = gate0_175_monitor();
        let mut boss = BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 7001,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(120, 80, 1400, 960),
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: mon,
        };

        // Simulate stale unpinned + collapsed strip state prior to first launch
        let _ = sm.reconcile(Some(&boss));
        let (collapsed, _) = sm.collapse_to_strip(Some(&boss));
        assert_eq!(collapsed.mode, DockMode::DockedStrip);
        assert!(!collapsed.is_pinned);

        let t0 = Instant::now();
        let d1 = guard.evaluate(true, true, Some(&boss), t0, false);
        assert!(d1.maximize_boss);
        assert!(!d1.restore_first);
        assert!(d1.force_pin_expanded);
        assert!(d1.keep_watching);

        // Apply forced pin + simulated SW_MAXIMIZE result
        sm.force_pin_expanded_for_first_launch();
        boss.is_zoomed = true;
        boss.frame_rect = mon.work_rect;
        let placement = sm.reconcile(Some(&boss));
        assert_eq!(placement.mode, DockMode::PinnedSplit);
        assert!(placement.is_pinned);
        assert!(placement.is_fullscreen_embedded);
        assert_eq!(placement.dock_side, DockSide::RightEmbedded);

        // Also verify iconic (minimized) first launch requests SW_RESTORE before SW_MAXIMIZE
        let mut guard_iconic = BossFirstLaunchGuard::new();
        let mut iconic_boss = boss.clone();
        iconic_boss.pid = 7002;
        iconic_boss.is_iconic = true;
        iconic_boss.is_zoomed = false;
        iconic_boss.frame_rect = Rect::new(2600, 40, 3800, 900); // secondary monitor normal rect
        let d_iconic = guard_iconic.evaluate(true, true, Some(&iconic_boss), t0, false);
        assert!(d_iconic.maximize_boss);
        assert!(d_iconic.restore_first);
        assert!(d_iconic.force_pin_expanded);
    }

    #[test]
    fn test_first_launch_guard_does_not_reforce_same_pid_after_settled_and_retriggers_on_new_pid() {
        let mut guard = BossFirstLaunchGuard::new();
        let mon = gate0_175_monitor();
        let t0 = Instant::now();
        let mut boss = BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 8001,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(100, 80, 1280, 900),
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: mon,
        };

        let d0 = guard.evaluate(true, true, Some(&boss), t0, false);
        assert!(d0.maximize_boss);
        assert!(d0.force_pin_expanded);

        // BOSS maximizes and remains stable across stabilization window -> settles
        boss.is_zoomed = true;
        boss.frame_rect = mon.work_rect;
        let _ = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_millis(800), false);
        let _ = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_millis(1400), false);
        let d_settle = guard.evaluate(
            true,
            true,
            Some(&boss),
            t0 + FIRST_LAUNCH_MIN_STABLE_DURATION + Duration::from_millis(100),
            false,
        );
        assert!(!d_settle.maximize_boss);
        assert!(!d_settle.keep_watching);
        assert_eq!(guard.phase(), FirstLaunchPhase::Settled { pid: 8001 });

        // User manually unmaximizes same PID after settle -> must NOT re-maximize or re-pin
        boss.is_zoomed = false;
        boss.frame_rect = Rect::new(150, 90, 1350, 920);
        let d_manual = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_secs(5), false);
        assert!(!d_manual.maximize_boss);
        assert!(!d_manual.force_pin_expanded);
        assert!(!d_manual.keep_watching);

        // BOSS restarted with new PID -> triggers first-launch maximize + pin again
        boss.pid = 8002;
        let d_restart = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_secs(6), false);
        assert!(d_restart.maximize_boss);
        assert!(d_restart.force_pin_expanded);
        assert!(d_restart.keep_watching);
    }

    #[test]
    fn verified_workbench_rearms_only_for_matching_window_and_yields_to_resize() {
        for hwnd in [42, 43] {
            let mut guard = BossFirstLaunchGuard::new();
            let mut boss = make_boss(42, Rect::new(0, 0, 1300, 900), gate0_175_monitor());
            let now = Instant::now();
            guard.evaluate(true, true, Some(&boss), now, false);
            guard.mark_user_override();
            let login = now + Duration::from_secs(20);
            guard.workbench_ready(boss.pid, hwnd, login);
            boss.hwnd = 99;
            assert!(!guard.evaluate(true, true, Some(&boss), login, false).maximize_boss);
            boss.hwnd = hwnd;
            let action = guard.evaluate(true, true, Some(&boss), login, false);
            assert!(action.maximize_boss && !action.force_pin_expanded);
            assert!(!guard.evaluate(true, true, Some(&boss), login, true).maximize_boss);
            assert!(!guard.evaluate(true, true, Some(&boss), login, false).maximize_boss);
            guard.workbench_ready(boss.pid, hwnd, login);
            boss.is_iconic = true;
            assert_eq!(guard.evaluate(true, true, Some(&boss), login, false), FirstLaunchDirective::default());
            boss.is_iconic = false;
            assert!(!guard.evaluate(true, true, Some(&boss), login, false).maximize_boss);
        }
    }

    #[test]
    fn test_first_launch_guard_anti_rebound_is_bounded_and_yields_to_user_gesture() {
        let mut guard = BossFirstLaunchGuard::new();
        let t0 = Instant::now();
        let boss = BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 9001,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(100, 80, 1280, 900),
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: gate0_175_monitor(),
        };

        // Simulate Electron repeatedly bouncing back to windowed mode; total attempts must be bounded
        let mut maximize_calls = 0u32;
        for step in 0..20u64 {
            let now = t0 + Duration::from_millis(step * 300);
            let d = guard.evaluate(true, true, Some(&boss), now, false);
            if d.maximize_boss {
                maximize_calls += 1;
            }
        }
        assert_eq!(maximize_calls, FIRST_LAUNCH_MAX_ATTEMPTS as u32);
        assert_eq!(guard.phase(), FirstLaunchPhase::Settled { pid: 9001 });

        // User drag gesture during stabilizing immediately yields control
        let mut guard2 = BossFirstLaunchGuard::new();
        let d_init = guard2.evaluate(true, true, Some(&boss), t0, false);
        assert!(d_init.maximize_boss);
        let d_drag = guard2.evaluate(true, true, Some(&boss), t0 + Duration::from_millis(500), true);
        assert!(!d_drag.maximize_boss);
        assert!(!d_drag.keep_watching);
        assert_eq!(guard2.phase(), FirstLaunchPhase::Settled { pid: 9001 });
    }

    #[test]
    fn test_first_launch_guard_ignores_unauthenticated_and_untitled_splash_windows() {
        let mut guard = BossFirstLaunchGuard::new();
        let t0 = Instant::now();
        let mut boss = BossWindowSnapshot {
            hwnd: 0x3102a,
            pid: 9101,
            class_name: "Chrome_WidgetWin_0".to_string(),
            title: "BOSS直聘".to_string(),
            frame_rect: Rect::new(100, 80, 1280, 900),
            dwm_insets: FrameInsets::default(),
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_moving_or_sizing: false,
            is_foreground: true,
            monitor: gate0_175_monitor(),
        };

        // While unauthenticated (standalone login page), must NOT trigger maximize/pin or settle PID
        let d_unauth = guard.evaluate(false, true, Some(&boss), t0, false);
        assert!(!d_unauth.maximize_boss);
        assert!(!d_unauth.force_pin_expanded);
        assert_eq!(guard.phase(), FirstLaunchPhase::Idle);

        // Untitled Electron splash/helper window must be ignored even when logged in
        boss.title = "   ".to_string();
        assert!(!is_ready_boss_main_window(&boss));
        let d_splash = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_millis(200), false);
        assert!(!d_splash.maximize_boss);
        assert_eq!(guard.phase(), FirstLaunchPhase::Idle);

        // Once logged in and genuine titled main window appears, onboarding fires immediately
        boss.title = "BOSS直聘".to_string();
        assert!(is_ready_boss_main_window(&boss));
        let d_ready = guard.evaluate(true, true, Some(&boss), t0 + Duration::from_millis(400), false);
        assert!(d_ready.maximize_boss);
        assert!(d_ready.force_pin_expanded);
    }
}
