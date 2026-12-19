import type { GreetingRecordItem, SentReplyRecordItem, TakeoverItem } from '../types/ipc';

const MISSING_NAME_PLACEHOLDER = '姓名未获取';
const NUMERIC_EPOCH_RE = /^\d+(?:\.\d+)?$/;

export function resolveExactCandidateName(
  ...candidates: Array<string | null | undefined>
): string {
  for (const raw of candidates) {
    if (typeof raw !== 'string') continue;
    const trimmed = raw.trim();
    if (trimmed && trimmed !== MISSING_NAME_PLACEHOLDER) {
      return trimmed;
    }
  }
  return '';
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function formatDateLocal(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/**
 * Format raw Unix epoch seconds/milliseconds (e.g. `1797577006.4067767`) or ISO timestamps
 * into a clean readable string (`YYYY-MM-DD HH:mm:ss`). Pre-formatted strings are preserved.
 */
export function formatDisplayTimestamp(
  raw?: string | number | null,
  fallbackIso?: string | null,
  fallbackEpochSec?: number | null,
): string {
  const tryFormatValue = (val: string | number | null | undefined): string => {
    if (val === null || val === undefined) return '';
    if (typeof val === 'number' && Number.isFinite(val) && val > 0) {
      const ms = val > 1e11 ? val : val * 1000;
      const d = new Date(ms);
      return Number.isNaN(d.getTime()) ? '' : formatDateLocal(d);
    }
    const text = String(val).trim();
    if (!text) return '';
    if (NUMERIC_EPOCH_RE.test(text)) {
      const num = Number(text);
      if (Number.isFinite(num) && num > 0) {
        const ms = num > 1e11 ? num : num * 1000;
        const d = new Date(ms);
        if (!Number.isNaN(d.getTime())) {
          return formatDateLocal(d);
        }
      }
      return '';
    }
    // Already clean formatted string like "2026-12-18 15:00:00"
    if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?$/.test(text)) {
      return text.replace('T', ' ');
    }
    // ISO string with timezone offset / Z
    if (/^\d{4}-\d{2}-\d{2}T/.test(text)) {
      const d = new Date(text);
      if (!Number.isNaN(d.getTime())) {
        return formatDateLocal(d);
      }
    }
    return text;
  };

  return (
    tryFormatValue(raw) ||
    tryFormatValue(fallbackIso) ||
    tryFormatValue(fallbackEpochSec) ||
    ''
  );
}

export function formatTakeoverTimestamp(
  item: Pick<TakeoverItem, 'created_at' | 'created_at_iso' | 'updated_at_ts'>,
): string {
  return formatDisplayTimestamp(item.created_at, item.created_at_iso, item.updated_at_ts);
}

export interface GreetingRecordView {
  displayName: string;
  maskedSource: boolean;
  missingNameHint: boolean;
  chatLinkLabel: string;
}

export function greetingRecordView(
  item: Pick<
    GreetingRecordItem,
    | 'candidate_display_name'
    | 'candidate_name'
    | 'candidate_alias'
    | 'candidate_name_state'
    | 'chat_link_state'
  >,
): GreetingRecordView {
  const exactName = resolveExactCandidateName(
    item.candidate_display_name,
    item.candidate_name,
    item.candidate_alias,
  );
  const hasName = exactName.length > 0;
  return {
    displayName: hasName ? exactName : MISSING_NAME_PLACEHOLDER,
    maskedSource: false,
    missingNameHint: !hasName,
    chatLinkLabel: item.chat_link_state === 'linked' ? '已关联聊天记录' : '未关联聊天记录',
  };
}

export interface ReplySourceMeta {
  kind: 'hosting' | 'manual';
  label: '托管回复' | '人工回复';
  pillClass: string;
}

/**
 * Normalize backend reply source values to unified Chinese labels:
 * - `auto_rag` / `auto_followup` / `自动 RAG` / `fallback` / `greeting` / default -> `托管回复`
 * - `manual` / `manual_takeover` / `人工接管` / `人工回复` -> `人工回复`
 */
export function formatReplySource(raw?: string | null): ReplySourceMeta {
  const norm = String(raw ?? '').trim().toLowerCase();
  if (
    norm === 'manual' ||
    norm === 'manual_takeover' ||
    norm === 'human' ||
    norm === 'human_reply' ||
    norm === 'takeover' ||
    norm === '人工接管' ||
    norm === '人工回复' ||
    norm === '人工'
  ) {
    return {
      kind: 'manual',
      label: '人工回复',
      pillClass: 'reply-source-pill--manual',
    };
  }
  return {
    kind: 'hosting',
    label: '托管回复',
    pillClass: 'reply-source-pill--hosting',
  };
}

export interface ExchangedInfoFields {
  exchanged_wechat?: string | boolean | null;
  exchanged_phone?: string | boolean | null;
  exchanged_resume?: string | boolean | null;
  wechat_exchanged?: boolean | null;
  phone_exchanged?: boolean | null;
  resume_exchanged?: boolean | null;
  wechat_id?: string | null;
  phone?: string | null;
  resume_name?: string | null;
}

export interface ExchangedInfoItem {
  kind: 'wechat' | 'phone' | 'resume';
  label: string;
  value: string | null;
  hasValue: boolean;
}

export interface ExchangedInfoView {
  hasWechat: boolean;
  hasPhone: boolean;
  hasResume: boolean;
  items: ExchangedInfoItem[];
  summaryText: string;
  isEmpty: boolean;
}

function normalizeExchangeValue(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const lower = trimmed.toLowerCase();
  if (
    lower === 'true' ||
    lower === 'false' ||
    lower === 'null' ||
    lower === 'none' ||
    lower === 'undefined' ||
    trimmed === '否' ||
    trimmed === '无' ||
    trimmed === '未交换'
  ) {
    return null;
  }
  return trimmed;
}

const WECHAT_STATUS_PLACEHOLDERS = new Set(['已交换微信', '已交换']);
const PHONE_STATUS_PLACEHOLDERS = new Set(['已交换电话', '已交换']);
const RESUME_STATUS_PLACEHOLDERS = new Set(['已交换简历', '简历', '已交换']);

function isExchangeFlagTrue(raw: unknown): boolean {
  if (raw === true) return true;
  if (typeof raw === 'string') {
    const lower = raw.trim().toLowerCase();
    return lower === 'true' || lower === '1';
  }
  return false;
}

/**
 * Resolve exchanged contact/resume info from both new structured fields
 * (`exchanged_wechat` / `exchanged_phone` / `exchanged_resume`) and legacy boolean/alias fields
 * (`wechat_exchanged` / `phone_exchanged` / `resume_exchanged`, `wechat_id` / `phone` / `resume_name`).
 */
export function resolveExchangedInfo(rec: ExchangedInfoFields): ExchangedInfoView {
  const rawWechatValue =
    normalizeExchangeValue(rec.exchanged_wechat) ?? normalizeExchangeValue(rec.wechat_id);
  const rawPhoneValue =
    normalizeExchangeValue(rec.exchanged_phone) ?? normalizeExchangeValue(rec.phone);
  const rawResumeValue =
    normalizeExchangeValue(rec.exchanged_resume) ?? normalizeExchangeValue(rec.resume_name);

  const wechatValue =
    rawWechatValue && !WECHAT_STATUS_PLACEHOLDERS.has(rawWechatValue) ? rawWechatValue : null;
  const phoneValue =
    rawPhoneValue && !PHONE_STATUS_PLACEHOLDERS.has(rawPhoneValue) ? rawPhoneValue : null;
  const resumeValue =
    rawResumeValue && !RESUME_STATUS_PLACEHOLDERS.has(rawResumeValue) ? rawResumeValue : null;

  const hasWechat =
    Boolean(rawWechatValue) ||
    isExchangeFlagTrue(rec.exchanged_wechat) ||
    rec.wechat_exchanged === true;
  const hasPhone =
    Boolean(rawPhoneValue) ||
    isExchangeFlagTrue(rec.exchanged_phone) ||
    rec.phone_exchanged === true;
  const hasResume =
    Boolean(rawResumeValue) ||
    isExchangeFlagTrue(rec.exchanged_resume) ||
    rec.resume_exchanged === true;

  const items: ExchangedInfoItem[] = [];
  if (hasWechat) {
    items.push({
      kind: 'wechat',
      label: wechatValue ? `微信: ${wechatValue}` : '微信(已交换)',
      value: wechatValue,
      hasValue: Boolean(wechatValue),
    });
  }
  if (hasPhone) {
    items.push({
      kind: 'phone',
      label: phoneValue ? `手机: ${phoneValue}` : '手机(已交换)',
      value: phoneValue,
      hasValue: Boolean(phoneValue),
    });
  }
  if (hasResume) {
    items.push({
      kind: 'resume',
      label: resumeValue ? `简历: ${resumeValue}` : '简历',
      value: resumeValue,
      hasValue: Boolean(resumeValue),
    });
  }

  return {
    hasWechat,
    hasPhone,
    hasResume,
    items,
    summaryText: items.length > 0 ? items.map((it) => it.label).join(' · ') : '暂无',
    isEmpty: items.length === 0,
  };
}

export interface ReplyRecordView {
  displayName: string;
  maskedSource: boolean;
  legacyMissing: boolean;
  timeText: string;
  source: ReplySourceMeta;
  exchanged: ExchangedInfoView;
}

export function replyRecordView(
  rec: Pick<
    SentReplyRecordItem,
    | 'candidate_display_name'
    | 'candidate_name'
    | 'candidate_alias'
    | 'source_name_masked'
    | 'conversation_key'
    | 'conversation_id'
    | 'candidate_uid'
    | 'sent_at'
    | 'timestamp'
    | 'reply_source'
    | 'source'
    | 'wechat_exchanged'
    | 'phone_exchanged'
    | 'resume_exchanged'
    | 'exchanged_wechat'
    | 'exchanged_phone'
    | 'exchanged_resume'
    | 'wechat_id'
    | 'phone'
    | 'resume_name'
  >,
): ReplyRecordView {
  const exactName = resolveExactCandidateName(
    rec.candidate_display_name,
    rec.candidate_name,
    rec.candidate_alias,
  );
  const hasName = exactName.length > 0;
  const hasConversationId = Boolean(
    (typeof rec.conversation_key === 'string' && rec.conversation_key.trim()) ||
      (typeof rec.conversation_id === 'string' && rec.conversation_id.trim()) ||
      (typeof rec.candidate_uid === 'string' && rec.candidate_uid.trim()),
  );
  const hasSentAt = typeof rec.sent_at === 'string' && rec.sent_at.trim().length > 0;
  const rawTime =
    (typeof rec.sent_at === 'string' && rec.sent_at.trim()) || rec.timestamp;
  return {
    displayName: hasName ? exactName : MISSING_NAME_PLACEHOLDER,
    maskedSource: false,
    legacyMissing: !hasName || (!hasConversationId && !hasSentAt),
    timeText: formatDisplayTimestamp(rawTime) || rawTime,
    source: formatReplySource(rec.reply_source ?? rec.source),
    exchanged: resolveExchangedInfo(rec),
  };
}
