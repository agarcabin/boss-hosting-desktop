import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  DOCK_PINNED_STORAGE_KEY,
  isDockPinnedState,
  normalizeBossWindowEvent,
  shouldAutoCollapseOnPointerLeave,
  syncDockPinnedStorage,
  type MinimalStorage,
} from '../src/lib/dockSync.ts';
import { ipc } from '../src/lib/ipc.ts';
import type { BossWindowEvent } from '../src/types/ipc.ts';

function makeMemoryStorage(initial: Record<string, string> = {}): MinimalStorage & { map: Map<string, string> } {
  const map = new Map<string, string>(Object.entries(initial));
  return {
    map,
    getItem: (key: string) => (map.has(key) ? map.get(key)! : null),
    setItem: (key: string, value: string) => {
      map.set(key, value);
    },
  };
}

function sampleEvent(overrides: Partial<BossWindowEvent> = {}): BossWindowEvent {
  return {
    attached: true,
    hwnd: 0x3102a,
    pid: 4242,
    title: 'BOSS直聘',
    mode: 'pinned_split',
    folded_inward: false,
    is_zoomed: true,
    is_foreground: true,
    dpi_scale: 1.75,
    boss_running: true,
    boss_visible: true,
    focus_input_mode: false,
    is_pinned: true,
    is_fullscreen_embedded: true,
    dock_side: 'right_embedded',
    standalone_auth: false,
    ...overrides,
  };
}

test('beta14: first-launch pinned event overrides stale localStorage pinned=false and suppresses auto-collapse', () => {
  const storage = makeMemoryStorage({ [DOCK_PINNED_STORAGE_KEY]: 'false' });
  const firstAttach = normalizeBossWindowEvent(
    sampleEvent({
      mode: 'pinned_split',
      is_pinned: true,
      is_fullscreen_embedded: true,
    }),
  );

  assert.equal(isDockPinnedState(firstAttach), true);
  assert.equal(shouldAutoCollapseOnPointerLeave(firstAttach), false);

  syncDockPinnedStorage(storage, firstAttach);
  assert.equal(storage.getItem(DOCK_PINNED_STORAGE_KEY), 'true');
});

test('beta14: manual unpin allows pointer-leave auto-collapse and mirrors false to storage', () => {
  const storage = makeMemoryStorage({ [DOCK_PINNED_STORAGE_KEY]: 'true' });
  const unpinned = normalizeBossWindowEvent(
    sampleEvent({
      mode: 'docked_drawer',
      is_pinned: false,
      is_fullscreen_embedded: false,
      dock_side: 'right_external',
    }),
  );

  assert.equal(isDockPinnedState(unpinned), false);
  assert.equal(shouldAutoCollapseOnPointerLeave(unpinned), true);

  syncDockPinnedStorage(storage, unpinned);
  assert.equal(storage.getItem(DOCK_PINNED_STORAGE_KEY), 'false');
});

test('beta14: standalone auth window never auto-collapses or mutates pinned storage', async () => {
  const storage = makeMemoryStorage({ [DOCK_PINNED_STORAGE_KEY]: 'true' });
  const authEv = await ipc.setStandaloneAuthMode(true);
  assert.equal(authEv.standalone_auth, true);
  assert.equal(authEv.attached, false);
  assert.equal(authEv.is_pinned, false);
  assert.equal(shouldAutoCollapseOnPointerLeave(authEv), false);

  syncDockPinnedStorage(storage, authEv);
  assert.equal(storage.getItem(DOCK_PINNED_STORAGE_KEY), 'true');

  // Exiting standalone auth enters pinned fullscreen by default
  const dockedEv = await ipc.setStandaloneAuthMode(false);
  assert.equal(dockedEv.standalone_auth, false);
  assert.equal(dockedEv.attached, true);
  assert.equal(dockedEv.is_pinned, true);
  assert.equal(dockedEv.mode, 'pinned_split');
  assert.equal(dockedEv.is_zoomed, true);
  assert.equal(dockedEv.is_fullscreen_embedded, true);
});

test('beta14: App.tsx keeps Rust as single source of truth without sending stale pinned=false on boot', () => {
  const appPath = path.resolve(import.meta.dirname, '..', 'src', 'App.tsx');
  const source = fs.readFileSync(appPath, 'utf-8');

  assert.match(source, /applyBossWindowEvent/);
  assert.match(source, /aria-pressed=\{isPinned\}/);
  assert.match(source, /data-dock-pinned=\{isPinned \? 'true' : 'false'\}/);
  assert.doesNotMatch(source, /ipc\.setDockPinned\(false\)/);
});
