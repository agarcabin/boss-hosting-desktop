import { RECORDS_PAGE_SIZE, RecordPagination, RecordScopeTabs, type RecordScope } from './RecordScopeControls';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Clock,
  Eye,
  FolderOpen,
  MessageSquareText,
  MessageSquareWarning,
  Pause,
  Play,
  RefreshCw,
  Save,
  ShieldCheck,
  Sliders,
  Square,
  UserCheck,
  Zap,
} from 'lucide-react';
import type {
  ForceCurrentDialogReplyResult,
  JobSummary,
  ReplyHostingStatus,
  ReplyMappingRow,
  ReplyQueueEvent,
  ReplyRecordsResult,
  TakeoverItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { formatRecordReason } from '../lib/recordReasons';
import { replyRecordView } from '../lib/recordMeta';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

type ReplySubTab = 'settings' | 'records';
const REPLY_FILTERS = { all: '全部', sent: '已回复', handoff: '待人工' } as const;
type ReplyFilter = keyof typeof REPLY_FILTERS;

interface ReplyTabProps {
  mappings: ReplyMappingRow[];
  jobs: JobSummary[];
  replyQueue: ReplyQueueEvent;
  takeovers: TakeoverItem[];
  isGuestOnline?: boolean;
  onClearStaleAlert?: () => void;
  onMappingsChange: (rows: ReplyMappingRow[]) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function ReplyTab({
  mappings,
  jobs,
  replyQueue,
  takeovers,
  isGuestOnline = false,
  onClearStaleAlert,
  onMappingsChange,
  onNotify,
}: ReplyTabProps): React.JSX.Element {
  const [subTab, setSubTab] = useState<ReplySubTab>('records');
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState<ReplyFilter>('all');
  const [recordsFailed, setRecordsFailed] = useState(false);
  const [scope, setScope] = useState<RecordScope>('recent');
  const [page, setPage] = useState(0);
  const recordsRequest = useRef(0);
  const [records, setRecords] = useState<ReplyRecordsResult | null>(null);
  const [loadingRecords, setLoadingRecords] = useState(false);
  const [replyStatus, setReplyStatus] = useState<ReplyHostingStatus | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [forceResult, setForceResult] = useState<ForceCurrentDialogReplyResult | null>(null);

  const jobOptions: SearchableSelectOption[] = useMemo(
    () =>
      jobs.map((j) => ({
        value: j.id,
        label: j.title,
        sublabel: j.company,
        keywords: [j.company, j.title],
      })),
    [jobs],
  );

  const refreshReplyStatus = useCallback(async () => {
    try {
      const st = await ipc.replyStatus();
      setReplyStatus(st);
    } catch {
      // Ignore if sidecar not yet connected
    }
  }, []);

  const loadReplyRecords = useCallback(async () => {
    const request = ++recordsRequest.current;
    setLoadingRecords(true);
    try {
      const res = await ipc.replyRecordsList({ scope, limit: RECORDS_PAGE_SIZE, offset: page * RECORDS_PAGE_SIZE });
      if (request !== recordsRequest.current) return;
      if (page > 0 && page * RECORDS_PAGE_SIZE >= res.total) setPage(0);
      setRecords(res);
      setRecordsFailed(false);
      if (res.reply_status) {
        setReplyStatus(res.reply_status);
      }
    } catch {
      if (request === recordsRequest.current) setRecordsFailed(true);
    } finally {
      if (request === recordsRequest.current) setLoadingRecords(false);
    }
  }, [scope, page]);

  useEffect(() => {
    void refreshReplyStatus();
  }, [refreshReplyStatus, replyQueue.state, replyQueue.pending_count]);

  useEffect(() => {
    if (subTab !== 'records') return;
    void loadReplyRecords();
    const timer = setInterval(() => void loadReplyRecords(), 5000);
    return () => { clearInterval(timer); ++recordsRequest.current; };
  }, [subTab, loadReplyRecords, replyQueue.stats?.replied]);

  const handleReplyControl = async (action: 'start' | 'pause' | 'resume' | 'stop') => {
    if (isGuestOnline && (action === 'start' || action === 'resume')) {
      onNotify('当前账号无法开启自动回复托管', 'warn');
      return;
    }
    setBusyAction(action);
    try {
      const next =
        action === 'start'
          ? await ipc.replyStart()
          : action === 'pause'
            ? await ipc.replyPause()
            : action === 'resume'
              ? await ipc.replyResume()
              : await ipc.replyStop();
      setReplyStatus(next);
      const labelMap = {
        start: next.message || '独立自动回复托管已开启（高频监听 BOSS 消息未读红点）',
        pause: '自动回复托管已暂停',
        resume: '自动回复托管已恢复监听',
        stop: '自动回复托管已终止',
      };
      onNotify(labelMap[action], 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleForceCurrentDialog = async (previewOnly = false) => {
    if (isGuestOnline) {
      onNotify('当前账号无法执行回复操作', 'warn');
      return;
    }
    setBusyAction(previewOnly ? 'force_preview' : 'force_reply');
    try {
      const res = await ipc.replyForceCurrentDialog({ preview_only: previewOnly });
      setForceResult(res);
      if (
        Array.isArray(res.cleared_anomalies) &&
        res.cleared_anomalies.length > 0 &&
        !res.active_alert &&
        onClearStaleAlert
      ) {
        onClearStaleAlert();
      }
      await refreshReplyStatus();
      if (subTab === 'records' || res.ok) {
        void loadReplyRecords();
      }
      onNotify(
        res.message || (res.ok ? '已对当前聊天对话框执行自动回复' : '当前对话框未发送回复'),
        res.ok ? 'info' : res.action === 'manual' || res.action === 'skipped' ? 'warn' : 'error',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const updateRow = (index: number, patch: Partial<ReplyMappingRow>) => {
    const next = mappings.map((row, i) => (i === index ? { ...row, ...patch } : row));
    onMappingsChange(next);
  };

  const handleSaveMappings = async () => {
    setSaving(true);
    try {
      const saved = await ipc.replyMappingsSave(mappings);
      onMappingsChange(saved);
      onNotify('当日岗位映射与回复白名单已保存', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleOpenReplyReport = async () => {
    try {
      await ipc.openDesktopDir('03 回复记录');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    }
  };

  const silencePct =
    replyQueue.silence_total_sec > 0
      ? Math.round((replyQueue.silence_remaining_sec / replyQueue.silence_total_sec) * 100)
      : 0;

  const effectiveTakeovers = records?.takeovers ?? takeovers;
  const sentRecords = records?.sent_records ?? [];
  const effectivePhase = replyStatus?.state ?? replyQueue.state ?? 'idle';
  const repliedTotal = replyStatus?.stats?.replied ?? replyQueue.stats?.replied ?? sentRecords.length;
  const phaseBadgeText =
    effectivePhase === 'combined'
      ? '联动打招呼自动回复中'
      : effectivePhase === 'running'
        ? '独立监听中'
        : effectivePhase === 'paused'
          ? '已暂停'
          : '待机';

  return (
    <div className="tab-stack">
      {/* Sub-navigation: 回复设置 / 回复记录 */}
      <div className="subtab-bar" role="tablist" aria-label="回复子功能切换">
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'records'}
          className={`subtab-btn ${subTab === 'records' ? 'is-active' : ''}`}
          onClick={() => setSubTab('records')}
        >
          <MessageSquareText size={12} />
          <span>回复记录</span>
          {(replyQueue.pending_count > 0 || effectiveTakeovers.length > 0) && (
            <span className="subtab-badge subtab-badge--warn">
              {replyQueue.pending_count + effectiveTakeovers.length}
            </span>
          )}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'settings'}
          className={`subtab-btn ${subTab === 'settings' ? 'is-active' : ''}`}
          onClick={() => setSubTab('settings')}
        >
          <Sliders size={12} />
          <span>回复设置</span>
        </button>
      </div>

      {subTab === 'settings' ? (
        <>
          <section className="card reply-control-card" aria-label="自动回复实操控制区">
            <div className="card-row">
              <div className="card-header-mini">自动回复控制中心</div>
              <span
                className={`cloud-pill ${
                  effectivePhase === 'running' || effectivePhase === 'combined'
                    ? 'cloud-pill--ok'
                    : 'badge--neutral'
                }`}
              >
                {phaseBadgeText} · 已回复 {repliedTotal}
              </span>
            </div>

            <div className="force-action-row">
              <button
                type="button"
                className="btn btn-sm flex-1 btn-force"
                disabled={busyAction !== null || isGuestOnline}
                title="自动清理残留异常状态，不切换会话、不要求未读红点，直接读取当前正打开的 BOSS 聊天对话框并结合云端公开轨知识库立即生成发送回复"
                onClick={() => void handleForceCurrentDialog(false)}
              >
                <Zap size={13} />
                {busyAction === 'force_reply'
                  ? '正在读取并回复当前对话...'
                  : '强制从当前对话框开始回复'}
              </button>
              <button
                type="button"
                className="btn btn-sm btn-secondary"
                disabled={busyAction !== null || isGuestOnline}
                title="仅预览当前打开对话框的云端知识库拟回复话术，不执行点击发送"
                onClick={() => void handleForceCurrentDialog(true)}
              >
                <Eye size={13} />
                {busyAction === 'force_preview' ? '预览中...' : '预览'}
              </button>
            </div>

            <div className="control-grid">
              {effectivePhase !== 'running' && effectivePhase !== 'paused' ? (
                <button
                  type="button"
                  className="btn btn-primary btn-xs"
                  disabled={busyAction !== null || isGuestOnline || effectivePhase === 'combined'}
                  onClick={() => void handleReplyControl('start')}
                >
                  <Play size={12} />
                  {effectivePhase === 'combined' ? '联动自动回复中' : '开始自动回复'}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-warning btn-xs"
                  disabled={busyAction !== null}
                  onClick={() =>
                    void handleReplyControl(effectivePhase === 'paused' ? 'resume' : 'pause')
                  }
                >
                  {effectivePhase === 'paused' ? <Play size={12} /> : <Pause size={12} />}
                  {effectivePhase === 'paused' ? '继续回复' : '暂停'}
                </button>
              )}
              <button
                type="button"
                className="btn btn-danger btn-xs"
                disabled={
                  busyAction !== null ||
                  (effectivePhase !== 'running' && effectivePhase !== 'paused')
                }
                onClick={() => void handleReplyControl('stop')}
              >
                <Square size={11} />
                终止
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={loadingRecords || busyAction !== null}
                onClick={() => {
                  void refreshReplyStatus();
                  void loadReplyRecords();
                }}
              >
                <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                刷新记录
              </button>
            </div>

            {forceResult && (
              <div
                className={`reply-force-result ${
                  forceResult.ok ? 'reply-force-result--ok' : 'reply-force-result--warn'
                }`}
                role="status"
              >
                <div className="reply-force-result__head">
                  <span>
                    {forceResult.preview_only ? '当前对话拟回复预览' : '当前对话执行结果'}
                    {forceResult.candidate_name ? ` · ${forceResult.candidate_name}` : forceResult.candidate_alias ? ' · 姓名未获取' : ''}
                    {forceResult.job_title ? `（${forceResult.job_title}）` : ''}
                  </span>
                  <span>{forceResult.ok ? (forceResult.preview_only ? '未发送' : '已发送') : '待处理'}</span>
                </div>
                {forceResult.question_summary && (
                  <div className="record-card__q">候选人：{forceResult.question_summary}</div>
                )}
                <div>{forceResult.reply_text || formatRecordReason(forceResult.message || forceResult.reason, '需要人工检查当前会话')}</div>
              </div>
            )}

          </section>
          {/* Cloud Three-Track External RAG Guard & Reply Policy */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">云端三轨 RAG 与回复策略</div>
              <span className="cloud-pill cloud-pill--ok">
                <ShieldCheck size={11} />
                仅使用公开轨
              </span>
            </div>
            <div className="kv-list">
              <div className="kv-row">
                <span className="kv-label">知识库轨道隔离</span>
                <span className="kv-val kv-val--ok">仅检索公开知识库</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">未命中知识兜底</span>
                <span className="kv-val">未答问题自动标记人工接管并回流业务员</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">回复风格 / 静默时长</span>
                <span className="kv-val">自然亲切 · 静默等待 {replyQueue.silence_total_sec || 30} 秒后回复</span>
              </div>
            </div>
          </section>

          {/* Embedded Daily Job Mapping & Whitelist Table */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">各映射岗位自动回复开关</div>
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={saving}
                onClick={() => void handleSaveMappings()}
              >
                <Save size={12} />
                {saving ? '保存中...' : '保存映射'}
              </button>
            </div>

            {mappings.length === 0 ? (
              <div className="empty-hint">暂未检测到今日 BOSS 岗位列表，打开消息页或完成映射后自动同步。</div>
            ) : (
              <div className="mapping-table">
                <div className="mapping-head">
                  <span>自动回复</span>
                  <span>BOSS 岗位</span>
                  <span>绑定规则</span>
                </div>
                {mappings.map((row, idx) => (
                  <div key={`${row.boss_job_name}-${idx}`} className="mapping-row">
                    <label className="checkbox-cell">
                      <input
                        type="checkbox"
                        checked={row.reply_enabled}
                        onChange={(e) => updateRow(idx, { reply_enabled: e.target.checked })}
                      />
                    </label>
                    <div className="mapping-job-name" title={row.boss_job_name}>
                      <span>{row.boss_job_name}</span>
                      {row.pending_count > 0 && (
                        <span className="mini-count">{row.pending_count}</span>
                      )}
                    </div>
                    <SearchableSelect
                      compact
                      clearable
                      ariaLabel={`为 ${row.boss_job_name} 选择绑定规则`}
                      value={row.config_job_id}
                      options={jobOptions}
                      placeholder="不绑定"
                      searchPlaceholder="搜索岗位 / 首字母..."
                      onChange={(val) => updateRow(idx, { config_job_id: val })}
                    />
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      ) : (
        <>
          <div className="filter-pill-row" role="group" aria-label="按结果筛选回复记录">
            {(Object.keys(REPLY_FILTERS) as ReplyFilter[]).map((value) => (
              <button key={value} type="button" aria-pressed={filter === value}
                className={filter === value ? 'filter-pill is-active' : 'filter-pill'}
                onClick={() => setFilter(value)}>
                {REPLY_FILTERS[value]}
              </button>
            ))}
          </div>
          {filter !== 'handoff' && (
            <section className="card card-grow">
              <div className="card-row">
                <div className="card-header-mini">已发送自动回复明细 ({records?.total ?? 0})</div>
                <button type="button" className="btn btn-secondary btn-xs" disabled={loadingRecords}
                  onClick={() => void loadReplyRecords()}>
                  <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                  刷新记录
                </button>
              </div>

              <RecordScopeTabs value={scope} onChange={(next) => {
                if (next === scope) return;
                ++recordsRequest.current;
                setRecords(null);
                setRecordsFailed(false);
                setPage(0);
                setScope(next);
              }} />
              {recordsFailed && <div className="empty-hint" role="status">读取回复记录失败，请刷新重试。</div>}
              {sentRecords.length === 0 && !recordsFailed ? (
                <div className="empty-hint">
                  {loadingRecords ? '正在读取回复记录…' : '当前范围暂无已发送的自动回复记录。'}
                </div>
              ) : sentRecords.length > 0 ? (
                <div className="record-list">
                  {sentRecords.map((rec) => {
                    const view = replyRecordView(rec);
                    return (
                      <article key={rec.id} className="record-card">
                        <div className="record-card__top">
                          <div className="record-card__who">
                            <span className="decision-pill decision-pill--sent">已回复</span>
                            <span className="record-card__alias">{view.displayName}</span>
                            {view.maskedSource && (
                              <span className="badge badge--neutral">来源已脱敏</span>
                            )}
                            {view.legacyMissing && (
                              <span className="badge badge--neutral">历史记录未含完整姓名/会话标识</span>
                            )}
                          </div>
                          <span className="record-card__time">{view.timeText}</span>
                        </div>
                        {rec.job_title && (
                          <div className="record-card__job">
                            岗位：{rec.job_title}
                          </div>
                        )}
                        <details className="record-details">
                          <summary>查看问答</summary>
                          {rec.question_summary && (
                            <div className="record-card__q">问：{rec.question_summary}</div>
                          )}
                          <div className="record-card__reason">答：{rec.reply_text || '历史记录未保留回复内容'}</div>
                          <div className="record-card__job">知识库：公开轨</div>
                        </details>
                      </article>
                    );
                  })}
                </div>
              ) : null}
              <RecordPagination page={page} total={records?.total ?? 0} loading={loadingRecords} onChange={setPage} />
            </section>
          )}
          {filter !== 'sent' && (
            <section className="card">
              <div className="card-row">
                <div className="card-header-mini">当前待人工 ({effectiveTakeovers.length})</div>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  onClick={() => void handleOpenReplyReport()}
                >
                  <FolderOpen size={12} />
                  打开沟通报告
                </button>
              </div>

              {effectiveTakeovers.length === 0 ? (
                <div className="empty-hint empty-hint--ok">
                  <UserCheck size={14} />
                  <span>暂无待人工接管会话</span>
                </div>
              ) : (
                <div className="takeover-list">
                  {effectiveTakeovers.map((item) => (
                    <div key={item.id} className="takeover-card">
                      <div className="takeover-top">
                        <MessageSquareWarning size={14} className="text-warn" />
                        <span className="takeover-title">
                          {item.candidate_name || '姓名未获取'}
                        </span>
                        <span className="takeover-time">{item.created_at}</span>
                      </div>
                      <details className="record-details">
                        <summary>{formatRecordReason(item.reason, '待人工处理')}</summary>
                        <div className="record-card__job">岗位：{item.job_title || '未知'}</div>
                      </details>
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}
          {filter === 'all' && (
            <section className="card">
              <div className="card-row">
                <div className="card-header-mini">静默等待队列</div>
                <div className="btn-inline">
                  <span className="badge badge--neutral">待处理 {replyQueue.pending_count}</span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    disabled={loadingRecords}
                    onClick={() => void loadReplyRecords()}
                  >
                    <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                    刷新
                  </button>
                </div>
              </div>

              <div className="silence-box">
                <div className="silence-meta">
                  <Clock size={13} />
                  <span>
                    {replyQueue.silence_remaining_sec > 0
                      ? `静默等待 ${replyQueue.silence_remaining_sec}s / ${replyQueue.silence_total_sec || 30}s`
                      : '当前无静默等待会话'}
                  </span>
                </div>
                {replyQueue.active_candidate_label && (
                  <div className="silence-sub">当前会话：{replyQueue.active_candidate_label}</div>
                )}
                <div className="progress-track">
                  <div className="progress-fill" style={{ width: `${silencePct}%` }} />
                </div>
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}
