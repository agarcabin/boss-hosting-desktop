import React, { useCallback, useEffect, useState } from 'react';
import {
  Clock,
  Eye,
  FolderOpen,
  MessageSquareText,
  MessageSquareWarning,
  Pause,
  Play,
  RefreshCw,
  ShieldCheck,
  Sliders,
  Square,
  UserCheck,
  Zap,
} from 'lucide-react';
import type {
  ForceCurrentDialogReplyResult,
  ReplyHostingStatus,
  ReplyQueueEvent,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { useRecordPage } from '../lib/useRecordPage';
import { formatRecordReason } from '../lib/recordReasons';
import {
  formatTakeoverTimestamp,
  replyRecordView,
  resolveExactCandidateName,
} from '../lib/recordMeta';
import { CollapsibleCard } from './CollapsibleCard';
import {
  RECORDS_PAGE_SIZE,
  RecordPagination,
  RecordScopeTabs,
  type RecordScope,
} from './RecordScopeControls';

type ReplySubTab = 'settings' | 'records';
const REPLY_FILTERS = { all: '全部', sent: '已回复', handoff: '待人工' } as const;
type ReplyFilter = keyof typeof REPLY_FILTERS;

interface ReplyTabProps {
  recordsAccount: string;
  replyQueue: ReplyQueueEvent;
  isGuestOnline?: boolean;
  onClearStaleAlert?: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function ReplyTab({
  recordsAccount,
  replyQueue,
  isGuestOnline = false,
  onClearStaleAlert,
  onNotify,
}: ReplyTabProps): React.JSX.Element {
  const [subTab, setSubTab] = useState<ReplySubTab>('records');
  const [filter, setFilter] = useState<ReplyFilter>('all');
  const [scope, setScope] = useState<RecordScope>('recent');
  const [page, setPage] = useState(0);
  const [replyStatus, setReplyStatus] = useState<ReplyHostingStatus | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [forceResult, setForceResult] = useState<ForceCurrentDialogReplyResult | null>(null);

  const refreshReplyStatus = useCallback(async () => {
    try {
      const st = await ipc.replyStatus();
      setReplyStatus(st);
    } catch {
      // Ignore if sidecar not yet connected
    }
  }, []);

  const readRecords = useCallback(
    () =>
      ipc.replyRecordsList({
        records_account: recordsAccount,
        scope,
        limit: RECORDS_PAGE_SIZE,
        offset: page * RECORDS_PAGE_SIZE,
      }),
    [scope, page, recordsAccount],
  );
  const {
    data: records,
    error: recordsError,
    loading: loadingRecords,
    refresh: loadReplyRecords,
  } = useRecordPage(readRecords, subTab === 'records');

  useEffect(() => {
    if (records && page > 0 && page * RECORDS_PAGE_SIZE >= records.total) setPage(0);
    if (records?.reply_status) setReplyStatus(records.reply_status);
  }, [records, page]);

  useEffect(() => {
    void refreshReplyStatus();
  }, [refreshReplyStatus, replyQueue.state, replyQueue.pending_count]);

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

  const effectiveTakeovers = records?.takeovers ?? [];
  const sentRecords = records?.sent_records ?? [];
  const effectivePhase = replyStatus?.state ?? replyQueue.state ?? 'idle';
  const repliedTotal =
    replyStatus?.stats?.replied ?? replyQueue.stats?.replied ?? sentRecords.length;
  const phaseBadgeText =
    effectivePhase === 'combined'
      ? '联动打招呼自动回复中'
      : effectivePhase === 'running'
        ? '独立监听中'
        : effectivePhase === 'paused'
          ? '已暂停'
          : '待机';

  const forceCandidateName = forceResult
    ? resolveExactCandidateName(forceResult.candidate_name, forceResult.candidate_alias)
    : '';

  return (
    <div className="tab-stack">
      {/* Sub-navigation: 回复记录 / 回复设置 */}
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
          <CollapsibleCard
            title="自动回复控制中心"
            icon={<Zap size={15} className="text-brand" />}
            summary={`${phaseBadgeText} · 已回复 ${repliedTotal}`}
            summaryTone={effectivePhase === 'running' || effectivePhase === 'combined' ? 'ok' : 'neutral'}
            alwaysShowSummary
            className="reply-control-card"
            ariaLabel="自动回复实操控制区"
          >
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
                    {forceCandidateName ? ` · ${forceCandidateName}` : ''}
                    {forceResult.job_title ? `（${forceResult.job_title}）` : ''}
                  </span>
                  <span>
                    {forceResult.ok ? (forceResult.preview_only ? '未发送' : '已发送') : '待处理'}
                  </span>
                </div>
                {forceResult.question_summary && (
                  <div className="record-card__q">候选人：{forceResult.question_summary}</div>
                )}
                <div>
                  {forceResult.reply_text ||
                    formatRecordReason(forceResult.message || forceResult.reason, '需要人工检查当前会话')}
                </div>
              </div>
            )}
          </CollapsibleCard>

          <CollapsibleCard
            title="云端三轨 RAG 与回复策略"
            icon={<ShieldCheck size={15} className="text-ok" />}
            summary="仅使用公开轨"
            summaryTone="ok"
          >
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
                <span className="kv-val">
                  自然亲切 · 静默等待 {replyQueue.silence_total_sec || 30} 秒后回复
                </span>
              </div>
              <div className="kv-row">
                <span className="kv-label">自动回复岗位开关</span>
                <span className="kv-val">请在「托管」页第二步按在招岗位独立勾选</span>
              </div>
            </div>
          </CollapsibleCard>
        </>
      ) : (
        <>
          <div className="filter-pill-row" role="group" aria-label="按结果筛选回复记录">
            {(Object.keys(REPLY_FILTERS) as ReplyFilter[]).map((value) => (
              <button
                key={value}
                type="button"
                aria-pressed={filter === value}
                className={filter === value ? 'filter-pill is-active' : 'filter-pill'}
                onClick={() => setFilter(value)}
              >
                {REPLY_FILTERS[value]}
              </button>
            ))}
          </div>
          {recordsError && (
            <div className="empty-hint" role="status">
              {recordsError}
            </div>
          )}
          {filter !== 'handoff' && (
            <CollapsibleCard
              title={`已发送自动回复明细${records ? ` (${records.total})` : ''}`}
              icon={<MessageSquareText size={15} className="text-brand" />}
              summary={records ? `${records.total} 条` : '读取中'}
              className="card-grow"
              headerActions={
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={loadingRecords}
                  onClick={() => void loadReplyRecords()}
                >
                  <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                  刷新记录
                </button>
              }
            >
              <RecordScopeTabs
                value={scope}
                onChange={(next) => {
                  if (next === scope) return;
                  setPage(0);
                  setScope(next);
                }}
              />
              {sentRecords.length === 0 && !recordsError ? (
                <div className="empty-hint" role="status">
                  {!records ? '正在读取回复记录…' : '当前范围暂无已发送的自动回复记录。'}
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
                            {view.legacyMissing && (
                              <span className="badge badge--neutral">
                                历史记录未含完整姓名/会话标识
                              </span>
                            )}
                          </div>
                          <span className="record-card__time">{view.timeText}</span>
                        </div>
                        {rec.job_title && (
                          <div className="record-card__job">岗位：{rec.job_title}</div>
                        )}
                        <details className="record-details">
                          <summary>查看问答</summary>
                          {rec.question_summary && (
                            <div className="record-card__q">问：{rec.question_summary}</div>
                          )}
                          <div className="record-card__reason">
                            答：{rec.reply_text || '历史记录未保留回复内容'}
                          </div>
                          <div className="record-card__job">知识库：公开轨</div>
                        </details>
                      </article>
                    );
                  })}
                </div>
              ) : null}
              <RecordPagination
                page={page}
                total={records?.total ?? 0}
                loading={loadingRecords}
                onChange={setPage}
              />
            </CollapsibleCard>
          )}
          {filter !== 'sent' && (
            <CollapsibleCard
              title={`当前待人工${records ? ` (${effectiveTakeovers.length})` : ''}`}
              icon={<MessageSquareWarning size={15} className="text-warn" />}
              summary={records ? `${effectiveTakeovers.length} 条` : '读取中'}
              summaryTone={effectiveTakeovers.length > 0 ? 'warn' : 'ok'}
              headerActions={
                <div className="btn-inline">
                  {filter === 'handoff' && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      disabled={loadingRecords}
                      onClick={() => void loadReplyRecords()}
                    >
                      <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                      刷新记录
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    onClick={() => void handleOpenReplyReport()}
                  >
                    <FolderOpen size={12} />
                    打开沟通报告
                  </button>
                </div>
              }
            >
              {records && effectiveTakeovers.length === 0 ? (
                <div className="empty-hint empty-hint--ok">
                  <UserCheck size={14} />
                  <span>暂无待人工接管会话</span>
                </div>
              ) : (
                <div className="takeover-list">
                  {effectiveTakeovers.map((item) => {
                    const candidateLabel =
                      resolveExactCandidateName(
                        item.candidate_display_name,
                        item.candidate_name,
                        item.candidate_alias,
                      ) || '姓名未获取';
                    const timeLabel = formatTakeoverTimestamp(item);
                    return (
                      <div key={item.id} className="takeover-card">
                        <div className="takeover-top">
                          <MessageSquareWarning size={14} className="text-warn" />
                          <span className="takeover-title">{candidateLabel}</span>
                          <span className="takeover-time">{timeLabel}</span>
                        </div>
                        <details className="record-details">
                          <summary>{formatRecordReason(item.reason, '待人工处理')}</summary>
                          <div className="record-card__job">岗位：{item.job_title || '未知'}</div>
                        </details>
                      </div>
                    );
                  })}
                </div>
              )}
            </CollapsibleCard>
          )}
          {filter === 'all' && (
            <CollapsibleCard
              title="静默等待队列"
              icon={<Clock size={15} className="text-brand" />}
              summary={`待处理 ${replyQueue.pending_count}`}
              headerActions={
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={loadingRecords}
                  onClick={() => void loadReplyRecords()}
                >
                  <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                  刷新
                </button>
              }
            >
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
            </CollapsibleCard>
          )}
        </>
      )}
    </div>
  );
}
