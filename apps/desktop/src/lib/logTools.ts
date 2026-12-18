import type { GreetingRecordItem, LogEntry } from '../types/ipc';

function pickExactCandidateName(item: GreetingRecordItem): string {
  for (const raw of [item.candidate_display_name, item.candidate_name, item.candidate_alias]) {
    if (typeof raw !== 'string') continue;
    const trimmed = raw.trim();
    if (trimmed && trimmed !== '姓名未获取') {
      return trimmed;
    }
  }
  return '姓名未获取';
}

const PEM_BLOCK_RE =
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/gi;
const URL_CREDENTIALS_RE = /(https?:\/\/)([^:@/\s]+):([^@/\s]+)@/gi;
const BEARER_RE = /\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}/gi;
const AUTH_HEADER_RE =
  /((?:Authorization|X-API-Key|X-Auth-Token)\s*[:=]\s*)(?:Bearer\s+)?[^\s,;'"\}]+/gi;
const API_KEY_RE =
  /\b(?:sk-[A-Za-z0-9_-]{8,}|rag_[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|gho_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b/g;
const KV_SECRET_JSON_RE =
  /(["']?(?:password|passwd|pwd|secret|access_token|refresh_token|session_token|bearer_token|token|api_key|deepseek_api_key|rag_api_key|saved_password)["']?\s*[:=]\s*)(["'])([^"']{1,512})\2/gi;
const KV_SECRET_PLAIN_RE =
  /(\b(?:password|passwd|pwd|secret|access_token|refresh_token|session_token|bearer_token|token|api_key|deepseek_api_key|rag_api_key)\s*[=:]\s*)([^\s,;'"&\}]{1,256})/gi;
const CN_PHONE_RE = /(?<!\d)1[3-9]\d{9}(?!\d)/g;
const CN_ID_RE = /(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)/g;
const EMAIL_RE = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
const IPV4_RE = /(?<![\d.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])/g;

function redactIpv4(match: string): string {
  const parts = match.split('.').map((p) => Number(p));
  if (parts.length !== 4 || parts.some((n) => Number.isNaN(n) || n < 0 || n > 255)) {
    return match;
  }
  if (parts[0] === 127 || parts[0] === 0 || parts[0] < 10) {
    return match;
  }
  return '[IP_REDACTED]';
}

/**
 * Defense-in-depth client-side log sanitization mirroring engine/error_reporter.py.
 * Strips passwords, Bearer tokens, API keys, PEM keys, phones, IDs, emails, and non-loopback IPs.
 */
export function sanitizeLogText(raw: string): string {
  if (!raw) return '';
  let out = String(raw);
  out = out.replace(PEM_BLOCK_RE, '[PRIVATE_KEY_REDACTED]');
  out = out.replace(URL_CREDENTIALS_RE, '$1[USER_REDACTED]:[SECRET_REDACTED]@');
  out = out.replace(BEARER_RE, '$1[TOKEN_REDACTED]');
  out = out.replace(AUTH_HEADER_RE, '$1[TOKEN_REDACTED]');
  out = out.replace(API_KEY_RE, '[API_KEY_REDACTED]');
  out = out.replace(KV_SECRET_JSON_RE, '$1$2[SECRET_REDACTED]$2');
  out = out.replace(KV_SECRET_PLAIN_RE, '$1[SECRET_REDACTED]');
  out = out.replace(CN_PHONE_RE, '[PHONE_REDACTED]');
  out = out.replace(CN_ID_RE, '[ID_REDACTED]');
  out = out.replace(EMAIL_RE, '[EMAIL_REDACTED]');
  out = out.replace(IPV4_RE, redactIpv4);
  return out;
}

/**
 * Format LogEntry list into strictly sanitized `[时间] [模块] 内容` multiline text.
 */
export function formatLogEntriesForCopy(entries: LogEntry[]): string {
  if (!Array.isArray(entries) || entries.length === 0) return '';
  return entries
    .map((entry) => {
      const ts = String(entry.timestamp || '--:--:--').trim();
      const stage = sanitizeLogText(String(entry.stage || 'sidecar').trim());
      const msg = sanitizeLogText(String(entry.message || '')).replace(/\r?\n/g, ' ');
      const lvl = String(entry.level || 'info').toLowerCase();
      if (lvl === 'warn' || lvl === 'error') {
        return `[${ts}] [${stage}] [${lvl.toUpperCase()}] ${msg}`;
      }
      return `[${ts}] [${stage}] ${msg}`;
    })
    .join('\n');
}

function decisionLabelZh(decision: string): string {
  switch (decision) {
    case 'sent':
      return '已招呼';
    case 'skipped':
      return '已跳过';
    case 'review':
      return '转人工';
    case 'unknown':
      return '待确认';
    default:
      return decision || '已处理';
  }
}

function shortTime(raw: string): string {
  if (!raw) return '--:--:--';
  const d = new Date(raw);
  if (!Number.isNaN(d.getTime())) {
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  }
  const m = raw.match(/\d{2}:\d{2}:\d{2}/);
  return m ? m[0] : raw.slice(-8);
}

/**
 * Format PII-safe greeting decision records into a concise copyable summary.
 */
export function formatGreetingRecordsSummary(
  items: GreetingRecordItem[],
  scopeLabel = '本次/今日',
): string {
  if (!Array.isArray(items) || items.length === 0) {
    return `自动招呼决策明细（${scopeLabel}，共 0 条）`;
  }
  let sent = 0;
  let skipped = 0;
  let review = 0;
  for (const it of items) {
    if (it.decision === 'sent') sent += 1;
    else if (it.decision === 'skipped') skipped += 1;
    else review += 1;
  }
  const header = `自动招呼决策明细（${scopeLabel}，共 ${items.length} 条：已招呼 ${sent} / 已跳过 ${skipped} / 转人工 ${review}）`;
  const lines = items.map((it) => {
    const scorePart = it.score !== null && it.score !== undefined ? ` | ${it.score}分` : '';
    const jobPart = it.job_title ? ` | ${it.job_title}` : '';
    const exactName = pickExactCandidateName(it);
    return `- [${shortTime(it.timestamp)}] [${decisionLabelZh(it.decision)}] ${exactName}${scorePart}${jobPart} | ${it.reason_zh}`;
  });
  return sanitizeLogText([header, ...lines].join('\n'));
}

/**
 * Copy text to system clipboard with WebView2 fallback when navigator.clipboard rejects.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand fallback (e.g. non-focused companion sidebar window)
    }
  }
  if (typeof document !== 'undefined' && document.body) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'true');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.top = '0';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      const ok = document.execCommand('copy');
      return Boolean(ok);
    } catch {
      return false;
    } finally {
      document.body.removeChild(ta);
    }
  }
  return false;
}
