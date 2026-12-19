import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';

import { greetingRecordView, replyRecordView } from '../src/lib/recordMeta.ts';
import { formatGreetingRecordsSummary } from '../src/lib/logTools.ts';
import type { GreetingRecordItem, SentReplyRecordItem } from '../src/types/ipc.ts';

describe('item 92 desktop record metadata display contracts', () => {
  it('preserves exact BOSS candidate names without masking and flags legacy-missing hints for reply records', () => {
    const full: SentReplyRecordItem = {
      id: 'r-new',
      timestamp: '2026-12-15 10:00:00',
      sent_at: '2026-12-15 10:00:00',
      candidate_alias: '示**',
      candidate_name: '示例甲',
      source_name_masked: false,
      conversation_key: 'conv-key-sample',
      candidate_uid: 'uid-sample',
      job_title: '合成岗位',
      question_summary: '问题样本',
      reply_text: '回答样本',
      knowledge_track: '公开轨 (external)',
    };
    const fullView = replyRecordView(full);
    assert.equal(fullView.displayName, '示例甲');
    assert.equal(fullView.maskedSource, false);
    assert.equal(fullView.legacyMissing, false);
    assert.equal(fullView.timeText, '2026-12-15 10:00:00');

    const bossNativeStar = replyRecordView({
      ...full,
      candidate_name: '张*',
      source_name_masked: true,
    });
    assert.equal(bossNativeStar.displayName, '张*');
    assert.equal(bossNativeStar.maskedSource, false);

    // Composite-identity BOSS Electron records (without native conversation_key) must NOT be flagged legacyMissing
    const compositeNew = replyRecordView({
      id: 'r-composite',
      timestamp: '2026-12-20 00:55:23',
      sent_at: '2026-12-20T00:55:23+08:00',
      candidate_alias: 'xiix',
      candidate_name: 'xiix',
      conversation_key: null,
      conversation_id: 'composite-xiix-job1',
      job_title: '24 元/小时+年底结清+装配普工',
      question_summary: '请问怎么上班',
      reply_text: '您好，这边为您介绍',
      knowledge_track: '公开轨 (external)',
    });
    assert.equal(compositeNew.displayName, 'xiix');
    assert.equal(compositeNew.legacyMissing, false);

    const legacy: SentReplyRecordItem = {
      id: 'r-old',
      timestamp: '2026-12-14 09:30:00',
      candidate_alias: '',
      job_title: '合成岗位',
      question_summary: '历史问题',
      reply_text: '历史回答',
      knowledge_track: '公开轨 (external)',
    };
    const legacyView = replyRecordView(legacy);
    assert.equal(legacyView.displayName, '姓名未获取');
    assert.equal(legacyView.legacyMissing, true);
    assert.equal(legacyView.timeText, '2026-12-14 09:30:00');
  });

  it('shows exact greeting names including BOSS native star names without 来源已脱敏', () => {
    const missing: Pick<
      GreetingRecordItem,
      'candidate_name' | 'candidate_alias' | 'candidate_name_state' | 'chat_link_state'
    > = {
      candidate_name: '',
      candidate_alias: '',
      candidate_name_state: 'missing',
      chat_link_state: 'unlinked',
    };
    const missingView = greetingRecordView(missing);
    assert.equal(missingView.displayName, '姓名未获取');
    assert.equal(missingView.maskedSource, false);
    assert.equal(missingView.missingNameHint, true);
    assert.equal(missingView.chatLinkLabel, '未关联聊天记录');

    const starNameView = greetingRecordView({
      candidate_name: '乙*',
      candidate_alias: '乙*',
      candidate_name_state: 'source_masked',
      chat_link_state: 'unlinked',
    });
    assert.equal(starNameView.displayName, '乙*');
    assert.equal(starNameView.maskedSource, false);
    assert.equal(starNameView.missingNameHint, false);

    const linkedView = greetingRecordView({
      candidate_name: '示例甲',
      candidate_alias: '示例甲',
      candidate_name_state: 'source_full',
      chat_link_state: 'linked',
    });
    assert.equal(linkedView.displayName, '示例甲');
    assert.equal(linkedView.chatLinkLabel, '已关联聊天记录');
  });

  it('keeps exact BOSS names in copy summary without artificial masking', () => {
    const item: GreetingRecordItem = {
      id: 'g1',
      run_id: 'run1',
      timestamp: '2026-12-15T09:00:00+08:00',
      candidate_display_name: '示例甲',
      candidate_name: '示例甲',
      candidate_name_state: 'source_full',
      chat_link_state: 'unlinked',
      candidate_alias: '示**',
      job_title: '合成岗位',
      decision: 'sent',
      score: 80,
      hits: [],
      negative_hits: [],
      reason_code: 'hr_job_eligible',
      reason_zh: '合成原因',
      duration_seconds: 1.2,
      ai_decision: '',
    };
    const summary = formatGreetingRecordsSummary([item], '全部历史');
    assert.ok(summary.includes('示例甲'));
    assert.ok(!summary.includes('示**'));
  });

  it('wires metadata fields into ReplyTab, GreetingTab and shared types without 来源已脱敏', () => {
    const desktopRoot = process.cwd();
    const replySrc = readFileSync(resolve(desktopRoot, 'src/components/ReplyTab.tsx'), 'utf-8');
    const greetingSrc = readFileSync(resolve(desktopRoot, 'src/components/GreetingTab.tsx'), 'utf-8');
    const metaSrc = readFileSync(resolve(desktopRoot, 'src/lib/recordMeta.ts'), 'utf-8');
    const typesSrc = readFileSync(resolve(desktopRoot, 'src/types/ipc.ts'), 'utf-8');
    assert.ok(replySrc.includes('replyRecordView'));
    assert.ok(!replySrc.includes('历史记录未含完整姓名/会话标识'));
    assert.ok(replySrc.includes('早期记录信息较少'));
    assert.ok(!replySrc.includes('来源已脱敏'));
    assert.ok(greetingSrc.includes('greetingRecordView'));
    assert.ok(greetingSrc.includes('view.chatLinkLabel'));
    assert.ok(!greetingSrc.includes('来源已脱敏'));
    assert.ok(metaSrc.includes('未关联聊天记录'));
    assert.ok(metaSrc.includes('已关联聊天记录'));
    assert.ok(!metaSrc.includes('MASKED_NAME_RE'));
    assert.ok(typesSrc.includes('candidate_name_state'));
    assert.ok(typesSrc.includes('chat_link_state'));
    assert.ok(typesSrc.includes('conversation_key'));
    assert.ok(typesSrc.includes('sent_at'));
  });
});
