import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { buildPlatformHomeUrl } from '../src/lib/authLinks.ts';
import { formatRecordReason } from '../src/lib/recordReasons.ts';
import { createRecordPoll } from '../src/lib/recordPolling.ts';

const source = (name: string) => readFileSync(new URL('../src/' + name, import.meta.url), 'utf8');

test('keeps a slow same-scope read and shows its empty result', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const response = Promise.withResolvers<string[]>();
  const rows: string[][] = [];
  let calls = 0;
  const poll = createRecordPoll(() => {
    calls++;
    return response.promise;
  }, () => {}, (items) => rows.push(items), assert.fail, 5000);
  const firstRead = poll.refresh();
  for (let index = 0; index < 3; index++) {
    t.mock.timers.tick(5000);
    await poll.refresh();
  }
  t.mock.timers.tick(2000);
  assert.equal(calls, 1);
  response.resolve([]);
  await firstRead;
  assert.deepEqual(rows, [[]]);
  t.mock.timers.tick(5000);
  assert.equal(calls, 2);
  poll.stop();
});

test('ignores an older query that returns after switching scope or account', async () => {
  const old = Promise.withResolvers<string[]>();
  const shown: string[][] = [];
  const previous = createRecordPoll(() => old.promise, () => {}, (rows) => shown.push(rows), assert.fail, null);
  const pending = previous.refresh();
  previous.stop();
  const current = createRecordPoll(async () => ['current'], () => {}, (rows) => shown.push(rows), assert.fail, null);
  await current.refresh();
  old.resolve(['stale']);
  await pending;
  assert.deepEqual(shown, [['current']]);
});

test('leaves an error visible until a manual retry completes', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const states: string[] = [];
  let attempts = 0;
  const poll = createRecordPoll(async () => {
    if (++attempts === 1) throw new Error('fixture_timeout');
    return [];
  }, () => states.push('loading'), () => states.push('empty'), () => states.push('error'), 5000);
  await poll.refresh();
  t.mock.timers.tick(15000);
  assert.deepEqual(states, ['loading', 'error']);
  await poll.refresh();
  assert.deepEqual(states, ['loading', 'error', 'loading', 'empty']);
  poll.stop();
});

test('does not let a late cumulative timeout replace a fresh empty result after switching', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const states: string[] = [];
  const late = Promise.withResolvers<string[]>();
  const fresh = Promise.withResolvers<string[]>();
  const previous = createRecordPoll(() => late.promise, () => {}, assert.fail, assert.fail, null);
  const pending = previous.refresh();
  previous.stop();

  const current = createRecordPoll(
    () => fresh.promise,
    () => states.push('loading'),
    (rows) => { assert.deepEqual(rows, []); states.push('empty'); },
    () => states.push('error'),
    null,
  );
  const retry = current.refresh();
  setTimeout(() => fresh.resolve([]), 5430);
  t.mock.timers.tick(5429);
  assert.deepEqual(states, ['loading']);
  t.mock.timers.tick(1);
  await retry;
  late.reject(new Error('fixture_timeout'));
  await pending;
  assert.deepEqual(states, ['loading', 'empty']);
  current.stop();
});

test('opens the applied platform root without credentials or query parameters', () => {
  assert.equal(
    buildPlatformHomeUrl(' https://example.test/platform?tab=register#form '),
    'https://example.test/platform/',
  );
  assert.equal(
    buildPlatformHomeUrl('https://user@example.test/platform', 'http://127.0.0.1/platform/'),
    'http://127.0.0.1/platform/',
  );
  assert.equal(buildPlatformHomeUrl('javascript:void(0)'), buildPlatformHomeUrl());
});

test('translates reason codes and preserves Chinese business context', () => {
  assert.equal(formatRecordReason('cloud_generate_failed:internal detail', '待人工处理'), '云端生成回复失败');
  assert.equal(formatRecordReason('发送回执待人工核对（send_failed）', '待人工处理'), '发送回执待人工核对（回复发送失败）');
  assert.equal(formatRecordReason('岗位未绑定云端映射', '待人工处理'), '岗位未绑定云端映射');
  assert.equal(formatRecordReason('new_reason_code', '待人工处理'), '待人工处理');
});

test('defaults both tabs to records, with filtering, scope and expandable details', () => {
  const app = source('App.tsx');
  const greeting = source('components/GreetingTab.tsx');
  const reply = source('components/ReplyTab.tsx');
  assert.match(app, /useState<GreetingSubTab>\('records'\)/);
  assert.match(greeting, /initialSubTab = 'records'/);
  assert.match(reply, /useState<ReplySubTab>\('records'\)/);
  for (const page of [greeting, reply]) {
    assert.match(page, /<RecordScopeTabs/);
    assert.match(page, /aria-pressed=/);
    assert.match(page, /<details className="record-details">/);
  }
});

test('puts the signed-in account strip and collapsed diagnostics in settings', () => {
  const app = source('App.tsx');
  const settings = source('components/SettingsTab.tsx');
  assert.doesNotMatch(app, /<PlatformStatusBar/);
  assert.match(settings, /<PlatformStatusBar/);
  assert.match(settings, /ipc\.openExternalUrl\(buildPlatformHomeUrl\(platformStatus\.base_url/);
  assert.match(settings, /<details className="card settings-diagnostics">/);
  assert.doesNotMatch(source('components/HostingTab.tsx'), /className="log-stream"/);
  assert.doesNotMatch(source('components/ReplyTab.tsx'), /className="log-stream/);
});

test('invalidates hosting names and record views when the native account scope changes', () => {
  const app = source('App.tsx');
  const hosting = source('components/HostingTab.tsx');
  assert.match(app, /ipc\.recordsAccount\(\)/);
  assert.match(app, /ipc\.replyTakeoversList\(account\)/);
  assert.match(app, /takeoverCount: rows\.length/);
  assert.match(source('components/ReplyTab.tsx'), /const effectiveTakeovers = records\?\.takeovers \?\? \[\]/);
  assert.match(app, /const recordsAccount = JSON\.stringify\(\[recordsPlatform, recordsNative\]\)/);
  assert.match(app, /<GreetingTab\s+key=\{recordsAccount\}/);
  assert.match(app, /<ReplyTab\s+key=\{recordsAccount\}/);
  assert.match(hosting, /recordsAccount === runStatus\.records_account/);
  assert.match(hosting, /const outcomeScope = JSON\.stringify\(\[outcomeAccount, recordsAccount, runStatus\.run_id, outcomeIds\]\)/);
  assert.match(hosting, /outcomeNames\?\.scope === outcomeScope/);
  assert.match(hosting, /outcomeNames\.rows === recentOutcomes/);
});
