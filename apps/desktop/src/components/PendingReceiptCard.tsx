import React from 'react';
import { Info, CheckCircle2, RotateCcw } from 'lucide-react';
import type { PendingGreetingReceipt } from '../types/ipc';

export interface PendingReceiptCardProps {
  pendingReceipts: PendingGreetingReceipt[];
  fallbackPending?: boolean;
  busyResolution: 'sent' | 'not_sent' | null;
  onResolve: (resolution: 'sent' | 'not_sent', token: string) => void;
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
  return `已跳过 ${pendingReceipts.length} 条回执未确认的招呼 · 不影响托管`;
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
    <details className="pending-receipt-card" data-testid="pending-receipt-card">
      <summary>
        <Info size={15} aria-hidden="true" />
        <span>{pendingReceipts.length ? promptText : '打招呼结果待确认，可直接继续托管'}</span>
      </summary>
      <p className="pending-receipt-card__text">不会自动重发。未确认的招呼暂占当天岗位名额，不计入成功数。可稍后在 BOSS 核实后逐条更正。</p>
      {pendingReceipts.map((receipt) => (
        <div className="pending-receipt-card__entry" key={receipt.token}>
          <strong>{[receipt.day, formatPendingReceiptTime(receipt), receipt.job_title].filter(Boolean).join(' · ')}</strong>
          <div className="pending-receipt-card__actions">
            <button type="button" className="btn btn-secondary btn-sm pending-receipt-card__btn"
              data-testid="pending-receipt-confirm-sent" disabled={busy || !receipt.token}
              onClick={() => onResolve('sent', receipt.token)}>
              <CheckCircle2 size={13} />已发出，记为已招呼
            </button>
            <button type="button" className="btn btn-secondary btn-sm pending-receipt-card__btn"
              data-testid="pending-receipt-confirm-not-sent" disabled={busy || !receipt.token}
              onClick={() => onResolve('not_sent', receipt.token)}>
              <RotateCcw size={13} />未发出，释放名额
            </button>
          </div>
        </div>
      ))}
    </details>
  );
}
