import { mappingWordbookLabel } from '../lib/wordbookNotice';
import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  BarChart3,
  BookOpen,
  Briefcase,
  CheckCircle2,
  Circle,
  Clock,
  ExternalLink,
  Layers,
  Loader2,
  RefreshCw,
  Sparkles,
  Target,
  Zap,
} from 'lucide-react';
import type {
  BossPublishedJob,
  BossPublishedJobsResult,
  DailyMappingResult,
  PerformanceSyncStatus,
  PlatformStatusResult,
  SelectorCatalogResult,
  SelectorCompanyGroup,
  SelectorJobItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';
import { WordbookVersionNotice } from './WordbookVersionNotice';
import { GreetingQuotaField } from './GreetingQuotaField';

interface BossJobMappingPanelProps {
  platformStatus: PlatformStatusResult;
  catalog: SelectorCatalogResult | null;
  publishedJobs: BossPublishedJob[];
  publishedJobsMeta: Omit<BossPublishedJobsResult, 'jobs'> | null;
  publishedJobsLoading?: boolean;
  publishedJobsDisabled?: boolean;
  performanceSync: PerformanceSyncStatus | null;
  performanceSyncing?: boolean;
  isHostingRunning?: boolean;
  onFetchPublishedJobs: () => Promise<void>;
  onSyncPerformance: (force?: boolean) => Promise<void>;
  onWakeBoss: () => Promise<void>;
  onRefreshCatalog: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

interface RowDraft {
  companyId: number | null;
  jobId: number | null;
  replyEnabled: boolean;
  saving: boolean;
  justSavedLabel: string | null;
  error: string | null;
  suggested: boolean;
}

/** Suggest the best matching cloud (company, job) pair for an unmapped BOSS published job. */
function findBestSuggestion(
  bossJob: BossPublishedJob,
  companies: SelectorCompanyGroup[],
): { companyId: number; jobId: number } | null {
  if (companies.length === 0) return null;
  const targetTitle = (bossJob.title || '').trim().toLowerCase();
  const targetCompany = (bossJob.company || '').trim().toLowerCase();
  if (!targetTitle) return null;

  let bestScore = 0;
  let bestPair: { companyId: number; jobId: number } | null = null;

  for (const comp of companies) {
    const compName = (comp.company_name || '').trim().toLowerCase();
    const compBonus =
      targetCompany && (compName.includes(targetCompany) || targetCompany.includes(compName))
        ? 30
        : 0;
    for (const job of comp.jobs) {
      const jt = (job.title || '').trim().toLowerCase();
      let score = compBonus;
      if (jt === targetTitle) {
        score += 100;
      } else if (jt.includes(targetTitle) || targetTitle.includes(jt)) {
        score += 70;
      } else {
        // Character overlap heuristic for similar titles (e.g. "数控车床工" vs "数控车床操作工")
        let overlap = 0;
        for (const ch of targetTitle) {
          if (ch.trim() && jt.includes(ch)) overlap += 1;
        }
        const ratio = overlap / Math.max(1, targetTitle.length);
        if (ratio >= 0.5) {
          score += Math.round(ratio * 50);
        }
      }
      if (score > bestScore) {
        bestScore = score;
        bestPair = { companyId: comp.company_id, jobId: job.job_id };
      }
    }
  }
  return bestScore >= 40 ? bestPair : null;
}

/**
 * Real-time BOSS Published Jobs <-> Cloud Company & Job Mapping Library.
 * Every change immediately persists to cloud API, reloads active wordbook + RAG context,
 * and safely hot-swaps an active hosting loop without restarting.
 */
export function BossJobMappingPanel({
  platformStatus,
  catalog,
  publishedJobs,
  publishedJobsMeta,
  publishedJobsLoading = false,
  publishedJobsDisabled = false,
  performanceSync,
  performanceSyncing = false,
  isHostingRunning = false,
  onFetchPublishedJobs,
  onSyncPerformance,
  onWakeBoss,
  onRefreshCatalog,
  onMappingConfirmed,
  onNotify,
}: BossJobMappingPanelProps): React.JSX.Element {
  const companies = useMemo(() => catalog?.items ?? [], [catalog?.items]);
  const dailyMappings = useMemo(() => platformStatus.daily_mappings ?? [], [platformStatus.daily_mappings]);
  const activeMapping = platformStatus.active_mapping;
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode && !platformStatus.is_guest,
  );

  const [busyTop, setBusyTop] = useState<'fetch' | 'catalog' | 'wake' | null>(null);
  const [drafts, setDrafts] = useState<Record<string, RowDraft>>({});

  const titleCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const job of publishedJobs) {
      for (const title of new Set([job.title, ...(job.title_aliases ?? [])])) {
        counts.set(title, (counts.get(title) ?? 0) + 1);
      }
    }
    return counts;
  }, [publishedJobs]);

  const savedByJobKey = useMemo(() => {
    const saved = new Map<string, DailyMappingResult>();
    const available = [...dailyMappings, ...(activeMapping ? [activeMapping] : [])];
    for (const job of publishedJobs) {
      if (titleCounts.get(job.title) !== 1) continue;
      const exact = available.find((mapping) => mapping.boss_published_title === job.title);
      const aliases = new Set(available.filter((mapping) => (
        titleCounts.get(mapping.boss_published_title) === 1 &&
        job.title_aliases?.includes(mapping.boss_published_title)
      )).map((mapping) => mapping.boss_published_title));
      const match = exact ?? (aliases.size === 1
        ? available.find((mapping) => aliases.has(mapping.boss_published_title))
        : undefined);
      if (match) saved.set(job.key, match);
    }
    return saved;
  }, [publishedJobs, titleCounts, dailyMappings, activeMapping]);

  const companyOptions: SearchableSelectOption[] = useMemo(
    () =>
      companies.map((comp) => ({
        value: String(comp.company_id),
        label: comp.company_name,
        sublabel: `${comp.city ? `${comp.city} · ` : ''}${comp.jobs.length} 个在招岗`,
        keywords: [comp.company_code, comp.city].filter(Boolean),
      })),
    [companies],
  );

  const jobOptionsByCompany = useMemo(() => {
    const map = new Map<number, SearchableSelectOption[]>();
    for (const comp of companies) {
      map.set(
        comp.company_id,
        comp.jobs.map((job: SelectorJobItem) => ({
          value: String(job.job_id),
          label: job.title,
          sublabel: job.salary_structure || job.work_location || undefined,
          badge: job.wordbook ? `v${job.wordbook.version}` : undefined,
          badgeTone: job.rag_sync.rag_ready ? 'ok' : 'brand',
          keywords: [job.job_code, job.work_location, job.wordbook?.title || ''].filter(Boolean),
        })),
      );
    }
    return map;
  }, [companies]);

  // Hydrate row drafts from saved daily_mappings or smart suggestions whenever jobs/catalog update
  useEffect(() => {
    if (publishedJobs.length === 0) return;
    setDrafts((prev) => {
      const next: Record<string, RowDraft> = { ...prev };
      for (const bJob of publishedJobs) {
        const saved = savedByJobKey.get(bJob.key);
        const existing = next[bJob.key];

        if (saved) {
          if (!existing || (!existing.saving && existing.jobId !== saved.job_id)) {
            next[bJob.key] = {
              companyId: saved.company_id,
              jobId: saved.job_id,
              replyEnabled: saved.reply_enabled !== false,
              saving: false,
              justSavedLabel: existing?.justSavedLabel ?? null,
              error: null,
              suggested: false,
            };
          }
        } else if (!existing) {
          const suggestion = findBestSuggestion(bJob, companies);
          next[bJob.key] = {
            companyId: suggestion?.companyId ?? null,
            jobId: suggestion?.jobId ?? null,
            replyEnabled: true,
            saving: false,
            justSavedLabel: null,
            error: null,
            suggested: suggestion !== null,
          };
        }
      }
      return next;
    });
  }, [publishedJobs, savedByJobKey, companies]);

  const applyLiveMapping = async (
    bJob: BossPublishedJob,
    companyId: number,
    jobId: number,
    replyEnabled: boolean,
  ) => {
    if (titleCounts.get(bJob.title) !== 1) return;
    const comp = companies.find((c) => c.company_id === companyId);
    const job = comp?.jobs.find((j) => j.job_id === jobId);
    if (!comp || !job) return;

    setDrafts((prev) => ({
      ...prev,
      [bJob.key]: {
        companyId,
        jobId,
        replyEnabled,
        saving: true,
        justSavedLabel: null,
        error: null,
        suggested: false,
      },
    }));

    try {
      const accLabel = publishedJobsMeta?.account_label || '当前BOSS账号';
      const mapping = await ipc.platformConfirmMapping({
        boss_account_label: accLabel,
        boss_published_title: savedByJobKey.get(bJob.key)?.boss_published_title ?? bJob.title,
        company_id: comp.company_id,
        job_id: job.job_id,
        wordbook_id: job.wordbook?.id ?? null,
        reply_enabled: replyEnabled,
        boss_job_status: bJob.status_label || bJob.status,
        boss_city: bJob.city || undefined,
        boss_salary: bJob.salary || undefined,
        viewed_me_count:
          typeof bJob.viewed_me_count === 'number' ? bJob.viewed_me_count : undefined,
        chatted_count:
          typeof bJob.chatted_count === 'number' ? bJob.chatted_count : undefined,
        interested_count:
          typeof bJob.interested_count === 'number' ? bJob.interested_count : undefined,
      });
      onMappingConfirmed(mapping);
      setDrafts((prev) => ({
        ...prev,
        [bJob.key]: {
          companyId: mapping.company_id,
          jobId: mapping.job_id,
          replyEnabled: mapping.reply_enabled,
          saving: false,
          justSavedLabel: mapping.hot_reloaded ? '已热切生效' : '已实时生效',
          error: null,
          suggested: false,
        },
      }));
      onNotify(
        mapping.hot_reloaded
          ? `已实时热切映射与词库：${bJob.title} ⇄ ${comp.company_name} · ${job.title}`
          : `映射已实时生效：${bJob.title} ⇄ ${comp.company_name} · ${job.title}`,
        'info',
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setDrafts((prev) => ({
        ...prev,
        [bJob.key]: {
          ...(prev[bJob.key] ?? {
            companyId,
            jobId,
            replyEnabled,
            suggested: false,
          }),
          saving: false,
          justSavedLabel: null,
          error: msg,
        },
      }));
      onNotify(`映射实时保存失败：${msg}`, 'error');
    }
  };

  const handleCompanySelect = (bJob: BossPublishedJob, rawCompanyId: string) => {
    if (!rawCompanyId) {
      setDrafts((prev) => ({
        ...prev,
        [bJob.key]: {
          companyId: null,
          jobId: null,
          replyEnabled: prev[bJob.key]?.replyEnabled ?? true,
          saving: false,
          justSavedLabel: null,
          error: null,
          suggested: false,
        },
      }));
      return;
    }
    const nextCompId = Number(rawCompanyId);
    const comp = companies.find((c) => c.company_id === nextCompId);
    const firstJob = comp?.jobs[0] ?? null;
    const replyEnabled = drafts[bJob.key]?.replyEnabled ?? true;

    if (firstJob && isPlatformOnline) {
      void applyLiveMapping(bJob, nextCompId, firstJob.job_id, replyEnabled);
    } else {
      setDrafts((prev) => ({
        ...prev,
        [bJob.key]: {
          companyId: nextCompId,
          jobId: firstJob?.job_id ?? null,
          replyEnabled,
          saving: false,
          justSavedLabel: null,
          error: null,
          suggested: false,
        },
      }));
    }
  };

  const handleJobSelect = (bJob: BossPublishedJob, rawJobId: string) => {
    const current = drafts[bJob.key];
    if (!rawJobId || !current?.companyId) return;
    const nextJobId = Number(rawJobId);
    const replyEnabled = current.replyEnabled;
    if (isPlatformOnline) {
      void applyLiveMapping(bJob, current.companyId, nextJobId, replyEnabled);
    }
  };

  const handleReplyToggle = (bJob: BossPublishedJob, checked: boolean) => {
    const current = drafts[bJob.key];
    setDrafts((prev) => ({
      ...prev,
      [bJob.key]: {
        companyId: current?.companyId ?? null,
        jobId: current?.jobId ?? null,
        replyEnabled: checked,
        saving: false,
        justSavedLabel: null,
        error: null,
        suggested: current?.suggested ?? false,
      },
    }));
    if (current?.companyId && current?.jobId && isPlatformOnline) {
      void applyLiveMapping(bJob, current.companyId, current.jobId, checked);
    }
  };

  const handleFetchClick = async () => {
    setBusyTop('fetch');
    try {
      await onFetchPublishedJobs();
    } finally {
      setBusyTop(null);
    }
  };

  const handleCatalogClick = async () => {
    setBusyTop('catalog');
    try {
      await onRefreshCatalog();
      onNotify('已刷新云端企业与岗位目录', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyTop(null);
    }
  };

  const handleWakeClick = async () => {
    setBusyTop('wake');
    try {
      await onWakeBoss();
    } finally {
      setBusyTop(null);
    }
  };

  if (!isPlatformOnline) {
    return <></>;
  }

  return (
    <section className="card boss-mapping-card" aria-label="BOSS 已发布岗位实时云端映射库">
      <div className="card-row">
        <div className="cloud-selector__head">
          <Briefcase size={13} className="text-brand" />
          <span className="card-header-mini">BOSS 岗位 ⇄ 云端映射库</span>
          {publishedJobs.length > 0 && (
            <span className="count-pill">{publishedJobs.length}</span>
          )}
        </div>
        <div className="btn-inline">
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={publishedJobsDisabled || busyTop !== null || performanceSyncing || publishedJobsLoading}
            onClick={() => void handleFetchClick()}
            title="从当前已登录的 BOSS 账号拉取全部已发布岗位、实时指标与昨日业绩"
          >
            <RefreshCw size={11} className={publishedJobsLoading ? 'spin' : ''} />
            拉取岗位
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={busyTop !== null}
            onClick={() => void handleCatalogClick()}
            title="刷新云端企业与统一岗位目录"
          >
            <Layers size={11} className={busyTop === 'catalog' ? 'spin' : ''} />
            云端库
          </button>
        </div>
      </div>

      <div className="boss-mapping-sub">
        <Zap size={11} />
        <span>
          {isHostingRunning
            ? '修改映射后自动热切换当前词库与 RAG 上下文，无需重启'
            : '支持中文 / 拼音 / 首字母搜索，选中即实时同步云端并切换打招呼目标'}
        </span>
      </div>

      <WordbookVersionNotice
        platformBaseUrl={platformStatus.base_url}
        activeWordbook={platformStatus.active_wordbook}
        onNotify={onNotify}
      />

      {publishedJobs.length === 0 ? (
        <div className="boss-mapping-empty">
          <div className="boss-mapping-empty__text" role="status">
            {publishedJobsLoading
              ? '正在读取 BOSS 岗位…'
              : publishedJobsMeta?.message ||
                '请先通过「一键自检」或「拉取岗位」读取 BOSS 岗位，再确认云端映射以设置今日总目标。'}
          </div>
          <div className="btn-inline">
            {(publishedJobsMeta?.action_hint === 'wake_boss' ||
              publishedJobsMeta?.code === 'boss_not_running' ||
              publishedJobsMeta?.code === 'boss_tray_hidden') && (
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                disabled={busyTop !== null}
                onClick={() => void handleWakeClick()}
              >
                <ExternalLink size={11} />
                唤起 BOSS
              </button>
            )}
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={publishedJobsDisabled || busyTop !== null || publishedJobsLoading}
              onClick={() => void handleFetchClick()}
            >
              <RefreshCw size={11} className={publishedJobsLoading ? 'spin' : ''} />
              立即拉取 BOSS 岗位
            </button>
          </div>
        </div>
      ) : (
        <div className="boss-mapping-list">
          {publishedJobs.map((bJob) => {
            const ambiguous = titleCounts.get(bJob.title) !== 1;
            const draft = ambiguous ? undefined : drafts[bJob.key];
            const savedRecord = savedByJobKey.get(bJob.key);
            const isCurrentTarget =
              Boolean(savedRecord) &&
              activeMapping?.boss_published_title === savedRecord?.boss_published_title &&
              activeMapping?.job_id === (draft?.jobId ?? savedRecord?.job_id);
            const isSynced =
              Boolean(savedRecord) &&
              draft?.jobId === savedRecord?.job_id &&
              draft?.companyId === savedRecord?.company_id &&
              !draft?.saving;
            const jobOpts =
              draft?.companyId != null
                ? jobOptionsByCompany.get(draft.companyId) ?? []
                : [];
            const selectedCloudComp = companies.find(
              (c) => c.company_id === draft?.companyId,
            );
            const selectedCloudJob = selectedCloudComp?.jobs.find(
              (j) => j.job_id === draft?.jobId,
            );
            const subtitleParts = [bJob.company, bJob.city, bJob.salary].filter(Boolean);
            const hasMetrics =
              Boolean(bJob.metrics_available) ||
              typeof bJob.viewed_me_count === 'number' ||
              typeof bJob.chatted_count === 'number' ||
              typeof bJob.interested_count === 'number';
            const statusTone =
              bJob.status === 'active'
                ? 'active'
                : bJob.status === 'pending'
                  ? 'pending'
                  : 'inactive';

            return (
              <div
                key={bJob.key}
                className={`boss-map-row ${isCurrentTarget ? 'is-active-target' : ''}`}
              >
                <div className="boss-map-row__head">
                  <div className="boss-map-row__title-wrap">
                    <div className="boss-map-row__title-line">
                      <span className="boss-map-row__title" title={bJob.title}>
                        {bJob.title}
                      </span>
                      <span className={`boss-job-status-tag boss-job-status-tag--${statusTone}`}>
                        {bJob.status_label || '开放中'}
                      </span>
                    </div>
                    {subtitleParts.length > 0 && (
                      <span className="boss-map-row__meta">{subtitleParts.join(' · ')}</span>
                    )}
                    {hasMetrics && (
                      <div
                        className="boss-map-row__metrics"
                        aria-label={`看过我 ${bJob.viewed_me_count ?? 0}，沟通过 ${bJob.chatted_count ?? 0}，感兴趣 ${bJob.interested_count ?? 0}`}
                      >
                        <span>
                          看过我 <strong>{bJob.viewed_me_count ?? 0}</strong>
                        </span>
                        <span className="boss-map-row__metric-sep" aria-hidden="true">
                          ·
                        </span>
                        <span>
                          沟通过 <strong>{bJob.chatted_count ?? 0}</strong>
                        </span>
                        <span className="boss-map-row__metric-sep" aria-hidden="true">
                          ·
                        </span>
                        <span>
                          感兴趣 <strong>{bJob.interested_count ?? 0}</strong>
                        </span>
                      </div>
                    )}
                  </div>

                  <div className="boss-map-row__status">
                    {ambiguous ? (
                      <span className="cloud-pill cloud-pill--warn">同名岗位需人工核对</span>
                    ) : draft?.saving ? (
                      <span className="cloud-pill cloud-pill--brand">
                        <Loader2 size={10} className="spin" />
                        同步中
                      </span>
                    ) : isSynced ? (
                      <span className="cloud-pill cloud-pill--ok">
                        <CheckCircle2 size={10} />
                        {draft?.justSavedLabel || '已同步'}
                      </span>
                    ) : draft?.suggested ? (
                      <span className="cloud-pill cloud-pill--warn">
                        <Sparkles size={10} />
                        建议匹配
                      </span>
                    ) : (
                      <span className="cloud-pill cloud-pill--muted">待映射</span>
                    )}
                  </div>
                </div>

                <div className="boss-map-row__selectors">
                  <div className="boss-map-row__field">
                    <span className="boss-map-row__field-lbl">云端企业</span>
                    <SearchableSelect
                      compact
                      clearable
                      ariaLabel={`为 ${bJob.title} 选择云端企业`}
                      value={draft?.companyId != null ? String(draft.companyId) : ''}
                      options={companyOptions}
                      placeholder="搜企业（支持首字母）"
                      searchPlaceholder="输中文 / 拼音 / 首字母..."
                      disabled={ambiguous || draft?.saving || companies.length === 0}
                      onChange={(val) => handleCompanySelect(bJob, val)}
                    />
                  </div>
                  <div className="boss-map-row__field">
                    <span className="boss-map-row__field-lbl">云端岗位</span>
                    <SearchableSelect
                      compact
                      ariaLabel={`为 ${bJob.title} 选择云端岗位`}
                      value={draft?.jobId != null ? String(draft.jobId) : ''}
                      options={jobOpts}
                      placeholder={
                        draft?.companyId == null ? '请先选企业' : '搜岗位（支持首字母）'
                      }
                      searchPlaceholder="输岗位名 / 首字母..."
                      disabled={ambiguous || draft?.saving || draft?.companyId == null || jobOpts.length === 0}
                      onChange={(val) => handleJobSelect(bJob, val)}
                    />
                  </div>
                </div>

                {savedRecord ? (
                  <GreetingQuotaField
                    key={JSON.stringify([platformStatus.base_url, platformStatus.user?.id, platformStatus.user?.username, savedRecord.job_id, savedRecord.boss_published_title])}
                    jobId={`cloud:${savedRecord.job_id}`}
                    jobTitle={savedRecord.boss_published_title}
                    showReceipt={isCurrentTarget}
                    onNotify={onNotify}
                  />
                ) : (
                  <small role="status">
                    {ambiguous
                      ? '请先核对同名岗位，确认唯一映射后可设置今日总目标。'
                      : draft?.saving
                        ? '正在保存岗位映射，保存后可设置今日总目标。'
                        : '请确认云端企业和岗位映射，再设置今日总目标。'}
                  </small>
                )}

                <div className="boss-map-row__foot">
                  <div className="boss-map-row__foot-left">
                    <button
                      type="button"
                      className={`boss-target-radio ${isCurrentTarget ? 'is-selected' : ''}`}
                      disabled={
                        draft?.saving ||
                        isCurrentTarget ||
                        draft?.companyId == null ||
                        draft?.jobId == null
                      }
                      title={
                        isCurrentTarget
                          ? '当前托管打招呼使用的目标岗位'
                          : draft?.companyId != null && draft?.jobId != null
                            ? '切换为当前打招呼目标岗位'
                            : '请先选择云端企业与岗位'
                      }
                      onClick={() => {
                        if (draft?.companyId && draft?.jobId) {
                          void applyLiveMapping(
                            bJob,
                            draft.companyId,
                            draft.jobId,
                            draft.replyEnabled,
                          );
                        }
                      }}
                    >
                      {isCurrentTarget ? <Target size={11} /> : <Circle size={11} />}
                      <span>{isCurrentTarget ? '当前打招呼目标' : '设为打招呼目标'}</span>
                    </button>

                    <label className="boss-map-row__reply-toggle">
                      <input
                        type="checkbox"
                        checked={!ambiguous && (draft?.replyEnabled ?? true)}
                        disabled={ambiguous || draft?.saving}
                        onChange={(e) => handleReplyToggle(bJob, e.target.checked)}
                      />
                      <span>自动回复</span>
                    </label>
                  </div>

                  <div className="boss-map-row__foot-right">
                    {selectedCloudJob && (
                      <span
                        className={`mini-meta-tag ${
                          selectedCloudJob.rag_sync.rag_ready ? 'is-ok' : 'is-muted'
                        }`}
                      >
                        <BookOpen size={10} />
                        {mappingWordbookLabel(selectedCloudJob.wordbook)}
                        {selectedCloudJob.rag_sync.rag_ready ? ' · RAG 就绪' : ''}
                      </span>
                    )}

                    {draft?.suggested && draft.companyId && draft.jobId && (
                      <button
                        type="button"
                        className="btn btn-primary btn-xs"
                        disabled={draft.saving}
                        onClick={() =>
                          void applyLiveMapping(
                            bJob,
                            draft.companyId!,
                            draft.jobId!,
                            draft.replyEnabled,
                          )
                        }
                      >
                        采纳并生效
                      </button>
                    )}
                  </div>
                </div>

                {draft?.error && (
                  <div className="boss-map-row__error" role="alert">
                    <AlertCircle size={11} />
                    <span>{draft.error}</span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Minimalist 1-Line Yesterday Performance Sync Strip */}
      <div
        className={`perf-sync-bar ${performanceSync?.synced || performanceSync?.uploaded ? 'is-synced' : ''}`}
        role="status"
        aria-live="polite"
      >
        <div
          className="perf-sync-bar__info"
          title={
            performanceSync?.all_jobs_metrics
              ? `我看过 ${performanceSync.all_jobs_metrics.viewed_by_me ?? '未采集'} · 看过我 ${performanceSync.all_jobs_metrics.viewed_me ?? '未采集'} · 我打招呼 ${performanceSync.all_jobs_metrics.greeted_by_me ?? '未采集'} · 牛人新招呼 ${performanceSync.all_jobs_metrics.candidate_new_greetings ?? '未采集'} · 我沟通 ${performanceSync.all_jobs_metrics.chatted_by_me ?? '未采集'} · 收获简历 ${performanceSync.all_jobs_metrics.resumes_received ?? '未采集'} · 交换电话微信 ${performanceSync.all_jobs_metrics.exchanged_contact ?? '未采集'} · 接受面试 ${performanceSync.all_jobs_metrics.interview_accepted ?? '未采集'}`
              : '采集 BOSS「数据」页昨日全部 8 项业绩并上报云端 SQL'
          }
        >
          {performanceSyncing ? (
            <Loader2 size={12} className="spin text-brand" />
          ) : performanceSync?.synced || performanceSync?.uploaded ? (
            <CheckCircle2 size={12} className="text-ok" />
          ) : performanceSync ? (
            <Clock size={12} className="text-muted" />
          ) : (
            <BarChart3 size={12} className="text-muted" />
          )}
          <span className="perf-sync-bar__text">
            {performanceSyncing
              ? '正在采集昨日业绩数据...'
              : performanceSync?.synced || performanceSync?.uploaded
                ? `昨日业绩(${performanceSync.stat_date})已同步`
                : performanceSync?.stat_date
                  ? performanceSync.message || `昨日业绩(${performanceSync.stat_date})待同步`
                  : '昨日业绩待同步'}
          </span>
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-xs perf-sync-bar__btn"
          disabled={performanceSyncing || busyTop !== null}
          onClick={() => void onSyncPerformance(true)}
          title="重新采集 BOSS 数据页前一天（回查昨日）全部个人业绩并同步云端"
        >
          <RefreshCw size={10} className={performanceSyncing ? 'spin' : ''} />
          重采昨日业绩
        </button>
      </div>
    </section>
  );
}
