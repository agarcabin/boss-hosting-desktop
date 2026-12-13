import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

describe('0.0.1-beta.3 four-tab layout and top floating HUD bar contract', () => {
  it('renders the exact 4 primary navigation tabs in strict order: 托管, 招呼, 回复, 设置', () => {
    const appSource = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'App.tsx'), 'utf8');
    const navMatch = appSource.match(/<nav className="tab-bar"[\s\S]*?<\/nav>/);
    assert.ok(navMatch, 'App.tsx must contain tab-bar navigation');
    const labels = Array.from(navMatch[0].matchAll(/<span>([^<]+)<\/span>/g)).map((m) => m[1]);
    assert.deepEqual(labels, ['托管', '招呼', '回复', '设置']);
  });

  it('provides segmented settings/records views in both GreetingTab and ReplyTab', () => {
    const greetingSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'GreetingTab.tsx'),
      'utf8',
    );
    assert.match(greetingSrc, /<span>招呼设置<\/span>/);
    assert.match(greetingSrc, /<span>招呼记录<\/span>/);
    assert.match(greetingSrc, /runGreetingRecords/);

    const replySrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'ReplyTab.tsx'),
      'utf8',
    );
    assert.match(replySrc, /<span>回复设置<\/span>/);
    assert.match(replySrc, /<span>回复记录<\/span>/);
    assert.match(replySrc, /replyRecordsList/);
    assert.match(replySrc, /channel=external/);
  });

  it('wires the top floating HUD bar window across main.tsx, HudBarApp.tsx, and tauri.conf.json', () => {
    const mainSrc = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'main.tsx'), 'utf8');
    assert.match(mainSrc, /view.*===.*'hud'/);
    assert.match(mainSrc, /HudBarApp/);

    const hudSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'HudBarApp.tsx'),
      'utf8',
    );
    assert.match(hudSrc, /restoreFromHud/);
    assert.match(hudSrc, /切回主屏/);
    assert.match(hudSrc, /召回主屏处理/);

    const conf = JSON.parse(
      fs.readFileSync(path.join(DESKTOP_ROOT, 'src-tauri', 'tauri.conf.json'), 'utf8'),
    );
    assert.equal(conf.version, '0.0.1-beta.11');
    const hudWin = conf.app.windows.find((w: { label?: string }) => w.label === 'hud_bar');
    assert.ok(hudWin, 'tauri.conf.json must define hud_bar window');
    assert.equal(hudWin.alwaysOnTop, true);
    assert.equal(hudWin.skipTaskbar, true);
    assert.equal(hudWin.decorations, false);
    assert.equal(hudWin.url, 'index.html?view=hud');
  });
});
