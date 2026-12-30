import assert from 'node:assert/strict';
import { it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { ipc, normalizeRunStatus } from '../src/lib/ipc.ts';

it('keeps the dashboard backlog when notifications are muted', async () => {
  const status = normalizeRunStatus({ stats: { pending_takeover: 3, pending_takeover_unread: 0 },
    metrics_by_scope: { session: { pending_takeover: 3, pending_takeover_unread: 0 } } } as any, await ipc.runStatus());
  assert.equal(status.stats.pending_takeover, 3);
  assert.equal(status.stats.pending_takeover_unread, 0);
  assert.equal(status.metrics_by_scope?.session.pending_takeover_unread, 0);
});

it('offers scoped recovery actions, never treats a skip token as a conversation', async () => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom', logLevel: 'error' });
  try {
    const { ReplyIssueActions, takeoverConversation } = await vite.ssrLoadModule('/src/components/ReplyIssueActions.tsx');
    const item = { id: 'x', token: 'ticket', issue_kind: 'job_not_mapped', muted: true,
      job_title: '测试岗位', conversation_id: 'handoff-skip-111', candidate_name: '同名' };
    assert.equal(takeoverConversation(item, 'one'), undefined);
    assert.equal(takeoverConversation({ ...item, conversation_key: 'chat:12' }, ''), undefined);
    assert.deepEqual(takeoverConversation({ ...item, conversation_key: 'chat:12' }, 'one').request,
      { records_account: 'one', conversation_key: 'chat:12' });
    const base = { account: 'one', onConfigureMapping() {}, onRefresh() {}, onNotify() {} };
    const html = renderToStaticMarkup(createElement(ReplyIssueActions, { ...base, item }));
    assert.match(html, /已静音.*配置岗位.*标记已处理/s);
    const receipt = { token: 'abc', segments: 3, confirmed: 1, submitted: 2, preview: '等待确认', can_verify: true };
    const proof = renderToStaticMarkup(createElement(ReplyIssueActions, { ...base, receipt }));
    assert.match(proof, /已确认 1 段.*第 2 段待核对.*等待确认.*后续 1 段未发送.*重新核验.*确认已发送.*确认未发送/s);
    assert.doesNotMatch(proof, /标记已处理/);
    const locked = renderToStaticMarkup(createElement(ReplyIssueActions, { ...base, item: { ...item,
      issue_kind: 'reply_receipt_unconfirmed', receipt_token: 'abc' } }));
    assert.doesNotMatch(locked, /标记已处理|确认已发送/);
  } finally { await vite.close(); }
});
