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

/// Four-state docking state machine for the companion sidebar.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum DockMode {
    /// BOSS is not running, minimized, or hidden in system tray.
    #[default]
    DetachedHidden,
    /// 10px logical edge status strip snapped to BOSS right edge.
    DockedStrip,
    /// 360px logical drawer expanded on hover/click.
    DockedDrawer,
    /// User-pinned side-by-side split: BOSS shrunk to left, sidebar pinned on right.
    PinnedSplit,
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

/// Computed placement output for both sidebar and (when pinned) BOSS window.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct DockPlacement {
    pub mode: DockMode,
    pub visible: bool,
    pub sidebar_rect: Option<Rect>,
    pub boss_target_rect: Option<Rect>,
    pub folded_inward: bool,
    pub should_restore_boss_before_move: bool,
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

/// Pure geometry calculation for `DockedStrip` (10px logical width).
/// Snaps to BOSS right outer edge by default; automatically folds to BOSS right inner edge
/// if extending outward would cross `rcWork.right`.
pub fn compute_strip_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let strip_w = boss
        .monitor
        .logical_to_physical(STRIP_LOGICAL_WIDTH)
        .max(8)
        .min(work.width().max(1));
    let (top, bottom) = clamp_vertical_span(boss);

    let outer_left = boss.frame_rect.right;
    let outer_right = outer_left + strip_w;

    let (left, right, folded_inward) = if outer_right <= work.right && outer_left >= work.left {
        (outer_left, outer_right, false)
    } else {
        let inner_right = boss.frame_rect.right.min(work.right);
        let inner_left = (inner_right - strip_w).max(work.left);
        (inner_left, inner_left + strip_w, true)
    };

    DockPlacement {
        mode: DockMode::DockedStrip,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        folded_inward,
        should_restore_boss_before_move: false,
    }
}

/// Pure geometry calculation for `DockedDrawer` (360px logical width).
/// Expands rightward from BOSS right edge by default; folds leftward over BOSS right side
/// if expanding rightward would overflow `rcWork.right`. Never leaves `[rcWork.left, rcWork.right]`.
pub fn compute_drawer_placement(boss: &BossWindowSnapshot) -> DockPlacement {
    let work = boss.monitor.work_rect;
    let drawer_w = boss
        .monitor
        .logical_to_physical(DRAWER_LOGICAL_WIDTH)
        .min(work.width().max(1));
    let (top, bottom) = clamp_vertical_span(boss);

    let outer_left = boss.frame_rect.right;
    let outer_right = outer_left + drawer_w;

    let (left, right, folded_inward) = if outer_right <= work.right && outer_left >= work.left {
        (outer_left, outer_right, false)
    } else {
        let inner_right = boss.frame_rect.right.min(work.right);
        let inner_left = (inner_right - drawer_w).max(work.left);
        let clamped_right = (inner_left + drawer_w).min(work.right);
        (inner_left, clamped_right, true)
    };

    DockPlacement {
        mode: DockMode::DockedDrawer,
        visible: true,
        sidebar_rect: Some(Rect::new(left, top, right, bottom)),
        boss_target_rect: None,
        folded_inward,
        should_restore_boss_before_move: false,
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
        folded_inward: false,
        should_restore_boss_before_move: boss.is_zoomed,
    })
}

/// Stateful 4-mode docking state machine.
#[derive(Debug, Default)]
pub struct DockStateMachine {
    mode: DockMode,
    saved_restore: Option<SavedBossRestore>,
    last_boss_hwnd: Option<isize>,
    /// Tracks whether user prefers drawer expanded or strip collapsed when attached.
    desired_attached_mode: Option<DockMode>,
}

impl DockStateMachine {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn mode(&self) -> DockMode {
        self.mode
    }

    pub fn saved_restore(&self) -> Option<SavedBossRestore> {
        self.saved_restore
    }

    pub fn last_boss_hwnd(&self) -> Option<isize> {
        self.last_boss_hwnd
    }

    /// Reconcile placement against the latest BOSS window snapshot (including login -> workbench
    /// HWND switches, minimize/hide to tray, and monitor/DPI changes).
    pub fn reconcile(&mut self, boss: Option<&BossWindowSnapshot>) -> DockPlacement {
        let Some(snapshot) = boss else {
            self.mode = DockMode::DetachedHidden;
            return DockPlacement {
                mode: DockMode::DetachedHidden,
                visible: false,
                sidebar_rect: None,
                boss_target_rect: None,
                folded_inward: false,
                should_restore_boss_before_move: false,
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
                folded_inward: false,
                should_restore_boss_before_move: false,
            };
        }

        let hwnd_switched = self
            .last_boss_hwnd
            .map(|prev| prev != snapshot.hwnd)
            .unwrap_or(false);
        self.last_boss_hwnd = Some(snapshot.hwnd);

        // If BOSS transitioned from login HWND to workbench HWND while pinned, update restore target.
        if hwnd_switched && self.mode == DockMode::PinnedSplit {
            self.saved_restore = Some(SavedBossRestore {
                hwnd: snapshot.hwnd,
                original_rect: snapshot.frame_rect,
                was_zoomed: snapshot.is_zoomed,
            });
        }

        let target_mode = match self.mode {
            DockMode::DetachedHidden => self
                .desired_attached_mode
                .unwrap_or(DockMode::DockedDrawer),
            other => other,
        };

        match target_mode {
            DockMode::DockedStrip => {
                self.mode = DockMode::DockedStrip;
                compute_strip_placement(snapshot)
            }
            DockMode::DockedDrawer => {
                self.mode = DockMode::DockedDrawer;
                compute_drawer_placement(snapshot)
            }
            DockMode::PinnedSplit => match compute_pinned_split(snapshot) {
                Ok(placement) => {
                    self.mode = DockMode::PinnedSplit;
                    placement
                }
                Err(_) => {
                    self.mode = DockMode::DockedDrawer;
                    compute_drawer_placement(snapshot)
                }
            },
            DockMode::DetachedHidden => {
                self.mode = DockMode::DockedDrawer;
                compute_drawer_placement(snapshot)
            }
        }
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
        self.desired_attached_mode = Some(DockMode::DockedDrawer);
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
        self.desired_attached_mode = Some(DockMode::DockedStrip);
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
                placement
            }
            Err(_) => {
                self.mode = DockMode::DockedDrawer;
                self.desired_attached_mode = Some(DockMode::DockedDrawer);
                compute_drawer_placement(boss)
            }
        }
    }

    /// Unpin and return the original BOSS window geometry to restore.
    pub fn unpin(&mut self) -> Option<SavedBossRestore> {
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

        // Near right edge (e.g. boss.right = 2300): strip fits outside, drawer folds inward
        let near_edge = make_boss(0x3102a, Rect::new(300, 100, 2300, 1400), mon);
        let strip_near = compute_strip_placement(&near_edge);
        assert!(!strip_near.folded_inward);
        assert_eq!(
            strip_near.sidebar_rect,
            Some(Rect::new(2300, 100, 2318, 1400))
        );

        let drawer_near = compute_drawer_placement(&near_edge);
        assert!(drawer_near.folded_inward);
        assert_eq!(
            drawer_near.sidebar_rect,
            Some(Rect::new(1670, 100, 2300, 1400))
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
        // -100 + 360 = +260 > 0 (left_mon.work_rect.right), so must fold inward to [-460, -100]
        assert!(drawer.folded_inward);
        assert_eq!(drawer.sidebar_rect, Some(Rect::new(-460, 40, -100, 980)));
    }
}
