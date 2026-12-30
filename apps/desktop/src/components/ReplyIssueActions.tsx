import { useCallback, useState } from 'react';
import { ipc } from '../lib/ipc';
import { formatDisplayTimestamp, resolveExactCandidateName } from '../lib/recordMeta';
import { useRecordPage } from '../lib/useRecordPage';
import type { ReplyReceiptAction, ReplyReceiptItem, TakeoverItem } from '../types/ipc';
import type { ReplyConversationTarget } from './ReplyConversationModal';
import './ReplyIssueActions.css';

export function useReplyReceipts(account: string, active: boolean) {
  const read = useCallback(() => ipc.replyReceiptsList(account), [account]);
  return useRecordPage(read, Boolean(account) && active);
}

export function takeoverConversation(item: TakeoverItem, account: string): ReplyConversationTarget | undefined {
  const id = item.conversation_key || (!item.token && (!item.issue_kind || item.issue_kind === 'manual') ? item.conversation_id : null);
  if (!id || !account || id.startsWith('handoff-')) return;
  const name = resolveExactCandidateName(item.candidate_display_name, item.candidate_name, item.candidate_alias);
  return {
    request: { ...(item.conversation_key ? { conversation_key: id } : { conversation_id: id }), records_account: account },
    displayName: name || '姓名未获取', jobTitle: item.job_title || '',
    fallbackResumeRecord: item.resume_record ?? null,
  };
}

type Action = ReplyReceiptAction | 'handled';
type Props = {
  item?: TakeoverItem;
  receipt?: ReplyReceiptItem;
  account: string;
  onRefresh: () => void;
  onConfigureMapping?: (title: string) => void;
  onNotify: (message: string, level?: 'info' | 'warn' | 'error') => void;
};

const labels = { verify: '重新核验', sent: '确认已发送', not_sent: '确认未发送', handled: '标记已处理' };

export function ReplyIssueActions({ item, receipt, account, onRefresh, onConfigureMapping, onNotify }: Props) {
  const [confirm, setConfirm] = useState<Exclude<Action, 'verify'> | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [notice, setNotice] = useState('');
  const mapping = item?.issue_kind === 'job_not_mapped' || item?.issue_kind === 'ambiguous_job_title';
  const isReceipt = !!receipt || !!item?.receipt_token;
  const legacyReceipt = !isReceipt && item?.issue_kind === 'reply_receipt_unconfirmed';
  const onlyConfirmed = receipt && receipt.submitted === receipt.confirmed;
  const token = isReceipt ? receipt?.token : item?.token;
  if (!isReceipt && !item?.token) return null;

  async function apply(action: Action) {
    if (!account || !token || busy || (action !== 'verify' && action !== confirm)) return;
    setBusy(action);
    setNotice('');
    setConfirm(null);
    try {
      const result = action === 'handled'
        ? await ipc.replyHandoffResolve(account, token)
        : await ipc.replyReceiptResolve(account, token, action);
      if (result.ok && result.resolved) {
        onRefresh();
        onNotify('message' in result && result.message ? result.message : '已标记处理，未发送消息。', 'info');
      } else {
        setNotice('message' in result && result.message ? result.message : '记录已变化或无法确认账号，请刷新核对。');
      }
    } catch {
      setNotice('暂时无法确认处理结果，请刷新核对。请勿重复发送。');
    } finally {
      setBusy(null);
    }
  }

  const disabled = !!busy || !account || !token;
  return (
    <section className="reply-issue" aria-label={isReceipt ? '核对回复回执' : '处理待接管记录'}>
      {item?.muted && <strong>已静音 · 待处理</strong>}
      {item?.first_seen && (
        <div className="reply-issue__meta">
          <span>首次 {formatDisplayTimestamp(item.first_seen)}</span>
          {(item.hits ?? 0) > 1 && <span>最近 {formatDisplayTimestamp(item.last_seen)} · 共 {item.hits} 次</span>}
        </div>
      )}
      {legacyReceipt && <span>旧版回执未保留可核对的消息，请在 BOSS 核实后标记处理。不会补发或补记次数。</span>}
      {mapping && !item?.conversation_key && <span>尚未确认会话，请到 BOSS 核对原消息。</span>}
      {receipt?.unavailable ? <span role="alert">{receipt.detail}</span> : receipt ? <>
        <strong>已确认 {receipt.confirmed} 段{onlyConfirmed ? ' · 待补记' : ' · 第 ' + (receipt.confirmed + 1) + ' 段待核对'}</strong>
        {receipt.preview && <div className="reply-issue__text">{receipt.preview}</div>}
        {receipt.segments > (receipt.submitted ?? receipt.confirmed + 1)
          && <span>后续 {receipt.segments - (receipt.submitted ?? receipt.confirmed + 1)} 段未发送</span>}
        <span>{receipt.detail}</span>
        <span className="reply-issue__meta">自动核验 {receipt.attempts} 次
          {receipt.last_check_at && ' · 最近 ' + formatDisplayTimestamp(receipt.last_check_at)}</span>
        <span>{receipt.can_verify ? '请先在 BOSS 打开原会话。核验只读取消息，不会重发。' : '请在 BOSS 中人工核对这段消息。'}</span>
      </> : isReceipt && <span>未读取到关联回执，请刷新核对。请勿重复发送。</span>}
      {notice && <span role="status">{notice}</span>}
      {confirm ? <>
        <strong>{confirm === 'handled' ? '确定已处理这条记录？不会发送消息。'
          : onlyConfirmed ? '只补记已确认的段落，不会发送消息。确定补记？' : '已核对第 ' + ((receipt?.confirmed ?? 0) + 1) + ' 段' + (confirm === 'sent' ? '已发送' : '未发送') + '？只更正记录，不会重发。'}</strong>
        <div className="reply-issue__buttons">
          <button type="button" className="btn btn-secondary btn-xs" onClick={() => setConfirm(null)}>取消</button>
          <button type="button" disabled={disabled} className="btn btn-primary btn-xs" onClick={() => void apply(confirm)}>确定{onlyConfirmed ? '补记' : labels[confirm].replace('确认', '')}</button>
        </div>
      </> : <div className="reply-issue__buttons">
        {mapping && onConfigureMapping && <button type="button" className="btn btn-secondary btn-xs"
          disabled={!!busy || !account} onClick={() => onConfigureMapping(item?.job_title ?? '')}>配置岗位</button>}
        {receipt?.can_verify && <button type="button" className="btn btn-primary btn-xs" disabled={disabled}
          onClick={() => void apply('verify')}>{busy === 'verify' ? '核验中…' : labels.verify}</button>}
        {(receipt?.unavailable ? [] : onlyConfirmed ? (['sent'] as const) : receipt ? (['sent', 'not_sent'] as const) : isReceipt ? [] : (['handled'] as const)).map(action =>
          <button key={action} type="button" className="btn btn-secondary btn-xs" disabled={disabled}
            onClick={() => setConfirm(action)}>{onlyConfirmed ? '补记已发送段落' : labels[action]}</button>)}
      </div>}
    </section>
  );
}
