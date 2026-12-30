import { RECORD_SCOPES, RECORDS_PAGE_SIZE, RecordPagination, RecordScopeTabs, type RecordScope } from './RecordScopeControls';
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useRecordPage } from '../lib/useRecordPage';
import {
  BellOff,
  BookOpen,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  FileImage,
  Filter,
  FolderOpen,
  RefreshCw,
  Sliders,
  UserCheck,
  AlertTriangle,
  SkipForward,
} from 'lucide-react';
import type {
  ClearManualReminderScope,
  DailyMappingResult,
  GreetingRecordItem,
  JobSummary,
  PlatformStatusResult,
  RunStatusResult,
  SelectorCatalogResult,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { copyTextToClipboard, formatGreetingRecordsSummary } from '../lib/logTools';
import { formatRecordReason } from '../lib/recordReasons';
import { greetingRecordView, resolveExchangedInfo } from '../lib/recordMeta';
import { describeActiveWordbookSource, resolveWordbookVersionText } from '../lib/wordbookNotice';
import { CollapsibleCard } from './CollapsibleCard';
import { JobsTab } from './JobsTab';
import { ResumeScreenshotModal } from './ResumeScreenshotModal';
import { WordbookVersionNotice } from './WordbookVersionNotice';

export type GreetingSubTab = 'settings' | 'records';
type DecisionFilter = 'all' | 'sent' | 'skipped' | 'review';


export type GreetingView = { subTab: GreetingSubTab; filter: DecisionFilter; scope: RecordScope; page: number };

interface GreetingTabProps {
  savedView?: GreetingView;
  onViewChange?: (view: GreetingView) => void;
  recordsAccount: string;
  initialSubTab?: GreetingSubTab;
  initialItems?: GreetingRecordItem[];
  runStatus: RunStatusResult;
  jobs: JobSummary[];
  selectedJobId: string;
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult | null;
  onSelectJobId: (id: string) => void;
  onJobUpdated: (job: JobSummary) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onRefreshEffectiveWordbook?: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onOpenAuthGate: () => void;
  onClearManualReminders?: (scope: ClearManualReminderScope) => Promise<void>;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

function formatRecordTime(raw: string): string {
  if (!raw) return '--:--:--';
  const d = new Date(raw);
  if (!Number.isNaN(d.getTime())) {
    return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  }
  const m = raw.match(/\d{2}:\d{2}:\d{2}/);
  return m ? m[0] : raw.slice(-8);
}

function decisionBadgeMeta(decision: string): { label: string; cls: string } {
  switch (decision) {
    case 'sent':
      return { label: '已招呼', cls: 'decision-pill--sent' };
    case 'skipped':
      return { label: '已跳过', cls: 'decision-pill--skipped' };
    case 'review':
      return { label: '转人工', cls: 'decision-pill--review' };
    case 'unknown':
      return { label: '待确认', cls: 'decision-pill--review' };
    default:
      return { label: decision || '已处理', cls: 'decision-pill--skipped' };
  }
}

export function GreetingTab({
  recordsAccount,
  initialSubTab = 'records',
  savedView,
  onViewChange,
  initialItems,
  runStatus,
  jobs,
  selectedJobId,
  platformStatus,
  selectorCatalog,
  onSelectJobId,
  onJobUpdated,
  onRefreshSelectorCatalog,
  onRefreshEffectiveWordbook,
  onMappingConfirmed,
  onOpenAuthGate,
  onClearManualReminders,
  onNotify,
}: GreetingTabProps): React.JSX.Element {
  const [subTab, setSubTab] = useState<GreetingSubTab>(savedView?.subTab ?? initialSubTab);
  const [filter, setFilter] = useState<DecisionFilter>(savedView?.filter ?? 'all');
  const [scope, setScope] = useState<RecordScope>(savedView?.scope ?? 'recent');
  const [page, setPage] = useState(savedView?.page ?? 0);
  const [summaryCopied, setSummaryCopied] = useState<boolean>(false);
  const [refreshingWb, setRefreshingWb] = useState<boolean>(false);
  const [clearingReminders, setClearingReminders] = useState<boolean>(false);
  const [clearedLocally, setClearedLocally] = useState<boolean>(false);
  const [selectedResumeRecord, setSelectedResumeRecord] = useState<GreetingRecordItem | null>(null);
  const [offlineSectionOpen, setOfflineSectionOpen] = useState<boolean>(
    Boolean(platformStatus.offline_mode),
  );

  // The parent keys this tab by platform and BOSS identity. Keep choices only,
  // so switching away still unmounts the modal and stops the records poll.
  useEffect(() => {
    onViewChange?.({ subTab, filter, scope, page });
  }, [subTab, filter, scope, page, onViewChange]);

  const activeMapping = platformStatus.active_mapping;
  const activeWordbook =
    runStatus.active_wordbook ??
    platformStatus.active_wordbook ??
    activeMapping?.effective_wordbook ??
    null;

  const readRecords = useCallback(() => ipc.runGreetingRecords({
    ...(recordsAccount ? { records_account: recordsAccount } : {}),
    decision: filter,
    scope,
    limit: RECORDS_PAGE_SIZE,
    offset: page * RECORDS_PAGE_SIZE,
  }), [filter, scope, page, recordsAccount]);
  const { data: recordsData, error: recordsError, loading: loadingRecords, refresh: loadRecords } =
    useRecordPage(readRecords, subTab === 'records', scope === 'recent' ? runStatus.run_id : null);

  useEffect(() => {
    if (recordsData && page > 0 && page * RECORDS_PAGE_SIZE >= recordsData.counts[filter]) setPage(0);
  }, [recordsData, filter, page]);

  const handleCopySummary = async () => {
    if (items.length === 0) {
      onNotify('当前筛选条件下暂无可复制的决策明细', 'warn');
      return;
    }
    const label = recordsData?.scope_label || RECORD_SCOPES[scope];
    const summary = formatGreetingRecordsSummary(items, label);
    const ok = await copyTextToClipboard(summary);
    if (!ok) {
      onNotify('写入系统剪贴板失败', 'warn');
      return;
    }
    setSummaryCopied(true);
    window.setTimeout(() => setSummaryCopied(false), 2000);
    onNotify(`已复制 ${items.length} 条招呼决策摘要到剪贴板`, 'info');
  };

  const handleRefreshWordbook = async () => {
    if (!onRefreshEffectiveWordbook) return;
    setRefreshingWb(true);
    try {
      await onRefreshEffectiveWordbook();
      onNotify('已同步当前映射岗位的最新云端词库', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setRefreshingWb(false);
    }
  };

  const handleSwitchOfflineMode = async (offline: boolean) => {
    try {
      await ipc.platformStatus({ set_offline_mode: offline });
      onNotify(offline ? '已切换至本机离线模式' : '已退出本机离线模式，请连接云端平台', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    }
  };

  const counts = recordsData?.counts ?? {
    all: 0,
    sent: runStatus.stats.greeted,
    skipped: runStatus.stats.skipped ?? 0,
    review: runStatus.stats.review ?? runStatus.stats.takeover,
    unknown: 0,
  };
  const rawReviewReminders =
    recordsData?.review_reminder_count ??
    recordsData?.counts?.review_unread ??
    runStatus.stats.review_unread ??
    runStatus.stats.review ??
    runStatus.stats.takeover ??
    0;
  const reviewReminderCount = clearedLocally && recordsData?.review_reminder_count === undefined ? 0 : rawReviewReminders;

  useEffect(() => {
    if (recordsData && (recordsData.review_reminder_count ?? 0) > 0) {
      setClearedLocally(false);
    }
  }, [recordsData]);

  const handleClearGreetingReminders = async () => {
    setClearingReminders(true);
    try {
      if (onClearManualReminders) {
        await onClearManualReminders('greeting');
      } else {
        await ipc.remindersClearManual('greeting', recordsAccount || undefined);
        onNotify('已清空招呼转人工提醒', 'info');
      }
      setClearedLocally(true);
      await loadRecords();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setClearingReminders(false);
    }
  };

  const items: GreetingRecordItem[] = useMemo(
    () => recordsData?.items ?? initialItems ?? [],
    [recordsData, initialItems],
  );

  return (
    <div className="tab-stack">
      {/* Sub-navigation: 招呼设置 / 招呼记录 */}
      <div className="subtab-bar" role="tablist" aria-label="招呼子功能切换">
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'records'}
          className={`subtab-btn ${subTab === 'records' ? 'is-active' : ''}`}
          onClick={() => setSubTab('records')}
        >
          <BookOpen size={12} />
          <span>招呼记录</span>
          {reviewReminderCount > 0 && (
            <span className="subtab-badge subtab-badge--warn" title="待处理转人工提醒数" data-testid="greeting-subtab-review-badge">
              {reviewReminderCount}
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
          <span>招呼设置</span>
        </button>
      </div>

      {subTab === 'settings' ? (
        <>
          {/* Cloud Wordbook & Effective Rules Summary */}
          <CollapsibleCard
            title="云端岗位与实时词库"
            icon={<BookOpen size={15} className="text-brand" />}
          >
            <div className="card-body-toolbar">
              <span className="collapsible-card__summary collapsible-card__summary--neutral">
                {resolveWordbookVersionText(activeWordbook, '未同步')}
              </span>
              {onRefreshEffectiveWordbook && activeMapping && (
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={refreshingWb}
                  onClick={() => void handleRefreshWordbook()}
                >
                  <RefreshCw size={11} className={refreshingWb ? 'spin' : ''} />
                  刷新词库
                </button>
              )}
            </div>
            {activeWordbook && (
              <WordbookVersionNotice
                platformBaseUrl={platformStatus.base_url}
                activeWordbook={activeWordbook}
                onNotify={onNotify}
              />
            )}

            <div className="kv-list">
              <div className="kv-row">
                <span className="kv-label">当前打招呼岗位</span>
                <span className="kv-val">
                  {activeMapping?.boss_published_title || runStatus.active_job_title || '尚未选定映射岗位'}
                </span>
              </div>
              <div className="kv-row">
                <span className="kv-label">生效词库来源</span>
                <span className="kv-val">
                  {activeWordbook
                    ? describeActiveWordbookSource(activeWordbook, '云端实时词库')
                    : platformStatus.offline_mode
                      ? '本机离线词库'
                      : '登录后按映射岗位自动拉取'}
                </span>
              </div>
              <div className="kv-row">
                <span className="kv-label">岗位筛选范围</span>
                <span className="kv-val kv-val--ok">严格仅检开放中岗位（自动跳过关闭岗位）</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">每日招呼额度</span>
                <span className="kv-val">在托管页按岗位查看和调整</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">托管节奏与避重</span>
                <span className="kv-val">拟人阅读节拍 · 同事沟通避重</span>
              </div>
            </div>
          </CollapsibleCard>

          {/* Local Offline Mode & Full Job Wordbook Manager */}
          <CollapsibleCard
            title="词库同步与本机离线模式"
            icon={<FolderOpen size={15} className="text-brand" />}
            open={offlineSectionOpen}
            onToggle={setOfflineSectionOpen}
            className="advanced-card"
          >
            <div className="card-row">
              <span className="field-label">
                当前模式：{platformStatus.offline_mode ? '本机离线模式' : '云端实时同步'}
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                onClick={() => void handleSwitchOfflineMode(!platformStatus.offline_mode)}
              >
                {platformStatus.offline_mode ? '切回云端模式' : '切换离线模式'}
              </button>
            </div>
            <JobsTab
              jobs={jobs}
              selectedJobId={selectedJobId}
              platformStatus={platformStatus}
              selectorCatalog={selectorCatalog}
              onSelectJobId={onSelectJobId}
              onJobUpdated={onJobUpdated}
              onRefreshSelectorCatalog={onRefreshSelectorCatalog}
              onMappingConfirmed={onMappingConfirmed}
              onOpenAuthGate={onOpenAuthGate}
              onNotify={onNotify}
            />
          </CollapsibleCard>
        </>
      ) : (
        /* 招呼记录 detailed ledger table */
        <CollapsibleCard
          title="自动招呼决策明细"
          icon={<BookOpen size={15} className="text-brand" />}
          className="card-grow"
        >
          <div className="card-body-toolbar">
            <span className="collapsible-card__summary collapsible-card__summary--neutral">
              {recordsData ? `${counts[filter]} 条` : '读取中'}
            </span>
            <div className="log-actions">
              <button
                type="button"
                className={`btn btn-secondary btn-xs ${summaryCopied ? 'btn-copied' : ''}`}
                disabled={items.length === 0 && !summaryCopied}
                title="复制当前展示的招呼决策明细摘要"
                onClick={() => void handleCopySummary()}
              >
                {summaryCopied ? <Check size={11} /> : <Copy size={11} />}
                {summaryCopied ? '已复制' : '复制摘要'}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={loadingRecords}
                onClick={() => void loadRecords()}
              >
                <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                刷新
              </button>
            </div>
          </div>

          <RecordScopeTabs value={scope} onChange={(next) => {
            if (next === scope) return;
            setPage(0);
            setScope(next);
          }} />

          {/* Filter Pills */}
          <div className="filter-pill-row" role="group" aria-label="按决策筛选招呼记录">
            {(
              [
                { key: 'all', label: '全部', count: counts.all },
                { key: 'sent', label: '已招呼', count: counts.sent },
                { key: 'skipped', label: '已跳过', count: counts.skipped },
                { key: 'review', label: '转人工', count: counts.review },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                aria-pressed={filter === opt.key}
                className={`filter-pill ${filter === opt.key ? 'is-active' : ''} ${
                  opt.key === 'review' && opt.count > 0 ? 'filter-pill--warn' : ''
                }`}
                onClick={() => {
                  if (filter === opt.key) return;
                  setPage(0);
                  setFilter(opt.key);
                }}
              >
                <Filter size={10} />
                <span>{opt.label}</span>
                {recordsData && <span className="filter-pill__num">{opt.count}</span>}
              </button>
            ))}
          </div>

          <div className="manual-reminder-bar" data-testid="greeting-manual-reminder-bar">
            <span className={`manual-reminder-bar__text ${reviewReminderCount > 0 ? 'is-warn' : ''}`}>
              {reviewReminderCount > 0
                ? `待处理转人工提醒：${reviewReminderCount} 条`
                : '暂无待处理提醒'}
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              data-testid="greeting-clear-reminders-btn"
              disabled={reviewReminderCount === 0 || clearingReminders}
              onClick={() => void handleClearGreetingReminders()}
            >
              <BellOff size={11} />
              {clearingReminders ? '清空中...' : '清空提醒'}
            </button>
          </div>

          {recordsError && <div className="empty-hint" role="status">{recordsError}</div>}
          {items.length === 0 && !recordsError ? (
            <div className="empty-hint" role="status">
              {!recordsData
                ? '正在从本地台账读取招呼记录...'
                : '当前筛选条件下暂无招呼记录，开始托管后每条候选人判定与原因都会实时记录在此。'}
            </div>
          ) : items.length > 0 ? (
            <div className="record-list" aria-label="自动招呼明细列表">
              {items.map((item) => {
                const badge = decisionBadgeMeta(item.decision);
                const view = greetingRecordView(item);
                const exchanged = resolveExchangedInfo(item);
                return (
                  <article key={item.id} className="record-card record-card--clickable">
                    <div className="record-card__top">
                      <div className="record-card__who">
                        <span className={`decision-pill ${badge.cls}`}>
                          {item.decision === 'sent' && <CheckCircle2 size={10} />}
                          {item.decision === 'skipped' && <SkipForward size={10} />}
                          {item.decision === 'review' && <AlertTriangle size={10} />}
                          {badge.label}
                        </span>
                        {item.replied && (
                          <span
                            className="link-pill link-pill--replied"
                            title={`已沟通过${item.reply_count ? `（${item.reply_count} 条回复）` : ''}`}
                          >
                            已沟通
                          </span>
                        )}
                        {exchanged.hasWechat && (
                          <span className="exchange-pill exchange-pill--wechat">已换微信</span>
                        )}
                        {exchanged.hasPhone && (
                          <span className="exchange-pill exchange-pill--phone">已换电话</span>
                        )}
                        {exchanged.hasResume && (
                          <span className="exchange-pill exchange-pill--resume">已换简历</span>
                        )}
                        <button
                          type="button"
                          className="record-card__alias-btn"
                          title={`点击查看 ${view.displayName} 的截图简历与红绿关键词高亮`}
                          onClick={() => setSelectedResumeRecord(item)}
                        >
                          <span className="record-card__alias">{view.displayName}</span>
                          <FileImage size={11} className="record-card__resume-icon" aria-hidden="true" />
                        </button>
                        {item.score !== null && (
                          <span className="record-card__score">{item.score}分</span>
                        )}
                      </div>
                      <span className="record-card__time">
                        <Clock size={10} />
                        {formatRecordTime(item.timestamp)}
                        {item.duration_seconds !== null ? ` · ${item.duration_seconds.toFixed(1)}s` : ''}
                      </span>
                    </div>

                    {item.job_title && (
                      <div className="record-card__job">岗位：{item.job_title}</div>
                    )}

                    <button
                      type="button"
                      className="record-card__reason-btn"
                      onClick={() => setSelectedResumeRecord(item)}
                    >
                      <div className="record-card__reason">{formatRecordReason(item.reason_zh, badge.label)}</div>
                    </button>

                    <details className="record-details">
                      <summary>判定详情</summary>
                      <div className="record-card__job">{view.chatLinkLabel}</div>
                      {!exchanged.isEmpty && (
                        <div className="record-card__job">已交换信息：{exchanged.summaryText}</div>
                      )}

                      {(item.hits.length > 0 || item.negative_hits.length > 0) && (
                        <div className="record-card__chips">
                          {item.hits.map((w) => (
                            <span key={`pos-${w}`} className="kw-chip kw-chip--pos">
                              +{w}
                            </span>
                          ))}
                          {item.negative_hits.map((w) => (
                            <span key={`neg-${w}`} className="kw-chip kw-chip--neg">
                              -{w}
                            </span>
                          ))}
                        </div>
                      )}
                    </details>
                  </article>
                );
              })}
            </div>
          ) : null}

          <RecordPagination page={page} total={counts[filter]} loading={loadingRecords} onChange={setPage} />

          {items.length > 0 && (
            <div className="record-footer-hint">
              <UserCheck size={11} />
              <span>已保留 BOSS 候选人原名与判定原因便于复盘调优（敏感信息与联系方式已自动隐藏）。</span>
            </div>
          )}
        </CollapsibleCard>
      )}

      <ResumeScreenshotModal
        record={selectedResumeRecord}
        onClose={() => setSelectedResumeRecord(null)}
      />
    </div>
  );
}
