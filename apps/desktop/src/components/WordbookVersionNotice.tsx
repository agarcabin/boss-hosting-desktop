import React, { useMemo, useState } from 'react';
import { ExternalLink, Info, X } from 'lucide-react';
import type { EffectiveWordbookInfo, SyncedWordbookItem } from '../types/ipc';
import { ipc } from '../lib/ipc';
import {
  buildPlatformWordbooksUrl,
  resolveWordbookVersionNotice,
} from '../lib/wordbookNotice';

const DISMISSED_STORAGE_KEY = 'boss_hosting_dismissed_wb_notices_v1';

function loadDismissedKeys(): Set<string> {
  try {
    const raw = window.sessionStorage.getItem(DISMISSED_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      return new Set(parsed.filter((v): v is string => typeof v === 'string'));
    }
  } catch {
    // Ignore storage unavailability in restricted contexts
  }
  return new Set();
}

function saveDismissedKeys(keys: Set<string>): void {
  try {
    window.sessionStorage.setItem(DISMISSED_STORAGE_KEY, JSON.stringify(Array.from(keys).slice(-50)));
  } catch {
    // Ignore storage unavailability
  }
}

interface WordbookVersionNoticeProps {
  platformBaseUrl?: string | null;
  activeWordbook?: EffectiveWordbookInfo | null;
  syncedWordbooks?: SyncedWordbookItem[] | null;
  onNotify?: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function WordbookVersionNotice({
  platformBaseUrl,
  activeWordbook = null,
  syncedWordbooks = null,
  onNotify,
}: WordbookVersionNoticeProps): React.JSX.Element | null {
  const [dismissedKeys, setDismissedKeys] = useState<Set<string>>(() => loadDismissedKeys());
  const [opening, setOpening] = useState(false);

  const notice = useMemo(
    () =>
      resolveWordbookVersionNotice({
        activeWordbook,
        syncedWordbooks,
        dismissedKeys,
      }),
    [activeWordbook, syncedWordbooks, dismissedKeys],
  );

  if (!notice) {
    return null;
  }

  const webUrl = buildPlatformWordbooksUrl(platformBaseUrl, notice.wordbookId);

  const handleOpenWeb = async () => {
    setOpening(true);
    try {
      await ipc.openExternalUrl(webUrl);
    } catch (err) {
      onNotify?.(
        `无法打开网页端：${err instanceof Error ? err.message : String(err)}`,
        'warn',
      );
    } finally {
      setOpening(false);
    }
  };

  const handleDismiss = () => {
    setDismissedKeys((prev) => {
      const next = new Set(prev);
      next.add(notice.key);
      saveDismissedKeys(next);
      return next;
    });
  };

  return (
    <div className="wordbook-version-notice" role="status" aria-live="polite">
      <div className="wordbook-version-notice__body">
        <Info size={12} className="wordbook-version-notice__icon" aria-hidden="true" />
        <span className="wordbook-version-notice__text">{notice.message}</span>
      </div>
      <div className="wordbook-version-notice__actions">
        <button
          type="button"
          className="wordbook-version-notice__link"
          disabled={opening}
          onClick={() => void handleOpenWeb()}
          title={`在浏览器打开网页端词库管理（${webUrl}）`}
        >
          <span>前往网页端</span>
          <ExternalLink size={10} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="wordbook-version-notice__close"
          aria-label="关闭词库更新提醒"
          title="关闭提醒"
          onClick={handleDismiss}
        >
          <X size={11} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
