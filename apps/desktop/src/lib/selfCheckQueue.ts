import type { BossPublishedJobsResult, SelfCheckProgressEvent, SelfCheckProgressItem } from '../types/ipc';

export function refreshedJobCheck(previous: SelfCheckProgressEvent | null, result: BossPublishedJobsResult) {
  if (!previous || previous.running || !result.ok || !result.jobs?.length ||
      result.total_count !== result.jobs.length || !previous.items.some(i => i.id === 'boss_published_jobs')) return null;
  const partial = result.platform_scoped ? Boolean(result.jobs_missing) : Boolean(result.partial || result.paging?.complete === false ||
    (result.paging?.expected_rows && result.paging.expected_rows !== result.jobs.length));
  const items = previous.items.map(item => {
    if (item.id !== 'boss_published_jobs') return item;
    const unverified = !result.platform_scoped && Boolean(result.scope_unverified);
    const suffix = unverified ? '，请重新登录平台' : partial ? '，还有岗位未读取' : '';
    return { ...item, status: 'passed' as const, scope_unverified: unverified, jobs_partial: partial,
      detail: `已读取 ${result.jobs.length} 个本机岗位${suffix}` };
  });
  const complete = items.every(checkItemComplete);
  return { ...previous, items, complete, ok: complete || previous.ok, published_jobs: result.jobs };
}

// Progress snapshots and push notifications share one per-request sequence.
// A result (including an error) closes that request even if a poll is still in flight.
export function acceptsCheckProgress(activeId: string | null, previous: SelfCheckProgressEvent | null,
                                     next: SelfCheckProgressEvent): boolean {
  if ((next.check_id || null) !== activeId) return false;
  if (!activeId) return true; // untagged, lightweight display checks
  return previous?.running === true && previous.check_id === activeId &&
    (next.sequence ?? 0) > (previous.sequence ?? 0);
}

// A finished check can still receive the receipt for its own background upload.
// Only replace the monthly row so a later manual job refresh is preserved.
export function applyMonthlyReceipt(previous: SelfCheckProgressEvent | null, next: SelfCheckProgressEvent) {
  if (!previous?.check_id || previous.running || next.running || previous.check_id !== next.check_id ||
      !previous.items.some(i => i.id === 'monthly_data' && i.monthly_outcome === 'queued')) return null;
  const row = next.items.find(i => i.id === 'monthly_data' && i.status === 'passed' &&
    (i.monthly_outcome === 'complete' || i.monthly_outcome === 'partial'));
  if (!row) return null;
  const items = previous.items.map(i => i.id === 'monthly_data' ? row : i);
  return { ...previous, items, sequence: next.sequence, complete: previous.ok === true && items.every(checkItemComplete) };
}

export function interruptedCheck(previous: SelfCheckProgressEvent): SelfCheckProgressEvent {
  return {
    ...previous, running: false, ok: false, restart_wait: null, active_step_id: null,
    items: previous.items.map(item => item.status === 'running'
      ? { ...item, status: 'failed', detail: '自检中断，请重新检查' } : item),
  };
}

export const SELF_CHECK_BOOTSTRAP_STEP_ID = 'bootstrap_self_check';
export const SELF_CHECK_BOOTSTRAP_STEP_MS = 1000;
export const SELF_CHECK_STEP_ANIMATION_MS = 460;
export const SELF_CHECK_ALL_PASSED_DWELL_MS = 700;

export const ORDERED_SELF_CHECK_STEP_IDS = [
  'bootstrap_self_check',
  'boss_proc',
  'boss_login',
  'uia3',
  'screenshot',
  'anomaly',
  'secondary_display',
  'config',
  'cloud_jobs',
  'boss_published_jobs',
  'monthly_data',
] as const;

export function isBootstrapSelfCheckStep(item: Pick<SelfCheckProgressItem, 'id' | 'key'> | undefined): boolean {
  if (!item) return false;
  return item.id === SELF_CHECK_BOOTSTRAP_STEP_ID || item.key === SELF_CHECK_BOOTSTRAP_STEP_ID;
}

export function stepAnimationDurationMs(
  item: Pick<SelfCheckProgressItem, 'id' | 'key'> | undefined,
  defaultStepMs = SELF_CHECK_STEP_ANIMATION_MS,
): number {
  return isBootstrapSelfCheckStep(item) ? SELF_CHECK_BOOTSTRAP_STEP_MS : defaultStepMs;
}

export function createBootstrapSelfCheckStep(
  status: SelfCheckProgressItem['status'] = 'pending',
): SelfCheckProgressItem {
  return {
    id: SELF_CHECK_BOOTSTRAP_STEP_ID,
    key: SELF_CHECK_BOOTSTRAP_STEP_ID,
    title: '启动自检程序',
    label: '启动自检程序',
    status,
    detail:
      status === 'passed'
        ? '自检程序已就绪'
        : status === 'running'
          ? '正在启动自检程序...'
          : '等待检查',
    will_navigate: false,
  };
}

export function normalizeSelfCheckItems(items: SelfCheckProgressItem[]): SelfCheckProgressItem[] {
  if (items.length === 0) return [];
  const hasBootstrap = items.some((it) => isBootstrapSelfCheckStep(it));
  if (hasBootstrap) {
    return items.map((it) => ({ ...it }));
  }
  return [createBootstrapSelfCheckStep('passed'), ...items.map((it) => ({ ...it }))];
}

export function createDefaultSelfCheckSteps(): SelfCheckProgressItem[] {
  return [
    createBootstrapSelfCheckStep('running'),
    {
      id: 'boss_proc',
      key: 'boss_proc',
      title: 'BOSS 客户端状态',
      label: 'BOSS 客户端状态',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'boss_login',
      key: 'boss_login',
      title: 'BOSS 账号登录状态',
      label: 'BOSS 账号登录状态',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'uia3',
      key: 'uia3',
      title: '页面内容读取',
      label: '页面内容读取',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'screenshot',
      key: 'screenshot',
      title: '简历画面读取',
      label: '简历画面读取',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'anomaly',
      key: 'anomaly',
      title: '页面状态检查',
      label: '页面状态检查',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'secondary_display',
      key: 'secondary_display',
      title: '副屏环境检查',
      label: '副屏环境检查',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'config',
      key: 'config',
      title: '云端服务状态',
      label: '云端服务状态',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'cloud_jobs',
      key: 'cloud_jobs',
      title: '同步云端岗位',
      label: '同步云端岗位',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'boss_published_jobs',
      key: 'boss_published_jobs',
      title: '读取 BOSS 在招岗位',
      label: '读取 BOSS 在招岗位',
      status: 'pending',
      detail: '等待检查',
      will_navigate: true,
    },
    {
      id: 'monthly_data', key: 'monthly_data', title: '月报数据', label: '月报数据',
      status: 'pending', detail: '等待检查', will_navigate: true,
    },
  ];
}

export interface SelfCheckVisualQueueState {
  /** Whether the queue is currently stepping through an active user-triggered self-check. */
  animating: boolean;
  /** True when mounted with already-settled data (no stepping replay needed). */
  settled: boolean;
  /** Backend truth items in strict backend order. */
  backendItems: SelfCheckProgressItem[];
  /** Index of the item currently highlighted as `running` in the visual queue. */
  cursor: number;
  /** Timestamp (ms) when `cursor` entered the visual `running` state. */
  stepEnteredAt: number;
  /** Non-null if stepping halted immediately because an item failed. */
  failedIndex: number | null;
  /** True once every item has visually turned green. */
  visualAllPassed: boolean;
  /** Timestamp (ms) when visualAllPassed first became true. */
  allPassedAt: number | null;
}

export function checkItemComplete(item: SelfCheckProgressItem): boolean {
  return item.status === 'passed' && !item.scope_unverified && !item.jobs_partial &&
    (!item.monthly_outcome || item.monthly_outcome === 'cached' || item.monthly_outcome === 'complete');
}

export function createSettledVisualQueue(
  items: SelfCheckProgressItem[],
): SelfCheckVisualQueueState {
  const failedIndex = items.findIndex((it) => it.status === 'failed');
  const allPassed = items.length > 0 && items.every(checkItemComplete);
  return {
    animating: false,
    settled: true,
    backendItems: items,
    cursor: allPassed ? items.length : Math.max(0, items.findIndex((it) => it.status === 'running')),
    stepEnteredAt: 0,
    failedIndex: failedIndex >= 0 ? failedIndex : null,
    visualAllPassed: allPassed,
    allPassedAt: allPassed ? 0 : null,
  };
}

export function createActiveVisualQueue(
  nowMs: number,
  initialItems?: SelfCheckProgressItem[],
): SelfCheckVisualQueueState {
  const items =
    initialItems && initialItems.length > 0
      ? normalizeSelfCheckItems(initialItems)
      : createDefaultSelfCheckSteps();
  return {
    animating: true,
    settled: false,
    backendItems: items,
    cursor: 0,
    stepEnteredAt: nowMs,
    failedIndex: null,
    visualAllPassed: false,
    allPassedAt: null,
  };
}

/**
 * Advance the visual stepping queue strictly gated by both:
 * 1) Real backend truth (never turns green before backend reports `passed`);
 * 2) Pacing budget (`1000ms` for the leading `bootstrap_self_check` step,
 *    `stepDurationMs` default 460ms for subsequent steps) so fast back-to-back passes
 *    animate smoothly one-by-one rather than flashing all green simultaneously.
 * Any failed item halts stepping immediately on that item in red.
 */
export function advanceVisualQueue(
  prev: SelfCheckVisualQueueState,
  backendItems: SelfCheckProgressItem[] | null,
  nowMs: number,
  stepDurationMs = SELF_CHECK_STEP_ANIMATION_MS,
): SelfCheckVisualQueueState {
  const items =
    backendItems && backendItems.length > 0
      ? normalizeSelfCheckItems(backendItems)
      : prev.backendItems;

  if (items.length === 0) {
    return prev;
  }

  if (!prev.animating) {
    return createSettledVisualQueue(items);
  }

  const cursor = Math.max(0, Math.min(prev.cursor, items.length));

  // If any item up to and including `cursor` has failed, stop immediately on the first failure.
  for (let i = 0; i <= Math.min(cursor, items.length - 1); i += 1) {
    if (items[i].status === 'failed') {
      return {
        ...prev,
        animating: false,
        settled: false,
        backendItems: items,
        cursor: i,
        failedIndex: i,
        visualAllPassed: false,
        allPassedAt: null,
      };
    }
  }

  if (cursor >= items.length) {
    return {
      ...prev,
      animating: false,
      backendItems: items,
      cursor: items.length,
      failedIndex: null,
      visualAllPassed: true,
      allPassedAt: prev.allPassedAt ?? nowMs,
    };
  }

  const currentTruth = items[cursor];
  const elapsed = nowMs - prev.stepEnteredAt;
  const requiredMs = stepAnimationDurationMs(currentTruth, stepDurationMs);
  const bootstrapReady = isBootstrapSelfCheckStep(currentTruth) && currentTruth.status !== 'failed';

  // Only advance when backend actually passed this item (or bootstrap 1s dwell finished) AND dwell elapsed.
  if ((currentTruth.status === 'passed' || bootstrapReady) && elapsed >= requiredMs) {
    const updatedItems = bootstrapReady && currentTruth.status !== 'passed'
      ? items.map((it, idx) =>
          idx === cursor
            ? { ...it, status: 'passed' as const, detail: '自检程序已就绪' }
            : it,
        )
      : items;
    const nextCursor = cursor + 1;
    // Check if the newly entered item has already failed on the backend.
    if (nextCursor < updatedItems.length && updatedItems[nextCursor].status === 'failed') {
      return {
        ...prev,
        animating: false,
        settled: false,
        backendItems: updatedItems,
        cursor: nextCursor,
        stepEnteredAt: nowMs,
        failedIndex: nextCursor,
        visualAllPassed: false,
        allPassedAt: null,
      };
    }
    if (nextCursor >= updatedItems.length) {
      return {
        ...prev,
        animating: false,
        settled: false,
        backendItems: updatedItems,
        cursor: updatedItems.length,
        stepEnteredAt: nowMs,
        failedIndex: null,
        visualAllPassed: true,
        allPassedAt: nowMs,
      };
    }
    return {
      ...prev,
      animating: true,
      settled: false,
      backendItems: updatedItems,
      cursor: nextCursor,
      stepEnteredAt: nowMs,
      failedIndex: null,
      visualAllPassed: false,
      allPassedAt: null,
    };
  }

  return {
    ...prev,
    backendItems: items,
  };
}

export function deriveVisualSelfCheckItems(
  state: SelfCheckVisualQueueState,
): SelfCheckProgressItem[] {
  const items = state.backendItems;
  if (items.length === 0) return [];
  if (state.settled) return items;

  if (state.failedIndex !== null) {
    return items.map((it, idx) => {
      if (idx < state.failedIndex!) {
        return { ...it, status: 'passed' };
      }
      if (idx === state.failedIndex) {
        return { ...it, status: 'failed' };
      }
      return { ...it, status: it.status === 'failed' ? 'failed' : 'pending' };
    });
  }

  if (state.visualAllPassed) {
    return items.map((it) => ({ ...it, status: 'passed' }));
  }

  return items.map((it, idx) => {
    if (idx < state.cursor) {
      return { ...it, status: 'passed' };
    }
    if (idx === state.cursor) {
      return {
        ...it,
        status: 'running',
        detail:
          it.status === 'running' && it.detail
            ? it.detail
            : `正在检查${it.title || it.label}...`,
      };
    }
    return {
      ...it,
      status: 'pending',
      detail: '等待检查',
    };
  });
}
