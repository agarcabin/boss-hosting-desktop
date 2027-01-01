import React, { useEffect, useId, useMemo, useState } from 'react';
import {
  AlertCircle,
  ChevronUp,
  ChevronDown,
  BookOpen,
  Briefcase,
  CheckCircle2,
  Check,
  Edit3,
  LockKeyhole,
  ExternalLink,
  SlidersHorizontal,
  RefreshCw,
  Sparkles,
  Plus,
  Trash2,
  Cloud,
} from 'lucide-react';
import type {
  BossPublishedJob,
  BossPublishedJobsResult,
  JobConfigItem,
  PlatformStatusResult,
  SavedJobList,
  SelectorCatalogResult,
  SelectorCompanyGroup,
  SelectorJobItem,
} from '../types/ipc';
import { mappingWordbookLabel, resolveWordbookVersionText } from '../lib/wordbookNotice';
import { useJobCardSort } from './useJobCardSort';
import { CollapsibleCard } from './CollapsibleCard';
import { FocusSafeInput } from './FocusSafeField';
import { SearchableSelect, companyColor, CompanyDot, type SearchableSelectOption } from './SearchableSelect';
import { WordbookVersionNotice } from './WordbookVersionNotice';

export interface FollowupTriggerSettings {
  followup_after_greeting: boolean;
  followup_at_time_enabled: boolean;
  followup_at_time: string;
}

export function isValidFollowupTime(raw: string): boolean {
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(raw || '').trim());
}

export interface MappingTotals {
  autoGreetCount: number;
  totalGreetTarget: number;
  autoReplyCount: number;
}

export function JobMappingSummary({ autoGreetCount, totalGreetTarget, autoReplyCount }: MappingTotals) {
  return <>
    <span>自动招呼 <strong>{autoGreetCount}</strong> 岗，剩余 <strong>{totalGreetTarget}</strong> 人</span>
    <span>自动回复 <strong>{autoReplyCount}</strong> 岗</span>
  </>;
}

export interface BossJobMappingPanelProps {
  onTotalsChange?: (totals: MappingTotals) => void;
  platformStatus: PlatformStatusResult;
  catalog: SelectorCatalogResult | null;
  publishedJobs: BossPublishedJob[];
  publishedJobsMeta: Omit<BossPublishedJobsResult, 'jobs'> | null;
  jobConfigs?: JobConfigItem[];
  followupTriggers?: FollowupTriggerSettings;
  onFollowupTriggersChange?: (next: FollowupTriggerSettings) => void;
  publishedJobsLoading?: boolean;
  cloudBlocked?: boolean;
  isHostingRunning?: boolean;
  mappingLocked?: boolean;
  scheduleSaving?: boolean;
  open?: boolean;
  tourStep?: import('./HostingTour').TourStep | null;
  scheduleSection?: React.ReactNode;
  contactReminder?: React.ReactNode;
  startRef?: React.Ref<() => Promise<void>>;
  onToggleOpen?: (nextOpen: boolean) => void;
  onFetchPublishedJobs: () => Promise<void>;
  onWakeBoss: () => Promise<void>;
  onRefreshCatalog: () => Promise<void>;
  onStartHosting: (configs: JobConfigItem[], accountLabel: string) => Promise<void | boolean>;
  mappingRequest?: { title: string; serial: number };
  deletionLocked?: boolean;
  onDeleteCard?: (job: BossPublishedJob) => Promise<void>;
  onBindingChange?: (item: JobConfigItem, label: string) => Promise<void>;
  onSaveJobOrder?: (
    configs: JobConfigItem[],
    accountLabel: string,
    orderKeys: string[],
  ) => Promise<void>;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export interface RowConfigDraft {
  companyName?: string;
  jobName?: string;
  companyId: number | null;
  jobId: number | null;
  autoReply: boolean;
  autoFollowup: boolean;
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

export function editedGreetingTarget(value: number) {
  const greetTarget = clampGreetTarget(value);
  return { greetTarget, autoGreet: greetTarget > 0 };
}

/** Suggest the best matching cloud (company, job) pair for an unmapped BOSS published job. */
function findBestSuggestion(
  bossJob: BossPublishedJob,
  companies: SelectorCompanyGroup[],
): { companyId: number; jobId: number } | null {
  if (companies.length === 0) return null;
  const targetTitle = (bossJob.title || '').trim().toLowerCase();
  if (!targetTitle) return null;

  let bestScore = 0;
  let bestPair: { companyId: number; jobId: number } | null = null;

  for (const comp of companies) {
    for (const job of comp.jobs) {
      if (job.status === 'paused') continue; // Paused jobs require an explicit choice.
      const jt = (job.title || '').trim().toLowerCase();
      let score = 0;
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

function availability(job: SelectorJobItem | undefined) {
  const hasBook = Boolean(job?.wordbook?.id && job.wordbook_ready !== false);
  const hasKnowledge = (job?.rag_sync?.rag_ready ?? job?.rag_ready) === true;
  const pending = job?.rag_sync?.rag_pending === true;
  const label = pending ? (hasBook ? '知识库待同步' : '词库未就绪 · 知识库待同步') :
    hasBook && hasKnowledge ? '知识库&词库 已就绪' :
    hasKnowledge ? '词库未就绪' : hasBook ? '知识库未就绪' : '词库&知识库未就绪';
  return { hasBook, hasKnowledge, pending, label };
}

function includeSavedOption(options: SearchableSelectOption[], id: number | null, name: string | undefined, kind: string) {
  if (id == null || options.some(option => option.value === String(id))) return options;
  return [{ value: String(id), label: name || `${kind} #${id}`, disabled: true, sublabel: '上次映射，当前目录未返回' }, ...options];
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
): { ok: true } | { ok: false; message: string; invalidKeys: string[] } {
  const invalidKeys: string[] = [];
  for (const cfg of configs) {
    if ((cfg.auto_reply || cfg.auto_greet || cfg.auto_followup) && cfg.cloud_job_id == null) {
      invalidKeys.push(cfg.boss_job_key);
    }
  }
  if (invalidKeys.length > 0) {
    return {
      ok: false,
      message: '已勾选回复、招呼或跟进的岗位必须先绑定云端岗位',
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
      message: '请至少为一个已上架岗位勾选「自动回复」，或勾选「自动招呼」并设置大于 0 的招呼次数',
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
  const user = [platform.base_url, platform.user?.id, platform.user?.username];
  const personal = !!(platform.base_url && platform.user?.id && platform.user?.username && !platform.is_guest);
  const owner = JSON.stringify(user);
  const account = meta?.boss_account_id || meta?.observed_account_label ||
    (meta?.account_label !== '当前BOSS账号' && meta?.account_label);
  const blocked = meta?.scope_unverified || meta?.code === 'boss_account_changed';
  const previous = platform.saved_job_lists?.[0];
  const lastKey = personal ? 'mapping-last:' + owner : '';
  const recent = React.useRef<{owner:string; account:string | number; jobs:BossPublishedJob[]; complete:boolean} | null>(null);
  const fallback = !blocked && !account && !meta?.ok && !props.publishedJobs.length;
  let last = recent.current?.owner === owner ? recent.current.account : undefined;
  if (fallback && lastKey && last === undefined) {
    try { last = JSON.parse(localStorage.getItem(lastKey) || 'null'); } catch { /* No previous editor. */ }
  }
  const scopeAccount = account || (fallback && (last ?? (previous?.account_id || previous?.account_label))) || null;
  const scope = JSON.stringify([...user, scopeAccount, null]);
  const incoming = recent.current?.owner === owner && recent.current.account === scopeAccount ? recent.current.jobs : [];
  useEffect(() => {
    if (blocked || !account || !meta?.ok || !personal) return;
    const jobs = [...props.publishedJobs];
    const lastScan = recent.current;
    const same = lastScan?.owner === owner && lastScan.account === account;
    const complete = !meta.partial && meta.paging?.complete !== false &&
      (meta.source === 'job_management' || !!meta.sources?.includes('job_management'));
    if (same && !complete) {
      for (const old of lastScan.jobs) {
        if (!jobs.some(j => j.key === old.key || j.title === old.title ||
            j.title_aliases?.includes(old.title) || (old.boss_job_id && j.boss_job_id === old.boss_job_id))) jobs.push(old);
      }
    }
    recent.current = { owner, account, jobs, complete:complete || (same && lastScan.complete) };
    try { localStorage.setItem(lastKey, JSON.stringify(account)); } catch { /* Session only. */ }
  }, [owner, account, meta, props.publishedJobs, blocked, personal, lastKey]);
  const prior = platform.saved_job_lists?.find(list => (list.account_id || list.account_label) === String(scopeAccount));
  const effective = useMemo(() => fallback && scopeAccount ? {
    ...meta, ok:false, boss_account_id:prior?.account_id || (prior ? null : scopeAccount),
    account_label:prior?.account_label || '当前BOSS账号',
  } as BossJobMappingPanelProps['publishedJobsMeta'] : meta, [fallback, scopeAccount, prior, meta]);
  return <MappingEditor key={blocked ? 'blocked:' + scope : scope} {...props} publishedJobsMeta={effective}
    onDeleteCard={props.onDeleteCard && (async job => {
      await props.onDeleteCard!(job);
      const lastScan = recent.current;
      if (lastScan?.owner === owner && lastScan.account === scopeAccount) {
        lastScan.jobs = lastScan.jobs.filter(j => j.key !== job.key);
      }
    })}
    storageKey={personal && !blocked ? 'mapping-v2:' + scope : ''}
    unboundKey={personal && !blocked ? 'mapping-v2:' + JSON.stringify([...user, null, null]) : ''}
    legacyKey={personal && !blocked ? 'unbound-job-titles:' + owner : ''}
    hasFullScan={recent.current?.owner === owner && recent.current.account === scopeAccount && recent.current.complete}
    incoming={incoming} />;
}

function manualCard(title: string, key = 'manual:' + crypto.randomUUID()): BossPublishedJob {
  return { key, boss_job_key:key, title, boss_published_title:title, source:'manual_mapping',
    status:'active', status_label:'手动添加' };
}

type CardSettings = Pick<RowConfigDraft, 'autoReply' | 'autoGreet' | 'autoFollowup' | 'companyId' | 'jobId'> & {
  // After start the ledger owns the remaining count. Never refill it from an old draft.
  greetTarget: number | null;
};

function settingsId(job: BossPublishedJob) {
  return job.boss_job_id ? 'id:' + job.boss_job_id : 'key:' + (job.boss_job_key || job.key);
}

function readSettings(key: string): Record<string, CardSettings> {
  if (!key) return {};
  try {
    const value = JSON.parse(localStorage.getItem(key) || '{}');
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch { return {}; }
}

function restoreSettings(row: RowConfigDraft, saved?: CardSettings): RowConfigDraft {
  if (!saved || row.suggested || !row.jobId || !row.companyId ||
      saved.companyId !== row.companyId || saved.jobId !== row.jobId ||
      typeof saved.autoReply !== 'boolean' || typeof saved.autoGreet !== 'boolean' ||
      typeof saved.autoFollowup !== 'boolean') return row;
  return { ...row, autoReply: saved.autoReply, autoGreet: saved.autoGreet, autoFollowup: saved.autoFollowup,
    greetTarget: saved.greetTarget == null ? row.greetTarget : clampGreetTarget(saved.greetTarget) };
}

type HistoryItem = SavedJobList['items'][number];
type LocalCard = BossPublishedJob & { restoredFrom?: HistoryItem };

// A restored listing is an editable local card, never evidence that a BOSS job is open.
// Reuse a verified pair, or require one exact company + position match for older snapshots.
export function restoredBinding(
  item: HistoryItem, companies: SelectorCompanyGroup[],
  rows: Array<JobConfigItem | NonNullable<PlatformStatusResult['active_mapping']>>,
  account: Pick<SavedJobList, 'account_id' | 'account_label'>,
) {
  const pairs = new Map<string, {companyId: number; jobId: number}>();
  for (const row of rows) {
    if (row.boss_account_id ? String(row.boss_account_id) !== account.account_id :
        row.boss_account_label && row.boss_account_label !== '当前BOSS账号' &&
        row.boss_account_label !== account.account_label) continue;
    const native = row.boss_job_id || (row.boss_job_key?.startsWith('boss-id:') && row.boss_job_key.slice(8));
    if (native && item.id ? String(native) !== item.id : !item.key || row.boss_job_key !== item.key) continue;
    const companyId = Number(row.company_id);
    const jobId = Number(('cloud_job_id' in row && row.cloud_job_id) || row.job_id);
    if (companyId && jobId) pairs.set(companyId + ':' + jobId, {companyId, jobId});
  }
  if (pairs.size) return pairs.size === 1 ? [...pairs.values()][0] : null;
  if (!item.company || !item.position) return null;
  const hits = companies.filter(c => c.company_name === item.company).flatMap(c =>
    c.jobs.filter(j => j.title === item.position).map(j => ({companyId:c.company_id, jobId:j.job_id})));
  return hits.length === 1 ? hits[0] : null;
}

function readEdits(key: string): { manualJobs: LocalCard[]; titles: Record<string,string> } {
  try {
    const data = key && JSON.parse(localStorage.getItem(key) || 'null');
    if (Array.isArray(data?.manualJobs) && data.manualJobs.every((j: BossPublishedJob) =>
      j?.key?.startsWith('manual:') && typeof j.title === 'string' && j.title.trim()) && data.titles &&
      Object.values(data.titles).every(v => typeof v === 'string')) return data;
  } catch { /* Storage unavailable or corrupt. */ }
  return { manualJobs: [], titles: {} };
}

export function compareSavedJobs(
  jobs: BossPublishedJob[], meta: BossJobMappingPanelProps['publishedJobsMeta'], lists: SavedJobList[],
) {
  const id = String(meta?.boss_account_id || '');
  const label = meta?.observed_account_label || (meta?.account_label !== '当前BOSS账号' && meta?.account_label) || '';
  const verified = !!meta?.ok && !meta.scope_unverified && meta.code !== 'boss_account_changed' && !!(id || label);
  const exact = id ? lists.find(list => list.account_id === id) : undefined;
  const byLabel = label ? lists.filter(list => list.account_label === label) : [];
  // Keep the comparison anchored to the scan, even after a platform status refresh.
  const previous = meta?.previous_job_list !== undefined ? meta.previous_job_list ?? undefined
    : !id && !label ? lists[0] : exact ??
      (byLabel.length === 1 && (!id || !byLabel[0].account_id) ? byLabel[0] : undefined);
  const saved = previous?.items ?? [];
  const matched = new Set<SavedJobList['items'][number]>();
  const badges = new Map<string, string>();
  const nativeId = (job: BossPublishedJob) => {
    const key = job.boss_job_key || job.key;
    return String(job.boss_job_id || (key.startsWith('boss-id:') ? key.slice(8) : ''));
  };
  const norm = (text: string) => text.normalize('NFKC').replace(/\s+/g, '');
  const names = (job: BossPublishedJob) => [job.title, ...(job.title_aliases ?? [])].map(norm);
  const mapped = (item: SavedJobList['items'][number]) => item.mapped ?? Boolean(item.position);
  for (const job of jobs) {
    const manual = job.source === 'manual_mapping';
    const key = job.boss_job_key || job.key;
    const native = nativeId(job);
    let hits = native ? saved.filter(item => item.id === native) : [];
    if (!hits.length) {
      hits = saved.filter(item => !(native && item.id) && item.key === key && !key.startsWith('title:'));
    }
    let ambiguous = false;
    if (!hits.length && !manual) {
      // Content equivalence is only for badges. It never transfers a binding or permissions.
      hits = saved.filter(item => names(job).includes(norm(item.title))
        && (!job.city || !item.city || norm(job.city) === norm(item.city)));
      ambiguous = hits.some(item => jobs.filter(other => names(other).includes(norm(item.title))).length !== 1);
    }
    if (hits.length === 1 && !ambiguous && !matched.has(hits[0])) {
      matched.add(hits[0]);
      if (job.source === 'retained' && mapped(hits[0])) badges.set(job.key, '上次保存');
    } else if (!hits.length && previous && verified && !meta?.daily_cached
               && !manual && job.source !== 'retained') {
      badges.set(job.key, '本次新增');
    }
  }
  return { previous, verified, badges, missing: saved.filter(item => mapped(item) && !matched.has(item)) };
}

const EMPTY_CONFIGS: JobConfigItem[] = [];

function MappingEditor({
  storageKey, unboundKey, legacyKey, incoming, hasFullScan,
  platformStatus,
  catalog,
  publishedJobs,
  publishedJobsMeta,
  jobConfigs = EMPTY_CONFIGS,
  publishedJobsLoading = false,
  cloudBlocked = false,
  isHostingRunning = false,
  mappingLocked = false,
  onTotalsChange,
  scheduleSaving = false,
  open,
  tourStep, scheduleSection,
  contactReminder,
  startRef,
  onToggleOpen,
  onFetchPublishedJobs,
  onWakeBoss,
  onRefreshCatalog,
  onStartHosting,
  mappingRequest,
  onBindingChange,
  onSaveJobOrder,
  deletionLocked = false,
  onDeleteCard,
  onNotify,
}: BossJobMappingPanelProps & {
  storageKey: string; unboundKey: string; legacyKey: string; incoming: BossPublishedJob[]; hasFullScan: boolean;
}): React.JSX.Element {
  const idPrefix = useId();
  const companies = useMemo(() => (catalog?.items ?? []).map(company => ({
    ...company, company_id: Number(company.company_id),
    jobs: company.jobs.map(job => ({ ...job, job_id: Number(job.job_id) })),
  })), [catalog?.items]);
  const dailyMappings = useMemo(() => platformStatus.daily_mappings ?? [], [platformStatus.daily_mappings]);
  const activeMapping = platformStatus.active_mapping;
  const isPlatformOnline = Boolean(
    platformStatus.authenticated && !platformStatus.offline_mode && !platformStatus.is_guest,
  );

  const [busyTop, setBusyTop] = useState<'fetch' | 'catalog' | 'wake' | null>(null);
  const [mappingOverride, setMappingOverride] = useState<boolean | null>(null);
  const [picker, setPicker] = useState<{
    key: string; companyId: number | null; jobId: number | null;
  } | null>(null);
  const [initial] = useState(() => {
    const edits = readEdits(storageKey);
    const unbound = storageKey !== unboundKey && publishedJobsMeta?.ok ? readEdits(unboundKey) : null;
    const cards = [...edits.manualJobs, ...(unbound?.manualJobs ?? [])];
    if (legacyKey) {
      try {
        const names = JSON.parse(localStorage.getItem(legacyKey) || '[]');
        if (Array.isArray(names)) for (const name of names) {
          if (typeof name === 'string' && name.trim() && name.length <= 120 &&
              !cards.some(j => j.title === name.trim())) cards.push(manualCard(name.trim()));
        }
      } catch { /* Ignore invalid legacy drafts. */ }
    }
    return { manualJobs: cards.filter((j,i) => cards.findIndex(c => c.title === j.title) === i),
      titles:{...unbound?.titles, ...edits.titles}, migrated: !!unbound };
  });
  const [manualJobs, setManualJobs] = useState<LocalCard[]>(initial.manualJobs);
  const restoreTarget = React.useRef<string | null>(null);
  const [titleOverrides, setTitleOverrides] = useState<Record<string, string>>(initial.titles);
  const [editingTitleKey, setEditingTitleKey] = useState<string | null>(null);
  const [confirmKey, setConfirmKey] = useState<string | null>(null);
  const [editingTitleValue, setEditingTitleValue] = useState('');
  const [localOrderKeys, setLocalOrderKeys] = useState<string[]>([]);

  useEffect(() => {
    if (!storageKey) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify({ manualJobs, titles: titleOverrides }));
      if (initial.migrated) localStorage.removeItem(unboundKey);
      localStorage.removeItem(legacyKey);
    } catch { onNotify('本地保存失败，本次修改仅在当前页面有效', 'warn'); }
  }, [manualJobs, titleOverrides, storageKey]);

  const openJobs = useMemo<LocalCard[]>(() => {
    // A display edit never changes BOSS identity, aliases or sort keys.
    const names = new Set(publishedJobs.flatMap(job => [job.title, ...(job.title_aliases ?? [])]));
    const cards: LocalCard[] = [...publishedJobs];
    const append = (job: LocalCard) => {
      if (names.has(job.title) || cards.some(c => c.key === job.key ||
          (job.boss_job_id && job.boss_job_id === c.boss_job_id))) return;
      cards.push(job);
      names.add(job.title);
    };
    const meta = publishedJobsMeta;
    const blocked = meta?.scope_unverified || meta?.code === 'boss_account_changed';
    const incomplete = !blocked && (!meta?.ok || meta.partial || meta.paging?.complete === false);
    const previous = compareSavedJobs(publishedJobs, meta, platformStatus.saved_job_lists ?? []).previous;
    const replaced = new Set<string>();
    if (!blocked) for (const card of manualJobs) {
      const prior = card.restoredFrom;
      if (!prior) continue;
      if (publishedJobs.some(j => j.key === prior.key || j.boss_job_key === prior.key ||
          (prior.id && (j.boss_job_id === prior.id || j.key === 'boss-id:' + prior.id)))) {
        replaced.add(card.key);
      } else append(card);
    }
    for (const saved of jobConfigs) {
      const key = saved.boss_job_key;
      const title = saved.boss_published_title?.trim();
      if (!title || !key || blocked || replaced.has(key)) continue;
      if (meta?.boss_account_id && saved.boss_account_id && String(saved.boss_account_id) !== String(meta?.boss_account_id)) continue;
      if (key.startsWith('manual:') && !saved.boss_job_id) append(manualCard(title, key));
      else if (saved.boss_job_status === '上次识别' && incomplete)
        append({key, title, boss_job_id:saved.boss_job_id, city:saved.boss_city, status:'active',
          status_label:'上次识别', source:'retained'});
    }
    if (!blocked) {
      for (const job of manualJobs) if (!job.restoredFrom) append(job);
      if (incomplete) for (const j of incoming) append({...j, status_label:'上次识别', source:'retained'});
      for (const item of previous?.items ?? []) {
        if (!item.key || !item.title || replaced.has(item.key)) continue;
        if (item.key.startsWith('manual:')) append(manualCard(item.title, item.key));
        else if (incomplete && !hasFullScan && previous?.items.filter(i => i.title === item.title).length === 1)
          append({key:item.key, title:item.title, boss_job_id:item.id || null, city:item.city,
            status:'active', status_label:'上次识别', source:'retained'});
      }
    }
    return mergeOrderedOpenJobs(cards, jobConfigs, localOrderKeys);
  }, [publishedJobs, jobConfigs, localOrderKeys, manualJobs, publishedJobsMeta, platformStatus.saved_job_lists, incoming, hasFullScan]);

  const comparison = useMemo(() => {
    const result = compareSavedJobs(openJobs, publishedJobsMeta, platformStatus.saved_job_lists ?? []);
    const used = new Set(openJobs.flatMap(job => [job.key, job.restoredFrom?.key]));
    result.missing = result.missing.filter(i => !used.has(i.key));
    return result;
  }, [openJobs, publishedJobsMeta, platformStatus.saved_job_lists]);

  // Display names and historical aliases are not current BOSS publications.
  const duplicateTitles = useMemo(() => {
    const groups = new Map<string, Set<string>>();
    for (const job of openJobs) {
      if (job.status !== 'active' || job.source === 'retained') continue;
      const title = job.title.trim().replace(/\s+/g, ' ');
      if (!title) continue;
      const ids = groups.get(title) ?? new Set<string>();
      ids.add(job.boss_job_id ? 'boss-id:' + job.boss_job_id : job.boss_job_key || job.key);
      groups.set(title, ids);
    }
    return groups;
  }, [openJobs]);

  const titleCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const job of openJobs) {
      for (const title of new Set([job.title, ...(job.title_aliases ?? [])])) {
        counts.set(title, (counts.get(title) ?? 0) + 1);
      }
    }
    return counts;
  }, [openJobs]);

  const configByJobKey = useMemo(() => {
    const map = new Map<string, JobConfigItem>();
    for (const cfg of jobConfigs) {
      if (publishedJobsMeta?.boss_account_id && cfg.boss_account_id && String(cfg.boss_account_id) !== String(publishedJobsMeta?.boss_account_id)) continue;
      if (cfg.boss_job_key) map.set(cfg.boss_job_key, cfg);
      if (cfg.boss_published_title) map.set(`title:${cfg.boss_published_title}`, cfg);
    }
    return map;
  }, [jobConfigs, publishedJobsMeta?.boss_account_id]);

  const configFor = (job: LocalCard) => {
    const config = configByJobKey.get(job.boss_job_key || job.key) ??
      (!job.restoredFrom && titleCounts.get(job.title) === 1 ? configByJobKey.get('title:' + job.title) : undefined);
    if (config?.boss_job_id && job.boss_job_id && String(config.boss_job_id) !== String(job.boss_job_id)) return;
    return config;
  };

  const displayFor = (job: LocalCard) =>
    (titleOverrides[job.key] ?? configFor(job)?.boss_display_title ??
      job.restoredFrom?.display ?? comparison.previous?.items.find(i => i.key === job.key)?.display) || job.title;

  const savedMappingByTitle = useMemo(() => {
    const map = new Map<string, { companyId: number; jobId: number; companyName: string; jobName: string; replyEnabled: boolean; followupEnabled: boolean }>();
    const all = [...(activeMapping ? [activeMapping] : []), ...dailyMappings];
    for (const m of all) {
      if (publishedJobsMeta?.boss_account_id && m.boss_account_id && String(m.boss_account_id) !== String(publishedJobsMeta?.boss_account_id)) continue;
      const published = openJobs.find(j => j.title === m.boss_published_title || j.title_aliases?.includes(m.boss_published_title));
      if (published?.boss_job_id && m.boss_job_id && String(published.boss_job_id) !== String(m.boss_job_id)) continue;
      if (m.boss_published_title && m.job_id) {
        map.set(m.boss_published_title, {
          companyId: Number(m.company_id) || 0,
          jobId: Number(m.job_id),
          companyName: m.company_name || m.mapped_company_name || '',
          jobName: m.cloud_job_name || m.job_title || m.mapped_job_title || '',
          replyEnabled: m.reply_enabled !== false,
          followupEnabled: m.auto_followup ?? m.reply_enabled !== false,
        });
      }
    }
    return map;
  }, [dailyMappings, activeMapping, openJobs, publishedJobsMeta]);

  const companyOptions: SearchableSelectOption[] = useMemo(
    () =>
      companies.map((comp) => ({
        value: String(comp.company_id),
        label: comp.company_name,
        dotColor: companyColor(comp.company_color),
        sublabel: `${comp.city ? `${comp.city} · ` : ''}${comp.jobs.length} 个可选岗位`,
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
          dotColor: companyColor(comp.company_color),
          label: job.title,
          sublabel: [job.salary_structure || job.work_location,
            job.status === 'paused' && job.wordbook && resolveWordbookVersionText(job.wordbook, ''),
          ].filter(Boolean).join(' · ') || undefined,
          badge: job.status === 'paused' ? '临时停招' :
            job.wordbook ? resolveWordbookVersionText(job.wordbook, '') || undefined : undefined,
          badgeTone: job.status === 'paused' ? 'warn' : !job.rag_sync?.rag_pending && availability(job).hasKnowledge ? 'ok' : 'brand',
          keywords: [job.job_code, job.work_location, job.wordbook?.title || ''].filter(Boolean),
        })),
      );
    }
    return map;
  }, [companies]);

  const settingsKey = storageKey && 'card-settings:' + storageKey;
  const [settings, setSettings] = useState(() => readSettings(settingsKey));
  const persistSettings = (values: Record<string, CardSettings>) => {
    setSettings(values);
    if (!settingsKey) return;
    try { localStorage.setItem(settingsKey, JSON.stringify(values)); }
    catch { onNotify('本机保存失败，本次修改仅在当前页面有效', 'warn'); }
  };

  const rememberSettings = (values: Record<string, CardSettings>, job: BossPublishedJob, row: RowConfigDraft, started = false) => {
    if (row.suggested || !row.companyId || !row.jobId) return;
    const { companyId, jobId, autoReply, autoGreet, autoFollowup } = row;
    values[settingsId(job)] = { companyId, jobId, autoReply, autoGreet, autoFollowup,
      greetTarget: started && autoGreet ? null : clampGreetTarget(row.greetTarget) };
  };

  // Hydrate row drafts from backend jobConfigs / saved mappings / smart suggestions
  // Also sync live decremented greet_target when backend updates jobConfigs (e.g. during/after run pause)
  const hydrateDrafts = React.useCallback(
    (prev: Record<string, RowConfigDraft>) => {
      if (!openJobs.length) return prev;
      const next: Record<string, RowConfigDraft> = { ...prev };
      for (const bJob of openJobs) {
        const backendCfg = configFor(bJob);
        const savedMapping =
          titleCounts.get(bJob.title) === 1
            ? savedMappingByTitle.get(bJob.title) ??
              (bJob.title_aliases ?? [])
                .map((alias) => savedMappingByTitle.get(alias))
                .find(Boolean)
            : undefined;
        const existing = next[bJob.key];

        if (backendCfg && (backendCfg.cloud_job_id || backendCfg.job_id)) {
          const resolvedJobId = Number(backendCfg.cloud_job_id ?? backendCfg.job_id) || null;
          const saved = resolvedJobId === savedMapping?.jobId ? savedMapping : undefined;
          // A saved pair must still exist together. Infer the company only for legacy job-only mappings.
          const resolvedCompId = Number(backendCfg.company_id) || saved?.companyId ||
            findCompanyIdForJob(companies, resolvedJobId);
          const names = {
            companyName: backendCfg.company_name || saved?.companyName,
            jobName: backendCfg.cloud_job_name || backendCfg.job_title || saved?.jobName,
          };
          if (!existing) {
            next[bJob.key] = {
              ...names,
              companyId: resolvedCompId,
              jobId: resolvedJobId,
              autoReply: Boolean(backendCfg.auto_reply ?? backendCfg.reply_enabled),
              autoFollowup: Boolean(backendCfg.auto_followup ?? backendCfg.auto_reply ?? backendCfg.reply_enabled),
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
              ...(!existing.dirty && names),
              suggested: false,
              companyId: existing.dirty ? existing.companyId : resolvedCompId,
              jobId: existing.dirty ? existing.jobId : resolvedJobId,
              autoReply: existing.dirty ? existing.autoReply : Boolean(backendCfg.auto_reply ?? backendCfg.reply_enabled),
              autoFollowup: existing.dirty ? existing.autoFollowup : Boolean(backendCfg.auto_followup ?? backendCfg.auto_reply ?? backendCfg.reply_enabled),
              autoGreet: existing.dirty ? existing.autoGreet : Boolean(backendCfg.auto_greet),
              greetTarget: clampGreetTarget(backendCfg.greet_target ?? existing.greetTarget),
              greetCompleted: Math.max(0, backendCfg.greet_completed ?? existing.greetCompleted),
            };
          }
        } else if (bJob.restoredFrom) {
          if (existing?.dirty) continue;
          const item = bJob.restoredFrom;
          const pair = restoredBinding(item, companies,
            [...jobConfigs, ...dailyMappings, ...(activeMapping ? [activeMapping] : [])],
            { account_id: String(publishedJobsMeta?.boss_account_id || ''),
              account_label: publishedJobsMeta?.observed_account_label || publishedJobsMeta?.account_label || '' });
          next[bJob.key] = {
            companyId: pair?.companyId ?? null, jobId: pair?.jobId ?? null,
            companyName: item.company, jobName: item.position,
            autoReply: false, autoFollowup: false, autoGreet: false, greetTarget: 0, greetCompleted: 0,
            error: null, suggested: false, dirty: false,
          };
        } else if (savedMapping && !existing?.dirty) {
          next[bJob.key] = {
            companyName: savedMapping.companyName,
            jobName: savedMapping.jobName,
            companyId: savedMapping.companyId || findCompanyIdForJob(companies, savedMapping.jobId),
            jobId: savedMapping.jobId,
            autoReply: savedMapping.replyEnabled,
            autoFollowup: savedMapping.followupEnabled,
            autoGreet: false,
            greetTarget: 0,
            greetCompleted: 0,
            error: null,
            suggested: false,
            dirty: false,
          };
        } else if (!existing?.dirty) {
          const suggestion = findBestSuggestion(bJob, companies);
          next[bJob.key] = {
            companyId: suggestion?.companyId ?? null,
            jobId: suggestion?.jobId ?? null,
            autoReply: false,
            autoFollowup: false,
            autoGreet: false,
            greetTarget: 0,
            greetCompleted: 0,
            error: null,
            suggested: suggestion !== null,
            dirty: false,
          };
        }
        if (!isHostingRunning && !next[bJob.key].dirty) {
          next[bJob.key] = restoreSettings(next[bJob.key], settings[settingsId(bJob)]);
        }
      }
      return next;
    }, [openJobs, configByJobKey, savedMappingByTitle, titleCounts, companies, isHostingRunning, settings,
        jobConfigs, dailyMappings, activeMapping, publishedJobsMeta],
  );
  const [drafts, setDrafts] = useState(() => hydrateDrafts({}));
  useEffect(() => { setDrafts(hydrateDrafts); }, [hydrateDrafts]);

  const updateDraft = (jobKey: string, updater: (cur: RowConfigDraft) => RowConfigDraft) => {
    const job = openJobs.find(j => j.key === jobKey);
    const current = drafts[jobKey];
    if (!job || !current) return;
    const next = { ...updater(current), dirty: true };
    const values = { ...settings };
    if (next.jobId !== current.jobId || next.companyId !== current.companyId) {
      delete values[settingsId(job)];
      next.greetTarget = 0;
    } else {
      rememberSettings(values, job, next);
    }
    persistSettings(values);
    setDrafts(prev => ({ ...prev, [jobKey]: next }));
  };

  const mappedJob = (draft?: { companyId: number | null; jobId: number | null }) => {
    const company = companies.find(c => c.company_id === draft?.companyId);
    const job = company?.jobs.find(j => j.job_id === draft?.jobId);
    return { company, job, ...availability(job) };
  };

  const confirmMapping = (key: string, selection: NonNullable<typeof picker>, cur: RowConfigDraft) => {
    const { company, job, hasBook, hasKnowledge } = mappedJob(selection);
    const same = cur.companyId === selection.companyId && cur.jobId === selection.jobId;
    const value = {
        ...cur, companyId: selection.companyId, jobId: selection.jobId,
        companyName: company?.company_name || (same ? cur.companyName : ''),
        jobName: job?.title || (same ? cur.jobName : ''),
        autoReply: same && hasKnowledge && cur.autoReply,
        autoFollowup: same && hasKnowledge && cur.autoFollowup,
        autoGreet: same && hasBook && cur.autoGreet,
        error: null, suggested: false,
    };
    updateDraft(key, () => value);
    const index = openJobs.findIndex(job => job.key === key);
    if (index >= 0 && onBindingChange) {
      const item = buildPayloadItems(openJobs, { ...drafts, [key]: value })[index];
      void onBindingChange(item, publishedJobsMeta?.account_label || '当前BOSS账号');
    }
  };

  const handleAutoReplyToggle = (bJob: BossPublishedJob, checked: boolean) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      autoReply: checked,
      suggested: false,
      error: null,
    }));
  };

  const handleAutoGreetToggle = (bJob: BossPublishedJob, checked: boolean) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      autoGreet: checked,
      suggested: false,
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
      ...editedGreetingTarget(parsed),
      error: null,
    }));
  };

  const handleGreetTargetStep = (bJob: BossPublishedJob, delta: number) => {
    updateDraft(bJob.key, (cur) => ({
      ...cur,
      ...editedGreetingTarget(cur.greetTarget + delta),
      error: null,
    }));
  };

  const buildPayloadItems = (jobsList: readonly BossPublishedJob[] = openJobs, rows = drafts): JobConfigItem[] => {
    const accLabel = publishedJobsMeta?.account_label || '当前BOSS账号';
    return jobsList.map((bJob, sortIdx) => {
      // A recommendation is never a confirmed binding, even during a bulk save.
      const draft = rows[bJob.key]?.suggested ? undefined : rows[bJob.key];
      const { company, job: cloudJob, hasBook, hasKnowledge } = mappedJob(draft);
      const autoGreet = Boolean(hasBook && draft?.autoGreet);
      const autoReply = Boolean(hasKnowledge && draft?.autoReply);
      return {
        boss_job_key: bJob.boss_job_key || bJob.key,
        boss_job_id: bJob.boss_job_id ?? null,
        boss_published_title: bJob.boss_published_title || bJob.title,
        boss_original_title: bJob.boss_published_title || bJob.title,
        boss_account_id: publishedJobsMeta?.boss_account_id,
        boss_display_title: displayFor(bJob) === bJob.title ? '' : displayFor(bJob),
        boss_account_label: accLabel,
        boss_city: bJob.city || '',
        boss_salary: bJob.salary || '',
        boss_job_status: bJob.status_label || bJob.status || '开放中',
        company_id: draft?.companyId ?? null,
        cloud_job_id: draft?.jobId ?? null,
        job_id: draft?.jobId ?? null,
        company_name: company?.company_name || draft?.companyName || '',
        cloud_job_name: cloudJob?.title || draft?.jobName || '',
        job_title: cloudJob?.title || draft?.jobName || '',
        wordbook_ready: hasBook,
        rag_ready: hasKnowledge,
        wordbook_id: cloudJob?.wordbook?.id ?? null,
        auto_reply: autoReply,
        auto_followup: Boolean(hasKnowledge && draft?.autoFollowup),
        reply_enabled: autoReply,
        auto_greet: autoGreet,
        greet_target: autoGreet ? clampGreetTarget(draft?.greetTarget ?? 0) : 0,
        greet_completed: draft?.greetCompleted ?? 0,
        sort_order: sortIdx,
      };
    });
  };

  const mappingStates = new Map(openJobs.map(({ key }) => {
    const draft = drafts[key];
    const saved = draft?.jobId != null && !draft.suggested;
    const state = !saved ? 'pending' : !catalog ? 'unverified' : mappedJob(draft).job ? 'mapped' : 'invalid';
    return [key, state] as const;
  }));
  const configuredRows = openJobs.filter(job => mappingStates.get(job.key) === 'mapped');
  const pending = openJobs.filter(job => mappingStates.get(job.key) !== 'mapped');
  // Freeze visual slots when editing begins, independently of the live mapped counts.
  const [slots, setSlots] = useState<{ keys: string[]; split: number } | null>(null);
  const byKey = new Map(openJobs.map(job => [job.key, job]));
  const frozen = slots && slots.keys.length === openJobs.length && slots.keys.every(key => byKey.has(key))
    ? slots : null;
  const displayJobs = frozen ? frozen.keys.map(key => byKey.get(key)!) : [...pending, ...configuredRows];
  const split = frozen?.split ?? pending.length;
  const freezeSlots = () => setSlots({ keys: displayJobs.map(job => job.key), split });
  const mappingOpen = mappingOverride ?? (!!picker || pending.length > 0 || openJobs.length === 0);
  const jobSet = JSON.stringify(openJobs.map(job => job.key).sort());
  useEffect(() => {
    const key = restoreTarget.current;
    restoreTarget.current = null;
    setMappingOverride(key ? true : null);
    setPicker(null);
    setSlots(null);
    if (key) requestAnimationFrame(() => {
      const card = document.getElementById(idPrefix + '-job-' + encodeURIComponent(key));
      card?.focus({ preventScroll: true });
      card?.scrollIntoView({ block: 'nearest' });
    });
  }, [jobSet, publishedJobsMeta?.account_label]);
  useEffect(() => {
    if (open === false || publishedJobsLoading) {
      setMappingOverride(null);
      setSlots(null);
    }
  }, [open, publishedJobsLoading]);
  const revealMapping = () => {
    onToggleOpen?.(true);
    setMappingOverride(true);
  };

  const locked = cloudBlocked || isHostingRunning || mappingLocked;
  const lockedHint = '终止托管后可修改岗位配置';

  const commitJobReorder = (fromIndex: number, insertSlot: number) => {
    if (locked) return;
    // Pending jobs are pinned for display only. Reorder the original slots of the
    // dragged group, leaving other jobs at their original execution positions.
    const ready = fromIndex >= split;
    const offset = ready ? split : 0;
    const group = ready ? displayJobs.slice(split) : displayJobs.slice(0, split);
    const inGroup = new Set(group.map(job => job.key));
    const slot = Math.max(0, Math.min(group.length, insertSlot - offset));
    const moved = reorderItemsBySlot(group, fromIndex - offset, slot);
    let cursor = 0;
    const reordered = openJobs.map(job => inGroup.has(job.key) ? moved[cursor++] : job);
    if (frozen) {
      const keys = [...frozen.keys];
      keys.splice(offset, moved.length, ...moved.map(job => job.key));
      setSlots({ keys, split });
    }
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

  useEffect(() => {
    if (!locked) return;
    setPicker(null);
    setEditingTitleKey(null);
    setConfirmKey(null);
  }, [locked]);
  const handledRequest = React.useRef<number | null>(null);
  useEffect(() => {
    if (!mappingRequest || mappingRequest.serial === handledRequest.current || publishedJobsLoading) return;
    handledRequest.current = mappingRequest.serial;
    if (locked) {
      onNotify('请先终止托管或等待当前操作完成，再配置岗位。', 'warn');
      return;
    }
    revealMapping();
    const title = mappingRequest.title.trim().replace(/\s+/g, ' ');
    const current = openJobs.filter(job => job.source !== 'retained' && job.status === 'active' &&
      job.title.trim().replace(/\s+/g, ' ') === title);
    const matches = current.length ? current : openJobs.filter(job => {
      const names = [job.title, job.boss_published_title, ...(job.title_aliases ?? []), ...(configFor(job)?.boss_title_aliases ?? [])];
      return title && names.some(name => name?.trim().replace(/\s+/g, ' ') === title);
    });
    if (matches.length !== 1 || /(?:…|\.\.\.)$/.test(title)) {
      onNotify(matches.length > 1 ? '找到多个岗位，请在岗位映射中选择对应的卡片。'
        : '请在岗位映射中选择对应的卡片。', 'warn');
      return;
    }
    const target = idPrefix + '-job-' + encodeURIComponent(matches[0].key);
    requestAnimationFrame(() => {
      const card = document.getElementById(target);
      card?.focus({ preventScroll: true });
      card?.scrollIntoView({ block: 'center' });
    });
  }, [mappingRequest, publishedJobsLoading, openJobs, locked, idPrefix, onNotify]);

  const sortDisabled = locked || publishedJobsLoading || editingTitleKey !== null ||
    !mappingOpen || picker !== null || openJobs.length < 2 || open === false || !isPlatformOnline;
  const sort = useJobCardSort(JSON.stringify([split, ...displayJobs.map(job => job.key)]), sortDisabled, commitJobReorder);

  const handleStartClick = async () => {
    if (locked || scheduleSaving || publishedJobsLoading) return;
    if (!openJobs.length) {
      revealMapping();
      onNotify('请先刷新本地岗位或手动添加岗位', 'warn');
      return;
    }
    if (!catalog) {
      revealMapping();
      await handleCatalogClick();
      return;
    }
    if (editingTitleKey !== null) return onNotify('请先保存或取消岗位名称编辑', 'warn');
    if (picker) {
      revealMapping();
      onNotify('请先确认或取消正在编辑的岗位映射', 'warn');
      return;
    }
    const payload = buildPayloadItems();
    const validation = validateJobConfigsBeforeStart(payload);
    if (!validation.ok) {
      revealMapping();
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
    if (await onStartHosting(payload, accLabel) === false) return;
    const values = { ...settings };
    for (const job of openJobs) {
      const row = drafts[job.key];
      if (row) rememberSettings(values, job, row, true);
    }
    persistSettings(values);
    setDrafts((prev) => {
      const next: Record<string, RowConfigDraft> = {};
      for (const [k, v] of Object.entries(prev)) {
        next[k] = { ...v, dirty: false, error: null };
      }
      return next;
    });
  };

  // Keep validation and unsaved edits in the editor even when the card is collapsed.
  React.useImperativeHandle(startRef, () => handleStartClick);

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
    if (locked) return;
    const title = editingTitleValue.trim();
    if (!title || openJobs.some(j => j.key !== job?.key &&
      (j.title === title || displayFor(j) === title || j.title_aliases?.includes(title)))) {
      onNotify('请输入非空且不重复的 BOSS 岗位名称', 'warn');
      return;
    }
    if (!job) {
      const card = manualCard(title);
      setManualJobs(prev => [...prev, card]);
    } else {
      setTitleOverrides(prev => ({ ...prev, [job.key]: title }));
    }
    setEditingTitleKey(null);
  };

  const [deleting, setDeleting] = useState(false);
  const restoreDisabled = locked || busyTop !== null || publishedJobsLoading || deleting || !!picker ||
    editingTitleKey !== null || !storageKey || !comparison.verified || !!confirmKey ||
    Boolean(comparison.previous?.account_id && publishedJobsMeta?.boss_account_id &&
      comparison.previous.account_id !== String(publishedJobsMeta.boss_account_id));
  const restoreCard = (item: HistoryItem) => {
    if (restoreDisabled || restoreTarget.current || !comparison.missing.includes(item)) return;
    if (openJobs.some(j => j.title === item.title || j.title_aliases?.includes(item.title))) {
      onNotify('已有同名岗位，请先核对当前卡片。', 'warn');
      return;
    }
    const card = { ...manualCard(item.title), city: item.city, restoredFrom: item };
    restoreTarget.current = card.key;
    setManualJobs(prev => [...prev, card]);
    onNotify('已还原到岗位映射，请核对映射和开关。', 'info');
  };
  const deleteCard = async (job: BossPublishedJob) => {
    if (locked || deletionLocked || deleting || !onDeleteCard) return;
    setDeleting(true);
    try {
      await onDeleteCard(job);
      const values = { ...settings };
      delete values[settingsId(job)];
      persistSettings(values);
      setManualJobs(prev => prev.filter(item => item.key !== job.key && item.title !== job.title &&
        !job.title_aliases?.includes(item.title)));
      setTitleOverrides(prev => { const next = { ...prev }; delete next[job.key]; return next; });
      setDrafts(prev => { const next = { ...prev }; delete next[job.key]; return next; });
      setPicker(null);
      setEditingTitleKey(null);
      setMappingOverride(true);
      onNotify('已删除本地岗位卡片，BOSS 发布状态未改变', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '删除未完成，请刷新后重试', 'error');
    } finally {
      setDeleting(false);
      setConfirmKey(null);
    }
  };

  const titleEditor = (job?: BossPublishedJob) => job && confirmKey === job.key ? (
    <div className="mapping-delete-confirm" role="group" aria-label="确认删除岗位卡片">
      <span>删除「{job.title}」的本地卡片和托管配置？BOSS 岗位和历史记录会保留。
        {job.source !== 'manual_mapping' && '刷新本地岗位可重新导入。'}</span>
      <button type="button" className="btn btn-xs btn-secondary" autoFocus disabled={deleting}
        onClick={() => setConfirmKey(null)}>取消</button>
      <button type="button" className="btn btn-xs btn-danger" disabled={deleting || locked || deletionLocked}
        onClick={() => void deleteCard(job)}>{deleting ? '删除中…' : '确认删除'}</button>
    </div>
  ) : (
    <div className="boss-map-row__title-line" style={{ flex: 1 }}>
      <FocusSafeInput className="boss-map-row__title-edit" disabled={locked} value={editingTitleValue}
        autoFocus maxLength={120} placeholder={job ? '仅修改本地显示名称' : '输入 BOSS 上的完整岗位名称'} aria-label="编辑本地岗位名称"
        onChange={e => setEditingTitleValue(e.target.value)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === 'Enter') saveTitleOverride(job);
          if (e.key === 'Escape') setEditingTitleKey(null);
        }} />
      <button type="button" className="boss-map-row__edit-title" aria-label="保存名称"
        disabled={locked} onClick={() => saveTitleOverride(job)}><Check size={14} /></button>
      <button type="button" className="btn btn-xs btn-secondary" onClick={() => setEditingTitleKey(null)}>取消</button>
      {job && onDeleteCard && <button type="button" className="btn btn-xs delete-local-card"
        title={deletionLocked ? '请先结束托管，再删除卡片' : '删除本地岗位卡片'}
        aria-label={'删除岗位卡片 ' + job.title} disabled={locked || deletionLocked}
        onClick={() => setConfirmKey(job.key)}><Trash2 size={13} />删除</button>}
    </div>
  );

  const handleCatalogClick = async () => {
    setBusyTop('catalog');
    try {
      await onRefreshCatalog();
      setSlots(null);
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

  const enabledRows = !isPlatformOnline || cloudBlocked ? [] : buildPayloadItems(configuredRows);
  const totalGreetTarget = enabledRows.reduce((sum, row) => sum + row.greet_target, 0);
  const autoGreetCount = enabledRows.filter(row => row.auto_greet && row.greet_target > 0).length;
  const autoReplyCount = enabledRows.filter(row => row.auto_reply).length;

  // Publish the current draft even when the editor is collapsed, before the footer paints.
  React.useLayoutEffect(() => {
    onTotalsChange?.({ autoGreetCount, totalGreetTarget, autoReplyCount });
  }, [onTotalsChange, autoGreetCount, totalGreetTarget, autoReplyCount]);

  // Keep the editor mounted so unsaved drafts survive a temporary loss of connectivity.
  if (!isPlatformOnline || cloudBlocked) return <></>;

  const summaryText = !openJobs.length ? '待添加'
    : `已映射 ${configuredRows.length}/${openJobs.length}${pending.length ? ' · 待处理 ' + pending.length : ''}`;
  const needsMapping = !!pending.length || !openJobs.length;

  return (
    <CollapsibleCard
      title="托管配置"
      icon={<SlidersHorizontal size={16} className="text-brand" />}
      open={open}
      onToggle={onToggleOpen}
      className="hosting-config"
      testId="step2-job-mapping-card"
      headerStatus={!open && <span className="config-meta">{needsMapping ? summaryText :
        `${autoGreetCount} 岗招呼 · ${autoReplyCount} 岗回复`}</span>}
    >
      <CollapsibleCard
        title="岗位映射"
        icon={<Briefcase size={15} className="text-brand" />}
        open={tourStep === 'jobs' || (tourStep !== 'config' && mappingOpen)}
        onToggle={setMappingOverride}
        className="boss-mapping-card"
        testId="job-mapping-panel"
        headerStatus={<span className={`collapsible-card__summary collapsible-card__summary--${needsMapping ? 'warn' : 'ok'}`}
          data-testid="step2-mapping-summary-pill">{summaryText}</span>}
      >
        <div className="card-body-toolbar">
          <div className="btn-inline">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={locked || busyTop !== null || publishedJobsLoading}
              onClick={() => void handleFetchClick()}
              title="从当前已登录的 BOSS 账号重新拉取在招岗位"
            >
              <RefreshCw size={11} className={publishedJobsLoading ? 'spin' : ''} />
              刷新本地岗位
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs btn-catalog"
              aria-label="刷新云端岗位"
              disabled={locked || busyTop !== null}
              onClick={() => void handleCatalogClick()}
              title="刷新云端企业与统一岗位目录"
            >
              <Cloud size={13} className={busyTop === 'catalog' ? 'spin' : ''} />
              刷新云端岗位
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={locked}
              onClick={handleAddManualJob}
              title="抓取失败时手动添加一个岗位映射"
            >
              <Plus size={11} />
              手动添加岗位
            </button>
          </div>
        </div>
        {editingTitleKey === 'new' && titleEditor()}
        {!storageKey && <small role="status">账号暂未确认，本次修改仅在当前页面有效。</small>}
        {storageKey && !publishedJobsMeta?.ok && openJobs.length > 0 && !publishedJobsLoading &&
          <small role="status">已保留本机岗位，可继续配置。</small>}
        <div className="boss-mapping-sub">
          <span>
            {locked
              ? '岗位配置已锁定，终止托管后可修改。'
              : pending.length ? '待映射岗位优先显示，配置后可开启回复和招呼。' : '勾选和招呼次数自动保存在本机。'}
          </span>
        </div>
        <WordbookVersionNotice
          platformBaseUrl={platformStatus.base_url}
          activeWordbook={platformStatus.active_wordbook}
          onNotify={onNotify}
        />

        {publishedJobsMeta?.partial && !publishedJobsMeta.platform_scoped && !publishedJobsLoading && openJobs.length > 0 && (
          <div className="boss-mapping-sub" role="status">
            <span>{publishedJobsMeta.message}</span>
          </div>
        )}
        {!publishedJobsLoading && comparison.previous && comparison.missing.length > 0 && (
          <details className="job-history" key={comparison.previous.saved_at}>
            <summary>上次保存 · 本次未识别 {comparison.missing.length} 岗</summary>
            <div className="job-history__note">
              {[comparison.previous.account_label, comparison.previous.saved_at?.slice(0, 16).replace('T', ' ')]
                .filter(Boolean).join(' · ')}
              <div>{comparison.verified ? '还原后，招呼、回复和跟进默认关闭。' : '请刷新本地岗位，确认当前账号后再还原。'}</div>
            </div>
            {comparison.missing.map(item => (
              <div className="job-history__row" key={item.key}>
                <div>
                  <strong>{item.display || item.title}</strong>
                  {item.display && item.display !== item.title && <div>发布标题 · {item.title}</div>}
                  <div>{[item.city, item.company, item.position].filter(Boolean).join(' · ')}</div>
                </div>
                <button type="button" className="btn btn-xs btn-secondary job-history__restore"
                  aria-label={'还原 ' + (item.display || item.title)} disabled={restoreDisabled}
                  title={locked ? lockedHint : '还原到岗位映射'} onClick={() => restoreCard(item)}>还原</button>
              </div>
            ))}
          </details>
        )}
        {openJobs.length === 0 ? (
          <div className="boss-mapping-empty">
            <div className="boss-mapping-empty__text" role="status">
              {publishedJobsLoading
                ? '正在读取 BOSS 岗位…'
                : publishedJobsMeta?.message ||
                  '请先完成「一键自检」（或点击「刷新本地岗位」）获取当前 BOSS 已上架在招岗位。'}
            </div>
            <div className="btn-inline">
              {(publishedJobsMeta?.action_hint === 'wake_boss' ||
                publishedJobsMeta?.code === 'boss_not_running' ||
                publishedJobsMeta?.code === 'boss_tray_hidden') && (
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={locked || busyTop !== null}
                  onClick={() => void handleWakeClick()}
                >
                  <ExternalLink size={11} />
                  打开boss
                </button>
              )}
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={locked || busyTop !== null || publishedJobsLoading}
                onClick={() => void handleFetchClick()}
              >
                <RefreshCw size={11} className={publishedJobsLoading ? 'spin' : ''} />
                立即拉取 BOSS 岗位
              </button>
            </div>
          </div>
        ) : (
            <div className="boss-mapping-list">
              {displayJobs.map((bJob, idx) => {
                const rowTitle = displayFor(bJob);
                const group = duplicateTitles.get(bJob.title.trim().replace(/\s+/g, ' '));
                const ambiguous = bJob.source !== 'retained' && bJob.status === 'active' && (group?.size ?? 0) > 1;
                const draft: RowConfigDraft = drafts[bJob.key] ?? {
                  companyId: null,
                  jobId: null,
                  autoReply: false,
                  autoFollowup: false,
                  autoGreet: false,
                  greetTarget: 0,
                  greetCompleted: 0,
                  error: null,
                  suggested: false,
                  dirty: false,
                };
                const editing = picker?.key === bJob.key ? picker : null;
                const { company: selectedCloudComp, job: selectedCloudJob, hasBook, hasKnowledge, pending, label } = mappedJob(draft);
                const pendingJob = editing && mappedJob(editing);
                const tint = companyColor((editing ? pendingJob?.company : selectedCloudComp)?.company_color);
                const jobOpts = editing?.companyId != null ? jobOptionsByCompany.get(editing.companyId) ?? [] : [];
                const subtitleParts = ambiguous ? [bJob.city, bJob.salary].filter(Boolean) : [];
                const hasMetrics =
                  Boolean(bJob.metrics_available) ||
                  typeof bJob.viewed_me_count === 'number' ||
                  typeof bJob.chatted_count === 'number' ||
                  typeof bJob.interested_count === 'number';
                const state = mappingStates.get(bJob.key);
                const mapped = state === 'mapped';
                const saved = mapped || state === 'unverified' || state === 'invalid';
                const origin = bJob.restoredFrom ? '已还原' : bJob.source === 'retained' && saved ? '上次保存' : comparison.badges.get(bJob.key);
                const mappedCompany = selectedCloudComp?.company_name || draft.companyName ||
                  (draft.companyId == null ? '企业待核对' : `企业 #${draft.companyId}`);
                const mappedPosition = selectedCloudJob?.title || draft.jobName || `岗位 #${draft.jobId}`;
                const mappingHint = state === 'unverified' ? '云端目录未加载，请刷新' :
                  state === 'invalid' ? `当前目录未找到该${selectedCloudComp ? '岗位' : '企业'}，请重新配置` : '';
                const controlsDisabled = locked || !mapped;
                const targetDisabled = controlsDisabled || !hasBook;
                const targetInputId = `${idPrefix}-target-${encodeURIComponent(bJob.key)}`;
                return (
                  <div key={bJob.key} id={idPrefix + '-job-' + encodeURIComponent(bJob.key)} tabIndex={-1}
                      data-job-key={bJob.boss_job_key || bJob.key}
                      style={{ '--company-color': tint } as React.CSSProperties}
                    className={`boss-map-row${mapped ? '' : ' is-pending'}${editing ? ' is-editing' : ''}`}>
                    {origin && <span className="job-origin" data-origin={origin}>{origin}</span>}
                    <div className={editingTitleKey === bJob.key ? "boss-map-row__head editing-name" : "boss-map-row__head"}>
                      <div className="boss-map-row__title-line">
                        {editingTitleKey === bJob.key ? titleEditor(bJob) : <>
                          <span className="boss-map-row__title" title={rowTitle}>{rowTitle}</span>
                          <button type="button" className="boss-map-row__edit-title"
                            aria-label={'编辑 ' + rowTitle + ' 名称'} title={locked ? lockedHint : '只修改显示名称，保留 发布标题、岗位映射和开关'}
                            disabled={locked}
                            onClick={() => { setConfirmKey(null); setPicker(null); setEditingTitleKey(bJob.key); setEditingTitleValue(rowTitle); }}>
                            <Edit3 size={12} />
                          </button>
                        </>}
                      </div>
                      <button type="button" className="mapping-toggle" aria-expanded={!!editing}
                        title={locked ? lockedHint : mappingHint || (mapped ? [mappedCompany, mappedPosition, selectedCloudJob?.status === 'paused' && '临时停招', '点击修改映射'].filter(Boolean).join(' · ') : '配置映射')}
                        disabled={locked || editingTitleKey !== null}
                        onClick={() => {
                          setMappingOverride(true);
                          if (!editing && !catalog && busyTop !== 'catalog') void handleCatalogClick();
                          setPicker(editing ? null : { key: bJob.key, companyId: draft.companyId, jobId: draft.jobId });
                        }}>
                        {mapped ? <><CheckCircle2 size={13} />已映射</> :
                          state === 'invalid' ? <>映射失效<b>配置</b></> :
                          state === 'unverified' ? '待核验' :
                          <>{draft.suggested ? <><Sparkles size={12} />AI匹配</> : '待映射'}<b>配置</b></>}
                        {locked ? <LockKeyhole size={13} aria-hidden="true" /> : <ChevronDown size={13} />}
                      </button>
                      <button type="button" className="boss-map-drag-handle"
                        data-testid={`job-drag-handle-${idx}`}
                        aria-label={`拖拽调整 ${rowTitle} 打招呼顺序`}
                        title={locked ? '请先终止托管再调整顺序' : '按住上下拖动调整打招呼顺序，也可按上下方向键'}
                        disabled={sortDisabled || (idx < split ? split : displayJobs.length - split) < 2}
                        onPointerDown={ev => sort.start(ev, idx)}
                        onPointerMove={sort.move} onPointerUp={sort.drop}
                        onPointerCancel={sort.cancel} onLostPointerCapture={sort.cancel}
                        onKeyDown={ev => sort.key(ev, idx)}>
                        <span className="boss-map-drag-grip" aria-hidden="true">⋮⋮</span>
                      </button>
                    </div>
                    {rowTitle !== bJob.title && <span className="boss-map-row__meta">发布标题 · {bJob.title}</span>}
                    <div className="boss-map-row__pair">
                      {saved && <>
                        {!mapped && <span>上次映射</span>}
                        <span title={'企业 · ' + mappedCompany}><CompanyDot color={companyColor(selectedCloudComp?.company_color)} />
                          <span>{mappedCompany}</span>
                        </span>
                        <span title={'岗位 · ' + mappedPosition}><Briefcase size={12} aria-hidden="true" />
                          <span>{mappedPosition}</span>
                        </span>
                        {selectedCloudJob?.status === 'paused' &&
                          <span className="sselect__inline-badge sselect__inline-badge--warn">临时停招</span>}
                      </>}
                    </div>
                    {bJob.source !== 'manual_mapping' && bJob.source !== 'retained' && bJob.status_label && bJob.status_label !== '开放中' && bJob.status_label !== origin &&
                      <span className="boss-map-row__meta">{bJob.status_label}</span>}
                    {ambiguous && (
                      <div className="job-duplicate">
                        <span>同名岗位</span>
                        <small>{[subtitleParts.join(' · '), '共 ' + group?.size + ' 岗'].filter(Boolean).join(' · ')}</small>
                      </div>
                    )}
                    {hasMetrics && (
                      <div
                        className="boss-map-row__metrics"
                        aria-label={`看过我 ${bJob.viewed_me_count ?? 0}，沟通过 ${bJob.chatted_count ?? 0}，感兴趣 ${bJob.interested_count ?? 0}`}
                      >
                        <span>
                          看过我 <strong>{bJob.viewed_me_count ?? 0}</strong>
                        </span>
                        <span>
                          沟通过 <strong>{bJob.chatted_count ?? 0}</strong>
                        </span>
                        <span>
                          感兴趣 <strong>{bJob.interested_count ?? 0}</strong>
                        </span>
                      </div>
                    )}
                    {editing ? <div className="mapping-editor">
                      <div className="boss-map-row__selectors">
                        <div className="boss-map-row__field">
                          <span className="boss-map-row__field-lbl">云端企业</span>
                          <SearchableSelect
                            compact
                            clearable
                            ariaLabel={`为 ${bJob.title} 选择云端企业`}
                            value={editing.companyId != null ? String(editing.companyId) : ''}
                            options={includeSavedOption(companyOptions, editing.companyId, draft.companyName, '企业')}
                            placeholder="请选择企业"
                            searchPlaceholder="输中文 / 拼音 / 首字母..."
                            disabled={locked || companies.length === 0}
                            onChange={(val) => {
                              const companyId = val ? Number(val) : null;
                              if (companyId !== editing.companyId) setPicker({ key: bJob.key, companyId, jobId: null });
                            }}
                          />
                        </div>
                        <div className="boss-map-row__field">
                          <span className="boss-map-row__field-lbl">云端岗位</span>
                          <SearchableSelect
                            compact
                            clearable
                            ariaLabel={`为 ${bJob.title} 选择云端岗位`}
                            value={editing.jobId != null ? String(editing.jobId) : ''}
                            options={includeSavedOption(jobOpts, editing.jobId, draft.jobName, '岗位')}
                            placeholder={
                              editing.companyId == null ? '请先选企业' : '请选择岗位'
                            }
                            searchPlaceholder="输岗位名 / 首字母..."
                            disabled={locked || editing.companyId == null || jobOpts.length === 0}
                            onChange={(val) => setPicker({ ...editing, jobId: val ? Number(val) : null })}
                          />
                        </div>
                      </div>

                      {pendingJob && editing.jobId != null && (pendingJob.pending || !pendingJob.hasBook || !pendingJob.hasKnowledge) && (
                        <span className="boss-map-row__readiness" role="status">
                          {pendingJob.job ? pendingJob.label : catalog ? `当前目录未找到该${pendingJob.company ? '岗位' : '企业'}，请重新选择` : '云端目录未加载，请刷新'}
                        </span>
                      )}
                      <div className="mapping-editor-actions">
                        <button type="button" className="btn btn-secondary btn-xs" onClick={() => setPicker(null)}>取消</button>
                        <button type="button" className="btn btn-primary btn-xs"
                          disabled={locked || (editing.jobId != null ? !pendingJob?.job : !saved)}
                          onClick={() => {
                            freezeSlots();
                            confirmMapping(bJob.key, editing, draft);
                            setPicker(null);
                            requestAnimationFrame(() => document.getElementById(targetInputId)?.closest('.boss-map-row')?.scrollIntoView({ block: 'nearest' }));
                          }}>
                          {saved && editing.jobId == null ? '解除映射' : '确认映射'}
                        </button>
                      </div>
                    </div> : <>
                      {/* Each action has its own permission. */}
                      <div className="job-hosting-controls">
                        <label className="job-action-check">
                          <input
                            type="checkbox"
                            checked={hasKnowledge && draft.autoReply}
                            disabled={controlsDisabled || !hasKnowledge}
                            onChange={(e) => handleAutoReplyToggle(bJob, e.target.checked)}
                          />
                          <span title="自动回复">回复</span>
                        </label>

                        <div className="job-greet-group">
                          <label className="job-action-check">
                            <input
                              type="checkbox"
                              checked={hasBook && draft.autoGreet}
                              disabled={controlsDisabled || !hasBook}
                              onChange={(e) => handleAutoGreetToggle(bJob, e.target.checked)}
                            />
                            <span title="自动招呼">招呼</span>
                          </label>

                          <label className="job-action-check">
                            <input
                              type="checkbox"
                              aria-label={`${bJob.title} 跟进`}
                              checked={hasKnowledge && draft.autoFollowup}
                              disabled={controlsDisabled || !hasKnowledge}
                              onChange={(e) => {
                                const checked = e.currentTarget.checked;
                                updateDraft(bJob.key, cur => ({ ...cur, autoFollowup: checked, error: null, suggested: false }));
                              }}
                            />
                            <span title="跟进回复">跟进</span>
                          </label>

                          <div className={`greet-target-control ${targetDisabled ? 'is-disabled' : ''}`}>
                            <label className="greet-target-control__label" htmlFor={targetInputId} title={locked ? lockedHint : draft.autoGreet || targetDisabled ? '本轮剩余目标，每成功招呼一人减一' : '填写正数自动勾选招呼，改为 0 自动取消'}>
                              招呼次数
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
                                aria-label={`${bJob.title} 招呼次数`}
                                disabled={targetDisabled}
                                value={String(hasBook ? draft.greetTarget : 0)}
                                onChange={(e) => handleGreetTargetInput(bJob, e.target.value)}
                              />
                              <div className="greet-stepper__btns">
                                <button
                                  type="button"
                                  className="greet-stepper__btn"
                                  aria-label={`增加 ${bJob.title} 招呼次数`}
                                  title="增加 1"
                                  disabled={targetDisabled || draft.greetTarget >= 500}
                                  onClick={() => handleGreetTargetStep(bJob, 1)}
                                >
                                  <ChevronUp size={13} strokeWidth={2.5} aria-hidden="true" />
                                </button>
                                <button
                                  type="button"
                                  className="greet-stepper__btn"
                                  aria-label={`减少 ${bJob.title} 招呼次数`}
                                  title="减少 1"
                                  disabled={targetDisabled || draft.greetTarget <= 0}
                                  onClick={() => handleGreetTargetStep(bJob, -1)}
                                >
                                  <ChevronDown size={13} strokeWidth={2.5} aria-hidden="true" />
                                </button>
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>

                      {(saved || draft.greetCompleted > 0) && (
                        <div className="boss-map-row__foot">
                          <div className="boss-map-row__foot-left">
                            <span>今日已招呼 <strong>{draft.greetCompleted} 人</strong></span>
                          </div>
                          {mappingHint ? <span className="boss-map-row__readiness" role="status">
                            <AlertCircle size={12} />{mappingHint}
                          </span> : mapped && (
                            <span className={`boss-map-row__readiness ${!pending && hasKnowledge && hasBook ? 'is-ready' : ''}`}
                              role="status" title={pending ? (hasKnowledge ? '同步完成前继续使用上一版知识库' : '首次同步完成后可开启自动回复') : mappingWordbookLabel(selectedCloudJob?.wordbook ?? null)}>
                              <BookOpen size={12} />
                              {label}
                            </span>
                          )}
                        </div>
                      )}

                    </>}
                    {draft.error && (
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
      </CollapsibleCard>
      <div className="step2-start-footer">
        <div className="step2-start-summary" role="status">
          {autoGreetCount || autoReplyCount ? (
            <JobMappingSummary autoGreetCount={autoGreetCount} totalGreetTarget={totalGreetTarget}
              autoReplyCount={autoReplyCount} />
          ) : <button type="button" className="config-fix" onClick={() => {
              revealMapping();
              requestAnimationFrame(() => document.querySelector('.boss-mapping-card')?.scrollIntoView({ block: 'start' }));
            }}>
            {openJobs.length ? '暂未启用有效任务，去设置岗位' : '请先添加岗位'}
          </button>}
        </div>
      </div>
      {scheduleSection}
      {contactReminder}
    </CollapsibleCard>
  );
}
