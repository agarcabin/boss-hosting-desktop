import React, { useEffect, useId, useState } from 'react';
import { ipc, isTauriRuntime } from '../lib/ipc';
import type { GreetingQuota } from '../types/ipc';
import { FocusSafeInput } from './FocusSafeField';

interface Props {
  jobId: string;
  jobTitle: string;
  onNotify: (message: string, level: 'error') => void;
  showReceipt?: boolean;
}

export function GreetingQuotaField({ jobId, jobTitle, onNotify, showReceipt = true }: Props): React.JSX.Element {
  const inputId = useId();
  const [quota, setQuota] = useState<GreetingQuota | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [verdict, setVerdict] = useState<'sent' | 'not-sent' | null>(null);

  useEffect(() => {
    if (!jobId || busy) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const next = await ipc.greetingQuota(jobId, jobTitle);
        if (!current) return;
        setQuota(next);
        setUnavailable(false);
      } catch {
        if (current) setUnavailable(true);
      } finally {
        if (current) timer = setTimeout(refresh, 1000);
      }
    };
    void refresh();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [jobId, jobTitle, busy]);

  const validTarget = draft !== null && /^\d{1,3}$/.test(draft) && Number(draft) <= 500;
  const saveTarget = async () => {
    if (!validTarget || busy || unavailable || !quota || !isTauriRuntime()) {
      onNotify('请输入 0 至 500 的整数', 'error');
      return;
    }
    setBusy(true);
    try {
      setQuota(await ipc.setGreetingQuota(jobId, jobTitle, Number(draft)));
      setDraft(null);
    } catch (error) {
      onNotify(String(error), 'error');
    } finally {
      setBusy(false);
    }
  };

  const resolve = async () => {
    if (!quota?.pending || !verdict) return;
    setBusy(true);
    try {
      await ipc.resolveGreetingReceipt(quota.pending.token, verdict);
      setVerdict(null);
      setQuota(await ipc.greetingQuota(jobId, jobTitle));
    } catch (error) {
      onNotify(String(error), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="field-group flex-1">
      <label className="field-label" htmlFor={inputId}>
        今日总目标
      </label>
      <FocusSafeInput
        id={inputId}
        type="text"
        inputMode="numeric"
        className="text-input"
        value={draft ?? (!unavailable && quota ? String(quota.target) : '')}
        placeholder={unavailable ? '额度暂不可用' : undefined}
        disabled={busy || unavailable || !quota || !isTauriRuntime()}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && validTarget) void saveTarget();
          if (event.key === 'Escape') setDraft(null);
        }}
        onChange={(event) => setDraft(event.target.value)}
      />
      {!unavailable && quota && (
        <>
          <small>今日剩余 {quota.remaining} 人 · 已完成 {quota.completed} 人</small>
          <small>有剩余额度的已配置岗位会轮转。</small>
        </>
      )}
      {draft !== null && (
        <>
          <small>保存后保留今日已完成数。目标达到或低于已完成人数时，本岗位停止发起新的招呼。</small>
          {!validTarget && <small role="status">请输入 0 至 500 的整数。</small>}
          <button type="button" className="btn" disabled={busy || !validTarget} onClick={saveTarget}>保存</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setDraft(null)}>取消</button>
        </>
      )}
      {showReceipt && quota?.pending && (
        <>
          <small>{new Date(quota.pending.opened_at).toLocaleString()} 的招呼回执待核对。请核对对应会话后再确认结果。</small>
          <select aria-label="已核对的招呼结果" value={verdict ?? ''} disabled={busy}
            onChange={(event) => setVerdict(event.target.value as typeof verdict || null)}>
            <option value="">选择已核对的结果</option>
            <option value="sent">已发送</option>
            <option value="not-sent">确认未发送</option>
          </select>
          <button type="button" className="btn" disabled={busy || !verdict} onClick={resolve}>确认回执</button>
        </>
      )}
    </div>
  );
}
