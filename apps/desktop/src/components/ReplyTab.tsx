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
  Send,
  ShieldCheck,
  Sliders,
  Square,
  UserCheck,
  Zap,
} from 'lucide-react';
import type {
  ClearManualReminderScope,
  FollowupConfig,
  FollowupDateRange,
  FollowupStatusResult,
  ForceCurrentDialogReplyResult,
  GreetingRecordItem,
  ReplyConversationMessage,
  ReplyHostingStatus,
  ReplyQueueEvent,
  SentReplyRecordItem,
  TakeoverItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { useRecordPage } from '../lib/useRecordPage';
import { formatRecordReason } from '../lib/recordReasons';
import {
  formatReplySource,
  formatTakeoverTimestamp,
  replyRecordView,
  resolveExactCandidateName,
} from '../lib/recordMeta';
import { CollapsibleCard } from './CollapsibleCard';
import { FocusSafeInput } from './FocusSafeField';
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

export function isValidFollowupTime(raw: string): boolean {
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(raw || '').trim());
}

type ReplySubTab = 'settings' | 'records';
const REPLY_FILTERS = { all: '全部', sent: '已回复', handoff: '待人工' } as const;
type ReplyFilter = keyof typeof REPLY_FILTERS;

const FOLLOWUP_DATE_RANGES: ReadonlyArray<{ key: FollowupDateRange; label: string }> = [
  { key: 'today', label: '今日' },
  { key: 'recent_3d', label: '近三日' },
  { key: 'all', label: '所有' },
];

const DEFAULT_FOLLOWUP_CONFIG: FollowupConfig = {
  date_range: 'today',
  reply_peer_read_unreplied: true,
  reply_we_unreplied: true,
  followup_after_greeting: true,
  followup_at_time_enabled: false,
  followup_at_time: '18:00',
};

function followupStageLabel(stage: string): string {
  switch (stage) {
    case 'scanning':
      return '扫描会话列表';
    case 'scrolling':
      return '向下翻页扫描';
    case 'opening':
      return '打开目标会话';
    case 'syncing_history':
      return '同步全量聊天';
    case 'replying':
      return '生成并发送跟进';
    case 'finished':
      return '本轮已完成';
    case 'stopped':
      return '已手动停止';
    case 'frozen':
      return '异常已冻结';
    case 'error':
      return '执行异常';
    default:
      return '待机';
  }
}

function followupStateBadge(state: string): { label: string; tone: 'neutral' | 'ok' | 'warn' | 'err' } {
  switch (state) {
    case 'running':
      return { label: '跟进中', tone: 'ok' };
    case 'stopping':
      return { label: '停止中', tone: 'warn' };
    case 'completed':
      return { label: '已完成', tone: 'ok' };
    case 'stopped':
      return { label: '已停止', tone: 'neutral' };
    case 'frozen':
      return { label: '已冻结', tone: 'err' };
    case 'error':
      return { label: '异常', tone: 'err' };
    default:
      return { label: '待机', tone: 'neutral' };
  }
}

interface ReplyTabProps {
  recordsAccount: string;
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
  const [followupConfig, setFollowupConfig] = useState<FollowupConfig>(DEFAULT_FOLLOWUP_CONFIG);
  const [followupStatus, setFollowupStatus] = useState<FollowupStatusResult | null>(null);
  const [followupOpen, setFollowupOpen] = useState<boolean>(true);
  const [selectedGreetRecord, setSelectedGreetRecord] = useState<GreetingRecordItem | null>(null);
  const [selectedConversation, setSelectedConversation] =
    useState<ReplyConversationTarget | null>(null);

  useEffect(() => {
    setScope('recent');
    setPage(0);
  }, [recordsAccount]);

  const openSentReplyConversation = useCallback(
    (rec: SentReplyRecordItem) => {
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
          reply_source_label: view.source.label,
          timestamp: view.timeText,
          sent_at: rec.sent_at ?? null,
        });
      }
      setSelectedConversation({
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
      });
    },
    [recordsAccount],
  );

  const openTakeoverConversation = useCallback(
    (item: TakeoverItem) => {
      const candidateLabel =
        resolveExactCandidateName(
          item.candidate_display_name,
          item.candidate_name,
          item.candidate_alias,
        ) || '姓名未获取';
      setSelectedConversation({
        request: {
          conversation_id: item.conversation_id ?? null,
          candidate_name: candidateLabel !== '姓名未获取' ? candidateLabel : null,
          job_title: item.job_title || null,
          ...(recordsAccount ? { records_account: recordsAccount } : {}),
        },
        displayName: candidateLabel,
        jobTitle: item.job_title || '',
      });
    },
    [recordsAccount],
  );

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

  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;

    void Promise.allSettled([ipc.followupConfigGet(), ipc.followupStatus()]).then(
      ([cfgRes, stRes]) => {
        if (!active) return;
        if (cfgRes.status === 'fulfilled' && cfgRes.value?.ok) {
          setFollowupConfig({
            ...DEFAULT_FOLLOWUP_CONFIG,
            ...(cfgRes.value.config ?? cfgRes.value),
          });
        }
        if (stRes.status === 'fulfilled' && stRes.value?.ok) {
          setFollowupStatus(stRes.value);
          if (stRes.value.config) {
            setFollowupConfig((prev) => ({ ...prev, ...stRes.value.config }));
          }
        }
      },
    );

    void ipc
      .onFollowupProgress((payload) => {
        if (!active || !payload) return;
        setFollowupStatus(payload);
        if (payload.config) {
          setFollowupConfig((prev) => ({ ...prev, ...payload.config }));
        }
      })
      .then((stop) => {
        if (active) unlisten = stop;
        else stop();
      })
      .catch(() => {});

    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const handleFollowupConfigPatch = async (patch: Partial<FollowupConfig>) => {
    const next = { ...followupConfig, ...patch };
    setFollowupConfig(next);
    const toSave: Partial<FollowupConfig> = { ...patch };
    if (
      toSave.followup_at_time !== undefined &&
      !isValidFollowupTime(toSave.followup_at_time)
    ) {
      delete toSave.followup_at_time;
    }
    if (Object.keys(toSave).length === 0) return;
    try {
      const saved = await ipc.followupConfigSave(toSave);
      if (saved?.ok && saved.config) {
        setFollowupConfig((prev) => ({
          ...prev,
          ...saved.config,
          ...(patch.followup_at_time !== undefined && !isValidFollowupTime(patch.followup_at_time)
            ? { followup_at_time: patch.followup_at_time }
            : {}),
        }));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    }
  };

  const handleFollowupStart = async () => {
    if (isGuestOnline) {
      onNotify('当前账号无法启动跟进回复', 'warn');
      return;
    }
    if (
      followupConfig.followup_at_time_enabled &&
      !isValidFollowupTime(followupConfig.followup_at_time)
    ) {
      onNotify('定时跟进时间格式错误，请输入 24 小时制 HH:MM（如 18:00）', 'warn');
      return;
    }
    setBusyAction('followup_start');
    try {
      await ipc.followupConfigSave({
        date_range: followupConfig.date_range,
        reply_peer_read_unreplied: followupConfig.reply_peer_read_unreplied,
        reply_we_unreplied: followupConfig.reply_we_unreplied,
        followup_after_greeting: followupConfig.followup_after_greeting,
        followup_at_time_enabled: followupConfig.followup_at_time_enabled,
        ...(isValidFollowupTime(followupConfig.followup_at_time)
          ? { followup_at_time: followupConfig.followup_at_time.trim() }
          : {}),
      });
      const res = await ipc.followupStart({
        date_range: followupConfig.date_range,
        reply_peer_read_unreplied: followupConfig.reply_peer_read_unreplied,
        reply_we_unreplied: followupConfig.reply_we_unreplied,
        trigger: 'manual',
      });
      setFollowupStatus(res);
      onNotify(
        res.already_running ? '跟进回复正在运行中' : res.message || '已启动跟进回复',
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleFollowupStop = async () => {
    setBusyAction('followup_stop');
    try {
      const res = await ipc.followupStop();
      setFollowupStatus(res);
      onNotify(res.message || '已请求停止跟进回复', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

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

  const handleClearReplyReminders = async () => {
    setBusyAction('clear_reminders');
    try {
      if (onClearManualReminders) {
        await onClearManualReminders('reply');
      } else {
        await ipc.remindersClearManual('reply', recordsAccount || undefined);
        onNotify('已清空回复待接管提醒', 'info');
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
  const sentRecords = records?.sent_records ?? initialSentRecords ?? [];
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

  const followupState = followupStatus?.state || 'idle';
  const followupRunning = followupState === 'running' || followupState === 'stopping';
  const followupBadge = followupStateBadge(followupState);
  const followupStats = followupStatus?.stats;
  const followupRepliedTotal =
    (followupStats?.replied_we_unreplied ?? 0) + (followupStats?.replied_peer_read ?? 0);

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
          {/* Collapsible Followup Reply Card (unified exclusively inside Reply -> Settings) */}
          <CollapsibleCard
            title="跟进回复"
            icon={<Send size={15} className="text-brand" />}
            open={followupOpen}
            onToggle={setFollowupOpen}
            className="followup-card"
            ariaLabel="跟进回复面板"
            testId="followup-reply-card"
          >
            <div className="card-body-toolbar">
              <span className={`collapsible-card__summary collapsible-card__summary--${followupBadge.tone}`}>
                {followupRunning
                  ? `${followupBadge.label} · 已跟进 ${followupRepliedTotal}`
                  : followupBadge.label}
              </span>
            </div>
            <div className="followup-range-row">
              <span className="field-label">日期范围</span>
              <div className="dashboard-scope-switch followup-range-switch" role="group" aria-label="跟进回复日期范围">
                {FOLLOWUP_DATE_RANGES.map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    aria-pressed={followupConfig.date_range === opt.key}
                    disabled={followupRunning}
                    className={`dashboard-scope-btn ${
                      followupConfig.date_range === opt.key ? 'is-active' : ''
                    }`}
                    onClick={() => void handleFollowupConfigPatch({ date_range: opt.key })}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="followup-checks-row">
              <label className="job-action-check">
                <input
                  type="checkbox"
                  checked={followupConfig.reply_peer_read_unreplied}
                  disabled={followupRunning}
                  onChange={(e) =>
                    void handleFollowupConfigPatch({ reply_peer_read_unreplied: e.target.checked })
                  }
                />
                <span>对方已读未回</span>
              </label>
              <label className="job-action-check">
                <input
                  type="checkbox"
                  checked={followupConfig.reply_we_unreplied}
                  disabled={followupRunning}
                  onChange={(e) =>
                    void handleFollowupConfigPatch({ reply_we_unreplied: e.target.checked })
                  }
                />
                <span>我方未回</span>
              </label>
            </div>

            <div className="followup-trigger-box" data-testid="reply-followup-triggers">
              <label className="job-action-check followup-trigger-row">
                <input
                  type="checkbox"
                  checked={followupConfig.followup_after_greeting}
                  disabled={followupRunning}
                  onChange={(e) =>
                    void handleFollowupConfigPatch({ followup_after_greeting: e.target.checked })
                  }
                />
                <span>在招呼结束后跟进回复</span>
              </label>
              <div className="followup-trigger-time-row">
                <label className="job-action-check">
                  <input
                    type="checkbox"
                    checked={followupConfig.followup_at_time_enabled}
                    disabled={followupRunning}
                    onChange={(e) =>
                      void handleFollowupConfigPatch({ followup_at_time_enabled: e.target.checked })
                    }
                  />
                  <span>在</span>
                </label>
                <FocusSafeInput
                  type="text"
                  inputMode="numeric"
                  className={`followup-time-input ${
                    followupConfig.followup_at_time_enabled &&
                    !isValidFollowupTime(followupConfig.followup_at_time)
                      ? 'is-invalid'
                      : ''
                  }`}
                  aria-label="每日定时跟进时间"
                  placeholder="18:00"
                  maxLength={5}
                  disabled={followupRunning}
                  value={followupConfig.followup_at_time}
                  onChange={(e) =>
                    void handleFollowupConfigPatch({ followup_at_time: e.target.value })
                  }
                />
                <span className="followup-trigger-suffix">跟进回复</span>
              </div>
              {followupConfig.followup_at_time_enabled &&
                !isValidFollowupTime(followupConfig.followup_at_time) && (
                  <div className="followup-time-error" role="alert">
                    请输入有效 24 小时制时间（HH:MM，如 18:00）
                  </div>
                )}
            </div>

            <div className="followup-legend-hint">
              自动跳过【送达】未读对话，并自动向下翻页扫描设定日期范围内的【已读】未回（询问顾虑并引导加微）与待回复对话
            </div>

            <div className="followup-action-row">
              {!followupRunning ? (
                <button
                  type="button"
                  className="btn btn-primary btn-sm full-width"
                  disabled={busyAction !== null || isGuestOnline}
                  onClick={() => void handleFollowupStart()}
                >
                  <Play size={13} />
                  {busyAction === 'followup_start' ? '正在启动跟进回复...' : '启动跟进回复'}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-danger btn-sm full-width"
                  disabled={busyAction !== null || followupState === 'stopping'}
                  onClick={() => void handleFollowupStop()}
                >
                  <Square size={12} />
                  {followupState === 'stopping' || busyAction === 'followup_stop'
                    ? '正在停止跟进...'
                    : '停止跟进'}
                </button>
              )}
            </div>

            {followupStatus && (
              <div className="followup-status-box" data-testid="followup-status-box">
                <div className="followup-status-head">
                  <span className="followup-status-stage">
                    阶段：{followupStageLabel(followupStatus.current_stage)}
                  </span>
                  {followupStatus.current_candidate && (
                    <span className="followup-status-candidate" title={followupStatus.current_candidate}>
                      当前：{followupStatus.current_candidate}
                      {followupStatus.current_job_title ? `（${followupStatus.current_job_title}）` : ''}
                    </span>
                  )}
                </div>
                {followupStatus.message && (
                  <div className="followup-status-msg">{followupStatus.message}</div>
                )}
                <div className="followup-stats-grid">
                  <span className="followup-stat-chip">
                    已翻页 <strong>{followupStats?.pages_scanned ?? 0}</strong>
                  </span>
                  <span className="followup-stat-chip">
                    已扫描 <strong>{followupStats?.scanned ?? 0}</strong>
                  </span>
                  <span className="followup-stat-chip">
                    已同步聊天 <strong>{followupStats?.history_synced ?? 0}</strong>
                  </span>
                  <span className="followup-stat-chip followup-stat-chip--ok">
                    已跟进 <strong>{followupRepliedTotal}</strong>
                  </span>
                  <span className="followup-stat-chip">
                    跳过送达 <strong>{followupStats?.skipped_sent_unread ?? 0}</strong>
                  </span>
                  <span className="followup-stat-chip followup-stat-chip--brand">
                    触发加微 <strong>{followupStats?.exchange_triggered ?? 0}</strong>
                  </span>
                </div>
              </div>
            )}
          </CollapsibleCard>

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
                    {(forceResult.ok || forceResult.reply_source) && (
                      <> · {formatReplySource(forceResult.reply_source).label}</>
                    )}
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
                            <span
                              className={`reply-source-pill ${view.source.pillClass}`}
                              data-reply-source={view.source.kind}
                            >
                              {view.source.label}
                            </span>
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
                            <div className="record-card__job">回复来源：{view.source.label}</div>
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
                    effectiveTakeovers.length > 0 ? 'warn' : 'ok'
                  }`}
                >
                  {records ? `${effectiveTakeovers.length} 条` : '读取中'}
                </span>
                <div className="btn-inline">
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs"
                    data-testid="reply-clear-reminders-btn"
                    disabled={effectiveTakeovers.length === 0 || busyAction === 'clear_reminders'}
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
              </div>
              {records && effectiveTakeovers.length === 0 ? (
                <div className="empty-hint empty-hint--ok">
                  <UserCheck size={14} />
                  <span>暂无待处理提醒（当前无待人工接管会话）</span>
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
                      <div key={item.id} className="takeover-card takeover-card--clickable">
                        <div className="takeover-top">
                          <MessageSquareWarning size={14} className="text-warn" />
                          <button
                            type="button"
                            className="record-card__alias-btn takeover-title-btn"
                            title={`点击查看 ${candidateLabel} 的完整聊天记录`}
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
                        <div className="record-card__footer-actions">
                          <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            onClick={() => openTakeoverConversation(item)}
                          >
                            <MessageSquareText size={11} />
                            查看聊天记录
                          </button>
                          <details className="record-details">
                            <summary>{formatRecordReason(item.reason, '待人工处理')}</summary>
                            <div className="record-card__job">岗位：{item.job_title || '未知'}</div>
                          </details>
                        </div>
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
