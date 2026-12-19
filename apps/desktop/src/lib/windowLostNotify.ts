export interface WindowLostAlertLike {
  code?: string | null;
  severity?: string | null;
  requires_manual_resume?: boolean;
  detected_at?: string | null;
  title?: string | null;
  detail?: string | null;
}

export interface WindowLostNotificationPayload {
  code: 'window_lost';
  title: string;
  detail: string;
  event_key: string;
}

export const WINDOW_LOST_NOTIFY_TITLE = '招呼托管提醒：BOSS 窗口失联';
export const WINDOW_LOST_NOTIFY_DETAIL =
  'BOSS 客户端窗口已关闭或失联，已自动暂停托管，请唤起后继续';

export function isBlockingWindowLostAlert(
  alert: WindowLostAlertLike | null | undefined,
): boolean {
  if (!alert || String(alert.code || '').trim().toLowerCase() !== 'window_lost') {
    return false;
  }
  const sev = String(alert.severity || '').trim().toLowerCase();
  return Boolean(alert.requires_manual_resume) || sev === 'critical' || sev === 'error';
}

export function buildWindowLostNotification(
  alert: WindowLostAlertLike,
): WindowLostNotificationPayload {
  const rawDetail = String(alert.detail || '').trim();
  const detail =
    rawDetail && !/boss-zhipin\.exe/i.test(rawDetail)
      ? rawDetail
      : WINDOW_LOST_NOTIFY_DETAIL;
  const eventKey = `window_lost:${String(alert.detected_at || 'active').trim() || 'active'}`;
  return {
    code: 'window_lost',
    title: WINDOW_LOST_NOTIFY_TITLE,
    detail,
    event_key: eventKey,
  };
}

/**
 * Pure episode-level deduplicator for `window_lost` Windows notifications:
 * - Fires ONCE on transition from normal -> blocking `window_lost`.
 * - Suppresses repeated polls/re-renders during the same unresolved episode.
 * - Resets when `window_lost` clears, allowing a future outage to notify again.
 */
export class WindowLostNotificationTracker {
  private activeEpisode = false;

  observe(
    alert: WindowLostAlertLike | null | undefined,
  ): { notify: WindowLostNotificationPayload | null; cleared: boolean } {
    if (!isBlockingWindowLostAlert(alert)) {
      const wasActive = this.activeEpisode;
      this.activeEpisode = false;
      return { notify: null, cleared: wasActive };
    }
    if (this.activeEpisode) {
      return { notify: null, cleared: false };
    }
    this.activeEpisode = true;
    return {
      notify: buildWindowLostNotification(alert!),
      cleared: false,
    };
  }

  reset(): void {
    this.activeEpisode = false;
  }
}
