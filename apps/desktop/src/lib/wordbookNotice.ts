import type { SelectorWordbookInfo } from '../types/ipc';

/**
 * Website wordbook labels look like `v1.2` or `v1.2@作者`; the trailing `@作者` is shown
 * separately on the web, so desktop UI only shows `vX.Y`. The integer `version` /
 * `published_version` is a database revision counter, never a display label.
 */
export const LEGACY_WORDBOOK_VERSION_LABEL = 'v1.0';
const WORDBOOK_LABEL_RE = /^[vV]?\s*(\d+)\.(\d+)(?:\s*@.*)?$/;

/** Normalise a cloud label to `vX.Y`; returns '' for empty / bare-integer / malformed text. */
export function normalizeWordbookVersionLabel(raw: string | null | undefined): string {
  const text = (raw ?? '').trim();
  if (!text) return '';
  const m = WORDBOOK_LABEL_RE.exec(text);
  if (!m) return '';
  let major = Number(m[1]);
  let minor = Number(m[2]);
  if (minor >= 10) {
    major += Math.floor(minor / 10);
    minor %= 10;
  }
  return `v${major}.${minor}`;
}

function hasAnyVersionSignal(book: WordbookVersionLike): boolean {
  const num = (v: number | null | undefined) => typeof v === 'number' && Number.isFinite(v) && v > 0;
  return (
    Boolean((book.version_label ?? '').trim()) ||
    Boolean((book.active_version ?? '').trim()) ||
    num(book.published_version) ||
    num(book.version)
  );
}

export function mappingWordbookLabel(book: SelectorWordbookInfo | null): string {
  if (!book) return '无词库';
  if (book.effective_source === 'personal_override') return '词库 · 个人草稿';
  return `词库 ${resolveWordbookVersionText(book, LEGACY_WORDBOOK_VERSION_LABEL)}`;
}

export interface WordbookVersionLike {
  version_label?: string | null;
  active_version?: string | null;
  published_version?: number | null;
  version?: number | null;
}

/**
 * Resolve the real cloud wordbook version label for UI display (`v1.2`).
 * Prefers `version_label` / `active_version`; a book that only carries the integer revision
 * falls back to the website's legacy `v1.0`; a missing book returns `fallback`.
 */
export function resolveWordbookVersionText(
  book: WordbookVersionLike | null | undefined,
  fallback: string = '未同步',
): string {
  if (!book) return fallback;
  const label =
    normalizeWordbookVersionLabel(book.version_label) ||
    normalizeWordbookVersionLabel(book.active_version);
  if (label) return label;
  return hasAnyVersionSignal(book) ? LEGACY_WORDBOOK_VERSION_LABEL : fallback;
}

import type { EffectiveWordbookInfo, SyncedWordbookItem } from '../types/ipc';
import { DEFAULT_WEB_PLATFORM_BASE_URL } from './authLinks.ts';

/** Source text for the active wordbook in HR-facing summaries (never exposes revision integers). */
export function describeActiveWordbookSource(
  book: (WordbookVersionLike & {
    is_personal_override?: boolean;
    effective_source?: string | null;
    override_base_version?: number | null;
    override_base_version_label?: string | null;
  }) | null | undefined,
  fallback: string,
): string {
  if (!book) return fallback;
  const teamLabel = resolveWordbookVersionText(book, LEGACY_WORDBOOK_VERSION_LABEL);
  const personal = Boolean(book.is_personal_override) || book.effective_source === 'personal_override';
  if (!personal) return `云端实时词库（正式版 ${teamLabel}）`;
  const baseLabel =
    normalizeWordbookVersionLabel(book.override_base_version_label) ||
    (book.override_base_version == null || book.override_base_version === book.published_version
      ? teamLabel
      : '');
  return baseLabel ? `云端实时词库（个人草稿 · 基 ${baseLabel}）` : '云端实时词库（个人草稿）';
}

export interface WordbookVersionNoticeModel {
  key: string;
  wordbookId: number | null;
  jobId: number | null;
  versionText: string;
  title: string;
  hasPersonalOverride: boolean;
  message: string;
}

/**
 * Normalize a cloud wordbook version string or number into a concise `vX` / `vX.Y` label.
 */
export function formatWordbookVersionLabel(
  versionLabel?: string | null,
  publishedVersion?: number | null,
): string {
  return resolveWordbookVersionText(
    { version_label: versionLabel, published_version: publishedVersion },
    LEGACY_WORDBOOK_VERSION_LABEL,
  );
}

/**
 * Build a safe external web URL pointing to the platform's wordbook page
 * so recruiters can inspect or merge their personal draft against the latest team version.
 */
export function buildPlatformWordbooksUrl(
  baseUrl?: string | null,
  wordbookId?: number | null,
  fallbackBaseUrl: string = DEFAULT_WEB_PLATFORM_BASE_URL,
): string {
  const safeFallback =
    (fallbackBaseUrl || DEFAULT_WEB_PLATFORM_BASE_URL).trim().replace(/\/+$/, '') ||
    DEFAULT_WEB_PLATFORM_BASE_URL;
  const candidate = (baseUrl ?? '').trim().replace(/\/+$/, '') || safeFallback;
  const applyParams = (parsed: URL): string => {
    parsed.pathname = parsed.pathname.endsWith('/') ? parsed.pathname : `${parsed.pathname}/`;
    parsed.searchParams.set('tab', 'wordbooks');
    if (typeof wordbookId === 'number' && Number.isInteger(wordbookId) && wordbookId > 0) {
      parsed.searchParams.set('wordbook_id', String(wordbookId));
    }
    return parsed.toString();
  };
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return applyParams(new URL(safeFallback));
    }
    return applyParams(parsed);
  } catch {
    return applyParams(new URL(safeFallback));
  }
}

/**
 * Determine whether a restrained team-wordbook upgrade reminder should be displayed.
 * Triggers when the team's published version increased vs last cached version,
 * or when a personal draft overrides an older team version.
 */
export function resolveWordbookVersionNotice(options: {
  activeWordbook?: EffectiveWordbookInfo | null;
  syncedWordbooks?: SyncedWordbookItem[] | null;
  dismissedKeys?: ReadonlySet<string> | readonly string[];
}): WordbookVersionNoticeModel | null {
  const dismissed =
    options.dismissedKeys instanceof Set
      ? options.dismissedKeys
      : new Set(options.dismissedKeys ?? []);

  const candidates: Array<{
    wordbookId: number | null;
    jobId: number | null;
    title: string;
    versionText: string;
    hasPersonalOverride: boolean;
    shouldNotify: boolean;
  }> = [];

  const active = options.activeWordbook;
  if (active) {
    const hasPersonal = Boolean(active.has_personal_override ?? active.is_personal_override);
    const shouldNotify =
      Boolean(active.version_changed) || (Boolean(active.has_newer_team_version) && hasPersonal);
    candidates.push({
      wordbookId: active.wordbook_id ?? null,
      jobId: active.job_id ?? null,
      title: active.title || active.job_title || '',
      versionText: formatWordbookVersionLabel(active.version_label, active.published_version),
      hasPersonalOverride: hasPersonal,
      shouldNotify,
    });
  }

  for (const item of options.syncedWordbooks ?? []) {
    const hasPersonal = Boolean(
      item.has_personal_override ??
        item.is_personal_override ??
        item.effective_source === 'local_override',
    );
    const shouldNotify =
      Boolean(item.version_changed) || (Boolean(item.has_newer_team_version) && hasPersonal);
    candidates.push({
      wordbookId: item.wordbook_id ?? null,
      jobId: item.job_id ?? null,
      title: item.title || item.job_title || '',
      versionText: formatWordbookVersionLabel(item.version_label, item.published_version),
      hasPersonalOverride: hasPersonal,
      shouldNotify,
    });
  }

  for (const c of candidates) {
    if (!c.shouldNotify) continue;
    const targetId = c.wordbookId ?? c.jobId ?? 'default';
    const key = `wb:${targetId}:${c.versionText}`;
    if (dismissed.has(key)) continue;
    return {
      key,
      wordbookId: c.wordbookId,
      jobId: c.jobId,
      versionText: c.versionText,
      title: c.title,
      hasPersonalOverride: c.hasPersonalOverride,
      message: `团队词库已更新至 ${c.versionText}（若你有未提交个人草稿，可前往网页端合并）`,
    };
  }

  return null;
}
