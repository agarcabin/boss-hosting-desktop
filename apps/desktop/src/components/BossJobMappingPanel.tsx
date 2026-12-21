import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  BookOpen,
  Briefcase,
  CheckCircle2,
  Check,
  Edit3,
  ExternalLink,
  Layers,
  Play,
  RefreshCw,
  Sparkles,
  Plus,
  Trash2,
  Zap,
} from 'lucide-react';
import type {
  BossPublishedJob,
  BossPublishedJobsResult,
  JobConfigItem,
  PlatformStatusResult,
  SelectorCatalogResult,
  SelectorCompanyGroup,
  SelectorJobItem,
} from '../types/ipc';
import { mappingWordbookLabel, resolveWordbookVersionText } from '../lib/wordbookNotice';
import { CollapsibleCard } from './CollapsibleCard';
import { FocusSafeInput } from './FocusSafeField';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';
import { WordbookVersionNotice } from './WordbookVersionNotice';

export interface FollowupTriggerSettings {
  followup_after_greeting: boolean;
  followup_at_time_enabled: boolean;
  followup_at_time: string;
}

export function isValidFollowupTime(raw: string): boolean {
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(raw || '').trim());
}

export interface BossJobMappingPanelProps {
  platformStatus: PlatformStatusResult;
  catalog: SelectorCatalogResult | null;
  publishedJobs: BossPublishedJob[];
  publishedJobsMeta: Omit<BossPublishedJobsResult, 'jobs'> | null;
  jobConfigs?: JobConfigItem[];
  followupTriggers?: FollowupTriggerSettings;
  onFollowupTriggersChange?: (next: FollowupTriggerSettings) => void;
  publishedJobsLoading?: boolean;
  publishedJobsDisabled?: boolean;
  isHostingRunning?: boolean;
  startingHosting?: boolean;
  open?: boolean;
  scheduleSection?: React.ReactNode;
  onToggleOpen?: (nextOpen: boolean) => void;
  onFetchPublishedJobs: () => Promise<void>;
  onWakeBoss: () => Promise<void>;
  onRefreshCatalog: () => Promise<void>;
  onStartHosting: (configs: JobConfigItem[], accountLabel: string) => Promise<void>;
  onSaveJobOrder?: (
    configs: JobConfigItem[],
    accountLabel: string,
    orderKeys: string[],
  ) => Promise<void>;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export interface RowConfigDraft {
  companyId: number | null;
  jobId: number | null;
  autoReply: boolean;
  autoGreet: boolean;
  greetTarget: number;
  greetCompleted: number;
  error: string | null;
  suggested: boolean;
  dirty: boolean;
}

function clampGreetTarget(raw: number): number {
  if (!Number.isFinite(raw)) return 0;
  return Math.max(0, Math.min(500, Math.trunc(raw)));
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

function findCompanyIdForJob(
  companies: SelectorCompanyGroup[],
  jobId: number | null | undefined,
): number | null {
  if (jobId == null) return null;
  for (const comp of companies) {
    if (comp.jobs.some((j) => j.job_id === jobId)) {
      return comp.company_id;
    }
  }
  return null;
}

export function validateJobConfigsBeforeStart(
  configs: JobConfigItem[],
  ambiguousTitles: Set<string>,
): { ok: true } | { ok: false; message: string; invalidKeys: string[] } {
  const invalidKeys: string[] = [];
  for (const cfg of configs) {
    if ((cfg.auto_reply || cfg.auto_greet) && ambiguousTitles.has(cfg.boss_published_title)) {
      invalidKeys.push(cfg.boss_job_key);
      return {
        ok: false,
        message: `同名岗位「${cfg.boss_published_title}」存在冲突，请先人工核对后再启动`,
        invalidKeys,
      };
    }
    if ((cfg.auto_reply || cfg.auto_greet) && cfg.cloud_job_id == null) {
      invalidKeys.push(cfg.boss_job_key);
    }
  }
  if (invalidKeys.length > 0) {
    return {
      ok: false,
      message: '已勾选「自动回复」或「自动招呼」的岗位必须先绑定云端岗位',
      invalidKeys,
    };
  }
  const hasAutoReply = configs.some((cfg) => cfg.auto_reply && cfg.cloud_job_id != null);
  const hasAutoGreet = configs.some(
    (cfg) => cfg.auto_greet && cfg.cloud_job_id != null && cfg.greet_target > 0,
  );
  if (!hasAutoReply && !hasAutoGreet) {
    return {
      ok: false,
      message: '请至少为一个已上架岗位勾选「自动回复」，或勾选「自动招呼」并设置大于 0 的招呼目标数量',
      invalidKeys: [],
    };
  }
  return { ok: true };
}

export function reorderItemsBySlot<T>(
  items: readonly T[],
  fromIndex: number,
  insertSlot: number,
): T[] {
  if (fromIndex < 0 || fromIndex >= items.length || items.length <= 1) {
    return [...items];
  }
  const clampedSlot = Math.max(0, Math.min(items.length, insertSlot));
  if (clampedSlot === fromIndex || clampedSlot === fromIndex + 1) {
    return [...items];
  }
  const copy = [...items];
  const [moved] = copy.splice(fromIndex, 1);
  const targetIdx = clampedSlot > fromIndex ? clampedSlot - 1 : clampedSlot;
  copy.splice(targetIdx, 0, moved);
  return copy;
}

export function computePointerDropSlot(
  pointerClientY: number,
  rowMidpointsY: readonly number[],
): number {
  for (let i = 0; i < rowMidpointsY.length; i += 1) {
    if (pointerClientY < rowMidpointsY[i]) {
      return i;
    }
  }
  return rowMidpointsY.length;
}

export function mergeOrderedOpenJobs(
  rawJobs: readonly BossPublishedJob[],
  savedConfigs: readonly JobConfigItem[],
  localOrderKeys: readonly string[] = [],
): BossPublishedJob[] {
  if (rawJobs.length <= 1) return [...rawJobs];
  const rankMap = new Map<string, number>();
  let rank = 0;
  for (const key of localOrderKeys) {
    const k = String(key || '').trim();
    if (k && !rankMap.has(k)) {
      rankMap.set(k, rank);
      rank += 1;
    }
  }
  if (rankMap.size === 0) {
    for (const cfg of savedConfigs) {
      if (cfg.boss_job_key && !rankMap.has(cfg.boss_job_key)) {
        rankMap.set(cfg.boss_job_key, rank);
        rank += 1;
      }
      const titleKey = `title:${cfg.boss_published_title}`;
      if (cfg.boss_published_title && !rankMap.has(titleKey)) {
        rankMap.set(titleKey, rank);
        rank += 1;
      }
    }
  }
  if (rankMap.size === 0) return [...rawJobs];

  return rawJobs
    .map((job, idx) => {
      const bKey = job.boss_job_key || job.key;
      const tKey = `title:${job.boss_published_title || job.title}`;
      const matchedRank = rankMap.get(bKey) ?? rankMap.get(tKey) ?? 1_000_000 + idx;
      return { job, matchedRank, idx };
    })
    .sort((a, b) => a.matchedRank - b.matchedRank || a.idx - b.idx)
    .map((entry) => entry.job);
}

/**
 * Step 2 Card: Open BOSS Jobs <-> Cloud Job Mapping & Multi-Job Hosting Configuration.
 * Directly consumes cached open jobs from Step 1 self-check without triggering secondary BOSS navigation.
 */
export function BossJobMappingPanel(props: BossJobMappingPanelProps) {
  const { platformStatus: platform, publishedJobsMeta: meta } = props;
  const account = meta?.boss_account_id || meta?.observed_account_label ||
    (meta?.account_label !== '当前BOSS账号' && meta?.account_label);
  const scope = JSON.stringify([platform.base_url, platform.user?.id, platform.user?.username,
    account || null, account ? null : meta?.fetched_at]);
  return <MappingEditor key={scope} {...props} storageKey={account ? 'mapping-v2:' + scope : ''} />;
}

function MappingEditor({
  storageKey,
  platformStatus,
  catalog,
  publishedJobs,
  publishedJobsMeta,
  jobConfigs = [],
  publishedJobsLoading = false,
  publishedJobsDisabled = false,
  isHostingRunning = false,
  startingHosting = false,
  open,
  scheduleSection,
  onToggleOpen,
  onFetchPublishedJobs,
  onWakeBoss,
  onRefreshCatalog,
  onStartHosting,
  onSaveJobOrder,
  onNotify,
}: BossJobMappingPanelProps & { storageKey: string }): React.JSX.Element {
  const idPrefix = useId();
  const companies = useMemo(() => catalog?.items ?? [], [catalog?.items]);
  const dailyMappings = useMemo(() => platformStatus.daily_mappings ?? [], [platformStatus.daily_mappings]);
  const activeMapping = platformStatus.active_mapping;
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode && !platformStatus.is_guest,
  );

  const [busyTop, setBusyTop] = useState<'fetch' | 'catalog' | 'wake' | null>(null);
  const [drafts, setDrafts] = useState<Record<string, RowConfigDraft>>({});
  const [initial] = useState(() => {
    try {
      const data = storageKey && JSON.parse(localStorage.getItem(storageKey) || 'null');
      if (Array.isArray(data?.manualJobs) && data.manualJobs.every((j: BossPublishedJob) =>
        j?.key?.startsWith('manual:') && typeof j.title === 'string') && data.titles &&
        Object.values(data.titles).every(v => typeof v === 'string')) return data;
    } catch { /* Continue with empty local edits. */ }
    return { manualJobs: [], titles: {} };
  });
  const [manualJobs, setManualJobs] = useState<BossPublishedJob[]>(initial.manualJobs);
  const [titleOverrides, setTitleOverrides] = useState<Record<string, string>>(initial.titles);
  const [editingTitleKey, setEditingTitleKey] = useState<string | null>(null);
  const [editingTitleValue, setEditingTitleValue] = useState('');
  const [localOrderKeys, setLocalOrderKeys] = useState<string[]>([]);
  const [dragState, setDragState] = useState<{
    draggingKey: string;
    fromIndex: number;
    insertSlot: number;
    pointerId: number;
  } | null>(null);
  const rowRefs = useRef<Map<string, HTMLDivElement>>(new Map());

  useEffect(() => {
    if (!storageKey) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify({ manualJobs, titles: titleOverrides }));
    } catch { onNotify('本地保存失败，本次修改仅在当前页面有效', 'warn'); }
  }, [manualJobs, titleOverrides, storageKey]);

  const openJobs = useMemo<BossPublishedJob[]>(() => {
    const fetched = publishedJobs.map(job => {
      const title = titleOverrides[job.key];
      return title ? { ...job, title, boss_published_title: title, title_aliases: [] } : job;
    });
    const names = new Set(fetched.map(job => job.title.trim()));
    const manual = manualJobs.filter(job => !names.has(job.title));
    return mergeOrderedOpenJobs([...fetched, ...manual], jobConfigs, localOrderKeys);
  }, [publishedJobs, jobConfigs, localOrderKeys, manualJobs, titleOverrides]);

  const titleCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const job of openJobs) {
      for (const title of new Set([job.title, ...(job.title_aliases ?? [])])) {
        counts.set(title, (counts.get(title) ?? 0) + 1);
      }
    }
    return counts;
  }, [openJobs]);

  const ambiguousTitles = useMemo(() => {
    const set = new Set<string>();
    for (const [title, count] of titleCounts.entries()) {
      if (count > 1) set.add(title);
    }
    return set;
  }, [titleCounts]);

  const configByJobKey = useMemo(() => {
    const map = new Map<string, JobConfigItem>();
    for (const cfg of jobConfigs) {
      if (cfg.boss_job_key) map.set(cfg.boss_job_key, cfg);
      if (cfg.boss_published_title) map.set(`title:${cfg.boss_published_title}`, cfg);
    }
    return map;
  }, [jobConfigs]);

  const savedMappingByTitle = useMemo(() => {
    const map = new Map<string, { companyId: number; jobId: number; replyEnabled: boolean }>();
    const all = [...dailyMappings, ...(activeMapping ? [activeMapping] : [])];
    for (const m of all) {
      if (m.boss_published_title && m.job_id) {
        map.set(m.boss_published_title, {
          companyId: m.company_id,
          jobId: m.job_id,
          replyEnabled: m.reply_enabled !== false,
        });
      }
    }
    return map;
  }, [dailyMappings, activeMapping]);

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
          badge: job.wordbook ? resolveWordbookVersionText(job.wordbook, '') || undefined : undefined,
          badgeTone: job.rag_sync.rag_ready ? 'ok' : 'brand',
          keywords: [job.job_code, job.work_location, job.wordbook?.title || ''].filter(Boolean),
        })),
      );
    }
    return map;
  }, [companies]);

  // Hydrate row drafts from backend jobConfigs / saved mappings / smart suggestions
  // Also sync live decremented greet_target when backend updates jobConfigs (e.g. during/after run pause)
  useEffect(() => {
    if (openJobs.length === 0) return;
    setDrafts((prev) => {
      const next: Record<string, RowConfigDraft> = { ...prev };
      for (const bJob of openJobs) {
        const key = bJob.boss_job_key || bJob.key;
        const backendCfg =
          configByJobKey.get(key) ??
          configByJobKey.get(`title:${bJob.title}`);
        const savedMapping =
          titleCounts.get(bJob.title) === 1
            ? savedMappingByTitle.get(bJob.title) ??
              (bJob.title_aliases ?? [])
                .map((alias) => savedMappingByTitle.get(alias))
                .find(Boolean)
            : undefined;
        const existing = next[bJob.key];

        if (backendCfg) {
          const resolvedJobId = backendCfg.cloud_job_id ?? backendCfg.job_id ?? null;
          const resolvedCompId =
            backendCfg.company_id ?? findCompanyIdForJob(companies, resolvedJobId);
          if (!existing) {
            next[bJob.key] = {
              companyId: resolvedCompId,
              jobId: resolvedJobId,
              autoReply: Boolean(backendCfg.auto_reply ?? backendCfg.reply_enabled),
              autoGreet: Boolean(backendCfg.auto_greet),
              greetTarget: clampGreetTarget(backendCfg.greet_target ?? 0),
              greetCompleted: Math.max(0, backendCfg.greet_completed ?? 0),
              error: null,
              suggested: false,
              dirty: false,
            };
          } else if (!existing.dirty || isHostingRunning) {
            // Keep remaining greetTarget and completed count synced with backend live deduction
            next[bJob.key] = {
              ...existing,
              companyId: existing.dirty ? existing.companyId : (resolvedCompId ?? existing.companyId),
              jobId: existing.dirty ? existing.jobId : (resolvedJobId ?? existing.jobId),
              autoReply: existing.dirty ? existing.autoReply : Boolean(backendCfg.auto_reply ?? backendCfg.reply_enabled),
              autoGreet: existing.dirty ? existing.autoGreet : Boolean(backendCfg.auto_greet),
              greetTarget: clampGreetTarget(backendCfg.greet_target ?? existing.greetTarget),
              greetCompleted: Math.max(0, backendCfg.greet_completed ?? existing.greetCompleted),
            };
          }
        } else if (savedMapping && !existing) {
          next[bJob.key] = {
            companyId: savedMapping.companyId || findCompanyIdForJob(companies, savedMapping.jobId),
            jobId: savedMapping.jobId,
            autoReply: savedMapping.replyEnabled,
            autoGreet: false,
            greetTarget: 0,
            greetCompleted: 0,
            error: null,
            suggested: false,
            dirty: false,
          };
        } else if (!existing) {
          const suggestion = findBestSuggestion(bJob, companies);
          next[bJob.key] = {
            companyId: suggestion?.companyId ?? null,
            jobId: suggestion?.jobId ?? null,
            autoReply: false,
            autoGreet: false,
            greetTarget: 0,
            greetCompleted: 0,
            error: null,
            suggested: suggestion !== null,
            dirty: false,
          };
        }
      }
      return next;
    });
  }, [openJobs, configByJobKey, savedMappingByTitle, titleCounts, companies, isHostingRunning]);

  const updateDraft = (jobKey: string, updater: (cur: RowConfigDraft) => RowConfigDraft) => {
    setDrafts((prev) => {
      const cur: RowConfigDraft = prev[jobKey] ?? {
        companyId: null,
        jobId: null,
        autoReply: false,
        autoGreet: false,
        greetTarget: 0,
        greetCompleted: 0,
        error: null,
        suggested: false,
        dirty: false,
      };
      return {
        ...prev,
        [jobKey]: { ...updater(cur), dirty: true },
      };
    });
  };

  const handleCompanySelect = (bJob: BossPublishedJob, rawCompanyId: string) => {
    if (!rawCompanyId) {
      updateDraft(bJob.key, (cur) => ({
        ...cur,
        companyId: null,
        jobId: null,
        error: null,
        suggested: false,
      }));
      return;
    }
    const nextCompId = Number(rawCompanyId);
    const comp = companies.find((c) => c.company_id === nextCompId);
    const firstJob = comp?.jobs[0] ?? null;
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      companyId: nextCompId,
      jobId: firstJob?.job_id ?? null,
      error: null,
      suggested: false,
    }));
  };

  const handleJobSelect = (bJob: BossPublishedJob, rawJobId: string) => {
    if (!rawJobId) {
      updateDraft(bJob.key, (cur) => ({
        ...cur,
        jobId: null,
        error: null,
        suggested: false,
      }));
      return;
    }
    const nextJobId = Number(rawJobId);
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      jobId: nextJobId,
      error: null,
      suggested: false,
    }));
  };

  const handleAutoReplyToggle = (bJob: BossPublishedJob, checked: boolean) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      autoReply: checked,
      error: null,
    }));
  };

  const handleAutoGreetToggle = (bJob: BossPublishedJob, checked: boolean) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      autoGreet: checked,
      // When enabled, default to 0 if unset; keep existing valid value when re-enabling
      greetTarget: checked ? clampGreetTarget(cur.greetTarget) : cur.greetTarget,
      error: null,
    }));
  };

  const handleGreetTargetInput = (bJob: BossPublishedJob, rawValue: string) => {
    const trimmed = rawValue.trim();
    const parsed = trimmed === '' ? 0 : Number(trimmed);
    if (Number.isNaN(parsed)) return;
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      greetTarget: clampGreetTarget(parsed),
      error: null,
    }));
  };

  const handleGreetTargetStep = (bJob: BossPublishedJob, delta: number) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      greetTarget: clampGreetTarget(cur.greetTarget + delta),
      error: null,
    }));
  };

  const buildPayloadItems = (jobsList: readonly BossPublishedJob[] = openJobs): JobConfigItem[] => {
    const accLabel = publishedJobsMeta?.account_label || '当前BOSS账号';
    return jobsList.map((bJob, sortIdx) => {
      const draft = drafts[bJob.key];
      const comp = companies.find((c) => c.company_id === draft?.companyId);
      const cloudJob = comp?.jobs.find((j) => j.job_id === draft?.jobId);
      const autoGreet = Boolean(draft?.autoGreet);
      const autoReply = Boolean(draft?.autoReply);
      return {
        boss_job_key: bJob.boss_job_key || bJob.key,
        boss_job_id: bJob.boss_job_id ?? null,
        boss_published_title: bJob.boss_published_title || bJob.title,
        boss_account_label: accLabel,
        boss_city: bJob.city || '',
        boss_salary: bJob.salary || '',
        boss_job_status: bJob.status_label || bJob.status || '开放中',
        company_id: draft?.companyId ?? null,
        cloud_job_id: draft?.jobId ?? null,
        job_id: draft?.jobId ?? null,
        cloud_job_name: cloudJob?.title || '',
        job_title: cloudJob?.title || '',
        wordbook_id: cloudJob?.wordbook?.id ?? null,
        auto_reply: autoReply,
        reply_enabled: autoReply,
        auto_greet: autoGreet,
        greet_target: autoGreet ? clampGreetTarget(draft?.greetTarget ?? 0) : 0,
        greet_completed: draft?.greetCompleted ?? 0,
        sort_order: sortIdx,
      };
    });
  };

  const commitJobReorder = (fromIndex: number, insertSlot: number) => {
    const reordered = reorderItemsBySlot(openJobs, fromIndex, insertSlot);
    const unchanged =
      reordered.length === openJobs.length &&
      reordered.every((job, i) => job.key === openJobs[i]?.key);
    if (unchanged) return;
    const nextOrderKeys: string[] = [];
    for (const j of reordered) {
      const bKey = j.boss_job_key || j.key;
      const tKey = `title:${j.boss_published_title || j.title}`;
      if (bKey && !nextOrderKeys.includes(bKey)) nextOrderKeys.push(bKey);
      if (tKey && !nextOrderKeys.includes(tKey)) nextOrderKeys.push(tKey);
    }
    setLocalOrderKeys(nextOrderKeys);
    if (onSaveJobOrder) {
      const accLabel = publishedJobsMeta?.account_label || '当前BOSS账号';
      const payload = buildPayloadItems(reordered);
      void onSaveJobOrder(payload, accLabel, nextOrderKeys);
    }
  };

  const readRenderedRowMidpoints = (): number[] =>
    openJobs.map((j) => {
      const el = rowRefs.current.get(j.key);
      if (!el) return 0;
      const rect = el.getBoundingClientRect();
      return rect.top + rect.height / 2;
    });

  const handleDragPointerDown = (
    ev: React.PointerEvent<HTMLButtonElement>,
    bJob: BossPublishedJob,
    idx: number,
  ) => {
    if (isHostingRunning || startingHosting || openJobs.length <= 1) return;
    if (ev.button !== 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    try {
      ev.currentTarget.setPointerCapture(ev.pointerId);
    } catch {
      // Ignore synthetic test events without native pointer capture
    }
    setDragState({
      draggingKey: bJob.key,
      fromIndex: idx,
      insertSlot: idx,
      pointerId: ev.pointerId,
    });
  };

  const handleDragPointerMove = (ev: React.PointerEvent<HTMLButtonElement>) => {
    if (!dragState || ev.pointerId !== dragState.pointerId) return;
    ev.preventDefault();
    const midpoints = readRenderedRowMidpoints();
    const slot = computePointerDropSlot(ev.clientY, midpoints);
    if (slot !== dragState.insertSlot) {
      setDragState((prev) => (prev ? { ...prev, insertSlot: slot } : null));
    }
  };

  const handleDragPointerUp = (ev: React.PointerEvent<HTMLButtonElement>) => {
    if (!dragState || ev.pointerId !== dragState.pointerId) return;
    ev.preventDefault();
    const { fromIndex, insertSlot, pointerId } = dragState;
    try {
      if (ev.currentTarget.hasPointerCapture?.(pointerId)) {
        ev.currentTarget.releasePointerCapture(pointerId);
      }
    } catch {
      // Ignore
    }
    setDragState(null);
    commitJobReorder(fromIndex, insertSlot);
  };

  const handleDragPointerCancel = (ev: React.PointerEvent<HTMLButtonElement>) => {
    if (!dragState || ev.pointerId !== dragState.pointerId) return;
    try {
      if (ev.currentTarget.hasPointerCapture?.(ev.pointerId)) {
        ev.currentTarget.releasePointerCapture(ev.pointerId);
      }
    } catch {
      // Ignore
    }
    setDragState(null);
  };

  const handleDragHandleKeyDown = (
    ev: React.KeyboardEvent<HTMLButtonElement>,
    idx: number,
  ) => {
    if (isHostingRunning || startingHosting || openJobs.length <= 1) return;
    if (ev.key === 'ArrowUp' && idx > 0) {
      ev.preventDefault();
      commitJobReorder(idx, idx - 1);
    } else if (ev.key === 'ArrowDown' && idx < openJobs.length - 1) {
      ev.preventDefault();
      commitJobReorder(idx, idx + 2);
    }
  };

  const handleStartClick = async () => {
    if (editingTitleKey !== null) return onNotify('请先保存或取消岗位名称编辑', 'warn');
    const payload = buildPayloadItems();
    const validation = validateJobConfigsBeforeStart(payload, ambiguousTitles);
    if (!validation.ok) {
      if (validation.invalidKeys.length > 0) {
        setDrafts((prev) => {
          const next = { ...prev };
          for (const bJob of openJobs) {
            const k = bJob.boss_job_key || bJob.key;
            if (validation.invalidKeys.includes(k) && next[bJob.key]) {
              next[bJob.key] = { ...next[bJob.key], error: validation.message };
            }
          }
          return next;
        });
      }
      onNotify(validation.message, 'warn');
      return;
    }
    const accLabel = publishedJobsMeta?.account_label || '当前BOSS账号';
    await onStartHosting(payload, accLabel);
    setDrafts((prev) => {
      const next: Record<string, RowConfigDraft> = {};
      for (const [k, v] of Object.entries(prev)) {
        next[k] = { ...v, dirty: false, error: null };
      }
      return next;
    });
  };

  const handleFetchClick = async () => {
    setBusyTop('fetch');
    try {
      await onFetchPublishedJobs();
    } finally {
      setBusyTop(null);
    }
  };

  const handleAddManualJob = () => {
    setEditingTitleKey('new');
    setEditingTitleValue('');
  };

  const saveTitleOverride = (job?: BossPublishedJob) => {
    const title = editingTitleValue.trim();
    if (!title || openJobs.some(j => j.key !== job?.key && (j.title === title || j.title_aliases?.includes(title)))) {
      onNotify('请输入非空且不重复的 BOSS 岗位名称', 'warn');
      return;
    }
    if (!job) {
      const key = 'manual:' + crypto.randomUUID();
      setManualJobs(prev => [...prev, { key, boss_job_key: key, title, boss_published_title: title,
        status: 'active', status_label: '手动添加', source: 'manual_mapping' }]);
    } else if (job.source === 'manual_mapping') {
      setManualJobs(prev => prev.map(j => j.key === job.key ? { ...j, title, boss_published_title: title } : j));
    } else {
      setTitleOverrides(prev => ({ ...prev, [job.key]: title }));
    }
    setEditingTitleKey(null);
  };

  const titleEditor = (job?: BossPublishedJob) => (
    <div className="boss-map-row__title-line" style={{ flex: 1 }}>
      <FocusSafeInput className="boss-map-row__title-edit" value={editingTitleValue}
        autoFocus maxLength={120} placeholder="输入 BOSS 上的完整岗位名称" aria-label="编辑本地岗位名称"
        onChange={e => setEditingTitleValue(e.target.value)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === 'Enter') saveTitleOverride(job);
          if (e.key === 'Escape') setEditingTitleKey(null);
        }} />
      <button type="button" className="boss-map-row__edit-title" aria-label="保存名称"
        disabled={isHostingRunning || startingHosting} onClick={() => saveTitleOverride(job)}><Check size={14} /></button>
      <button type="button" className="btn btn-xs btn-secondary" onClick={() => setEditingTitleKey(null)}>取消</button>
    </div>
  );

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

  const configuredRows = openJobs.filter((j) => {
    const d = drafts[j.key];
    return d && d.jobId != null && d.companyId != null;
  });
  const totalGreetTarget = openJobs.reduce((sum, j) => {
    const d = drafts[j.key];
    return sum + (d?.autoGreet ? clampGreetTarget(d.greetTarget) : 0);
  }, 0);
  const autoGreetCount = openJobs.filter((j) => drafts[j.key]?.autoGreet && (drafts[j.key]?.greetTarget ?? 0) > 0).length;
  const autoReplyCount = openJobs.filter((j) => drafts[j.key]?.autoReply).length;

  const summaryText =
    openJobs.length > 0
      ? `已配置 ${configuredRows.length}/${openJobs.length} 岗`
      : '已配置 0/0 岗';

  return (
    <CollapsibleCard
      title="岗位映射填写"
      icon={<Briefcase size={15} className="text-brand" />}
      open={open}
      onToggle={onToggleOpen}
      className="boss-mapping-card"
      ariaLabel="岗位映射填写"
      testId="step2-job-mapping-card"
    >
      <div className="card-body-toolbar">
        <span
          className={`collapsible-card__summary collapsible-card__summary--${
            configuredRows.length > 0 ? 'ok' : 'neutral'
          }`}
          data-testid="step2-mapping-summary-pill"
        >
          {summaryText}
        </span>
        <div className="btn-inline">
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={publishedJobsDisabled || busyTop !== null || publishedJobsLoading}
            onClick={() => void handleFetchClick()}
            title="从当前已登录的 BOSS 账号重新拉取在招岗位"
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
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            disabled={startingHosting || isHostingRunning}
            onClick={handleAddManualJob}
            title="抓取失败时手动添加一个岗位映射"
          >
            <Plus size={11} />
            手动添加岗位
          </button>
        </div>
      </div>
      {editingTitleKey === 'new' && titleEditor()}
      {!storageKey && (manualJobs.length > 0 || editingTitleKey !== null) &&
        <small>尚未识别 BOSS 账号，手动修改仅在当前页面有效。</small>}
      <div className="boss-mapping-sub">
        <Zap size={11} />
        <span>
          {isHostingRunning
            ? '托管运行中：暂停后可拖拽调整顺序、修改岗位映射或剩余招呼目标数量'
            : '可拖拽调整打招呼顺序，将按从上往下依次打满目标后再切下一岗'}
        </span>
      </div>

      <WordbookVersionNotice
        platformBaseUrl={platformStatus.base_url}
        activeWordbook={platformStatus.active_wordbook}
        onNotify={onNotify}
      />

      {openJobs.length === 0 ? (
        <div className="boss-mapping-empty">
          <div className="boss-mapping-empty__text" role="status">
            {publishedJobsLoading
              ? '正在读取 BOSS 岗位…'
              : publishedJobsMeta?.message ||
                '请先完成「一键自检」（或点击「拉取岗位」）获取当前 BOSS 已上架在招岗位。'}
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
                打开boss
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
        <>
          <div className="boss-mapping-list">
            {openJobs.map((bJob, idx) => {
              const rowTitle = bJob.title;
              const ambiguous = titleCounts.get(rowTitle) !== 1;
              const draft: RowConfigDraft = drafts[bJob.key] ?? {
                companyId: null,
                jobId: null,
                autoReply: false,
                autoGreet: false,
                greetTarget: 0,
                greetCompleted: 0,
                error: null,
                suggested: false,
                dirty: false,
              };
              const jobOpts =
                draft.companyId != null
                  ? jobOptionsByCompany.get(draft.companyId) ?? []
                  : [];
              const selectedCloudComp = companies.find(
                (c) => c.company_id === draft.companyId,
              );
              const selectedCloudJob = selectedCloudComp?.jobs.find(
                (j) => j.job_id === draft.jobId,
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
              const isConfigured =
                !ambiguous &&
                draft.jobId != null &&
                (draft.autoReply || (draft.autoGreet && draft.greetTarget > 0));
              const targetInputId = `${idPrefix}-greet-target-${idx}`;

              const isDraggingThis = dragState?.draggingKey === bJob.key;
              const showIndicatorBefore =
                dragState !== null &&
                dragState.insertSlot === idx &&
                dragState.insertSlot !== dragState.fromIndex &&
                dragState.insertSlot !== dragState.fromIndex + 1;
              const showIndicatorAfterLast =
                idx === openJobs.length - 1 &&
                dragState !== null &&
                dragState.insertSlot === openJobs.length &&
                dragState.insertSlot !== dragState.fromIndex &&
                dragState.insertSlot !== dragState.fromIndex + 1;

              return (
                <React.Fragment key={bJob.key}>
                  {showIndicatorBefore && (
                    <div
                      className="boss-map-drop-indicator"
                      data-testid="boss-map-drop-indicator"
                      aria-hidden="true"
                    />
                  )}
                  <div
                    ref={(el) => {
                      if (el) {
                        rowRefs.current.set(bJob.key, el);
                      } else {
                        rowRefs.current.delete(bJob.key);
                      }
                    }}
                    data-job-key={bJob.boss_job_key || bJob.key}
                    className={`boss-map-row ${isConfigured ? 'is-active-target' : ''} ${
                      isDraggingThis ? 'is-dragging' : ''
                    }`}
                  >
                    <div className="boss-map-row__head">
                      <button
                        type="button"
                        className="boss-map-drag-handle"
                        data-testid={`job-drag-handle-${idx}`}
                        aria-label={`拖拽调整 ${rowTitle} 打招呼顺序`}
                        title={
                          isHostingRunning
                            ? '请先暂停托管后再拖拽调整顺序'
                            : '按住 ⋮⋮ 上下拖动调整打招呼顺序（也可按上下方向键）'
                        }
                        disabled={isHostingRunning || startingHosting || openJobs.length <= 1}
                        onPointerDown={(ev) => handleDragPointerDown(ev, bJob, idx)}
                        onPointerMove={handleDragPointerMove}
                        onPointerUp={handleDragPointerUp}
                        onPointerCancel={handleDragPointerCancel}
                        onKeyDown={(ev) => handleDragHandleKeyDown(ev, idx)}
                      >
                        <span className="boss-map-drag-grip" aria-hidden="true">
                          ⋮⋮
                        </span>
                      </button>
                      <div className="boss-map-row__title-wrap">
                      <div className="boss-map-row__title-line">
                        {editingTitleKey === bJob.key ? titleEditor(bJob) : <>
                          <span className="boss-map-row__title" title={rowTitle}>{rowTitle}</span>
                          <button type="button" className="boss-map-row__edit-title"
                            aria-label={'编辑 ' + rowTitle + ' 名称'} title="修改本地匹配名称"
                            disabled={isHostingRunning || startingHosting}
                            onClick={() => { setEditingTitleKey(bJob.key); setEditingTitleValue(rowTitle); }}>
                            <Edit3 size={12} />
                          </button>
                          {bJob.source === 'manual_mapping' && <button type="button"
                            className="boss-map-row__edit-title" aria-label="删除手动岗位"
                            disabled={isHostingRunning || startingHosting}
                            onClick={() => setManualJobs(prev => prev.filter(j => j.key !== bJob.key))}>
                            <Trash2 size={12} />
                          </button>}
                        </>}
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
                      ) : isConfigured ? (
                        <span className="cloud-pill cloud-pill--ok">
                          <CheckCircle2 size={10} />
                          已启用
                        </span>
                      ) : draft.jobId != null && draft.suggested ? (
                        <span className="cloud-pill cloud-pill--warn">
                          <Sparkles size={10} />
                          建议匹配
                        </span>
                      ) : draft.jobId != null ? (
                        <span className="cloud-pill cloud-pill--brand">已绑定</span>
                      ) : (
                        <span className="cloud-pill cloud-pill--muted">未绑定</span>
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
                        value={draft.companyId != null ? String(draft.companyId) : ''}
                        options={companyOptions}
                        placeholder="搜企业（支持首字母）"
                        searchPlaceholder="输中文 / 拼音 / 首字母..."
                        disabled={ambiguous || startingHosting || companies.length === 0}
                        onChange={(val) => handleCompanySelect(bJob, val)}
                      />
                    </div>
                    <div className="boss-map-row__field">
                      <span className="boss-map-row__field-lbl">云端岗位</span>
                      <SearchableSelect
                        compact
                        clearable
                        ariaLabel={`为 ${bJob.title} 选择云端岗位`}
                        value={draft.jobId != null ? String(draft.jobId) : ''}
                        options={jobOpts}
                        placeholder={
                          draft.companyId == null ? '请先选企业' : '搜岗位（可清空解绑）'
                        }
                        searchPlaceholder="输岗位名 / 首字母..."
                        disabled={ambiguous || startingHosting || draft.companyId == null || jobOpts.length === 0}
                        onChange={(val) => handleJobSelect(bJob, val)}
                      />
                    </div>
                  </div>

                  {/* Independent Auto-Reply + Auto-Greet + Greet Target Stepper */}
                  <div className="job-hosting-controls">
                    <label className="job-action-check">
                      <input
                        type="checkbox"
                        checked={!ambiguous && draft.autoReply}
                        disabled={ambiguous || startingHosting}
                        onChange={(e) => handleAutoReplyToggle(bJob, e.target.checked)}
                      />
                      <span>自动回复</span>
                    </label>

                    <div className="job-greet-group">
                      <label className="job-action-check">
                        <input
                          type="checkbox"
                          checked={!ambiguous && draft.autoGreet}
                          disabled={ambiguous || startingHosting}
                          onChange={(e) => handleAutoGreetToggle(bJob, e.target.checked)}
                        />
                        <span>自动招呼</span>
                      </label>

                      <div className={`greet-target-control ${!draft.autoGreet ? 'is-disabled' : ''}`}>
                        <label className="greet-target-control__label" htmlFor={targetInputId}>
                          招呼目标数量：
                        </label>
                        <div className="greet-stepper">
                          <FocusSafeInput
                            id={targetInputId}
                            type="number"
                            inputMode="numeric"
                            min={0}
                            max={500}
                            step={1}
                            className="greet-stepper__input"
                            aria-label={`${bJob.title} 招呼目标数量`}
                            disabled={ambiguous || !draft.autoGreet || startingHosting}
                            value={String(draft.greetTarget)}
                            onChange={(e) => handleGreetTargetInput(bJob, e.target.value)}
                          />
                          <div className="greet-stepper__btns">
                            <button
                              type="button"
                              className="greet-stepper__btn"
                              aria-label={`增加 ${bJob.title} 招呼目标数量`}
                              title="增加 1"
                              disabled={ambiguous || !draft.autoGreet || startingHosting || draft.greetTarget >= 500}
                              onClick={() => handleGreetTargetStep(bJob, 1)}
                            >
                              ▲
                            </button>
                            <button
                              type="button"
                              className="greet-stepper__btn"
                              aria-label={`减少 ${bJob.title} 招呼目标数量`}
                              title="减少 1"
                              disabled={ambiguous || !draft.autoGreet || startingHosting || draft.greetTarget <= 0}
                              onClick={() => handleGreetTargetStep(bJob, -1)}
                            >
                              ▼
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>

                  {(selectedCloudJob || draft.greetCompleted > 0) && (
                    <div className="boss-map-row__foot">
                      <div className="boss-map-row__foot-left">
                        {draft.greetCompleted > 0 && (
                          <span className="mini-meta-tag is-ok">
                            今日已招呼 {draft.greetCompleted} 人
                          </span>
                        )}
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
                            {selectedCloudJob.rag_sync.rag_ready ? ' · 知识库就绪' : ''}
                          </span>
                        )}
                      </div>
                    </div>
                  )}

                  {draft.error && (
                    <div className="boss-map-row__error" role="alert">
                      <AlertCircle size={11} />
                      <span>{draft.error}</span>
                    </div>
                  )}
                </div>
                {showIndicatorAfterLast && (
                  <div
                    className="boss-map-drop-indicator"
                    data-testid="boss-map-drop-indicator"
                    aria-hidden="true"
                  />
                )}
                </React.Fragment>
              );
            })}
          </div>

          <div className="step2-start-footer">
            <div className="step2-start-summary" role="status">
              自动招呼 <strong>{autoGreetCount}</strong> 岗（共 <strong>{totalGreetTarget}</strong> 人）
              {' · '}
              自动回复 <strong>{autoReplyCount}</strong> 岗
            </div>
            {scheduleSection}
            <button
              type="button"
              className="btn btn-primary full-width step2-start-btn"
              disabled={startingHosting || isHostingRunning || openJobs.length === 0}
              onClick={() => void handleStartClick()}
            >
              <Play size={14} />
              {startingHosting ? '正在保存配置并启动托管...' : '开始托管'}
            </button>
          </div>
        </>
      )}
    </CollapsibleCard>
  );
}
