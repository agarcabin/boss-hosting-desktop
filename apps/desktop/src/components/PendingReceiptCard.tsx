import React from 'react';
import { AlertTriangle, CheckCircle2, RotateCcw } from 'lucide-react';
import type { PendingGreetingReceipt } from '../types/ipc';

export interface PendingReceiptCardProps {
  pendingReceipts: PendingGreetingReceipt[];
  fallbackPending?: boolean;
  busyResolution: 'sent' | 'not_sent' | null;
  onResolve: (resolution: 'sent' | 'not_sent') => void;
}

export function formatPendingReceiptTime(receipt?: PendingGreetingReceipt): string {
  if (!receipt) return '';
  if (receipt.opened_time && /^\d{2}:\d{2}$/.test(receipt.opened_time.trim())) {
    return receipt.opened_time.trim();
  }
  const raw = String(receipt.opened_at || '').trim();
  if (!raw) return '';
  const isoClock = raw.match(/T(\d{2}:\d{2})/);
  if (isoClock) {
    return isoClock[1];
  }
  const parsed = new Date(raw);
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toLocaleTimeString('zh-CN', {
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
    });
  }
  return '';
}

export function formatPendingReceiptSummary(
  pendingReceipts: PendingGreetingReceipt[],
): string {
  const count = Math.max(1, pendingReceipts.length);
  const first = pendingReceipts[0];
  const timeText = formatPendingReceiptTime(first);
  const jobTitle = String(first?.job_title || '').trim();
  const metaParts = [timeText, jobTitle].filter(Boolean);
  const metaSuffix = metaParts.length > 0 ? `（${metaParts.join(' · ')}）` : '';
  return `有 ${count} 条打招呼结果待确认${metaSuffix}，请先在 BOSS 确认是否已发出后再选择：`;
}

export function PendingReceiptCard({
  pendingReceipts,
  fallbackPending = false,
  busyResolution,
  onResolve,
}: PendingReceiptCardProps): React.JSX.Element | null {
  if (pendingReceipts.length === 0 && !fallbackPending) {
    return null;
  }

  const busy = busyResolution !== null;
  const promptText = formatPendingReceiptSummary(pendingReceipts);

  return (
    <section
      className="pending-receipt-card"
      role="status"
      aria-live="polite"
      data-testid="pending-receipt-card"
    >
      <div className="pending-receipt-card__head">
        <AlertTriangle size={15} className="pending-receipt-card__icon" aria-hidden="true" />
        <p className="pending-receipt-card__text">{promptText}</p>
      </div>
      <div className="pending-receipt-card__actions">
        <button
          type="button"
          className="btn btn-primary btn-sm pending-receipt-card__btn"
          data-testid="pending-receipt-confirm-sent"
          disabled={busy}
          onClick={() => onResolve('sent')}
        >
          <CheckCircle2 size={13} />
          {busyResolution === 'sent' ? '正在确认...' : '已发出，记为已招呼'}
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-sm pending-receipt-card__btn"
          data-testid="pending-receipt-confirm-not-sent"
          disabled={busy}
          onClick={() => onResolve('not_sent')}
        >
          <RotateCcw size={13} />
          {busyResolution === 'not_sent' ? '正在清除...' : '未发出，清除状态并继续'}
        </button>
      </div>
    </section>
  );
}
