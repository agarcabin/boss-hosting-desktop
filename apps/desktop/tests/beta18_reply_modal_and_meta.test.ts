import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';

import { replyRecordView } from '../src/lib/recordMeta.ts';
import type { SentReplyRecordItem } from '../src/types/ipc.ts';

describe('0.3.1-beta.18 reply conversation modal, mislabeling fix & HR UI contracts', () => {
  it('never flags composite-identity or timestamped named reply records as legacyMissing', () => {
    const compositeRec: SentReplyRecordItem = {
      id: 'reply-composite-1',
      timestamp: '2026-12-20 00:55:23',
      sent_at: '2026-12-20T00:55:23+08:00',
      candidate_alias: '候选人甲',
      candidate_name: '候选人甲',
      conversation_key: null,
      conversation_id: 'composite:cand-a:job-1',
      job_title: '合成装配普工',
      question_summary: '请问上班时间？',
      reply_text: '您好，两班倒，欢迎了解。',
      knowledge_track: '公开轨 (external)',
      wechat_exchanged: true,
    };
    const v1 = replyRecordView(compositeRec);
    assert.equal(v1.displayName, '候选人甲');
    assert.equal(v1.legacyMissing, false);

    // Pre-beta.18 record with candidate_name and sent_at (before conversation_id was saved)
    const preBeta18Rec: SentReplyRecordItem = {
      id: 'reply-pre-18',
      timestamp: '2026-12-20 00:55:02',
      sent_at: '2026-12-20T00:55:02+08:00',
      candidate_alias: '候选人乙',
      candidate_name: '候选人乙',
      conversation_key: null,
      conversation_id: null,
      job_title: '合成操作普工',
      question_summary: '请问待遇如何？',
      reply_text: '您好，综合薪资 8K 左右。',
      knowledge_track: '公开轨 (external)',
    };
    const v2 = replyRecordView(preBeta18Rec);
    assert.equal(v2.displayName, '候选人乙');
    assert.equal(v2.legacyMissing, false);

    // Genuinely incomplete legacy record without name or conversation identity
    const genuinelyIncomplete: SentReplyRecordItem = {
      id: 'reply-old-empty',
      timestamp: '2026-12-10 09:00:00',
      candidate_alias: '',
      job_title: '合成岗位',
      question_summary: '旧问题',
      reply_text: '旧回答',
      knowledge_track: '公开轨 (external)',
    };
    const v3 = replyRecordView(genuinelyIncomplete);
    assert.equal(v3.displayName, '姓名未获取');
    assert.equal(v3.legacyMissing, true);
  });

  it('wires ReplyTab -> ReplyConversationModal -> ResumeScreenshotModal with WeChat bubbles and clean HR copy', () => {
    const root = process.cwd();
    const replySrc = readFileSync(resolve(root, 'src/components/ReplyTab.tsx'), 'utf-8');
    const modalSrc = readFileSync(resolve(root, 'src/components/ReplyConversationModal.tsx'), 'utf-8');
    const cssSrc = readFileSync(resolve(root, 'src/styles/app.css'), 'utf-8');
    const ipcSrc = readFileSync(resolve(root, 'src/lib/ipc.ts'), 'utf-8');

    const dashboard = readFileSync(resolve(root, 'src/components/DashboardDetails.tsx'), 'utf-8');
    assert.match(dashboard, /data\.sent_records\.map[\s\S]+buildSentReplyConversation\(r, account\)/);
    assert.match(dashboard, /<ReplyConversationModal target=\{row\.conversation\}/);
    assert.ok(replySrc.includes('setSelectedConversation(buildSentReplyConversation(rec, recordsAccount))'));

    // ReplyTab opens ReplyConversationModal from both sent replies and pending takeovers
    assert.ok(replySrc.includes('ReplyConversationModal'));
    assert.ok(replySrc.includes('openSentReplyConversation'));
    assert.ok(replySrc.includes('openTakeoverConversation'));
    assert.ok(replySrc.includes('查看聊天记录'));
    assert.ok(replySrc.includes('onOpenResume={(rec) => setSelectedGreetRecord(rec)}'));
    assert.ok(!replySrc.includes('历史记录未含完整姓名/会话标识'));

    // ReplyConversationModal renders WeChat bubbles, hosting/manual labels & resume screenshot button
    assert.ok(modalSrc.includes('chat-bubble--candidate'));
    assert.ok(modalSrc.includes('chat-bubble--recruiter'));
    assert.ok(modalSrc.includes('查看简历截图'));
    assert.ok(modalSrc.includes('formatReplySource'));
    assert.ok(modalSrc.includes('ipc.replyConversationDetail'));

    // IPC client exposes replyConversationDetail -> reply.conversation.detail
    assert.ok(ipcSrc.includes("rpcCall<ReplyConversationDetailResult>('reply.conversation.detail'"));

    // Zero transition: all in CSS
    assert.ok(!/transition\s*:\s*all\b/i.test(cssSrc));
  });
});
