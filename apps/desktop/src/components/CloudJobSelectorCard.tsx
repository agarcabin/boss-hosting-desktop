import React, { useEffect, useMemo, useState } from 'react';
import {
  BookOpen,
  CheckCircle2,
  Cloud,
  Layers,
  LogIn,
  RefreshCw,
  Send,
} from 'lucide-react';
import type {
  DailyMappingResult,
  EffectiveWordbookInfo,
  PlatformStatusResult,
  SelectorCatalogResult,
  SyncedWordbookItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import {
  mappingWordbookLabel,
  normalizeWordbookVersionLabel,
  resolveWordbookVersionText,
} from '../lib/wordbookNotice';
import { FocusSafeInput } from './FocusSafeField';
import { CollapsibleCard } from './CollapsibleCard';
import { SearchableSelect, companyColor, type SearchableSelectOption } from './SearchableSelect';
import { WordbookVersionNotice } from './WordbookVersionNotice';

export interface CloudJobSelection {
  company_id: number;
  company_name: string;
  job_id: number;
  job_title: string;
  wordbook_id: number | null;
  wordbook_version: number | null;
  boss_published_title: string;
}

interface CloudJobSelectorCardProps {
  platformStatus: PlatformStatusResult;
  catalog: SelectorCatalogResult | null;
  activeMapping: DailyMappingResult | null;
  activeWordbook?: EffectiveWordbookInfo | null;
  title?: string;
  disabled?: boolean;
  showWordbookSync?: boolean;
  onRefreshCatalog: () => Promise<void>;
  onMappingConfirmed: (mapping: DailyMappingResult) => void;
  onSelectionChange?: (selection: CloudJobSelection | null) => void;
  onOpenAuthGate?: () => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

/**
 * Unified cloud selector with Chinese + full-pinyin + initials searchable dropdowns
 * and live mapping confirmation shared by HostingTab and JobsTab.
 */
export function CloudJobSelectorCard({
  platformStatus,
  catalog,
  activeMapping,
  activeWordbook = null,
  title = '云端托管岗位快速切换',
  disabled = false,
  showWordbookSync = false,
  onRefreshCatalog,
  onMappingConfirmed,
  onSelectionChange,
  onOpenAuthGate,
  onNotify,
}: CloudJobSelectorCardProps): React.JSX.Element {
  const companies = catalog?.items ?? [];
  const [companyId, setCompanyId] = useState<number | ''>('');
  const [jobId, setJobId] = useState<number | ''>('');
  const [bossPublishedTitle, setBossPublishedTitle] = useState<string>('');
  const [bossAccountLabel, setBossAccountLabel] = useState<string>('当前BOSS账号');
  const [replyEnabled, setReplyEnabled] = useState<boolean>(true);
  const [busy, setBusy] = useState<'refresh' | 'confirm' | 'wordbooks' | null>(null);
  const [syncedWordbooks, setSyncedWordbooks] = useState<SyncedWordbookItem[] | null>(null);

  useEffect(() => {
    if (companies.length === 0) return;
    const matchedComp =
      companies.find((c) => c.company_id === (activeMapping?.company_id ?? companyId)) ??
      companies[0];
    if (matchedComp && matchedComp.company_id !== companyId) {
      setCompanyId(matchedComp.company_id);
    }
    const compJobs = matchedComp?.jobs ?? [];
    const matchedJob =
      compJobs.find((j) => j.job_id === (activeMapping?.job_id ?? jobId)) ?? compJobs.find((j) => j.status !== 'paused');
    if (matchedJob && matchedJob.job_id !== jobId) {
      setJobId(matchedJob.job_id);
      setBossPublishedTitle(
        (prev) => activeMapping?.boss_published_title || prev || matchedJob.title,
      );
    }
  }, [companies, activeMapping?.company_id, activeMapping?.job_id, activeMapping?.boss_published_title]);

  const selectedCompany = useMemo(
    () => companies.find((c) => c.company_id === companyId) ?? companies[0] ?? null,
    [companies, companyId],
  );
  const companyJobs = selectedCompany?.jobs ?? [];
  const selectedJob = useMemo(
    () => companyJobs.find((j) => j.job_id === jobId) ?? companyJobs.find((j) => j.status !== 'paused') ?? null,
    [companyJobs, jobId],
  );

  const companyOptions: SearchableSelectOption[] = useMemo(
    () =>
      companies.map((comp) => ({
        value: String(comp.company_id),
        label: comp.company_name,
        dotColor: companyColor(comp.company_color),
        sublabel: `${comp.city ? `${comp.city} · ` : ''}${comp.jobs.length} 个在招岗`,
        keywords: [comp.company_code, comp.city].filter(Boolean),
      })),
    [companies],
  );

  const jobOptions: SearchableSelectOption[] = useMemo(
    () =>
      companyJobs.map((job) => ({
        value: String(job.job_id),
        dotColor: companyColor(selectedCompany?.company_color),
        label: job.title,
        sublabel: job.salary_structure || job.work_location || undefined,
        badge: job.status === 'paused' ? '临时停招' :
          job.wordbook ? mappingWordbookLabel(job.wordbook) : '待绑定',
        badgeTone: job.status === 'paused' ? 'warn' : job.rag_sync?.rag_ready ? 'ok' : 'brand',
        keywords: [job.job_code, job.work_location, job.wordbook?.title || ''].filter(Boolean),
      })),
    [companyJobs, selectedCompany?.company_color],
  );

  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode,
  );

  useEffect(() => {
    if (!onSelectionChange) return;
    if (!isPlatformOnline || !selectedCompany || !selectedJob) {
      onSelectionChange(null);
      return;
    }
    onSelectionChange({
      company_id: selectedCompany.company_id,
      company_name: selectedCompany.company_name,
      job_id: selectedJob.job_id,
      job_title: selectedJob.title,
      wordbook_id: selectedJob.wordbook?.id ?? null,
      wordbook_version: selectedJob.wordbook?.version ?? null,
      boss_published_title: bossPublishedTitle.trim() || selectedJob.title,
    });
  }, [
    isPlatformOnline,
    selectedCompany,
    selectedJob,
    bossPublishedTitle,
    onSelectionChange,
  ]);

  if (!isPlatformOnline) {
    return (
      <CollapsibleCard
        title={title}
        icon={<Cloud size={15} className="text-brand" />}
        className="cloud-selector-card cloud-login-prompt"
        ariaLabel={title}
      >
        <div className="card-body-toolbar">
          <span className="collapsible-card__summary collapsible-card__summary--neutral">
            {platformStatus.offline_mode ? '离线' : '未登录'}
          </span>
        </div>
        <div className="cloud-login-prompt__desc">
          {platformStatus.offline_mode
            ? '当前处于本机离线模式，暂未同步云端企业、统一岗位与实时词库。登录后即可一键切换云端托管。'
            : '登录云端平台后，将自动同步团队已上线的企业、统一岗位、实时词库（个人草稿优先）及云端知识库。'}
        </div>
        {onOpenAuthGate && (
          <button
            type="button"
            className="btn btn-primary btn-sm full-width"
            onClick={onOpenAuthGate}
          >
            <LogIn size={13} />
            登录云端平台同步岗位与词库
          </button>
        )}
      </CollapsibleCard>
    );
  }

  const commitMapping = async (
    targetCompId: number,
    targetJobId: number,
    pubTitleOverride?: string,
  ) => {
    const comp = companies.find((c) => c.company_id === targetCompId);
    const job = comp?.jobs.find((j) => j.job_id === targetJobId);
    if (!comp || !job) return;
    const pubTitle = (pubTitleOverride ?? bossPublishedTitle).trim() || job.title;
    const accLabel = bossAccountLabel.trim() || '当前BOSS账号';
    setBusy('confirm');
    try {
      const mapping = await ipc.platformConfirmMapping({
        boss_account_label: accLabel,
        boss_published_title: pubTitle,
        company_id: comp.company_id,
        job_id: job.job_id,
        wordbook_id: job.wordbook?.id ?? null,
        reply_enabled: replyEnabled,
      });
      onMappingConfirmed(mapping);
      onNotify(
        mapping.hot_reloaded
          ? `已实时热切当前词库与映射：${comp.company_name} · ${job.title}`
          : `已实时生效：${comp.company_name} · ${job.title}`,
        'info',
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleCompanyChange = (rawCompanyId: string) => {
    if (!rawCompanyId) {
      setCompanyId('');
      setJobId('');
      return;
    }
    const nextCompanyId = Number(rawCompanyId);
    setCompanyId(nextCompanyId);
    const comp = companies.find((c) => c.company_id === nextCompanyId);
    // Opening a company must never silently bind a paused job.
    const firstJob = comp?.jobs.find((j) => j.status !== 'paused') ?? null;
    setJobId(firstJob ? firstJob.job_id : '');
    if (!firstJob) setBossPublishedTitle('');
    if (firstJob) {
      setBossPublishedTitle(firstJob.title);
      void commitMapping(nextCompanyId, firstJob.job_id, firstJob.title);
    }
  };

  const handleJobChange = (rawJobId: string) => {
    if (!rawJobId || !selectedCompany) return;
    const nextJobId = Number(rawJobId);
    setJobId(nextJobId);
    const job = companyJobs.find((j) => j.job_id === nextJobId);
    if (job) {
      setBossPublishedTitle(job.title);
      void commitMapping(selectedCompany.company_id, nextJobId, job.title);
    }
  };

  const handleRefresh = async () => {
    setBusy('refresh');
    try {
      await onRefreshCatalog();
      onNotify('已刷新云端企业与统一岗位目录', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleConfirm = async () => {
    if (!selectedCompany || !selectedJob) {
      onNotify('请先选择云端企业与统一岗位', 'warn');
      return;
    }
    await commitMapping(selectedCompany.company_id, selectedJob.job_id);
  };

  const handleSyncWordbooks = async () => {
    setBusy('wordbooks');
    try {
      const res = await ipc.platformSyncWordbooks();
      setSyncedWordbooks(res.items);
      onNotify(`已同步 ${res.count} 份云端词库（含个人覆写状态）`, 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusy(null);
    }
  };

  const isCurrentSynced =
    activeMapping != null &&
    selectedJob != null &&
    activeMapping.job_id === selectedJob.job_id;

  return (
    <CollapsibleCard
      title={title}
      icon={<Cloud size={15} className="text-brand" />}
      className="cloud-selector-card"
      ariaLabel={title}
    >
      <div className="card-body-toolbar">
        <span
          className={`collapsible-card__summary collapsible-card__summary--${
            isCurrentSynced ? 'ok' : 'neutral'
          }`}
        >
          {isCurrentSynced ? '已生效' : `${companies.length} 企业`}
        </span>
        <div className="btn-inline">
          {showWordbookSync && (
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={busy !== null}
              onClick={() => void handleSyncWordbooks()}
            >
              <BookOpen size={11} />
              同步词库
            </button>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={busy !== null}
            onClick={() => void handleRefresh()}
          >
            <RefreshCw size={11} className={busy === 'refresh' ? 'spin' : ''} />
            刷新目录
          </button>
        </div>
      </div>

      {companies.length === 0 ? (
        <div className="empty-hint">
          云端暂无启用中的企业/岗位，请点击「刷新目录」或在网页管理台导入。
        </div>
      ) : (
        <>
          <WordbookVersionNotice
            platformBaseUrl={platformStatus.base_url}
            activeWordbook={activeWordbook}
            syncedWordbooks={syncedWordbooks}
            onNotify={onNotify}
          />
          <div className="field-group">
            <label className="field-label" htmlFor="cloud-company-select">
              云端统一企业（支持中文 / 拼音 / 首字母）
            </label>
            <SearchableSelect
              id="cloud-company-select"
              ariaLabel="选择云端统一企业"
              clearable
              value={selectedCompany ? String(selectedCompany.company_id) : ''}
              options={companyOptions}
              placeholder="搜索或选择云端企业..."
              searchPlaceholder="输入中文 / 拼音 / 首字母（如 hd、qs、mk）"
              disabled={disabled || busy !== null}
              onChange={handleCompanyChange}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="cloud-job-select">
              云端统一岗位
            </label>
            <SearchableSelect
              id="cloud-job-select"
              ariaLabel="选择云端统一岗位"
              value={selectedJob ? String(selectedJob.job_id) : ''}
              options={jobOptions}
              placeholder={companyJobs.length === 0 ? '该企业下暂无启用岗位' : '搜索或选择云端岗位...'}
              searchPlaceholder="输入岗位名 / 拼音 / 首字母..."
              disabled={disabled || busy !== null || companyJobs.length === 0}
              onChange={handleJobChange}
            />
          </div>

          {selectedJob && (
            <div className="cloud-job-badges">
              <span
                className={`cloud-pill ${
                  activeWordbook && activeWordbook.job_id === selectedJob.job_id
                    ? activeWordbook.is_personal_override
                      ? 'cloud-pill--brand'
                      : 'cloud-pill--ok'
                    : selectedJob.wordbook
                      ? 'cloud-pill--brand'
                      : 'cloud-pill--muted'
                }`}
              >
                <BookOpen size={10} />
                {activeWordbook && activeWordbook.job_id === selectedJob.job_id
                  ? activeWordbook.is_personal_override
                    ? '个人草稿词库生效'
                    : `团队正式版 ${resolveWordbookVersionText(activeWordbook, '已同步')}`
                  : selectedJob.wordbook
                    ? mappingWordbookLabel(selectedJob.wordbook)
                    : '暂未绑定词库'}
              </span>
              <span
                className={`cloud-pill ${
                  !selectedJob.rag_sync.rag_pending && selectedJob.rag_sync.rag_ready ? 'cloud-pill--ok' : 'cloud-pill--warn'
                }`}
              >
                <Layers size={10} />
                {!selectedJob.rag_sync.rag_pending && selectedJob.rag_sync.rag_ready
                  ? '知识库就绪'
                  : selectedJob.rag_sync.rag_pending ? '知识库待同步' : '知识库未就绪'}
              </span>
              {selectedJob.salary_structure && (
                <span className="cloud-pill cloud-pill--muted" title={selectedJob.salary_structure}>
                  {selectedJob.salary_structure.slice(0, 18)}
                  {selectedJob.salary_structure.length > 18 ? '…' : ''}
                </span>
              )}
            </div>
          )}

          <div className="field-row">
            <div className="field-group flex-1">
              <label className="field-label" htmlFor="cloud-boss-title">
                BOSS 发布岗位名称
              </label>
              <FocusSafeInput
                id="cloud-boss-title"
                type="text"
                className="text-input"
                placeholder="输入当前 BOSS 在招岗位名"
                value={bossPublishedTitle}
                disabled={disabled || busy !== null}
                onChange={(e) => setBossPublishedTitle(e.target.value)}
              />
            </div>
            <div className="field-group cloud-account-field">
              <label className="field-label" htmlFor="cloud-boss-account">
                BOSS 账号标识
              </label>
              <FocusSafeInput
                id="cloud-boss-account"
                type="text"
                className="text-input"
                placeholder="如 专员A"
                value={bossAccountLabel}
                disabled={disabled || busy !== null}
                onChange={(e) => setBossAccountLabel(e.target.value)}
              />
            </div>
          </div>

          <div className="card-row">
            <label className="switch-row switch-row--toggle">
              <input
                type="checkbox"
                checked={replyEnabled}
                disabled={disabled || busy !== null}
                onChange={(e) => setReplyEnabled(e.target.checked)}
              />
              <span className="cloud-toggle-text">同步启用自动回复</span>
            </label>
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={disabled || busy !== null || !selectedJob}
              onClick={() => void handleConfirm()}
            >
              <Send size={11} />
              {busy === 'confirm' ? '同步中...' : '实时生效'}
            </button>
          </div>

          {isCurrentSynced && activeMapping && (
            <div className="cloud-sync-ok">
              <CheckCircle2 size={12} />
              <span>
                已实时生效（{activeMapping.mapping_date} · {activeMapping.boss_published_title}）
              </span>
            </div>
          )}
        </>
      )}

      {showWordbookSync && syncedWordbooks && (
        <div className="cloud-wordbooks-list">
          <div className="field-label">已同步云端词库（{syncedWordbooks.length}）</div>
          {syncedWordbooks.length === 0 ? (
            <div className="empty-hint">暂无可用云端词库。</div>
          ) : (
            syncedWordbooks.map((wb) => (
              <div key={wb.wordbook_id} className="cloud-wb-row">
                <div className="cloud-wb-title">
                  {wb.company_name ? `${wb.company_name} · ` : ''}
                  {wb.title}
                </div>
                <div className="cloud-wb-tags">
                  <span className="cloud-pill cloud-pill--brand">
                    {wb.effective_source === 'local_override'
                      ? `个人覆写(基 ${
                          normalizeWordbookVersionLabel(wb.override_base_version_label) ||
                          (wb.override_base_version == null ||
                          wb.override_base_version === wb.published_version
                            ? resolveWordbookVersionText(wb, '已同步')
                            : '旧版')
                        })`
                      : `团队版 ${resolveWordbookVersionText(wb, '已同步')}`}
                  </span>
                  {wb.has_newer_team_version && (
                    <span className="cloud-pill cloud-pill--warn">
                      团队已更新至 {resolveWordbookVersionText(wb, '最新版')}
                    </span>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </CollapsibleCard>
  );
}
