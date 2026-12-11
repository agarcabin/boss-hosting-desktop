import React, { useEffect, useMemo, useState } from 'react';
import { Building2, FileText, FolderOpen, Save } from 'lucide-react';
import type {
  DailyMappingResult,
  JobDetail,
  JobSummary,
  JobSwitches,
  PlatformStatusResult,
  SelectorCatalogResult,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { FocusSafeInput } from './FocusSafeField';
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
  onNotify,
}: JobsTabProps): React.JSX.Element {
  const activeId = selectedJobId || jobs[0]?.id || '';
  const activeJob = jobs.find((j) => j.id === activeId) ?? null;

  const [draft, setDraft] = useState<JobSwitches | null>(activeJob?.switches ?? null);
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const [saving, setSaving] = useState(false);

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
      onNotify('岗位快捷规则开关已写回桌面 Markdown 配置', 'info');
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
      {/* Unified Cloud Selector & Wordbook Sync */}
      <CloudJobSelectorCard
        platformStatus={platformStatus}
        catalog={selectorCatalog}
        activeMapping={platformStatus.active_mapping}
        showWordbookSync
        onRefreshCatalog={onRefreshSelectorCatalog}
        onMappingConfirmed={onMappingConfirmed}
        onNotify={onNotify}
      />

      {/* Company -> Job Tree */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">桌面公司 / 岗位树</div>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={handleOpenJobsDir}
          >
            <FolderOpen size={12} />
            打开 02 招呼配置
          </button>
        </div>

        {groupedByCompany.length === 0 ? (
          <div className="empty-hint">
            未在桌面「自动招呼/02 招呼配置」中发现岗位文件。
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
      </section>

      {/* Quick Rule Switches Editor */}
      {activeJob && draft && (
        <section className="card">
          <div className="card-row">
            <div className="card-header-mini">快捷开关编辑 · {activeJob.title}</div>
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
              <span className="switch-label">开启 AI 复盘二次核验</span>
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
        </section>
      )}
    </div>
  );
}
