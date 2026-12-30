import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createFeedbackSender, feedbackError } from '../src/lib/logFeedback.ts';

const receipt = { ok: true, delivered: true, queued: false, filename: 'log.txt', line_count: 8 };

test('log feedback trims input, rejects invalid drafts and never uploads arbitrary paths', async () => {
  const sent: unknown[] = [];
  const send = createFeedbackSender(async data => { sent.push(data); return receipt; });
  for (const [a, m] of [[' ', '内容'], ['测试', '  '], ['x'.repeat(81), '内容'], ['测试', 'x'.repeat(1001)]]) {
    await assert.rejects(send(a, m));
  }
  assert.equal(sent.length, 0);
  assert.match((await send(' 测试账号 ', ' 消息未显示 '))!, /已送达/);
  const draft = sent[0] as Record<string, string>;
  assert.deepEqual(Object.keys(draft).sort(), ['account', 'message', 'request_id']);
  assert.equal(draft.account, '测试账号');
  assert.equal(draft.message, '消息未显示');
  assert.match(draft.request_id, /^[a-f\d]{8}(-[a-f\d]{4})-4[a-f\d]{3}-[89ab][a-f\d]{3}-[a-f\d]{12}$/i);
});

test('a failed delivery can be retried with the same ID, only while the draft matches', async () => {
  const ids: string[] = [];
  const send = createFeedbackSender(async data => {
    ids.push(data.request_id);
    if (ids.length < 3) throw new Error('请求超时');
    return { ...receipt, delivered: false, queued: true };
  });
  await assert.rejects(send('账号', '问题'), /请求超时/);
  await assert.rejects(send('账号', '问题 '), /请求超时/);
  const queued = await send('账号', '补充问题');
  assert.match(queued!, /等待小八投递/);
  assert.doesNotMatch(queued!, /已送达/);
  assert.equal(ids[0], ids[1]);
  assert.notEqual(ids[1], ids[2]);
  await send('账号', '补充问题');
  assert.notEqual(ids[2], ids[3]);
});

test('double submit makes only one request; unknown acknowledgement is not success', async () => {
  let calls = 0;
  const { promise, resolve } = Promise.withResolvers<typeof receipt>();
  const send = createFeedbackSender(() => { calls++; return promise; });
  const first = send('账号', '反馈');
  assert.equal(await send('账号', '反馈'), undefined);
  assert.equal(calls, 1);
  resolve({ ...receipt, delivered: false, queued: false });
  await assert.rejects(first, /重试/);
  assert.equal(feedbackError('服务暂不可用'), '服务暂不可用');
  assert.match(feedbackError(null), /重试/);
});

test('feedback button belongs to runtime logs and uses platform credentials as the default account', () => {
  const src = (file: string) => readFileSync(new URL('../src/' + file, import.meta.url), 'utf-8');
  const settings = src('components/SettingsTab.tsx');
  assert.match(src('components/RunningLogs.tsx'), /className="log-stream"/);
  assert.match(settings, /<RunningLogs[\s\S]*<LogFeedback[\s\S]*username=\{platformStatus\.user\?\.username/);
  const form = src('components/LogFeedback.tsx');
  assert.match(form, /一键反馈/);
  assert.match(form, /<FocusSafeInput[\s\S]*<FocusSafeTextarea[\s\S]*请填写发现的 bug 内容/);
  assert.match(form, /脱敏运行日志（TXT）/);
  assert.match(src('lib/ipc.ts'), /case 'logs\.feedback':\s*throw new Error\('预览模式无法发送反馈/);
});
