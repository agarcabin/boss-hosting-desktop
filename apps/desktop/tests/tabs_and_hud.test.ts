import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { applyMonthlyReceipt, refreshedJobCheck, checkItemComplete } from '../src/lib/selfCheckQueue.ts';

it('applies late receipts only to the matching finished check', () => {
  const row = { id: 'monthly_data', status: 'passed', monthly_outcome: 'queued' };
  const prior = { running: false, ok: true, check_id: 'one', items: [row] };
  const done = { ...prior, items: [{ ...row, monthly_outcome: 'complete' }] };
  assert.equal(applyMonthlyReceipt(prior, done)?.complete, true);
  assert.equal(applyMonthlyReceipt(prior, { ...done, check_id: 'other' }), null);
  assert.equal(applyMonthlyReceipt(done, done), null);
  assert.equal(applyMonthlyReceipt(prior, { ...prior, items: [{ ...row, monthly_outcome: 'partial' }] })?.complete, false);
});

it('refresh replaces the job error alone and preserves pending scope and monthly checks', () => {
  const job = { id: 'boss_published_jobs', status: 'failed', detail: 'timeout' };
  const month = { id: 'monthly_data', status: 'passed', monthly_outcome: 'skipped' };
  const prior = { running: false, ok: false, items: [job, month] };
  const res = { ok: true, jobs: [{}, {}, {}], total_count: 3 };
  const next = refreshedJobCheck(prior, res);
  assert.ok(checkItemComplete(next.items[0]));
  assert.equal(next.items[1], month);
  assert.equal(next.complete, false);
  for (const extra of [{ partial: true }, { scope_unverified: true }, { paging: { expected_rows: 4 } }])
    assert.ok(!checkItemComplete(refreshedJobCheck(prior, { ...res, ...extra }).items[0]));
  assert.equal(refreshedJobCheck(prior, { ...res, ok: false }), null);
  assert.equal(refreshedJobCheck({ ...prior, running: true }, res), null);
});

it('passes 12 platform-owned jobs without a BOSS name or footer', () => {
  const prior = { running: false, ok: true, items: [
    { id: 'boss_published_jobs', status: 'passed', scope_unverified: true, jobs_partial: true },
  ] };
  const result = { ok: true, jobs: Array.from({ length: 12 }, () => ({})), total_count: 12,
    platform_scoped: true, partial: true, paging: { complete: false } };
  const next = refreshedJobCheck(prior, result);
  assert.equal(next.items[0].detail, '已读取 12 个本机岗位');
  assert.equal(next.complete, true);
  const missing = refreshedJobCheck(prior, { ...result, jobs_missing: true, paging: { expected_rows: 15 } });
  assert.equal(missing.items[0].scope_unverified, false);
  assert.equal(missing.items[0].jobs_partial, true);
});

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

describe('0.0.1-beta.3 four-tab layout and top floating HUD bar contract', () => {
  it('uses one automatic download action in all three update surfaces', () => {
    for (const file of ['UpdateWindow', 'HostingTab', 'SettingsTab']) {
      const source = fs.readFileSync(path.join(DESKTOP_ROOT, 'src/components', file + '.tsx'), 'utf8');
      assert.doesNotMatch(source, /备用下载|alternate_download_available|useAlternate/);
      assert.equal(source.match(/ipc\.updaterDownload\(/g)?.length, 1);
      assert.equal(source.match(/onClick=\{\(\) => void (?:proceed|handleDownloadUpdate)\(\)\}/g)?.length, 1);
    }
  });

  it('defaults the scheduling card to the loaded switch while preserving manual expansion', () => {
    const tab = fs.readFileSync(path.join(DESKTOP_ROOT, 'src/components/HostingTab.tsx'), 'utf8');
    assert.match(tab, /const \[scheduleOpen, setScheduleOpen\] = useState<boolean \| undefined>\(undefined\)/);
    assert.match(tab, /open=\{scheduleOpen \?\? scheduleEnabled\} onToggle=\{setScheduleOpen\}/);
  });

  it('places the confirmed greeting interval after resume time on the HUD', () => {
    const hud = fs.readFileSync(path.join(DESKTOP_ROOT, 'src/components/HudBarApp.tsx'), 'utf-8');
    assert.match(hud, /简历均耗.*招呼均耗.*health\?\.greeting_average == null.*回复成功率/s);
  });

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
    assert.match(replySrc, /仅检索公开知识库/);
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
    assert.equal(conf.version, '1.6.127');
    const hudWin = conf.app.windows.find((w: { label?: string }) => w.label === 'hud_bar');
    assert.ok(hudWin, 'tauri.conf.json must define hud_bar window');
    assert.equal(hudWin.alwaysOnTop, true);
    assert.equal(hudWin.skipTaskbar, true);
    assert.equal(hudWin.decorations, false);
    assert.equal(hudWin.url, 'index.html?view=hud');
  });

  it('wires HUD auto-collapse top-edge strip, 3-color status tones, and reply source/exchanged info labels', () => {
    const hudSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'HudBarApp.tsx'),
      'utf8',
    );
    assert.match(hudSrc, /resolveHudStatus/);
    assert.match(hudSrc, /hudBarPointerEnter/);
    assert.match(hudSrc, /hudBarPointerLeave/);
    assert.match(hudSrc, /hudBarAlertPeek/);
    assert.match(hudSrc, /hud-strip__status--/);

    const replySrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'ReplyTab.tsx'),
      'utf8',
    );
    assert.match(replySrc, /已交换信息：/);
    assert.match(replySrc, /暂无/);
    assert.match(replySrc, /formatReplySource/);
    assert.doesNotMatch(replySrc, /自动\s*RAG/);

    const metaSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'lib', 'recordMeta.ts'),
      'utf8',
    );
    assert.match(metaSrc, /托管回复/);
    assert.match(metaSrc, /人工回复/);
    assert.match(metaSrc, /resolveExchangedInfo/);
  });
});

it('keeps tutorial reset directly below feedback in the same settings card', () => {
  const settings = fs.readFileSync(path.join(DESKTOP_ROOT, 'src/components/SettingsTab.tsx'), 'utf8');
  const feedback = settings.split('提交异常反馈')[1].split('</CollapsibleCard>')[0];
  assert.match(feedback, /<\/button>\s*\{onResetTour && \(\s*<button[^>]+onClick=\{onResetTour\}[^>]*>[^]*?重置新手教程/);
  assert.equal(settings.split('重置新手教程').length, 2);
});

it('keeps the existing account completion key and tours the six live hosting controls', () => {
  const read = (file: string) => fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'components', file), 'utf8');
  const tour = read('HostingTour.tsx');
  const tab = read('HostingTab.tsx');
  assert.deepEqual([...tour.matchAll(/id: '[a-z]+', title: '([^']+)'/g)].map(m => m[1]),
    ['启动自检', '托管配置', '岗位设置', '开始托管', '进度看板', '托管控制']);
  assert.ok(tour.includes("'boss.hosting.onboarding.v1.' + id"));
  assert.ok(tour.includes("localStorage.getItem(key) === 'done'"));
  assert.ok(tour.includes('localStorage.removeItem(tourKey(id))'));
  assert.ok(tour.includes('onStep(null)'));
  assert.ok(tour.includes('.boss-mapping-card .card-body-toolbar'));
  assert.ok(tab.includes("tourStep === 'metrics' || dashboardOpen"));
  assert.ok(read('BossJobMappingPanel.tsx').includes("tourStep === 'jobs'"));
  assert.doesNotMatch(tour, /\.click\(|startMapping|handleOfflineStart/);
});
