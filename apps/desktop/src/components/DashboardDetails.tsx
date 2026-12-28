import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, FileText, RefreshCw } from 'lucide-react';
import { ipc, isTauriRuntime } from '../lib/ipc';
import { formatDisplayTimestamp, resolveExactCandidateName } from '../lib/recordMeta';
import { formatRecordReason } from '../lib/recordReasons';
import { ResumeScreenshotModal } from './ResumeScreenshotModal';
import type { DashboardScope, GreetingRecordItem } from '../types/ipc';

export const METRICS = {
  judged: '列表判断', viewed: '消耗查看次数', greeted: '已招呼', replied: '已回复',
  exchanged: '已换微', review: '转人工', pending_takeover: '待接管',
};
export type MetricKey = keyof typeof METRICS;
const scopes = { session: '本次', today: '今日', total: '累计' };
const decisions = { judged: 'all', viewed: 'all', greeted: 'sent', review: 'review' } as const;
const labels: Record<string, string> = { sent: '已招呼', skipped: '已跳过', review: '转人工', pending: '未完成' };
const pageSize = 20;

type Props = { metric: MetricKey; scope: DashboardScope; account: string; count: number; onBack: () => void };
type Row = { resume?: GreetingRecordItem | null; name: string; time: string; job: string; status: string; detail: string; answer?: string };
type Page = { rows: Row[]; total: number };

async function loadPage(metric: MetricKey, scope: DashboardScope, account: string, page: number): Promise<Page> {
  if (!account && isTauriRuntime()) throw new Error('records_identity_changed');
  const query = {
    scope: ({ session: 'recent', today: 'today', total: 'all' } as const)[scope],
    records_account: account, limit: pageSize, offset: page * pageSize,
  };
  if (metric === 'replied' || metric === 'exchanged' || metric === 'pending_takeover') {
    const data = await ipc.replyRecordsList({ ...query, dashboard_metric: metric });
    if (!data.ok) throw new Error('records_read_failed');
    if (metric === 'pending_takeover') {
      return {
        total: data.total,
        rows: data.takeovers.map(r => ({
          name: resolveExactCandidateName(r.candidate_display_name, r.candidate_name, r.candidate_alias),
          job: r.job_title, time: formatDisplayTimestamp(r.created_at, r.created_at_iso, r.updated_at_ts),
          resume: r.resume_record, status: METRICS.pending_takeover, detail: r.reason,
        })),
      };
    }
    return {
      total: data.total,
      rows: data.sent_records.map(r => ({
        name: resolveExactCandidateName(r.candidate_display_name, r.candidate_name, r.candidate_alias),
        job: r.job_title, time: formatDisplayTimestamp(r.timestamp, r.sent_at),
        resume: r.resume_record, status: METRICS[metric],
        detail: metric === 'exchanged'
          ? '已交换' + [r.wechat_exchanged && '微信', r.phone_exchanged && '电话', r.resume_exchanged && '简历'].filter(Boolean).join('、')
          : r.question_summary,
        answer: metric === 'replied' ? r.reply_text : undefined,
      })),
    };
  }
  const decision = decisions[metric];
  const data = await ipc.runGreetingRecords({ ...query, decision, dashboard_metric: metric });
  if (!data.ok) throw new Error('records_read_failed');
  return {
    total: data.counts[decision],
    rows: data.items.map(r => ({
      name: resolveExactCandidateName(r.candidate_display_name, r.candidate_name, r.candidate_alias),
      job: r.job_title, time: formatDisplayTimestamp(r.timestamp),
      resume: r, status: labels[r.decision] || '待确认',
      detail: formatRecordReason(r.reason_zh, '暂无判断说明'),
    })),
  };
}

function DetailResume({ row, close }: { row: Row; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);
  return (
    <dialog ref={dialog} className="metric-resume" aria-label={(row.name || '候选人') + '的简历'}
      onCancel={e => { e.preventDefault(); close(); }}
      onKeyDownCapture={e => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          close();
        }
      }}>
      {row.resume ? (
        <ResumeScreenshotModal record={row.resume} candidateNameOverride={row.name} onClose={close} />
      ) : (
        <div className="modal-backdrop" onClick={e => { if (e.currentTarget === e.target) close(); }}>
          <div className="modal-card metric-resume-empty">
            <strong>{row.name || '候选人'} · 暂无关联简历</strong>
            <p>未找到能与这条会话核对的简历，请在 BOSS 对应会话中查看。</p>
            <button className="btn btn-secondary" onClick={close}>返回明细</button>
          </div>
        </div>
      )}
    </dialog>
  );
}

export function DashboardDetails({ metric, scope, account, count, onBack }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [selected, select] = useState<Row | null>(null);
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState<Page | null>(null);
  const [error, setError] = useState('');

  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);

  useEffect(() => {
    let cancelled = false;
    select(null);
    setData(null);
    setError('');
    if (list.current) list.current.scrollTop = 0;
    loadPage(metric, scope, account, page).then(result => {
      if (cancelled) return;
      if (page && !result.rows.length) setPage(0);
      else setData(result);
    }).catch(err => {
      if (cancelled) return;
      setError(/identity|account|login/i.test(String(err))
        ? '无法确认当前 BOSS 账号，请检查登录状态后刷新。' : '暂时无法读取明细，请刷新重试。');
    });
    return () => { cancelled = true; };
  }, [account, metric, scope, page, refresh]);

  return (
    <dialog ref={dialog} className="metric-detail" aria-labelledby="metric-title"
      onCancel={e => { e.preventDefault(); onBack(); }}>
      <header>
        <button className="btn btn-sm btn-secondary" onClick={onBack}><ChevronLeft size={14} />返回</button>
        <h2 id="metric-title">{METRICS[metric]}明细</h2>
        <button className="btn btn-sm btn-secondary" onClick={() => { setPage(0); setRefresh(v => v + 1); }}>
          <RefreshCw size={13} />刷新
        </button>
      </header>
      <div className="metric-summary">
        <strong>{scopes[scope]} · {count} {metric === 'viewed' || metric === 'judged' ? '次' : '条'}</strong>
        <span>{metric === 'exchanged' ? '微信、电话、简历按会话去重' : '按时间倒序'}</span>
      </div>
      <div ref={list} className="metric-list" tabIndex={0} aria-label="明细记录" aria-busy={!data && !error}>
        {error && <p role="alert">{error}</p>}
        {!data && !error && <p role="status">正在读取明细…</p>}
        {data && data.total !== count && (
          <p role="status">已查到 {data.total} 条明细，和看板相差 {Math.abs(count - data.total)} 条。统计或记录可能仍在更新。</p>
        )}
        {data && !data.rows.length && <p role="status">{scopes[scope]}暂无{METRICS[metric]}明细</p>}
        {data?.rows.map((r, i) => (
          <article key={page * pageSize + i}>
            <button type="button" className="record-card metric-candidate" aria-haspopup="dialog"
              aria-label={['查看候选人详情', r.name || '姓名未获取', r.status, r.job, r.time].join(' · ')}
              onClick={() => select(r)}>
              <span className="metric-row">
                <span className="record-card__alias-btn">
                  <strong>{r.name || '姓名未获取'}</strong><FileText size={13} aria-hidden="true" />
                </span>
                <span className="metric-tag" data-status={r.status}>{r.status}</span>
                <time>{r.time}</time>
              </span>
              {r.job && <span className="record-card__job">岗位：{r.job}</span>}
              {r.detail && <span className="metric-text">{metric === 'replied' ? '对方：' : ''}{r.detail}</span>}
              {r.answer && <span className="metric-text metric-answer">回复：{r.answer}</span>}
            </button>
          </article>
        ))}
      </div>
      {data && data.total > pageSize && (
        <footer>
          <button className="btn btn-secondary" disabled={!page} onClick={() => setPage(page - 1)}>
            <ChevronLeft size={14} />上一页
          </button>
          <span>{page + 1} / {Math.ceil(data.total / pageSize)}</span>
          <button className="btn btn-secondary" disabled={(page + 1) * pageSize >= data.total} onClick={() => setPage(page + 1)}>
            下一页<ChevronRight size={14} />
          </button>
        </footer>
      )}
      {selected && <DetailResume row={selected} close={() => select(null)} />}
    </dialog>
  );
}
