import { useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import { FocusSafeInput } from './FocusSafeField';
import { ipc } from '../lib/ipc';
import type { LogFeed } from '../lib/logFeed';
import type { LogPage } from '../types/ipc';

type Position = { query: string; cursors: string[] };

export function RunningLogs({ active, feed }: { active: boolean; feed: LogFeed }) {
  const [input, setInput] = useState('');
  const [position, setPosition] = useState<Position>({ query: '', cursors: [] });
  const [page, setPage] = useState<LogPage>();
  const [pending, setPending] = useState(false);
  const [hasNew, setHasNew] = useState(false);
  const [failed, setFailed] = useState(false);
  const stream = useRef<HTMLDivElement>(null);
  const { query, cursors } = position;
  const before = cursors[cursors.length - 1];

  useEffect(() => {
    if (input.trim() === query) return;
    const timer = window.setTimeout(() => {
      setPosition({ query: input.trim(), cursors: [] });
    }, input.trim() ? 180 : 0);
    return () => window.clearTimeout(timer);
  }, [input, query]);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let loading = false;
    let dirty = false;
    let timer: number | undefined;
    const reading = () => !!before || (stream.current?.scrollTop ?? 0) > 1;
    function schedule() {
      if (cancelled) return;
      if (reading()) {
        setHasNew(true);
        return;
      }
      dirty = true;
      if (!loading && timer === undefined) {
        timer = window.setTimeout(() => {
          timer = undefined;
          if (reading()) setHasNew(true);
          else void load(false);
        }, 400);
      }
    }
    async function load(reset: boolean) {
      loading = true;
      dirty = false;
      if (reset) {
        setPending(true);
        setHasNew(false);
        setFailed(false);
        if (stream.current) stream.current.scrollTop = 0;
      }
      try {
        const next = await ipc.logsPage(query, before);
        if (cancelled) return;
        if (!reset && reading()) {
          setHasNew(true);
          return;
        }
        setPage(next);
        setFailed(false);
      } catch {
        if (!cancelled) setFailed(true);
      } finally {
        loading = false;
        if (!cancelled) {
          setPending(false);
          if (dirty) schedule();
        }
      }
    }
    const unsubscribe = feed.subscribe(schedule);
    void load(true);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      unsubscribe();
    };
  }, [active, feed, position, query, before]);

  const newest = () => setPosition({ query: input.trim(), cursors: [] });
  const busy = pending || input.trim() !== query;
  const lastId = page?.items[page.items.length - 1]?.id;
  return (
    <section className="running-logs" aria-label="运行日志">
      <label className="running-logs__search">
        <Search size={14} aria-hidden="true" />
        <FocusSafeInput type="search" aria-label="搜索运行日志" autoComplete="off"
          placeholder="搜索时间、模块、级别或内容" value={input}
          onChange={event => setInput(event.currentTarget.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing) newest();
          }} />
      </label>
      <div className="running-logs__bar">
        <span>{query ? `匹配 ${page?.matched ?? 0}/${page?.total ?? 0}` : `共 ${page?.total ?? 0} 条`}</span>
        <button type="button" onClick={newest} disabled={busy}
          className={hasNew ? 'has-new' : ''} title="回到最新日志">{hasNew ? '有新日志' : '最新'}</button>
        <button type="button" disabled={!before || busy || failed}
          onClick={() => setPosition({ query, cursors: cursors.slice(0, -1) })}>
          <ChevronLeft size={12} aria-hidden="true" />上一页
        </button>
        <button type="button" disabled={!lastId || !page?.has_more || busy || failed}
          onClick={() => lastId && setPosition({ query, cursors: [...cursors, lastId] })}>
          更早<ChevronRight size={12} aria-hidden="true" />
        </button>
      </div>
      <div ref={stream} className="log-stream" aria-label="实时阶段日志" tabIndex={0}
        aria-busy={busy} onScroll={event => {
          if (hasNew && !before && event.currentTarget.scrollTop <= 1 && !busy) newest();
        }}>
        {busy ? <div>读取中…</div> : failed ? (
          <div>读取日志失败，<button type="button" onClick={() => setPosition({ query, cursors })}>重试</button></div>
        ) : !page?.items.length ? (
          <div>{before ? '更早的记录已清理，请返回最新日志' : query ? '没有匹配的日志' : '暂无运行日志'}</div>
        ) : page.items.map(entry => (
          <div key={entry.id} className={'log-line log-line--' + entry.level}>
            <span className="log-time">{entry.timestamp}</span>
            <span className="log-stage">[{entry.stage}]</span>
            {entry.level !== 'info' && <span className="log-severity">{entry.level === 'warn' ? '警告' : '错误'}</span>}
            <div className="log-msg">{entry.message}</div>
          </div>
        ))}
      </div>
    </section>
  );
}
