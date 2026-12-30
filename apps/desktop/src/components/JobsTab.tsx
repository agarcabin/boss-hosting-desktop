import React, { useEffect, useMemo, useState } from 'react';
import {
  BookOpen,
  Building2,
  CheckCircle2,
  Cloud,
  FileText,
  FolderOpen,
  Layers,
  Save,
  Search,
  X,
} from 'lucide-react';
import type {
  DailyMappingResult,
  JobDetail,
  JobSummary,
  JobSwitches,
  PlatformStatusResult,
  SelectorCatalogResult,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { filterPinyinItems } from '../lib/pinyin';
import { mappingWordbookLabel } from '../lib/wordbookNotice';
import { FocusSafeInput } from './FocusSafeField';
import { CollapsibleCard } from './CollapsibleCard';
import { CloudJobSelectorCard } from './CloudJobSelectorCard';

interface JobsTabProps {
  jobs: JobSummary[];
  selectedJobId: string;
  platformStatus: PlatformStatusResult;
  selectorCatalog: SelectorCatalogResult | null;
  onSelectJobId: (id: string) => void;
  onJobUpdated: (updated: JobSummary) => void;
  onRefreshSelectorCatalog: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onOpenAuthGate: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function JobsTab({
  jobs,
  selectedJobId,
  platformStatus,
  selectorCatalog,
  onSelectJobId,
  onJobUpdated,
  onRefreshSelectorCatalog,
  onMappingConfirmed,
  onOpenAuthGate,
  onNotify,
}: JobsTabProps): React.JSX.Element {
  const isOfflineMode = Boolean(platformStatus.offline_mode);
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode,
  );
  const cloudCompanies = selectorCatalog?.items ?? [];
  const activeId = selectedJobId || jobs[0]?.id || '';
  const activeJob = jobs.find((j) => j.id === activeId) ?? null;

  const [draft, setDraft] = useState<JobSwitches | null>(activeJob?.switches ?? null);
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const [saving, setSaving] = useState(false);
  const [catalogSearch, setCatalogSearch] = useState('');

  const filteredCloudCompanies = useMemo(() => {
    const q = catalogSearch.trim();
    if (!q) return cloudCompanies;
    return cloudCompanies
      .map((comp) => {
        const compMatched =
          filterPinyinItems([comp], q, (c) => c.company_name, (c) => [c.city, c.company_code])
            .length > 0;
        if (compMatched) return comp;
        const matchedJobs = filterPinyinItems(
          comp.jobs,
          q,
          (j) => j.title,
          (j) => [j.job_code, j.work_location, j.wordbook?.title || '', j.status === 'paused' ? '临时停招' : ''],
        );
        if (matchedJobs.length === 0) return null;
        return { ...comp, jobs: matchedJobs };
      })
      .filter((c): c is NonNullable<typeof c> => c !== null);
  }, [cloudCompanies, catalogSearch]);

  const groupedByCompany = useMemo(() => {
    const map = new Map<string, JobSummary[]>();
    for (const job of jobs) {
      const list = map.get(job.company) ?? [];
      list.push(job);
      map.set(job.company, list);
    }
    return Array.from(map.entries());
  }, [jobs]);

  useEffect(() => {
    if (!activeId) {
      setDraft(null);
      setDetail(null);
      return;
    }
    const found = jobs.find((j) => j.id === activeId);
    if (found) {
      setDraft({ ...found.switches });
    }
    let cancelled = false;
    void ipc
      .jobsGet(activeId)
      .then((res) => {
        if (!cancelled) {
          setDetail(res);
          setDraft({ ...res.switches });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setDetail(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeId, jobs]);

  const handleSaveSwitches = async () => {
    if (!activeId || !draft) return;
    setSaving(true);
    try {
      const updated = await ipc.jobsUpdateSwitches(activeId, draft);
      onJobUpdated(updated);
      onNotify('岗位快捷规则开关已保存', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleOpenJobsDir = async () => {
    try {
      await ipc.openDesktopDir('02 招呼配置');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    }
  };

  return (
    <div className="tab-stack">
      {/* Primary Entry: Unified Cloud Selector & Wordbook Sync */}
      <CloudJobSelectorCard
        platformStatus={platformStatus}
        catalog={selectorCatalog}
        activeMapping={platformStatus.active_mapping}
        activeWordbook={platformStatus.active_wordbook}
        title="云端托管岗位与映射"
        showWordbookSync
        onRefreshCatalog={onRefreshSelectorCatalog}
        onMappingConfirmed={onMappingConfirmed}
        onOpenAuthGate={onOpenAuthGate}
        onNotify={onNotify}
      />

      {/* Cloud Unified Companies / Jobs & Wordbooks List (default online view) */}
      {isPlatformOnline && (
        <CollapsibleCard
          title="云端融合岗位清单"
          icon={<Cloud size={15} className="text-brand" />}
          ariaLabel="云端企业与融合岗位列表"
        >
          <div className="card-body-toolbar">
            <span className="collapsible-card__summary collapsible-card__summary--neutral">
              {selectorCatalog?.company_count ?? cloudCompanies.length} 企业 ·{' '}
              {selectorCatalog?.job_count ??
                cloudCompanies.reduce((sum, c) => sum + c.jobs.length, 0)}{' '}
              岗
            </span>
          </div>

          {cloudCompanies.length > 0 && (
            <div className="catalog-search-bar">
              <Search size={12} className="catalog-search-bar__icon" aria-hidden="true" />
              <FocusSafeInput
                type="text"
                className="catalog-search-bar__input"
                placeholder="筛选企业 / 岗位（支持中文 / 拼音 / 首字母）"
                aria-label="搜索云端企业或岗位"
                value={catalogSearch}
                onChange={(e) => setCatalogSearch(e.target.value)}
              />
              {catalogSearch && (
                <button
                  type="button"
                  className="catalog-search-bar__clear"
                  aria-label="清空筛选"
                  onClick={() => setCatalogSearch('')}
                >
                  <X size={11} />
                </button>
              )}
            </div>
          )}

          {cloudCompanies.length === 0 ? (
            <div className="empty-hint">
              云端暂无启用中的企业与岗位，请点击上方「刷新目录」同步或在网页管理台上线岗位。
            </div>
          ) : filteredCloudCompanies.length === 0 ? (
            <div className="empty-hint">未找到匹配「{catalogSearch}」的企业或岗位。</div>
          ) : (
            <div className="job-tree">
              {filteredCloudCompanies.map((company) => (
                <div key={company.company_id} className="tree-group">
                  <div className="tree-company">
                    <Building2 size={12} />
                    <span>
                      {company.company_name}
                      {company.city ? `（${company.city}）` : ''}
                    </span>
                  </div>
                  <div className="tree-items">
                    {company.jobs.map((job) => {
                      const isMapped = platformStatus.active_mapping?.job_id === job.job_id;
                      return (
                        <div
                          key={job.job_id}
                          className={`cloud-job-row ${isMapped ? 'is-mapped' : ''}`}
                        >
                          <div className="cloud-job-row__top">
                            <span className="cloud-job-row__title">{job.title}</span>
                            {job.status === 'paused' && (
                              <span className="cloud-pill cloud-pill--warn">临时停招</span>
                            )}
                            {isMapped && (
                              <span className="cloud-pill cloud-pill--ok">
                                <CheckCircle2 size={10} />
                                今日已映射
                              </span>
                            )}
                          </div>
                          <div className="cloud-job-badges">
                            <span
                              className={`cloud-pill ${
                                job.wordbook ? 'cloud-pill--brand' : 'cloud-pill--muted'
                              }`}
                            >
                              <BookOpen size={10} />
                              {job.wordbook ? mappingWordbookLabel(job.wordbook) : '未绑定词库'}
                            </span>
                            <span
                              className={`cloud-pill ${
                                !job.rag_sync.rag_pending && job.rag_sync.rag_ready ? 'cloud-pill--ok' : 'cloud-pill--warn'
                              }`}
                            >
                              <Layers size={10} />
                              {!job.rag_sync.rag_pending && job.rag_sync.rag_ready
                                ? '知识库就绪'
                                : job.rag_sync.rag_pending ? '知识库待同步' : '知识库未就绪'}
                            </span>
                            {job.salary_structure && (
                              <span
                                className="cloud-pill cloud-pill--muted"
                                title={job.salary_structure}
                              >
                                {job.salary_structure.slice(0, 18)}
                                {job.salary_structure.length > 18 ? '…' : ''}
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}
        </CollapsibleCard>
      )}

      {/* Local Desktop Directory Fallback — ONLY visible in explicit offline mode */}
      {isOfflineMode && (
        <>
          <CollapsibleCard
            title="本机离线模式 · 本地公司 / 岗位树"
            icon={<FolderOpen size={15} className="text-brand" />}
          >
            <div className="card-body-toolbar">
              <span className="collapsible-card__summary collapsible-card__summary--neutral">
                {jobs.length} 岗
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                onClick={handleOpenJobsDir}
              >
                <FolderOpen size={12} />
                打开本地配置目录
              </button>
            </div>

            {groupedByCompany.length === 0 ? (
              <div className="empty-hint">
                本机离线目录暂未发现岗位文件；建议登录云端平台自动同步统一岗位与词库。
              </div>
            ) : (
              <div className="job-tree">
                {groupedByCompany.map(([company, companyJobs]) => (
                  <div key={company} className="tree-group">
                    <div className="tree-company">
                      <Building2 size={12} />
                      <span>{company}</span>
                    </div>
                    <div className="tree-items">
                      {companyJobs.map((job) => (
                        <button
                          key={job.id}
                          type="button"
                          className={`tree-job-btn ${job.id === activeId ? 'is-active' : ''}`}
                          onClick={() => onSelectJobId(job.id)}
                        >
                          <FileText size={12} />
                          <span className="tree-job-title">{job.title}</span>
                          <span className="tree-job-tag">
                            {job.switches.greeting_mode === 'triple' ? '三句' : '单句'}
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </CollapsibleCard>

          {/* Quick Rule Switches Editor (offline local fallback only) */}
          {activeJob && draft && (
            <CollapsibleCard
              title={`快捷开关编辑 · ${activeJob.title}`}
              icon={<FileText size={15} className="text-brand" />}
            >
              <div className="card-body-toolbar">
                <span className="collapsible-card__summary collapsible-card__summary--neutral">
                  规则开关
                </span>
                <button
                  type="button"
                  className="btn btn-primary btn-xs"
                  disabled={saving}
                  onClick={handleSaveSwitches}
                >
                  <Save size={12} />
                  {saving ? '保存中...' : '保存规则'}
                </button>
              </div>

              <div className="switch-grid">
                <div className="switch-row">
                  <span className="switch-label">问候句式模式</span>
                  <div className="segmented">
                    <button
                      type="button"
                      className={`seg-btn ${draft.greeting_mode === 'single' ? 'is-active' : ''}`}
                      onClick={() => setDraft({ ...draft, greeting_mode: 'single' })}
                    >
                      单句精简
                    </button>
                    <button
                      type="button"
                      className={`seg-btn ${draft.greeting_mode === 'triple' ? 'is-active' : ''}`}
                      onClick={() => setDraft({ ...draft, greeting_mode: 'triple' })}
                    >
                      三句连发
                    </button>
                  </div>
                </div>

                <label className="switch-row switch-row--toggle">
                  <span className="switch-label">开启智能复盘二次核验</span>
                  <input
                    type="checkbox"
                    checked={draft.ai_review_enabled}
                    onChange={(e) =>
                      setDraft({ ...draft, ai_review_enabled: e.target.checked })
                    }
                  />
                </label>

                <div className="field-row">
                  <div className="field-group flex-1">
                    <label className="field-label" htmlFor="job-colleague-days">
                      同事沟通去重天数
                    </label>
                    <FocusSafeInput
                      id="job-colleague-days"
                      type="number"
                      min={0}
                      max={365}
                      className="text-input"
                      value={draft.colleague_days}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          colleague_days: Math.max(0, Number(e.target.value) || 0),
                        })
                      }
                    />
                  </div>

                  <div className="field-group flex-1">
                    <label className="field-label" htmlFor="job-rest-interval">
                      休息间隔（分钟）
                    </label>
                    <FocusSafeInput
                      id="job-rest-interval"
                      type="number"
                      min={1}
                      max={180}
                      className="text-input"
                      value={draft.rest_interval_minutes}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          rest_interval_minutes: Math.max(1, Number(e.target.value) || 1),
                        })
                      }
                    />
                  </div>
                </div>
              </div>

              {detail?.markdown_preview && (
                <pre className="md-preview">{detail.markdown_preview}</pre>
              )}
            </CollapsibleCard>
          )}
        </>
      )}
    </div>
  );
}
