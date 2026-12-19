import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { extractClearedAlertCodes, resolveAlertAfterClearEvent } from '../src/lib/alertProtocol.ts';

describe('0.0.1-beta.6 Codex 15-finding frontend & host regression guards', () => {
  it('P1-12: resolveAlertAfterClearEvent supports cleared_code + cleared_codes and NEVER wipes active CAPTCHA on mismatch or empty codes', () => {
    const captchaAlert = {
      code: 'human_verification_required',
      severity: 'critical' as const,
      title: '检测到人机验证',
    };

    // 1) Plural cleared_codes with only stale window_lost MUST NOT clear live CAPTCHA!
    const mismatchRes = resolveAlertAfterClearEvent(captchaAlert, {
      cleared: true,
      cleared_codes: ['window_lost'],
    });
    assert.equal(mismatchRes.didClear, false);
    assert.equal(mismatchRes.nextAlert, captchaAlert);

    // 2) Empty cleared_code / empty cleared_codes MUST NOT clear live CAPTCHA!
    const emptyRes1 = resolveAlertAfterClearEvent(captchaAlert, {
      cleared: true,
      cleared_codes: [],
    });
    assert.equal(emptyRes1.didClear, false);
    assert.equal(emptyRes1.nextAlert, captchaAlert);

    const emptyRes2 = resolveAlertAfterClearEvent(captchaAlert, {
      cleared: true,
      cleared_code: '   ',
    });
    assert.equal(emptyRes2.didClear, false);
    assert.equal(emptyRes2.nextAlert, captchaAlert);

    // 3) Matching singular cleared_code clears cleanly
    const winLostAlert = {
      code: 'window_lost',
      severity: 'warning' as const,
      title: '窗口失联',
    };
    const matchSingle = resolveAlertAfterClearEvent(winLostAlert, {
      cleared: true,
      cleared_code: 'window_lost',
    });
    assert.equal(matchSingle.didClear, true);
    assert.equal(matchSingle.nextAlert, null);

    // 4) Matching plural cleared_codes clears cleanly
    const matchPlural = resolveAlertAfterClearEvent(winLostAlert, {
      cleared: true,
      cleared_codes: ['capture_black_frame', 'window_lost'],
    });
    assert.equal(matchPlural.didClear, true);
    assert.equal(matchPlural.nextAlert, null);
    assert.deepEqual(
      extractClearedAlertCodes({
        cleared_code: 'window_lost',
        cleared_codes: ['window_lost', 'selector_mismatch'],
      }),
      ['window_lost', 'selector_mismatch'],
    );
  });

  it('P1-12 & P1-8 & P1-14: App.tsx, HudBarApp.tsx, HostingTab.tsx, Rust exit timeout & current beta version alignment', () => {
    const desktopRoot = process.cwd();
    const repoRoot = resolve(desktopRoot, '..', '..');

    const appSrc = readFileSync(resolve(desktopRoot, 'src/App.tsx'), 'utf-8');
    const hudSrc = readFileSync(resolve(desktopRoot, 'src/components/HudBarApp.tsx'), 'utf-8');
    assert.ok(appSrc.includes('resolveAlertAfterClearEvent'));
    assert.ok(hudSrc.includes('resolveAlertAfterClearEvent'));
    assert.ok(!appSrc.includes('!clearedCode'));

    const hostingSrc = readFileSync(resolve(desktopRoot, 'src/components/HostingTab.tsx'), 'utf-8');
    assert.ok(hostingSrc.includes('boss_published_title: activeMapping?.boss_published_title'));
    assert.ok(hostingSrc.includes('allow_auto_align_mapping: true'));
    assert.ok(hostingSrc.includes('aligned_boss_job'));

    const rustLib = readFileSync(resolve(desktopRoot, 'src-tauri/src/lib.rs'), 'utf-8');
    assert.ok(rustLib.includes('Duration::from_secs(9)'));
    assert.ok(rustLib.includes('Duration::from_secs(10)'));
    assert.ok(rustLib.includes('"timeout_seconds": 1.8'));

    const rustAlerts = readFileSync(resolve(desktopRoot, 'src-tauri/src/alerts.rs'), 'utf-8');
    assert.ok(rustAlerts.includes('"cleared_codes"'));

    const pkg = JSON.parse(readFileSync(resolve(desktopRoot, 'package.json'), 'utf-8'));
    const tauriConf = JSON.parse(readFileSync(resolve(desktopRoot, 'src-tauri/tauri.conf.json'), 'utf-8'));
    const engVer = JSON.parse(readFileSync(resolve(repoRoot, 'engine/version.json'), 'utf-8'));
    assert.equal(pkg.version, '0.3.1-beta.18');
    assert.equal(tauriConf.version, '0.3.1-beta.18');
    assert.equal(engVer.version, '0.3.1-beta.18');
    assert.equal(engVer.channel, 'beta');
    assert.equal(engVer.epoch, 2);
  });
});
