import type { GreetingRecordItem, SentReplyRecordItem } from '../types/ipc';

const MASKED_NAME_RE = /[*＊•…]|\.\.\.$/;

export interface GreetingRecordView {
  displayName: string;
  maskedSource: boolean;
  missingNameHint: boolean;
  chatLinkLabel: string;
}

export function greetingRecordView(
  item: Pick<
    GreetingRecordItem,
    'candidate_name' | 'candidate_alias' | 'candidate_name_state' | 'chat_link_state'
  >,
): GreetingRecordView {
  const rawName = typeof item.candidate_name === 'string' ? item.candidate_name.trim() : '';
  const hasName = rawName.length > 0;
  const state =
    item.candidate_name_state ||
    (hasName ? (MASKED_NAME_RE.test(rawName) ? 'source_masked' : 'source_full') : 'missing');
  return {
    displayName: state === 'source_full' && hasName ? rawName : '候选人',
    maskedSource: state === 'source_masked',
    missingNameHint: state === 'missing',
    chatLinkLabel: item.chat_link_state === 'linked' ? '已关联聊天记录' : '未关联聊天记录',
  };
}

export interface ReplyRecordView {
  displayName: string;
  maskedSource: boolean;
  legacyMissing: boolean;
  timeText: string;
}

export function replyRecordView(
  rec: Pick<
    SentReplyRecordItem,
    'candidate_name' | 'candidate_alias' | 'source_name_masked' | 'conversation_key' | 'sent_at' | 'timestamp'
  >,
): ReplyRecordView {
  const rawName = typeof rec.candidate_name === 'string' ? rec.candidate_name.trim() : '';
  const hasName = rawName.length > 0;
  const maskedSource =
    rec.source_name_masked === true || (hasName && MASKED_NAME_RE.test(rawName));
  return {
    displayName: hasName && !maskedSource ? rawName : '候选人',
    maskedSource,
    legacyMissing: !hasName || !rec.conversation_key,
    timeText: (typeof rec.sent_at === 'string' && rec.sent_at.trim()) || rec.timestamp,
  };
}
