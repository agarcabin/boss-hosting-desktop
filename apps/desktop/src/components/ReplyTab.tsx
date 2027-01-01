import React, { useCallback, useEffect, useState } from 'react';
import {
  BellOff,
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
  ClearManualReminderScope,
  ForceCurrentDialogReplyResult,
  GreetingRecordItem,
  ReplyConversationMessage,
  ReplyHostingStatus,
  ReplyQueueEvent,
  SentReplyRecordItem,
  TakeoverItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { ReplyIssueActions, takeoverConversation, useReplyReceipts } from './ReplyIssueActions';
import { useRecordPage } from '../lib/useRecordPage';
import { formatRecordReason } from '../lib/recordReasons';
import {
  formatReplySource,
  formatTakeoverTimestamp,
  replyRecordView,
  resolveExactCandidateName,
} from '../lib/recordMeta';
import { CollapsibleCard } from './CollapsibleCard';
import {
  ReplyConversationModal,
  type ReplyConversationTarget,
} from './ReplyConversationModal';
import { ResumeScreenshotModal } from './ResumeScreenshotModal';
import {
  RECORDS_PAGE_SIZE,
  RecordPagination,
  RecordScopeTabs,
  type RecordScope,
} from './RecordScopeControls';

export function buildGreetModalRecord(rec: SentReplyRecordItem): GreetingRecordItem {
  if (rec.greet_record) {
    return rec.greet_record;
  }
  const exactName =
    resolveExactCandidateName(
      rec.candidate_display_name,
      rec.candidate_name,
      rec.candidate_alias,
    ) || '候选人';
  return {
    id: `greet-link-${rec.id}`,
    run_id: rec.run_id || '',
    timestamp: rec.greeted_at || rec.sent_at || rec.timestamp,
    candidate_display_name: exactName,
    candidate_name: exactName,
    candidate_name_state: 'source_full',
    candidate_alias: exactName,
    job_title: rec.greet_job_title || rec.job_title,
    decision: 'sent',
    score: rec.greet_score ?? null,
    hits: [],
    negative_hits: [],
    reason_code: 'greeted',
    reason_zh: '已打招呼候选人（关联自历史打招呼记录）',
    duration_seconds: null,
    ai_decision: '',
    resume_image_path: null,
    resume_image_url: null,
    resume_summary: null,
    resume_highlights: null,
  };
}


export function buildSentReplyConversation(rec: SentReplyRecordItem, recordsAccount: string): ReplyConversationTarget {
  const view = replyRecordView(rec);
  const fallbackMessages: ReplyConversationMessage[] = [];
  if (rec.question_summary && !rec.question_summary.startsWith('[')) {
    fallbackMessages.push({
      id: `fallback-q-${rec.id}`,
      direction: 'candidate',
      kind: 'text',
      content: rec.question_summary,
      reply_source: 'candidate',
      reply_source_label: '候选人',
      timestamp: view.timeText,
      sent_at: rec.sent_at ?? null,
    });
  }
  if (rec.reply_text) {
    fallbackMessages.push({
      id: `fallback-r-${rec.id}`,
      direction: 'recruiter',
      kind: 'text',
      content: rec.reply_text,
      reply_source: view.source.kind,
      timestamp: view.timeText,
      sent_at: rec.sent_at ?? null,
    });
  }
  return {
    request: {
      conversation_id: rec.conversation_id ?? null,
      conversation_key: rec.conversation_key ?? null,
      candidate_uid: rec.candidate_uid ?? null,
      candidate_name: view.displayName !== '姓名未获取' ? view.displayName : null,
      job_title: rec.job_title || null,
      record_id: rec.id,
      ...(recordsAccount ? { records_account: recordsAccount } : {}),
    },
    displayName: view.displayName,
    jobTitle: rec.job_title || '',
    fallbackMessages,
    fallbackExchanged: {
      wechat_exchanged: rec.wechat_exchanged,
      phone_exchanged: rec.phone_exchanged,
      resume_exchanged: rec.resume_exchanged,
      exchanged_wechat: rec.exchanged_wechat,
      exchanged_phone: rec.exchanged_phone,
      exchanged_resume: rec.exchanged_resume,
    },
    fallbackResumeRecord: rec.greeted ? buildGreetModalRecord(rec) : null,
  };
}

type ReplySubTab = 'settings' | 'records';
const REPLY_FILTERS = { all: '全部', sent: '已回复', handoff: '待人工' } as const;
type ReplyFilter = keyof typeof REPLY_FILTERS;


interface ReplyTabProps {
  recordsAccount: string;
  onConfigureMapping?: (title: string) => void;
  onIssueChange?: () => void;
  replyQueue: ReplyQueueEvent;
  initialSubTab?: ReplySubTab;
  initialSentRecords?: SentReplyRecordItem[];
  isGuestOnline?: boolean;
  onClearStaleAlert?: () => void;
  onClearManualReminders?: (scope: ClearManualReminderScope) => Promise<void>;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function ReplyTab({
  recordsAccount,
  onConfigureMapping,
  onIssueChange,
  replyQueue,
  initialSubTab = 'records',
  initialSentRecords,
  isGuestOnline = false,
  onClearStaleAlert,
  onClearManualReminders,
  onNotify,
}: ReplyTabProps): React.JSX.Element {
  const [subTab, setSubTab] = useState<ReplySubTab>(initialSubTab);
  const [filter, setFilter] = useState<ReplyFilter>('all');
  const [scope, setScope] = useState<RecordScope>('recent');
  const [page, setPage] = useState(0);
  const [replyStatus, setReplyStatus] = useState<ReplyHostingStatus | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [forceResult, setForceResult] = useState<ForceCurrentDialogReplyResult | null>(null);
  const [selectedGreetRecord, setSelectedGreetRecord] = useState<GreetingRecordItem | null>(null);
  const [selectedConversation, setSelectedConversation] =
    useState<ReplyConversationTarget | null>(null);

  useEffect(() => {
    setScope('recent');
    setPage(0);
  }, [recordsAccount]);

  const openSentReplyConversation = useCallback(
    (rec: SentReplyRecordItem) => {
      setSelectedConversation(buildSentReplyConversation(rec, recordsAccount));
    },
    [recordsAccount],
  );

  const openTakeoverConversation = useCallback(
    (item: TakeoverItem) => {
      const target = takeoverConversation(item, recordsAccount);
      if (target) setSelectedConversation(target);
      else onNotify('尚未核对会话，请到 BOSS 查看原消息。', 'warn');
    },
    [recordsAccount, onNotify],
  );

  const refreshReplyStatus = useCallback(async () => {
    try {
      const st = await ipc.replyStatus();
      setReplyStatus(st);
    } catch {
      // Ignore if sidecar not yet connected
    }
  }, []);

  const receipts = useReplyReceipts(recordsAccount, subTab === 'records');
  const readRecords = useCallback(
    () =>
      ipc.replyRecordsList({
        ...(recordsAccount ? { records_account: recordsAccount } : {}),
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
    setForceResult(null);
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
      void refreshReplyStatus();
      if (subTab === 'records' || res.ok) {
        void loadReplyRecords();
        void receipts.refresh();
      }
      onNotify(
        res.message || (res.ok ? '已对当前聊天对话框执行自动回复' : '当前对话框未发送回复'),
        res.ok ? 'info' : res.action === 'manual' || res.action === 'skipped' ? 'warn' : 'error',
      );
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      const message = previewOnly
        ? '预览失败，未发送。' + detail
        : '未收到明确的发送结果，请先在 BOSS 中核对，避免重复发送。' + detail;
      setForceResult({
        ok: false, preview_only: previewOnly, action: previewOnly ? 'error' : 'unconfirmed', message,
      });
      onNotify(message, 'error');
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

  const handleClearReplyReminders = async () => {
    setBusyAction('clear_reminders');
    try {
      if (onClearManualReminders) {
        await onClearManualReminders('reply');
      } else {
        await ipc.remindersClearManual('reply', recordsAccount || undefined);
        onNotify('已清空提醒，未解决的岗位和回执仍在待人工', 'info');
      }
      await loadReplyRecords();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const silencePct =
    replyQueue.silence_total_sec > 0
      ? Math.round((replyQueue.silence_remaining_sec / replyQueue.silence_total_sec) * 100)
      : 0;

  const effectiveTakeovers = records?.takeovers ?? [];
  const unmatched = (receipts.data?.items ?? []).filter(r => !effectiveTakeovers.some(i => i.receipt_token === r.token));
  const manualCount = effectiveTakeovers.length + unmatched.length;
  const unmuted = effectiveTakeovers.filter(i => !i.muted).length;
  function refreshIssues() {
    void receipts.refresh();
    void loadReplyRecords();
    onIssueChange?.();
  }
  const sentRecords = records?.sent_records ?? initialSentRecords ?? [];
  const effectivePhase = replyStatus?.state ?? replyQueue.state ?? 'idle';
  const repliedTotal = records?.total ?? (scope === 'recent'
    ? Math.max(sentRecords.length, replyStatus?.stats?.replied ?? replyQueue.stats?.replied ?? 0)
    : sentRecords.length);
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

  const forceStatus = forceResult?.preview_only ? '未发送'
    : forceResult?.ok ? '已发送'
    : forceResult?.action === 'unconfirmed' || forceResult?.reason === 'pending_receipt_verification' ? '待核对'
    : forceResult?.reason === 'message_recalled' ? '消息已撤回' : '未完成';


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
          {(replyQueue.pending_count > 0 || unmuted > 0) && (
            <span className="subtab-badge subtab-badge--warn">
              {replyQueue.pending_count + unmuted}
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

      {subTab === 'records' && !!replyStatus?.recovery_items?.length && (
        <details className="reply-recovery" open={replyStatus.recovery_items.some(item => item.review)}>
          <summary>待补回复 {replyStatus.recovery_items.filter(item => !item.review).length} · 需人工核对 {replyStatus.recovery_items.filter(item => item.review).length}</summary>
          <ul>
            {replyStatus.recovery_items.map((item, i) => (
              <li key={i}>
                <strong>{item.label}</strong>
                <div>{item.review ? '请在 BOSS 核对' : '等待安全重试'} · {item.reason} · 已尝试 {item.attempts} 次</div>
              </li>
            ))}
          </ul>
        </details>
      )}

      {subTab === 'settings' ? (
        <>
          <CollapsibleCard
            title="自动回复控制中心"
            icon={<Zap size={15} className="text-brand" />}
            className="reply-control-card"
            ariaLabel="自动回复实操控制区"
          >
            <div className="card-body-toolbar">
              <span
                className={`collapsible-card__summary collapsible-card__summary--${
                  effectivePhase === 'running' || effectivePhase === 'combined' ? 'ok' : 'neutral'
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
                    {forceStatus}
                    {(forceResult.ok || forceResult.reply_source) && (
                      <> · {formatReplySource(forceResult.reply_source).label}</>
                    )}
                  </span>
                </div>
                {forceResult.question_summary && (
                  <div className="record-card__q">候选人：{forceResult.question_summary}</div>
                )}
                {!forceResult.ok && (
                  <div role="status">{forceResult.message || formatRecordReason(forceResult.reason, '请核对当前会话')}</div>
                )}
                {forceResult.segments?.length ? forceResult.segments.map((text, index) => (
                  <div key={index}>
                    {forceResult.ok && !forceResult.preview_only ? '回复' : '拟回复'} {index + 1} · {text}
                  </div>
                )) : forceResult.reply_text ? (
                  <div>{!forceResult.ok && '拟回复 · '}{forceResult.reply_text}</div>
                ) : forceResult.ok && <div>{forceResult.message}</div>}
              </div>
            )}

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
          </CollapsibleCard>

          <CollapsibleCard
            title="云端知识库与回复策略"
            icon={<ShieldCheck size={15} className="text-ok" />}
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
                <span className="kv-val">请在「托管」页「岗位映射填写」按在招岗位独立勾选</span>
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
              title="已发送自动回复明细"
              icon={<MessageSquareText size={15} className="text-brand" />}
              className="card-grow"
            >
              <div className="card-body-toolbar">
                <span className="collapsible-card__summary collapsible-card__summary--neutral">
                  {records ? `${records.total} 条` : '读取中'}
                </span>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={loadingRecords}
                  onClick={() => void loadReplyRecords()}
                >
                  <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                  刷新记录
                </button>
              </div>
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
                      <article
                        key={rec.id}
                        className="record-card record-card--clickable"
                        data-testid={`reply-record-card-${rec.id}`}
                      >
                        <div className="record-card__top">
                          <div className="record-card__who">
                            <span className="decision-pill decision-pill--sent">已回复</span>
                            {view.exchanged.hasWechat && (
                              <span className="exchange-pill exchange-pill--wechat">已换微信</span>
                            )}
                            {view.exchanged.hasPhone && (
                              <span className="exchange-pill exchange-pill--phone">已换电话</span>
                            )}
                            {view.exchanged.hasResume && (
                              <span className="exchange-pill exchange-pill--resume">已换简历</span>
                            )}
                            {rec.greeted && (
                              <button
                                type="button"
                                className="link-pill link-pill--greeted"
                                title={`已打招呼${rec.greet_job_title ? `（${rec.greet_job_title}）` : ''}${rec.greet_score != null ? ` · ${rec.greet_score}分` : ''}，点击查看当初打招呼的简历快照`}
                                onClick={() => setSelectedGreetRecord(buildGreetModalRecord(rec))}
                              >
                                已打招呼
                              </button>
                            )}
                            <button
                              type="button"
                              className="record-card__alias-btn"
                              title={`点击查看 ${view.displayName} 的完整聊天记录`}
                              onClick={() => openSentReplyConversation(rec)}
                            >
                              <span className="record-card__alias">{view.displayName}</span>
                              <MessageSquareText
                                size={11}
                                className="record-card__resume-icon"
                                aria-hidden="true"
                              />
                            </button>
                            {view.legacyMissing && (
                              <span className="badge badge--neutral">早期记录信息较少</span>
                            )}
                          </div>
                          <span className="record-card__time">{view.timeText}</span>
                        </div>
                        {rec.job_title && (
                          <div className="record-card__job">岗位：{rec.job_title}</div>
                        )}
                        <div className="record-card__exchange" data-testid="reply-exchanged-info">
                          <span className="record-card__exchange-label">已交换信息：</span>
                          {view.exchanged.isEmpty ? (
                            <span className="record-card__exchange-empty">暂无</span>
                          ) : (
                            <span className="record-card__exchange-items">
                              {view.exchanged.items.map((ex) => (
                                <span
                                  key={ex.kind}
                                  className={`exchange-detail-chip exchange-detail-chip--${ex.kind}`}
                                >
                                  {ex.label}
                                </span>
                              ))}
                            </span>
                          )}
                        </div>
                        <div className="record-card__footer-actions">
                          <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            data-testid={`open-chat-history-${rec.id}`}
                            onClick={() => openSentReplyConversation(rec)}
                          >
                            <MessageSquareText size={11} />
                            查看聊天记录
                          </button>
                          <details className="record-details">
                            <summary>查看本条问答</summary>
                            <div className="record-card__job">
                              已交换信息：{view.exchanged.summaryText}
                            </div>
                            {rec.question_summary && (
                              <div className="record-card__q">问：{rec.question_summary}</div>
                            )}
                            <div className="record-card__reason">
                              答：{rec.reply_text || '历史记录未保留回复内容'}
                            </div>
                          </details>
                        </div>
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
              title="当前待人工"
              icon={<MessageSquareWarning size={15} className="text-warn" />}
            >
              <div className="card-body-toolbar">
                <span
                  className={`collapsible-card__summary collapsible-card__summary--${
                    unmuted > 0 ? 'warn' : 'ok'
                  }`}
                >
                  {records ? `${manualCount} 条` : '读取中'}
                </span>
                <div className="btn-inline">
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    data-testid="reply-clear-reminders-btn"
                    disabled={unmuted === 0 || busyAction === 'clear_reminders'}
                    onClick={() => void handleClearReplyReminders()}
                  >
                    <BellOff size={11} />
                    {busyAction === 'clear_reminders' ? '清空中...' : '清空提醒'}
                  </button>
                  {filter === 'handoff' && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      disabled={loadingRecords}
                      onClick={refreshIssues}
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
              </div>
              {receipts.error && <p role="alert">回执暂时无法读取，请稍后刷新。</p>}
              {records && manualCount === 0 && !receipts.error ? (
                <div className="empty-hint empty-hint--ok">
                  <UserCheck size={14} />
                  <span>暂无待处理提醒（当前无待人工接管会话）</span>
                </div>
              ) : (
                <div className="takeover-list">
                  {unmatched.map(r => (
                    <div className="takeover-card" key={r.token}>
                      <strong>{r.candidate_name || '姓名未获取'} · 回复回执待核对</strong>
                      <div className="record-card__job">岗位：{r.job_title || '未知'}</div>
                      <ReplyIssueActions account={recordsAccount} receipt={r} onRefresh={refreshIssues} onNotify={onNotify} />
                    </div>
                  ))}
                  {effectiveTakeovers.map((item) => {
                    const target = takeoverConversation(item, recordsAccount);
                    const receipt = receipts.data?.items.find(r => r.token === item.receipt_token);
                    const candidateLabel =
                      resolveExactCandidateName(
                        item.candidate_display_name,
                        item.candidate_name,
                        item.candidate_alias,
                      ) || '姓名未获取';
                    const timeLabel = formatTakeoverTimestamp(item);
                    return (
                      <div key={item.token || item.id} className="takeover-card takeover-card--clickable">
                        <div className="takeover-top">
                          <MessageSquareWarning size={14} className="text-warn" />
                          <button
                            type="button"
                            className="record-card__alias-btn takeover-title-btn"
                            disabled={!target}
                            title={target ? `点击查看 ${candidateLabel} 的完整聊天记录` : '请到 BOSS 核对会话'}
                            onClick={() => openTakeoverConversation(item)}
                          >
                            <span className="takeover-title">{candidateLabel}</span>
                            <MessageSquareText
                              size={11}
                              className="record-card__resume-icon"
                              aria-hidden="true"
                            />
                          </button>
                          <span className="takeover-time">{timeLabel}</span>
                        </div>
                        {item.token && <>
                          <div className="record-card__job">岗位：{item.job_title || '未知'}</div>
                          <div className={item.issue_kind === 'ambiguous_job_title' ? 'reply-conflict' : undefined}>
                            {formatRecordReason(item.reason, '待人工处理')}
                          </div>
                        </>}
                        <div className="record-card__footer-actions">
                          {target && <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            onClick={() => openTakeoverConversation(item)}
                          >
                            <MessageSquareText size={11} />
                            查看聊天记录
                          </button>}
                          {!item.token && <details className="record-details">
                            <summary>{formatRecordReason(item.reason, '待人工处理')}</summary>
                            <div className="record-card__job">岗位：{item.job_title || '未知'}</div>
                          </details>}
                        </div>
                        <ReplyIssueActions key={receipt?.token ?? item.token} account={recordsAccount}
                          item={item} receipt={receipt} onRefresh={refreshIssues}
                          onConfigureMapping={onConfigureMapping} onNotify={onNotify} />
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
            >
              <div className="card-body-toolbar">
                <span className="collapsible-card__summary collapsible-card__summary--neutral">
                  待处理 {replyQueue.pending_count}
                </span>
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

      <ReplyConversationModal
        target={selectedConversation}
        onClose={() => setSelectedConversation(null)}
        onOpenResume={(rec) => setSelectedGreetRecord(rec)}
      />

      <ResumeScreenshotModal
        record={selectedGreetRecord}
        onClose={() => setSelectedGreetRecord(null)}
      />
    </div>
  );
}
