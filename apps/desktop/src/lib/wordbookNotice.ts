import type { SelectorWordbookInfo } from '../types/ipc';

export function mappingWordbookLabel(book: SelectorWordbookInfo | null): string {
  if (!book) return '无词库';
  if (book.effective_source === 'personal_override') return '词库 · 个人草稿';
  return book.version_label?.trim() ? `词库 ${book.version_label}` : '词库就绪';
}

import type { EffectiveWordbookInfo, SyncedWordbookItem } from '../types/ipc';
import { DEFAULT_WEB_PLATFORM_BASE_URL } from './authLinks.ts';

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
  const raw = (versionLabel ?? '').trim();
  if (raw) {
    return /^v/i.test(raw) ? `v${raw.slice(1)}` : `v${raw}`;
  }
  const num =
    typeof publishedVersion === 'number' && Number.isFinite(publishedVersion) && publishedVersion > 0
      ? Math.floor(publishedVersion)
      : 1;
  return `v${num}`;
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
