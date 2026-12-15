import { RECORD_SCOPES, RECORDS_PAGE_SIZE, RecordPagination, RecordScopeTabs, type RecordScope } from './RecordScopeControls';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpen,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Filter,
  FolderOpen,
  RefreshCw,
  Sliders,
  Sparkles,
  UserCheck,
  AlertTriangle,
  SkipForward,
  ChevronDown,
} from 'lucide-react';
import type {
  DailyMappingResult,
  GreetingRecordItem,
  GreetingRecordsResult,
  JobSummary,
  PlatformStatusResult,
  RunStatusResult,
  SelectorCatalogResult,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { copyTextToClipboard, formatGreetingRecordsSummary } from '../lib/logTools';
import { greetingRecordView } from '../lib/recordMeta';
import { JobsTab } from './JobsTab';
import { WordbookVersionNotice } from './WordbookVersionNotice';

export type GreetingSubTab = 'settings' | 'records';
type DecisionFilter = 'all' | 'sent' | 'skipped' | 'review';


interface GreetingTabProps {
  initialSubTab?: GreetingSubTab;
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
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

function formatRecordTime(raw: string): string {
  if (!raw) return '--:--:--';
  const d = new Date(raw);
  if (!Number.isNaN(d.getTime())) {
    return d.toLocaleTimeString('zh-CN', { hour12: false });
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
  initialSubTab = 'settings',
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
  onNotify,
}: GreetingTabProps): React.JSX.Element {
  const [subTab, setSubTab] = useState<GreetingSubTab>(initialSubTab);
  const [filter, setFilter] = useState<DecisionFilter>('all');
  const [scope, setScope] = useState<RecordScope>('recent');
  const [page, setPage] = useState(0);
  const recordsRequest = useRef(0);
  const [recordsData, setRecordsData] = useState<GreetingRecordsResult | null>(null);
  const [loadingRecords, setLoadingRecords] = useState<boolean>(false);
  const [summaryCopied, setSummaryCopied] = useState<boolean>(false);
  const [refreshingWb, setRefreshingWb] = useState<boolean>(false);
  const [offlineSectionOpen, setOfflineSectionOpen] = useState<boolean>(
    Boolean(platformStatus.offline_mode),
  );

  useEffect(() => {
    setSubTab(initialSubTab);
  }, [initialSubTab]);

  const activeMapping = platformStatus.active_mapping;
  const activeWordbook =
    runStatus.active_wordbook ??
    platformStatus.active_wordbook ??
    activeMapping?.effective_wordbook ??
    null;

  const loadRecords = useCallback(
    async (dec: DecisionFilter = filter, targetScope: RecordScope = scope) => {
      const request = ++recordsRequest.current;
      setLoadingRecords(true);
      try {
        const res = await ipc.runGreetingRecords({
          decision: dec,
          scope: targetScope,
          limit: RECORDS_PAGE_SIZE,
          offset: page * RECORDS_PAGE_SIZE,
        });
        if (request !== recordsRequest.current) return;
        setRecordsData(res);
        if (page > 0 && page * RECORDS_PAGE_SIZE >= (res.counts[dec] ?? 0)) setPage(0);
      } catch (err) {
        if (request !== recordsRequest.current) return;
        onNotify(
          `读取招呼记录失败：${err instanceof Error ? err.message : String(err)}`,
          'warn',
        );
      } finally {
        if (request === recordsRequest.current) setLoadingRecords(false);
      }
    },
    [filter, scope, page, onNotify],
  );

  useEffect(() => {
    if (subTab !== 'records') return;
    void loadRecords(filter, scope);
    const timer = setInterval(() => void loadRecords(filter, scope), 5000);
    return () => { clearInterval(timer); ++recordsRequest.current; };
  }, [subTab, filter, scope, loadRecords, runStatus.run_id, runStatus.stats.viewed, runStatus.stats.greeted, runStatus.stats.review]);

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

  const items: GreetingRecordItem[] = useMemo(() => recordsData?.items ?? [], [recordsData]);

  return (
    <div className="tab-stack">
      {/* Sub-navigation: 招呼设置 / 招呼记录 */}
      <div className="subtab-bar" role="tablist" aria-label="招呼子功能切换">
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
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'records'}
          className={`subtab-btn ${subTab === 'records' ? 'is-active' : ''}`}
          onClick={() => setSubTab('records')}
        >
          <BookOpen size={12} />
          <span>招呼记录</span>
          {counts.review > 0 && (
            <span className="subtab-badge subtab-badge--warn" title="转人工记录数">
              {counts.review}
            </span>
          )}
        </button>
      </div>

      {subTab === 'settings' ? (
        <>
          {/* Cloud Wordbook & Effective Rules Summary */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">云端岗位与实时词库</div>
              <div className="btn-inline">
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
                    ? `${activeWordbook.display_label}（v${activeWordbook.published_version}）`
                    : platformStatus.offline_mode
                      ? '本机离线 Markdown 词库'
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
                <span className="kv-label">AI 整体复盘</span>
                <span className="kv-val">
                  <Sparkles size={11} className="inline-icon" />{' '}
                  {platformStatus.cloud_ai_ready
                    ? '云端 DeepSeek 复盘已就绪（按词库规则自动触发）'
                    : '使用本机配置或登录后自动启用'}
                </span>
              </div>
              <div className="kv-row">
                <span className="kv-label">托管节奏与避重</span>
                <span className="kv-val">单简历 ≥8s · 连打 5 次休 35s · 同事沟通避重</span>
              </div>
            </div>
          </section>

          {/* Local Offline Mode & Full Job Wordbook Manager */}
          <section className="card advanced-card">
            <button
              type="button"
              className="advanced-toggle"
              aria-expanded={offlineSectionOpen}
              onClick={() => setOfflineSectionOpen((prev) => !prev)}
            >
              <div className="advanced-toggle__left">
                <FolderOpen size={14} className="advanced-toggle__icon" />
                <div className="advanced-toggle__text">
                  <span className="advanced-toggle__title">词库同步与本机离线模式</span>
                  <span className="advanced-toggle__sub">
                    查看云端词库列表、切换离线模式或微调本地 Markdown 规则开关
                  </span>
                </div>
              </div>
              <ChevronDown
                size={14}
                className={`advanced-toggle__chevron ${offlineSectionOpen ? 'is-open' : ''}`}
              />
            </button>

            {offlineSectionOpen && (
              <div className="advanced-body">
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
              </div>
            )}
          </section>
        </>
      ) : (
        /* 招呼记录 detailed ledger table */
        <section className="card card-grow">
          <div className="card-row log-panel-header">
            <div className="card-header-mini">自动招呼决策明细</div>
            <div className="log-actions">
              <button
                type="button"
                className={`btn btn-secondary btn-xs ${summaryCopied ? 'btn-copied' : ''}`}
                disabled={items.length === 0 && !summaryCopied}
                title="复制当前展示的脱敏决策明细摘要"
                onClick={() => void handleCopySummary()}
              >
                {summaryCopied ? <Check size={11} /> : <Copy size={11} />}
                {summaryCopied ? '已复制' : '复制摘要'}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={loadingRecords}
                onClick={() => void loadRecords(filter, scope)}
              >
                <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                刷新
              </button>
            </div>
          </div>

          <RecordScopeTabs value={scope} onChange={(next) => {
            if (next === scope) return;
            ++recordsRequest.current;
            setRecordsData(null);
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
                className={`filter-pill ${filter === opt.key ? 'is-active' : ''} ${
                  opt.key === 'review' && opt.count > 0 ? 'filter-pill--warn' : ''
                }`}
                onClick={() => {
                  if (filter === opt.key) return;
                  ++recordsRequest.current;
                  setRecordsData(null);
                  setPage(0);
                  setFilter(opt.key);
                }}
              >
                <Filter size={10} />
                <span>{opt.label}</span>
                <span className="filter-pill__num">{opt.count}</span>
              </button>
            ))}
          </div>

          {items.length === 0 ? (
            <div className="empty-hint">
              {loadingRecords
                ? '正在从本地台账读取招呼记录...'
                : '当前筛选条件下暂无招呼记录，开始托管后每条候选人判定与原因都会实时记录在此。'}
            </div>
          ) : (
            <div className="record-list" aria-label="自动招呼明细列表">
              {items.map((item) => {
                const badge = decisionBadgeMeta(item.decision);
                const view = greetingRecordView(item);
                return (
                  <article key={item.id} className="record-card">
                    <div className="record-card__top">
                      <div className="record-card__who">
                        <span className={`decision-pill ${badge.cls}`}>
                          {item.decision === 'sent' && <CheckCircle2 size={10} />}
                          {item.decision === 'skipped' && <SkipForward size={10} />}
                          {item.decision === 'review' && <AlertTriangle size={10} />}
                          {badge.label}
                        </span>
                        <span className="record-card__alias">{view.displayName}</span>
                        {view.maskedSource && (
                          <span className="badge badge--neutral">来源已脱敏</span>
                        )}
                        {view.missingNameHint && (
                          <span className="badge badge--neutral">历史仅含脱敏</span>
                        )}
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

                    <div className="record-card__reason">{item.reason_zh}</div>

                    <div className="record-card__job">{view.chatLinkLabel}</div>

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
                  </article>
                );
              })}
            </div>
          )}

          <RecordPagination page={page} total={counts[filter]} loading={loadingRecords} onChange={setPage} />

          {items.length > 0 && (
            <div className="record-footer-hint">
              <UserCheck size={11} />
              <span>已自动脱敏候选人隐私，仅保留判定摘要与原因便于复盘调优。</span>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
