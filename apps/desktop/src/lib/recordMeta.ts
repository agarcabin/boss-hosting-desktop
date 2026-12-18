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

export interface ReplyRecordView {
  displayName: string;
  maskedSource: boolean;
  legacyMissing: boolean;
  timeText: string;
}

export function replyRecordView(
  rec: Pick<
    SentReplyRecordItem,
    | 'candidate_display_name'
    | 'candidate_name'
    | 'candidate_alias'
    | 'source_name_masked'
    | 'conversation_key'
    | 'sent_at'
    | 'timestamp'
  >,
): ReplyRecordView {
  const exactName = resolveExactCandidateName(
    rec.candidate_display_name,
    rec.candidate_name,
    rec.candidate_alias,
  );
  const hasName = exactName.length > 0;
  const rawTime =
    (typeof rec.sent_at === 'string' && rec.sent_at.trim()) || rec.timestamp;
  return {
    displayName: hasName ? exactName : MISSING_NAME_PLACEHOLDER,
    maskedSource: false,
    legacyMissing: !hasName || !rec.conversation_key,
    timeText: formatDisplayTimestamp(rawTime) || rawTime,
  };
}
