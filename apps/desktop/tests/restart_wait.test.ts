import assert from 'node:assert/strict';
import { test } from 'node:test';
import { waitForBossWindow } from '../src/components/waitForBossWindow.ts';
import { frontendTiming, StartupSession, type StartupData } from '../src/lib/startupCheck.ts';
import { ipc } from '../src/lib/ipc.ts';
import type { BossWindowEvent } from '../src/types/ipc';
import { readFileSync } from 'node:fs';
const source = (file: string) => readFileSync(new URL('../src/' + file, import.meta.url), 'utf8');

test('a session crossing Shanghai midnight on the first checks the closed month once when idle', () => {
  const session = new StartupSession();
  const before = new Date('2026-12-31T15:59:59Z');
  const after = new Date('2026-12-31T16:00:00Z');
  assert.equal(session.previousMonthDue(after), false);
  session.noteCheckStart(before);
  assert.equal(session.previousMonthDue(before), false);
  assert.equal(session.previousMonthDue(after), true);
  session.noteCheckStart(after);
  assert.equal(session.previousMonthDue(new Date('2027-01-01T15:59:59Z')), false);
  assert.equal(session.previousMonthDue(new Date('2027-01-01T16:00:00Z')), false);
  assert.equal(session.previousMonthDue(new Date('2027-02-01T03:34:00Z')), true);
  session.reset();
  assert.equal(session.previousMonthDue(after), false);
});

test('startup timings split login preferences, login RPC, BOSS wait and render without identity data', () => {
  const timing = frontendTiming({
    login: { submitted: 100, rpcStarted: 110 }, authenticated: 260, dockReady: 690,
  }, 710, 1800000000000);
  assert.deepEqual(timing, {
    dispatch_at_ms: 1800000000000, prefs_ms: 10, login_rpc_ms: 150,
    boss_wait_ms: 430, mount_ms: 20, login_to_dispatch_ms: 610,
  });
  assert.deepEqual(frontendTiming(undefined, 900, 123), { dispatch_at_ms: 123 });
});

test('a delayed startup result cannot overwrite a changed mapping, refreshed catalog or later login', () => {
  const session = new StartupSession();
  const data: StartupData = {
    selector_catalog: { company_count: 0, job_count: 0, items: [] },
    daily_mappings: { ok: true, source: 'cloud', mapping_date: '', count: 0, items: [], active_mapping: null, job_configs: [] },
  };
  const first = session.beginRead(true);
  assert.deepEqual(first.accept(data), data);
  session.mappingChanged();
  assert.equal(first.accept(data).daily_mappings, undefined);
  assert.equal(first.accept(data).selector_catalog, data.selector_catalog);
  const second = session.beginRead(true);
  const manual = session.beginRead(false);
  assert.equal(second.accept(data).selector_catalog, undefined);
  assert.equal(second.accept(data).daily_mappings, data.daily_mappings);
  assert.equal(manual.accept(data).daily_mappings, undefined);
  assert.equal(manual.accept(data).selector_catalog, data.selector_catalog);
  const later = session.beginRead(true);
  assert.equal(second.accept(data).daily_mappings, undefined);
  session.reset();
  assert.equal(later.current(), false);
  assert.deepEqual(later.accept(data), {});
});

test('login hands off a single combined check before passive config and reminder requests', () => {
  const app = source('App.tsx');
  const login = app.slice(app.indexOf('const handlePlatformAuthenticated'), app.indexOf('const handlePlatformOffline'));
  assert.doesNotMatch(login, /platformSelectorCatalog|platformDailyMappings|refreshConfigSnapshot/);
  const tab = source('components/HostingTab.tsx');
  assert.match(tab, /useLayoutEffect\(\(\) => \{\s+if \(startupSelfCheckStarted\.current\) return;/);
  assert.match(tab, /ipc\.systemSelfCheck\(\{\s+startup,\s+include_startup_data: !!read,\s+frontend_timing:/);
  assert.match(tab, /setVisualQueue\(createSettledVisualQueue\(finalItems\)\)/);
  assert.doesNotMatch(tab, /advanceVisualQueue|SELF_CHECK_STEP_ANIMATION_MS/);
  assert.match(tab, /\}, SELF_CHECK_ALL_PASSED_DWELL_MS\);/);
  assert.match(tab, /if \(busyAction === 'check'\) return;\s+if \(isPlatformOnline && jobConfigs\.some\(c => c\.auto_reply[^}]+!jobConfigs\.some\(c => c\.auto_greet[^}]+await startMapping\.current\?\.\(\);\s+return \(await ipc\.runStatus\(\)\)\.phase === 'running';\s+}\s+const jobId = resolveOfflineOrActiveJobId\(true\)/);
  assert.match(source('components/BossJobMappingPanel.tsx'), /if \(!catalog\) \{\s+revealMapping\(\);\s+await handleCatalogClick\(\);\s+return;/);
});

test('native login and check forward queue deferral and the combined startup request exactly once', async () => {
  const requested: Array<{ method: string; params: Record<string, unknown> }> = [];
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    __TAURI_INTERNALS__: {
      invoke: async (command: string, args: typeof requested[number]) => {
        assert.equal(command, 'rpc_call');
        requested.push(args);
        return {};
      },
    },
  } });
  try {
    const timing = frontendTiming(undefined, 40, 500);
    await ipc.platformLogin({ username: 'example', password: '', use_saved_password: true });
    await ipc.systemSelfCheck({ startup: true, include_startup_data: true, frontend_timing: timing });
    assert.deepEqual(requested.map(req => req.method), ['platform.login', 'system.self_check']);
    assert.equal(requested[0].params.defer_queue_flush, true);
    assert.deepEqual(requested[1].params, { startup: true, include_startup_data: true, frontend_timing: timing });
  } finally {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('preview mirrors the opt-in combined response without changing manual lightweight checks', async () => {
  const result = await ipc.systemSelfCheck({ startup: true, include_startup_data: true });
  assert.ok(Array.isArray(result.selector_catalog?.items));
  assert.ok(Array.isArray(result.daily_mappings?.job_configs));
  const partial = await ipc.systemSelfCheck({ fetch_jobs: false });
  assert.equal(partial.selector_catalog, undefined);
  assert.equal(partial.daily_mappings, undefined);
});

test('self-check waits only when the sidecar confirms a verified restart', () => {
  const tab = source('components/HostingTab.tsx');
  assert.match(tab, /selfCheckProgress\?\.running && selfCheckProgress\.restart_wait/);
  assert.match(tab, /result\.cancelled/);
  assert.match(source('lib/ipc.ts'), /system\.restart_wait_action/);
});

test('restart timer uses actual elapsed time, has accessible manual open and cancellation', () => {
  const modal = source('components/BossRestartWait.tsx');
  assert.match(modal, /showModal\(/);
  assert.match(modal, /wait\.elapsed_ms/);
  assert.match(modal, /clearInterval/);
  assert.match(modal, /ipc\.restartWaitAction\(wait\.wait_id, action\)/);
  assert.match(modal, /手动打开/);
  assert.match(modal, /取消/);
  assert.match(modal, /onCancel=/);
});

test('restart is a separate window bound to one live wait, never a second login or self-check', () => {
  const entry = source('main.tsx');
  assert.match(entry, /isRestartView \? <RestartWindow \/>/);
  const view = source('components/BossRestartWait.tsx');
  assert.match(view, /ipc\.openRestartWindow\(id\)/);
  assert.match(view, /!current\.running \|\| !current\.restart_wait \|\| current\.restart_wait\.wait_id !== id/);
  assert.doesNotMatch(view, /ipc\.(?:platformLogin|systemSelfCheck\(|wakeBossClient)/);
  assert.match(view, /ipc\.closeRestartWindow\(id\)/);
  const host = source('../src-tauri/src/lib.rs');
  const child = host.slice(host.indexOf('async fn open_restart_window'), host.indexOf('fn set_standalone_auth_mode'));
  assert.match(child, /index\.html\?view=restart&wait=/);
  assert.match(child, /\.inner_size\(520\.0, 360\.0\)\s*\.min_inner_size[^\n]*\s*\.center\(\)/);
  assert.match(child, /\.visible\(false\)\s*\.focused\(false\)\s*\.always_on_top\(false\)/);
  assert.match(child, /SW_SHOWNOACTIVATE/);
  assert.doesNotMatch(child, /\.set_focus\(/);
  assert.match(host, /strip_prefix\(RESTART_WINDOW_PREFIX\)[\s\S]*?system\.restart_wait_action/);
});

test('login passes an existing process to startup self-check without polling for an HWND', async () => {
  for (const nativeResult of ['waiting_for_boss_window', 'restoring_boss_hwnd:9', 'reused_existing_boss_hwnd:8']) {
    const snapshot = { boss_running: false, boss_visible: false } as BossWindowEvent;
    let polls = 0;
    let wakes = 0;
    const result = await waitForBossWindow({
      getDockStatus: async () => { assert.equal(++polls, 1); return snapshot; },
      wakeBossClient: async (startup) => { assert.equal(startup, true); wakes++; return nativeResult; },
    }, 'startup', 500, 0);
    assert.equal(wakes, 1);
    assert.equal(result, snapshot);
  }
});

test('explicit wake and a brand new launch still wait for a visible BOSS window', async () => {
  for (const mode of ['startup', true] as const) {
    const states = [
      { boss_running: false, boss_visible: false },
      { boss_running: true, boss_visible: false },
      { boss_running: true, boss_visible: true },
    ] as BossWindowEvent[];
    const result = await waitForBossWindow({
      getDockStatus: async () => states.shift()!,
      wakeBossClient: async (startup) => {
        assert.equal(startup, mode === 'startup');
        return mode === 'startup' ? 'boss-zhipin.exe' : 'waiting_for_boss_window';
      },
    }, mode, 500, 0);
    assert.equal(result.boss_visible, true);
    assert.equal(states.length, 0);
  }
});

test('only successful login rearms startup and restart errors use the sidecar deadline', () => {
  const app = source('App.tsx');
  assert.match(app, /waitForBossWindow\(ipc, shouldLaunchBoss \? 'startup' : false\);\s+startupSelfCheckStarted\.current = false;/);
  assert.match(app, /startupSelfCheckStarted=\{startupSelfCheckStarted\}/);
  const tab = source('components/HostingTab.tsx');
  assert.match(tab, /if \(startupSelfCheckStarted\.current\) return;/);
  assert.match(tab, /startupSelfCheckStarted\.current = true;\s+void handleSelfCheck\(true\);/);
  const modal = source('components/BossRestartWait.tsx');
  assert.match(modal, /wait\.timed_out \? 'BOSS 重启超时'/);
  assert.match(modal, /role="alert">重启后 10 秒仍未检测到主窗口或登录窗口/);
  assert.match(modal, /hold\(false\)/);
});
