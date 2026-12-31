import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { BossClientMissingError, waitForBossWindow } from '../src/components/waitForBossWindow.ts';
import type { BossWindowEvent } from '../src/types/ipc.ts';
import {
  buildPlatformRegisterUrl,
  DEFAULT_WEB_PLATFORM_BASE_URL,
  STANDALONE_LOGIN_WINDOW_TITLE,
} from '../src/lib/authLinks.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP_ROOT = path.resolve(HERE, '..');

describe('minimal standalone login gate and external register URL', () => {
  it('constructs valid external web register URLs and rejects unsafe schemes', () => {
    assert.equal(
      buildPlatformRegisterUrl(DEFAULT_WEB_PLATFORM_BASE_URL),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=register`,
    );
    assert.equal(
      buildPlatformRegisterUrl(`${DEFAULT_WEB_PLATFORM_BASE_URL}///`),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=register`,
    );
    assert.equal(
      buildPlatformRegisterUrl('https://platform.example.com/platform'),
      'https://platform.example.com/platform/?tab=register',
    );
    assert.equal(
      buildPlatformRegisterUrl('http://127.0.0.1:8080/platform'),
      'http://127.0.0.1:8080/platform/?tab=register',
    );
    assert.equal(
      buildPlatformRegisterUrl(''),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=register`,
    );
    assert.equal(
      buildPlatformRegisterUrl('javascript:alert(1)'),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=register`,
    );
    assert.equal(
      buildPlatformRegisterUrl('file:///C:/Windows/cmd.exe'),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=register`,
    );
  });

  it('uses exact literal window title across UI, HTML, and Tauri config', () => {
    assert.equal(STANDALONE_LOGIN_WINDOW_TITLE, '招呼托管平台桌面端');
    const html = readFileSync(path.join(DESKTOP_ROOT, 'index.html'), 'utf-8');
    const tauriConf = readFileSync(
      path.join(DESKTOP_ROOT, 'src-tauri', 'tauri.conf.json'),
      'utf-8',
    );
    assert.ok(html.includes('<title>招呼托管平台桌面端</title>'));
    assert.ok(tauriConf.includes('"title": "招呼托管平台桌面端"'));
  });

  it('keeps minimal login gate free of hero/subtitle/in-app register tabs and places required controls in order', () => {
    const src = readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'PlatformAuthGate.tsx'),
      'utf-8',
    );
    // Removed legacy elements must not exist
    assert.ok(!src.includes('登录招聘一体化平台'));
    assert.ok(!src.includes('自动同步云端企业岗位、实时词库与专属 DeepSeek 引擎'));
    assert.ok(!src.includes('账号注册'));
    assert.ok(!src.includes('花名册姓名'));
    assert.ok(!src.includes('自动登录'));

    // Required minimal login controls must exist in exact top-to-bottom order
    const markers = [
      '登录账号',
      '登录密码',
      '注册账号',
      '记住密码',
      '立即登录',
      '高级设置',
      '平台服务器地址',
      '登录时打开 BOSS',
      '本机加密保护 · 无明文落盘',
      '本机离线模式',
    ];
    assert.ok(!src.includes('DPAPI 已加密记住'));
    assert.ok(!src.includes('DPAPI 加密保护'));
    let lastIdx = -1;
    for (const marker of markers) {
      const idx = src.indexOf(marker, Math.max(0, lastIdx));
      assert.ok(idx > lastIdx, `Expected marker "${marker}" in order after index ${lastIdx}`);
      lastIdx = idx;
    }
    // Advanced settings must default to collapsed
    assert.ok(src.includes('useState<boolean>(false)') && src.includes('advancedOpen'));
  });
  it('hydrates platform status after waiting for the sidecar without requesting login', () => {
    const app = readFileSync(path.join(DESKTOP_ROOT, 'src', 'App.tsx'), 'utf-8');
    const rpc = readFileSync(path.join(DESKTOP_ROOT, 'src', 'lib', 'ipc.ts'), 'utf-8');
    const waitForSidecar = app.indexOf('!infoRes.value.sidecar_connected');
    const getStatus = app.indexOf('ipc.platformStatus()');
    assert.ok(waitForSidecar >= 0 && waitForSidecar < getStatus);
    assert.ok(getStatus < app.indexOf('setPlatformHydrated(true)'));
    assert.doesNotMatch(app, /platformAutoLogin|autoLoggingIn/);
    assert.doesNotMatch(rpc, /platform\.auto_login/);
  });

  it('keeps a saved credential available after temporary edits and scopes reuse to the current login', () => {
    const gate = readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'PlatformAuthGate.tsx'),
      'utf-8',
    );
    const savedCheck = gate.slice(gate.indexOf('const savedCredReadyForCurrentUser'), gate.indexOf('// Dynamically sync'));
    assert.match(savedCheck, /normalizedBaseUrl ===/);
    assert.match(savedCheck, /rememberPassword &&/);
    assert.match(savedCheck, /!password &&/);
    assert.match(savedCheck, /a.username === username\.trim\(\) && a.has_saved_password/);
    assert.ok(gate.includes('onChange={(e) => selectAccount(e.target.value)}'));
    assert.ok(gate.includes('aria-label="切换登录账号"'));
    assert.match(gate, /const selectAccount[^]*?setPassword\(''\)/);
    assert.ok(gate.includes('onChange={(e) => setPassword(e.target.value)}'));
    assert.match(gate, /if \(!checked\) \{\s*setUseSavedPassword\(false\)/);
    assert.match(gate, /placeholder=\{\s*savedCredReadyForCurrentUser\s*\? '\*{6}'/);
    assert.match(gate, /use_saved_password: savedCredReadyForCurrentUser/);
  });

  it('keeps the login busy until the BOSS window becomes visible', async () => {
    const hidden = { boss_running: true, boss_visible: false } as BossWindowEvent;
    const visible = { ...hidden, boss_visible: true };
    const statuses = [hidden, hidden, visible];
    let launches = 0;
    const result = await waitForBossWindow({
      getDockStatus: async () => statuses.shift()!,
      wakeBossClient: async () => { launches += 1; return ''; },
    }, true, 1000, 0);
    assert.equal(result, visible);
    assert.equal(launches, 1);
    const gate = readFileSync(path.join(DESKTOP_ROOT, 'src', 'components', 'PlatformAuthGate.tsx'), 'utf-8');
    assert.match(gate, /await onAuthenticated\(next, \{ autoLaunchBoss, login: \{ submitted, rpcStarted \} \}\);\s*setPassword\(''\)/);
    assert.match(gate, /busy \? '登录中……' : '立即登录'/);
    const app = readFileSync(path.join(DESKTOP_ROOT, 'src', 'App.tsx'), 'utf-8');
    assert.match(app, /await waitForBossWindow[\s\S]*?setPlatformStatus\(next\)/);
  });

  it('raises a covered BOSS window once only for automatic login', async () => {
    for (const [autoLaunch, foreground, expected] of [
      [true, false, 1], [true, true, 0], [false, false, 0],
    ] as const) {
      const dock = { boss_running: true, boss_visible: true, is_foreground: foreground } as BossWindowEvent;
      let calls = 0;
      const result = await waitForBossWindow({
        getDockStatus: async () => dock,
        wakeBossClient: async () => { calls += 1; return 'reused'; },
      }, autoLaunch);
      assert.equal(result, dock);
      assert.equal(calls, expected);
    }
  });

  it('offers the desktop download only for confirmed missing installs on either login path', async () => {
    const absent = { boss_running: false, boss_visible: false } as BossWindowEvent;
    for (const mode of [false, 'startup'] as const) {
      let wakes = 0;
      const host = {
        getDockStatus: async () => absent,
        wakeBossClient: async () => { wakes++; throw new Error('launch failed'); },
        findBoss: async () => ({ found: false }),
      };
      await assert.rejects(waitForBossWindow(host, mode), BossClientMissingError);
      assert.equal(wakes, mode ? 1 : 0);
      for (const findBoss of [async () => ({ found: true }), async () => { throw new Error('unavailable'); }]) {
        await assert.rejects(waitForBossWindow({ ...host, findBoss }, mode, 30, 1),
          mode ? /无法自动打开/ : /等待 BOSS 窗口超时/);
      }
    }
  });

  it('does not suggest installation if BOSS is hidden or opens during detection', async () => {
    const visible = { boss_running: true, boss_visible: true } as BossWindowEvent;
    let checks = 0;
    const host = {
      getDockStatus: async () => ({ boss_running: true, boss_visible: false } as BossWindowEvent),
      wakeBossClient: async () => { throw new Error('launch failed'); },
      findBoss: async () => { checks++; return { found: false }; },
    };
    await assert.rejects(waitForBossWindow(host, 'startup'), /无法自动打开/);
    assert.equal(checks, 0);
    const statuses = [{ boss_running: false, boss_visible: false } as BossWindowEvent, visible];
    assert.equal(await waitForBossWindow({ ...host, getDockStatus: async () => statuses.shift()! }, false), visible);
    assert.equal(checks, 1);
  });

  it('times out with guidance and honors the option to open BOSS manually', async () => {
    const hidden = { boss_running: true, boss_visible: false } as BossWindowEvent;
    let launches = 0;
    const host = {
      getDockStatus: async () => hidden,
      wakeBossClient: async () => { launches += 1; throw new Error('launch failed'); },
    };
    await assert.rejects(waitForBossWindow(host, false, 10, 0), /等待 BOSS 窗口超时/);
    assert.equal(launches, 0);
    await assert.rejects(waitForBossWindow(host, true), /无法自动打开 BOSS/);
    assert.equal(launches, 1);
  });

  it('keeps login disabled until saved settings arrive after a delayed sidecar connection', () => {
    const app = readFileSync(path.join(DESKTOP_ROOT, 'src', 'App.tsx'), 'utf-8');
    const gate = readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'PlatformAuthGate.tsx'),
      'utf-8',
    );
    assert.match(app, /while \(active && !resolvedPlat\)[\s\S]*?resolvedPlat = await ipc\.platformStatus\(\)/);
    assert.match(app, /setPlatformStatus\(resolvedPlat\);\s*setPlatformStatusReady\(true\)/);
    assert.match(app, /connectionPending=\{!platformStatusReady\}/);
    assert.match(gate, /const formDisabled = busy \|\| connectionPending/);
    assert.match(gate, /type="submit"[\s\S]*?disabled=\{formDisabled\}/);
  });

  it('guards release builds with custom-protocol and guarantees startup/crash window visibility', () => {
    const app = readFileSync(path.join(DESKTOP_ROOT, 'src', 'App.tsx'), 'utf-8');
    const eb = readFileSync(path.join(DESKTOP_ROOT, 'src', 'components', 'ErrorBoundary.tsx'), 'utf-8');
    const cargo = readFileSync(path.join(DESKTOP_ROOT, 'src-tauri', 'Cargo.toml'), 'utf-8');
    const buildRs = readFileSync(path.join(DESKTOP_ROOT, 'src-tauri', 'build.rs'), 'utf-8');

    assert.ok(app.includes('ipc.ensureMainWindowVisible()'));
    assert.ok(app.includes('ipc.showMainWindow()'));
    assert.ok(eb.includes('ipc.showMainWindow()'));
    assert.match(cargo, /custom-protocol\s*=\s*\["tauri\/custom-protocol"\]/);
    assert.ok(buildRs.includes('DEP_TAURI_DEV'));
    assert.ok(buildRs.includes('verify_release_frontend_bundle'));
  });
});
