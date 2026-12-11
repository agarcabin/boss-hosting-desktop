use serde::{Deserialize, Serialize};

/// Logical width (in 96-DPI DIPs) of the collapsed companion edge strip.
pub const STRIP_LOGICAL_WIDTH: u32 = 10;
/// Logical width (in 96-DPI DIPs) of the expanded companion drawer / pinned sidebar.
pub const DRAWER_LOGICAL_WIDTH: u32 = 360;
/// Minimum logical sidebar width when narrowing on compact displays during PinnedSplit.
pub const MIN_COMPACT_SIDEBAR_LOGICAL_WIDTH: u32 = 280;
/// Minimum logical width preserved for the BOSS main window during PinnedSplit.
pub const MIN_PINNED_BOSS_LOGICAL_WIDTH: u32 = 640;
/// Minimum physical dimensions for an eligible BOSS top-level window (Gate 0 contract).
pub const MIN_BOSS_WINDOW_WIDTH: i32 = 400;
pub const MIN_BOSS_WINDOW_HEIGHT: i32 = 300;
/// Minimum logical height for the companion sidebar.
pub const MIN_SIDEBAR_LOGICAL_HEIGHT: u32 = 320;
/// Pixel tolerance when checking whether BOSS fills the monitor work area (fullscreen/borderless).
pub const FULLSCREEN_WORK_AREA_TOLERANCE_PX: i32 = 16;
/// Default hover-leave delay (ms) before an unpinned external drawer auto-collapses to the 10px strip.
pub const AUTO_COLLAPSE_LEAVE_DELAY_MS: u64 = 350;
/// Logical width (in 96-DPI DIPs) of the centered standalone login/registration window.
pub const STANDALONE_AUTH_LOGICAL_WIDTH: u32 = 436;
/// Logical height (in 96-DPI DIPs) of the centered standalone login/registration window.
pub const STANDALONE_AUTH_LOGICAL_HEIGHT: u32 = 636;

/// Compute a centered, DPI-aware physical-pixel rectangle inside `monitor.work_rect`
/// for the standalone authentication window before the user logs in.
pub fn compute_standalone_auth_rect(monitor: MonitorWorkArea) -> Rect {
    let work = monitor.work_rect;
    let max_w = (work.width() - 32).max(320).min(work.width().max(1));
    let max_h = (work.height() - 32).max(420).min(work.height().max(1));
    let w = monitor
        .logical_to_physical(STANDALONE_AUTH_LOGICAL_WIDTH)
        .min(max_w);
    let h = monitor
        .logical_to_physical(STANDALONE_AUTH_LOGICAL_HEIGHT)
        .min(max_h);
    let left = work.left + (work.width() - w) / 2;
    let top = work.top + (work.height() - h) / 2;
    Rect::new(left, top, left + w, top + h)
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
    pub fn scale_factor(&self) -> f64 {
        (self.dpi_x.max(96) as f64) / 96.0
    }

    pub fn logical_to_physical(&self, logical_px: u32) -> i32 {
        let dpi = self.dpi_x.max(96) as f64;
        ((logical_px as f64) * dpi / 96.0).round() as i32
    }
}

/// Snapshot of the currently bound BOSS Electron top-level window.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BossWindowSnapshot {
    pub hwnd: isize,
    pub pid: u32,
    pub class_name: String,
    pub title: String,
    pub frame_rect: Rect,
    pub is_visible: bool,
    pub is_iconic: bool,
    pub is_zoomed: bool,
    pub is_foreground: bool,
    pub monitor: MonitorWorkArea,
}

/// Saved original BOSS window geometry to restore on `unpin()` or application exit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SavedBossRestore {
    pub hwnd: isize,
    pub original_rect: Rect,
    pub was_zoomed: bool,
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
    pub should_restore_boss_before_move: bool,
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

/// Choose the preferred external dock side for a windowed BOSS client:
/// 1. Default to right outer edge (`RightExternal`) if right work-area margin >= `drawer_w`.
/// 2. Mirror to left outer edge (`LeftExternal`) if right margin < `drawer_w` and left margin >= `drawer_w`.
/// 3. Otherwise fall back to right embedded (`RightEmbedded`) so the panel stays inside `rcWork`.
fn choose_external_dock_side(boss: &BossWindowSnapshot, drawer_w: i32) -> DockSide {
    let work = boss.monitor.work_rect;
    let right_space = work.right - boss.frame_rect.right;
    let left_space = boss.frame_rect.left - work.left;

    if right_space >= drawer_w && boss.frame_rect.right >= work.left {
        DockSide::RightExternal
    } else if left_space >= drawer_w && boss.frame_rect.left <= work.right {
        DockSide::LeftExternal
    } else {
        DockSide::RightEmbedded
    }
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

/// Clamp vertical span of the companion sidebar to the monitor's work area while
/// respecting the minimum sidebar height.
fn clamp_vertical_span(boss: &BossWindowSnapshot) -> (i32, i32) {
    let work = boss.monitor.work_rect;
    let min_h = boss
        .monitor
        .logical_to_physical(MIN_SIDEBAR_LOGICAL_HEIGHT)
        .min(work.height().max(1));

    let mut top = boss.frame_rect.top.clamp(work.top, work.bottom - min_h);
    let mut bottom = boss.frame_rect.bottom.clamp(work.top + min_h, work.bottom);

    if bottom - top < min_h {
        bottom = (top + min_h).min(work.bottom);
        top = (bottom - min_h).max(work.top);
    }
    (top, bottom)
}

/// When a non-fullscreen BOSS window is wide enough that neither left nor right monitor
/// margin alone fits `required_w`, compute a non-intrusive left-shift (preferred when the
/// current width fits) or moderate narrowing to `work.width() - required_w` so the companion
/// attaches strictly outside `boss_adjust_rect.right` without overlapping BOSS or overflowing
/// `work.right`.
fn compute_windowed_boss_adjust_for_right_external(
    boss: &BossWindowSnapshot,
    required_w: i32,
) -> Option<Rect> {
    if is_boss_fullscreen_or_maximized(boss) {
        return None;
    }
    let work = boss.monitor.work_rect;
    if !work.is_valid() || !boss.frame_rect.is_valid() {
        return None;
    }
    let max_boss_w = work.width() - required_w;
    let min_boss_w = boss
        .monitor
        .logical_to_physical(MIN_PINNED_BOSS_LOGICAL_WIDTH)
        .max(MIN_BOSS_WINDOW_WIDTH);
    if max_boss_w < min_boss_w {
        return None;
    }

    let target_right = work.right - required_w;
    let current_w = boss.frame_rect.width();
    let target_left = if current_w <= max_boss_w {
        (target_right - current_w).max(work.left)
    } else {
        work.left
    };

    let adjusted = Rect::new(
        target_left,
        boss.frame_rect.top,
        target_right,
        boss.frame_rect.bottom,
    );
    if adjusted.is_valid() && adjusted.width() >= min_boss_w {
        Some(adjusted)
    } else {
        None
    }
}

/// Fallback placement when the OS/UIPI or window minimum width rejects adjusting a wide
/// non-fullscreen BOSS window: clamps the sidebar flush inside the monitor's right work edge
/// so it never overflows off-screen.
pub fn fallback_sidebar_rect_within_work_area(
    boss: &BossWindowSnapshot,
    sidebar_rect: Rect,
) -> Rect {
    let work = boss.monitor.work_rect;
    let sb_w = sidebar_rect.width().max(1).min(work.width().max(1));
    let left = (work.right - sb_w).max(work.left);
    let right = (left + sb_w).min(work.right);
    Rect::new(left, sidebar_rect.top, right, sidebar_rect.bottom)
}

/// Pure geometry calculation for `DockedStrip` (10px logical width).
/// Snaps externally to BOSS right outer edge by default; mirrors to BOSS left outer edge when
/// right margin cannot accommodate the expanded drawer while left margin can; nudges a wide
/// non-fullscreen BOSS window if needed so the 10px strip stays outside `boss.right` within
/// `work.right`; folds inward only for fullscreen/maximized or ultra-narrow monitors.
pub fn compute_strip_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let strip_w = boss
        .monitor
        .logical_to_physical(STRIP_LOGICAL_WIDTH)
        .max(8)
        .min(work.width().max(1));
    let drawer_w = boss
        .monitor
        .logical_to_physical(DRAWER_LOGICAL_WIDTH)
        .min(work.width().max(1));
    let (top, bottom) = clamp_vertical_span(boss);

    let preferred_side = choose_external_dock_side(boss, drawer_w);
    let (left, right, folded_inward, dock_side, boss_adjust_rect) = match preferred_side {
        DockSide::RightExternal => {
            let outer_left = boss.frame_rect.right;
            (
                outer_left,
                outer_left + strip_w,
                false,
                DockSide::RightExternal,
                None,
            )
        }
        DockSide::LeftExternal => {
            let outer_right = boss.frame_rect.left;
            (
                outer_right - strip_w,
                outer_right,
                false,
                DockSide::LeftExternal,
                None,
            )
        }
        DockSide::RightEmbedded => {
            let outer_left = boss.frame_rect.right;
            let outer_right = outer_left + strip_w;
            if outer_right <= work.right && outer_left >= work.left {
                (
                    outer_left,
                    outer_right,
                    false,
                    DockSide::RightExternal,
                    None,
                )
            } else if let Some(adj) =
                compute_windowed_boss_adjust_for_right_external(boss, strip_w)
            {
                (
                    adj.right,
                    adj.right + strip_w,
                    false,
                    DockSide::RightExternal,
                    Some(adj),
                )
            } else {
                let inner_right = boss.frame_rect.right.min(work.right);
                let inner_left = (inner_right - strip_w).max(work.left);
                (
                    inner_left,
                    inner_left + strip_w,
                    true,
                    DockSide::RightEmbedded,
                    None,
                )
            }
        }
    };

    DockPlacement {
        mode: DockMode::DockedStrip,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        boss_adjust_rect,
        folded_inward,
        should_restore_boss_before_move: false,
        dock_side,
        is_pinned: false,
        is_fullscreen_embedded: false,
    }
}

/// Pure geometry calculation for `DockedDrawer` (360px logical width).
/// For non-fullscreen BOSS windows:
/// 1. Docks externally on BOSS right outer edge when `work.right - boss.right >= drawer_w`.
/// 2. Mirrors externally onto BOSS left outer edge when right margin is short and left fits.
/// 3. If both single-side margins are `< drawer_w` (wide non-fullscreen BOSS window), computes
///    `boss_adjust_rect` to shift left or moderately narrow BOSS to `work.width() - drawer_w`
///    so the sidebar attaches 100% externally at `boss_adjust_rect.right == sidebar_rect.left`
///    with zero overlap and `sidebar_rect.right <= work.right`.
/// Folds inward only when BOSS is fullscreen/maximized or the display is too narrow.
pub fn compute_drawer_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let drawer_w = boss
        .monitor
        .logical_to_physical(DRAWER_LOGICAL_WIDTH)
        .min(work.width().max(1));
    let (top, bottom) = clamp_vertical_span(boss);

    let preferred_side = choose_external_dock_side(boss, drawer_w);
    let (left, right, folded_inward, dock_side, boss_adjust_rect) = match preferred_side {
        DockSide::RightExternal => {
            let outer_left = boss.frame_rect.right;
            (
                outer_left,
                outer_left + drawer_w,
                false,
                DockSide::RightExternal,
                None,
            )
        }
        DockSide::LeftExternal => {
            let outer_right = boss.frame_rect.left;
            (
                outer_right - drawer_w,
                outer_right,
                false,
                DockSide::LeftExternal,
                None,
            )
        }
        DockSide::RightEmbedded => {
            if let Some(adj) = compute_windowed_boss_adjust_for_right_external(boss, drawer_w) {
                (
                    adj.right,
                    adj.right + drawer_w,
                    false,
                    DockSide::RightExternal,
                    Some(adj),
                )
            } else {
                let inner_right = boss.frame_rect.right.min(work.right);
                let inner_left = (inner_right - drawer_w).max(work.left);
                let clamped_right = (inner_left + drawer_w).min(work.right);
                (
                    inner_left,
                    clamped_right,
                    true,
                    DockSide::RightEmbedded,
                    None,
                )
            }
        }
    };

    DockPlacement {
        mode: DockMode::DockedDrawer,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        boss_adjust_rect,
        folded_inward,
        should_restore_boss_before_move: false,
        dock_side,
        is_pinned: false,
        is_fullscreen_embedded: false,
    }
}

/// Pure geometry calculation for automatic fullscreen/maximized embedded pinned mode.
/// Docks the 360px logical sidebar flush inside the right edge of the monitor work area,
/// pinned open by default without overflowing off-screen or forcing BOSS out of fullscreen.
pub fn compute_fullscreen_embedded_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let drawer_w = boss
        .monitor
        .logical_to_physical(DRAWER_LOGICAL_WIDTH)
        .min(work.width().max(1));
    let left = (work.right - drawer_w).max(work.left);

    DockPlacement {
        mode: DockMode::PinnedSplit,
        visible: true,
        sidebar_rect: Some(Rect::new(left, work.top, work.right, work.bottom)),
        boss_target_rect: None,
        boss_adjust_rect: None,
        folded_inward: true,
        should_restore_boss_before_move: false,
        dock_side: DockSide::RightEmbedded,
        is_pinned: true,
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
        should_restore_boss_before_move: boss.is_zoomed,
        dock_side: DockSide::RightEmbedded,
        is_pinned: true,
        is_fullscreen_embedded: false,
    })
}

/// Stateful 4-mode docking state machine with smart external/embedded auto-switching.
#[derive(Debug, Default)]
pub struct DockStateMachine {
    mode: DockMode,
    saved_restore: Option<SavedBossRestore>,
    last_boss_hwnd: Option<isize>,
    /// Tracks whether user prefers drawer expanded or strip collapsed when attached (non-fullscreen).
    desired_attached_mode: Option<DockMode>,
    /// User's explicit pin preference while BOSS is in normal windowed mode.
    windowed_pinned: bool,
    /// True when BOSS is maximized/fullscreen and the companion is auto-docked inside the right edge.
    fullscreen_embedded: bool,
    /// Tracks explicit user unpin during a fullscreen session (resets on next fullscreen entry).
    fullscreen_user_unpinned: bool,
}

impl DockStateMachine {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn mode(&self) -> DockMode {
        self.mode
    }

    pub fn is_pinned(&self) -> bool {
        if self.fullscreen_embedded {
            !self.fullscreen_user_unpinned
        } else {
            self.windowed_pinned || self.mode == DockMode::PinnedSplit
        }
    }

    pub fn is_fullscreen_embedded(&self) -> bool {
        self.fullscreen_embedded
    }

    pub fn windowed_pinned(&self) -> bool {
        self.windowed_pinned
    }

    pub fn saved_restore(&self) -> Option<SavedBossRestore> {
        self.saved_restore
    }

    pub fn last_boss_hwnd(&self) -> Option<isize> {
        self.last_boss_hwnd
    }

    /// Reconcile placement against the latest BOSS window snapshot (including login -> workbench
    /// HWND switches, minimize/hide to tray, fullscreen/maximized transitions, and monitor/DPI changes).
    pub fn reconcile(&mut self, boss: Option<&BossWindowSnapshot>) -> DockPlacement {
        let Some(snapshot) = boss else {
            self.mode = DockMode::DetachedHidden;
            return DockPlacement {
                mode: DockMode::DetachedHidden,
                visible: false,
                sidebar_rect: None,
                boss_target_rect: None,
                boss_adjust_rect: None,
                folded_inward: false,
                should_restore_boss_before_move: false,
                dock_side: DockSide::RightExternal,
                is_pinned: self.is_pinned(),
                is_fullscreen_embedded: self.fullscreen_embedded,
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
            self.mode = DockMode::DetachedHidden;
            return DockPlacement {
                mode: DockMode::DetachedHidden,
                visible: false,
                sidebar_rect: None,
                boss_target_rect: None,
                boss_adjust_rect: None,
                folded_inward: false,
                should_restore_boss_before_move: false,
                dock_side: DockSide::RightExternal,
                is_pinned: self.is_pinned(),
                is_fullscreen_embedded: self.fullscreen_embedded,
            };
        }

        let hwnd_switched = self
            .last_boss_hwnd
            .map(|prev| prev != snapshot.hwnd)
            .unwrap_or(false);
        self.last_boss_hwnd = Some(snapshot.hwnd);

        // If BOSS transitioned from login HWND to workbench HWND while manually split-pinned, update restore target.
        if hwnd_switched && self.mode == DockMode::PinnedSplit && self.saved_restore.is_some() {
            self.saved_restore = Some(SavedBossRestore {
                hwnd: snapshot.hwnd,
                original_rect: snapshot.frame_rect,
                was_zoomed: snapshot.is_zoomed,
            });
        }

        let is_full = is_boss_fullscreen_or_maximized(snapshot);
        if is_full {
            // Preserve explicit manual split-screen resize when caller explicitly invoked `pin()`.
            if self.mode == DockMode::PinnedSplit
                && self.saved_restore.is_some()
                && !self.fullscreen_embedded
            {
                return match compute_pinned_split(snapshot) {
                    Ok(placement) => placement,
                    Err(_) => {
                        self.fullscreen_embedded = true;
                        self.fullscreen_user_unpinned = false;
                        self.mode = DockMode::PinnedSplit;
                        compute_fullscreen_embedded_placement(snapshot)
                    }
                };
            }

            if !self.fullscreen_embedded {
                self.fullscreen_embedded = true;
                self.fullscreen_user_unpinned = false;
            }

            if self.fullscreen_user_unpinned && self.mode == DockMode::DockedStrip {
                let mut strip = compute_strip_placement(snapshot);
                strip.is_pinned = false;
                strip.is_fullscreen_embedded = true;
                return strip;
            }

            let mut embedded = compute_fullscreen_embedded_placement(snapshot);
            if self.fullscreen_user_unpinned {
                embedded.is_pinned = false;
                embedded.mode = DockMode::DockedDrawer;
            }
            self.mode = embedded.mode;
            return embedded;
        }

        // BOSS is in normal windowed mode: if we were in fullscreen embedded mode, automatically
        // switch back to external docking and restore the user's prior windowed pin preference.
        if self.fullscreen_embedded {
            self.fullscreen_embedded = false;
            self.fullscreen_user_unpinned = false;
            self.mode = if self.windowed_pinned {
                DockMode::DockedDrawer
            } else {
                match self.desired_attached_mode {
                    Some(DockMode::DockedStrip) => DockMode::DockedStrip,
                    _ => DockMode::DockedDrawer,
                }
            };
        }

        let target_mode = match self.mode {
            DockMode::DetachedHidden => {
                if self.windowed_pinned {
                    DockMode::DockedDrawer
                } else {
                    self.desired_attached_mode.unwrap_or(DockMode::DockedDrawer)
                }
            }
            other => other,
        };

        match target_mode {
            DockMode::DockedStrip => {
                self.mode = DockMode::DockedStrip;
                let mut placement = compute_strip_placement(snapshot);
                placement.is_pinned = self.windowed_pinned;
                placement.is_fullscreen_embedded = false;
                placement
            }
            DockMode::DockedDrawer | DockMode::DetachedHidden => {
                self.mode = DockMode::DockedDrawer;
                let mut placement = compute_drawer_placement(snapshot);
                placement.is_pinned = self.windowed_pinned;
                placement.is_fullscreen_embedded = false;
                placement
            }
            DockMode::PinnedSplit => match compute_pinned_split(snapshot) {
                Ok(mut placement) => {
                    self.mode = DockMode::PinnedSplit;
                    placement.is_pinned = true;
                    placement.is_fullscreen_embedded = false;
                    placement
                }
                Err(_) => {
                    self.mode = DockMode::DockedDrawer;
                    let mut placement = compute_drawer_placement(snapshot);
                    placement.is_pinned = self.windowed_pinned;
                    placement.is_fullscreen_embedded = false;
                    placement
                }
            },
        }
    }

    /// Toggle pin state without losing external docking semantics:
    /// - In normal windowed mode: pinning keeps the external drawer expanded and disables auto-collapse;
    ///   unpinning restores auto-collapse on pointer leave.
    /// - In fullscreen/maximized mode: defaults to pinned embedded; user may explicitly unpin or re-pin.
    pub fn set_pinned(
        &mut self,
        pinned: bool,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        let is_full = boss
            .map(is_boss_fullscreen_or_maximized)
            .unwrap_or(self.fullscreen_embedded);
        if is_full {
            self.fullscreen_embedded = true;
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
        self.fullscreen_embedded = false;
        self.fullscreen_user_unpinned = false;

        let restore = if self.mode == DockMode::PinnedSplit {
            self.saved_restore.take()
        } else {
            None
        };
        self.windowed_pinned = pinned;
        self.desired_attached_mode = Some(DockMode::DockedDrawer);
        if boss.is_some() {
            self.mode = DockMode::DockedDrawer;
        }
        (self.reconcile(boss), restore)
    }

    /// Hover/pointer proximity on the collapsed external 10px strip -> expand outward to 360px drawer.
    pub fn on_pointer_enter(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> Option<DockPlacement> {
        if self.mode != DockMode::DockedStrip {
            return None;
        }
        self.mode = DockMode::DockedDrawer;
        if !self.fullscreen_embedded {
            self.desired_attached_mode = Some(DockMode::DockedDrawer);
        }
        Some(self.reconcile(boss))
    }

    /// Pointer left the expanded drawer after the leave delay -> auto-collapse to 10px strip
    /// ONLY when not pinned. Returns `None` when pinned or not in `DockedDrawer`.
    pub fn on_pointer_leave(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> Option<DockPlacement> {
        if self.is_pinned() || self.mode != DockMode::DockedDrawer {
            return None;
        }
        self.mode = DockMode::DockedStrip;
        if !self.fullscreen_embedded {
            self.desired_attached_mode = Some(DockMode::DockedStrip);
        }
        Some(self.reconcile(boss))
    }

    /// Expand the sidebar drawer (`DockedDrawer`), returning any saved restore if leaving `PinnedSplit`.
    pub fn expand_drawer(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        let restore = if self.mode == DockMode::PinnedSplit {
            self.saved_restore.take()
        } else {
            None
        };
        if !self.fullscreen_embedded {
            self.desired_attached_mode = Some(DockMode::DockedDrawer);
        }
        if boss.is_some() {
            self.mode = DockMode::DockedDrawer;
        }
        (self.reconcile(boss), restore)
    }

    /// Collapse back to the 10px edge strip (`DockedStrip`), restoring BOSS if leaving `PinnedSplit`.
    pub fn collapse_to_strip(
        &mut self,
        boss: Option<&BossWindowSnapshot>,
    ) -> (DockPlacement, Option<SavedBossRestore>) {
        let restore = if self.mode == DockMode::PinnedSplit {
            self.saved_restore.take()
        } else {
            None
        };
        if self.fullscreen_embedded {
            self.fullscreen_user_unpinned = true;
        } else {
            self.windowed_pinned = false;
            self.desired_attached_mode = Some(DockMode::DockedStrip);
        }
        if boss.is_some() {
            self.mode = DockMode::DockedStrip;
        }
        (self.reconcile(boss), restore)
    }

    /// Pin side-by-side (`PinnedSplit`), capturing BOSS's original geometry for later restoration.
    /// Falls back gracefully to `DockedDrawer` if the monitor is too narrow.
    pub fn pin(&mut self, boss: &BossWindowSnapshot) -> DockPlacement {
        match compute_pinned_split(boss) {
            Ok(placement) => {
                let should_capture = self
                    .saved_restore
                    .map(|s| s.hwnd != boss.hwnd)
                    .unwrap_or(true);
                if should_capture {
                    self.saved_restore = Some(SavedBossRestore {
                        hwnd: boss.hwnd,
                        original_rect: boss.frame_rect,
                        was_zoomed: boss.is_zoomed,
                    });
                }
                self.last_boss_hwnd = Some(boss.hwnd);
                self.mode = DockMode::PinnedSplit;
                self.desired_attached_mode = Some(DockMode::PinnedSplit);
                if !is_boss_fullscreen_or_maximized(boss) {
                    self.windowed_pinned = true;
                }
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

    /// Unpin and return the original BOSS window geometry to restore.
    pub fn unpin(&mut self) -> Option<SavedBossRestore> {
        self.windowed_pinned = false;
        if self.fullscreen_embedded {
            self.fullscreen_user_unpinned = true;
        }
        if self.mode == DockMode::PinnedSplit {
            self.mode = DockMode::DockedDrawer;
            self.desired_attached_mode = Some(DockMode::DockedDrawer);
        }
        self.saved_restore.take()
    }

    /// Take saved restore record on graceful shutdown without changing anything else.
    pub fn take_restore_on_exit(&mut self) -> Option<SavedBossRestore> {
        self.mode = DockMode::DetachedHidden;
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
            is_visible: true,
            is_iconic: false,
            is_zoomed: false,
            is_foreground: true,
            monitor,
        }
    }

    #[test]
    fn test_dpi_scaling_factors() {
        for (dpi, expected_strip, expected_drawer) in [
            (96, 10, 360),   // 100%
            (120, 13, 450),  // 125%
            (144, 15, 540),  // 150%
            (168, 18, 630),  // 175% (Gate 0 measured)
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
        // 360px @ 175% = 630px physical width -> 1592 + 630 = 2222 <= 2560
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(1592, 296, 2222, 1217)));
    }

    #[test]
    fn test_right_screen_edge_fold_inward_strip_and_drawer() {
        let mon = gate0_175_monitor();
        // Maximized/right-flushed workbench window touching rcWork.right (2560)
        let boss = make_boss(0x3102a, Rect::new(0, 0, 2560, 1516), mon);

        let strip = compute_strip_placement(&boss);
        assert!(strip.folded_inward);
        // Folds inside right edge: 2560 - 18 = 2542..2560
        assert_eq!(strip.sidebar_rect, Some(Rect::new(2542, 0, 2560, 1516)));

        let drawer = compute_drawer_placement(&boss);
        assert!(drawer.folded_inward);
        // Expands leftward inside right edge: 2560 - 630 = 1930..2560
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(1930, 0, 2560, 1516)));

        // Near right edge (non-fullscreen, e.g. boss.right = 2300): strip fits outside;
        // expanded drawer adjusts wide non-fullscreen BOSS so sidebar attaches externally with zero overlap.
        let near_edge = make_boss(0x3102a, Rect::new(300, 100, 2300, 1400), mon);
        let strip_near = compute_strip_placement(&near_edge);
        assert!(!strip_near.folded_inward);
        assert_eq!(strip_near.dock_side, DockSide::RightExternal);
        assert_eq!(
            strip_near.sidebar_rect,
            Some(Rect::new(2300, 100, 2318, 1400))
        );

        let drawer_near = compute_drawer_placement(&near_edge);
        assert!(!drawer_near.folded_inward);
        assert_eq!(drawer_near.dock_side, DockSide::RightExternal);
        assert_eq!(
            drawer_near.boss_adjust_rect,
            Some(Rect::new(0, 100, 1930, 1400))
        );
        assert_eq!(
            drawer_near.sidebar_rect,
            Some(Rect::new(1930, 100, 2560, 1400))
        );
    }

    #[test]
    fn test_pinned_split_and_unpin_restore_175dpi() {
        let mon = gate0_175_monitor();
        let mut boss = make_boss(0x3102a, Rect::new(100, 60, 2458, 1490), mon);
        boss.is_zoomed = true;

        let mut sm = DockStateMachine::new();
        let placed = sm.pin(&boss);
        assert_eq!(placed.mode, DockMode::PinnedSplit);
        assert!(placed.should_restore_boss_before_move);
        // 2560 - 630 = 1930
        assert_eq!(placed.boss_target_rect, Some(Rect::new(0, 0, 1930, 1516)));
        assert_eq!(placed.sidebar_rect, Some(Rect::new(1930, 0, 2560, 1516)));

        // Unpin must return exact original geometry + zoomed flag
        let restored = sm.unpin().expect("saved restore must exist");
        assert_eq!(restored.hwnd, 0x3102a);
        assert_eq!(restored.original_rect, Rect::new(100, 60, 2458, 1490));
        assert!(restored.was_zoomed);
        assert_eq!(sm.mode(), DockMode::DockedDrawer);
        assert!(sm.saved_restore().is_none());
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

        // Login window appears -> first attach defaults to DockedDrawer (360px logical)
        let login = make_boss(0x3b097e, Rect::new(965, 296, 1592, 1217), mon);
        let on_login = sm.reconcile(Some(&login));
        assert_eq!(on_login.mode, DockMode::DockedDrawer);
        assert!(on_login.visible);
        assert_eq!(on_login.sidebar_rect, Some(Rect::new(1592, 296, 2222, 1217)));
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
        let boss = make_boss(0x500, Rect::new(-1800, 40, -100, 980), left_mon);
        let drawer = compute_drawer_placement(&boss);
        // Non-fullscreen wide window on left secondary monitor: adjusts BOSS to [-1920, -360]
        // and docks externally at [-360, 0] with zero overlap and zero overflow past work.right (0).
        assert!(!drawer.folded_inward);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert_eq!(drawer.boss_adjust_rect, Some(Rect::new(-1920, 40, -360, 980)));
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(-360, 40, 0, 980)));

        // Maximized/fullscreen on negative-coordinate monitor still folds inward without adjusting BOSS
        let full_boss = make_boss(0x501, Rect::new(-1920, 0, 0, 1040), left_mon);
        let full_drawer = compute_drawer_placement(&full_boss);
        assert!(full_drawer.folded_inward);
        assert!(full_drawer.boss_adjust_rect.is_none());
        assert_eq!(full_drawer.sidebar_rect, Some(Rect::new(-360, 0, 0, 1040)));
    }

    #[test]
    fn test_windowed_right_external_expand_and_collapse_exact_coords() {
        let mon = MonitorWorkArea::default(); // 1920x1040 @ 100% DPI (strip=10, drawer=360)
        let boss = make_boss(0x701, Rect::new(120, 80, 1280, 960), mon);

        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.mode, DockMode::DockedDrawer);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(!drawer.folded_inward);
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(1280, 80, 1640, 960)));

        let strip = compute_strip_placement(&boss);
        assert_eq!(strip.mode, DockMode::DockedStrip);
        assert_eq!(strip.dock_side, DockSide::RightExternal);
        assert!(!strip.folded_inward);
        assert_eq!(strip.sidebar_rect, Some(Rect::new(1280, 80, 1290, 960)));
    }

    #[test]
    fn test_windowed_auto_mirror_to_left_external_when_right_space_insufficient() {
        let mon = MonitorWorkArea::default(); // 1920x1040 @ 100% DPI (strip=10, drawer=360)
        // Right margin = 1920 - 1720 = 200 < 360; left margin = 520 - 0 = 520 >= 360
        let boss = make_boss(0x702, Rect::new(520, 90, 1720, 940), mon);

        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.dock_side, DockSide::LeftExternal);
        assert!(!drawer.folded_inward);
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(160, 90, 520, 940)));

        let strip = compute_strip_placement(&boss);
        assert_eq!(strip.dock_side, DockSide::LeftExternal);
        assert!(!strip.folded_inward);
        assert_eq!(strip.sidebar_rect, Some(Rect::new(510, 90, 520, 940)));
    }

    #[test]
    fn test_fullscreen_and_maximized_auto_switch_to_embedded_pinned() {
        let mon = MonitorWorkArea::default(); // 1920x1040 @ 100% DPI
        let mut sm = DockStateMachine::new();

        // Start in normal windowed mode (unpinned)
        let windowed = make_boss(0x703, Rect::new(100, 80, 1260, 920), mon);
        let p_win = sm.reconcile(Some(&windowed));
        assert_eq!(p_win.mode, DockMode::DockedDrawer);
        assert_eq!(p_win.dock_side, DockSide::RightExternal);
        assert!(!p_win.is_pinned);
        assert!(!p_win.is_fullscreen_embedded);

        // Maximized via IsZoomed -> auto-switches to embedded right pinned (1560..1920, 0..1040)
        let mut zoomed = make_boss(0x703, Rect::new(0, 0, 1920, 1040), mon);
        zoomed.is_zoomed = true;
        let p_full = sm.reconcile(Some(&zoomed));
        assert_eq!(p_full.mode, DockMode::PinnedSplit);
        assert_eq!(p_full.dock_side, DockSide::RightEmbedded);
        assert!(p_full.is_pinned);
        assert!(p_full.is_fullscreen_embedded);
        assert!(p_full.boss_target_rect.is_none());
        assert_eq!(p_full.sidebar_rect, Some(Rect::new(1560, 0, 1920, 1040)));
        // Pointer leave must NOT collapse while fullscreen embedded pinned
        assert!(sm.on_pointer_leave(Some(&zoomed)).is_none());

        // Borderless near-fullscreen (within 16px tolerance, is_zoomed=false) also triggers embedded pinned
        let mut sm2 = DockStateMachine::new();
        let borderless = make_boss(0x704, Rect::new(4, 4, 1916, 1036), mon);
        assert!(is_boss_fullscreen_or_maximized(&borderless));
        let p_borderless = sm2.reconcile(Some(&borderless));
        assert_eq!(p_borderless.mode, DockMode::PinnedSplit);
        assert!(p_borderless.is_pinned);
        assert!(p_borderless.is_fullscreen_embedded);
        assert_eq!(p_borderless.sidebar_rect, Some(Rect::new(1560, 0, 1920, 1040)));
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
        assert_eq!(p_back.sidebar_rect, Some(Rect::new(1260, 80, 1620, 920)));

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

        // Pointer hovers strip -> expands back outward to 360px drawer
        let expanded = sm
            .on_pointer_enter(Some(&boss))
            .expect("strip should expand on pointer enter");
        assert_eq!(expanded.mode, DockMode::DockedDrawer);
        assert_eq!(expanded.sidebar_rect, Some(Rect::new(1260, 80, 1620, 920)));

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
    fn test_wide_non_fullscreen_2358x1491_on_2560x1520_175dpi_docks_externally_without_overlap() {
        // Real user display: 2560x1600 @ 175% DPI (168), work area 2560x1520; drawer_w = 630px.
        // Logged-in BOSS workbench is non-fullscreen 2358x1491 (only 202px right margin < 630px).
        let mon = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        let boss = make_boss(0x3102a, Rect::new(0, 10, 2358, 1501), mon);
        assert!(!is_boss_fullscreen_or_maximized(&boss));

        // 1. Expanded drawer must shift/narrow BOSS to 1930px and dock externally with zero overlap.
        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.mode, DockMode::DockedDrawer);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(!drawer.folded_inward);
        let boss_adj = drawer
            .boss_adjust_rect
            .expect("wide non-fullscreen BOSS must return boss_adjust_rect");
        let sb = drawer
            .sidebar_rect
            .expect("expanded drawer must return sidebar_rect");
        assert_eq!(boss_adj, Rect::new(0, 10, 1930, 1501));
        assert_eq!(sb, Rect::new(1930, 10, 2560, 1501));
        assert_eq!(boss_adj.right, sb.left, "zero overlap and zero gap");
        assert!(sb.right <= mon.work_rect.right, "sidebar must not overflow work area");

        // 2. Same guarantee through DockStateMachine for both unpinned drawer and pinned external.
        let mut sm = DockStateMachine::new();
        let p_open = sm.reconcile(Some(&boss));
        assert_eq!(p_open.mode, DockMode::DockedDrawer);
        assert_eq!(p_open.dock_side, DockSide::RightExternal);
        assert!(!p_open.folded_inward);
        assert_eq!(p_open.boss_adjust_rect, Some(Rect::new(0, 10, 1930, 1501)));
        assert_eq!(p_open.sidebar_rect, Some(Rect::new(1930, 10, 2560, 1501)));

        let (p_pin, _) = sm.set_pinned(true, Some(&boss));
        assert!(p_pin.is_pinned);
        assert_eq!(p_pin.dock_side, DockSide::RightExternal);
        assert_eq!(p_pin.boss_adjust_rect.unwrap().right, p_pin.sidebar_rect.unwrap().left);
        assert!(p_pin.sidebar_rect.unwrap().right <= mon.work_rect.right);

        // 3. After BOSS is adjusted to 1930px, collapsing to 10px strip (18px @ 175%) stays cleanly
        // outside boss.right without overflowing work.right.
        let adjusted_boss = make_boss(0x3102a, boss_adj, mon);
        let strip = compute_strip_placement(&adjusted_boss);
        assert_eq!(strip.mode, DockMode::DockedStrip);
        assert_eq!(strip.dock_side, DockSide::RightExternal);
        assert!(!strip.folded_inward);
        assert!(strip.boss_adjust_rect.is_none());
        let strip_rect = strip.sidebar_rect.unwrap();
        assert_eq!(strip_rect.left, adjusted_boss.frame_rect.right);
        assert!(strip_rect.right <= mon.work_rect.right);

        // 4. Fallback helper clamps flush inside work.right if OS/UIPI rejects moving BOSS.
        let fb = fallback_sidebar_rect_within_work_area(&boss, sb);
        assert_eq!(fb, Rect::new(1930, 10, 2560, 1501));
        assert!(fb.right <= mon.work_rect.right);
    }

    #[test]
    fn test_medium_width_non_fullscreen_window_shifts_left_without_resizing() {
        let mon = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        // Width 1800 <= 1930 (2560 - 630), right margin 260 < 630, left margin 500 < 630.
        // Should shift left by 370px without shrinking BOSS width!
        let boss = make_boss(0x3102b, Rect::new(500, 60, 2300, 1460), mon);
        let drawer = compute_drawer_placement(&boss);
        assert_eq!(drawer.dock_side, DockSide::RightExternal);
        assert!(!drawer.folded_inward);
        let adj = drawer.boss_adjust_rect.expect("should shift BOSS left");
        let sb = drawer.sidebar_rect.unwrap();
        assert_eq!(adj.width(), 1800, "width preserved when left-shift suffices");
        assert_eq!(adj, Rect::new(130, 60, 1930, 1460));
        assert_eq!(adj.right, sb.left);
        assert_eq!(sb, Rect::new(1930, 60, 2560, 1460));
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
        assert_eq!(r100.left, (1920 - 436) / 2);
        assert_eq!(r100.top, (1040 - 636) / 2);

        let mon_175 = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 2560, 1520),
            monitor_rect: Rect::new(0, 0, 2560, 1600),
            dpi_x: 168,
            dpi_y: 168,
        };
        let r175 = compute_standalone_auth_rect(mon_175);
        assert_eq!(r175.width(), mon_175.logical_to_physical(STANDALONE_AUTH_LOGICAL_WIDTH));
        assert_eq!(r175.height(), mon_175.logical_to_physical(STANDALONE_AUTH_LOGICAL_HEIGHT));
        assert!(r175.left > mon_175.work_rect.left);
        assert!(r175.right < mon_175.work_rect.right);
        assert!(r175.top > mon_175.work_rect.top);
        assert!(r175.bottom < mon_175.work_rect.bottom);

        // Compact 1366x728 work area clamps cleanly within margin.
        let mon_compact = MonitorWorkArea {
            work_rect: Rect::new(0, 0, 1366, 728),
            monitor_rect: Rect::new(0, 0, 1366, 768),
            dpi_x: 144,
            dpi_y: 144,
        };
        let rc = compute_standalone_auth_rect(mon_compact);
        assert!(rc.height() <= mon_compact.work_rect.height() - 32);
        assert!(rc.top >= mon_compact.work_rect.top);
        assert!(rc.bottom <= mon_compact.work_rect.bottom);
    }
}
