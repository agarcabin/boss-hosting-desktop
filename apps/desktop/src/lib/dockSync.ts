import type { BossWindowEvent } from '../types/ipc';

export const DOCK_PINNED_STORAGE_KEY = 'boss_hosting_dock_pinned';

export interface MinimalStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

/**
 * Authoritative pin state derived from Rust host `BossWindowEvent`.
 * Never reads stale `localStorage` to override host first-launch pin enforcement.
 */
export function isDockPinnedState(ev: Pick<BossWindowEvent, 'is_pinned' | 'mode'>): boolean {
  return Boolean(ev.is_pinned || ev.mode === 'pinned_split');
}

/**
 * Normalize an incoming `BossWindowEvent` from Rust so React state and top pin button visuals
 * stay strictly aligned with Rust's single source of truth.
 */
export function normalizeBossWindowEvent(ev: BossWindowEvent): BossWindowEvent {
  const pinned = isDockPinnedState(ev);
  return {
    ...ev,
    is_pinned: pinned,
    is_fullscreen_embedded: Boolean(ev.is_fullscreen_embedded || ev.mode === 'pinned_split'),
  };
}

/**
 * Determine whether pointer-leave from the sidebar drawer should schedule auto-collapse.
 * Suppressed whenever pinned, in input focus mode, in standalone auth, or not in docked_drawer.
 */
export function shouldAutoCollapseOnPointerLeave(ev: BossWindowEvent): boolean {
  if (ev.standalone_auth) return false;
  if (isDockPinnedState(ev)) return false;
  if (ev.focus_input_mode) return false;
  return ev.mode === 'docked_drawer';
}

/**
 * Mirror authoritative host pin state to `localStorage` (one-way host -> storage sync)
 * so stale `pinned=false` entries from prior sessions are immediately overwritten when
 * Rust enforces first-launch pinned fullscreen, and never sent back to override Rust.
 */
export function syncDockPinnedStorage(
  storage: MinimalStorage | null | undefined,
  ev: BossWindowEvent,
): void {
  if (!storage || ev.standalone_auth || !ev.attached) {
    return;
  }
  try {
    storage.setItem(DOCK_PINNED_STORAGE_KEY, isDockPinnedState(ev) ? 'true' : 'false');
  } catch {
    // Ignore restricted/private storage environments.
  }
}
