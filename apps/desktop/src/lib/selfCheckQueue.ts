import type { SelfCheckProgressItem } from '../types/ipc';

export const SELF_CHECK_STEP_ANIMATION_MS = 460;
export const SELF_CHECK_ALL_PASSED_DWELL_MS = 700;

export const ORDERED_SELF_CHECK_STEP_IDS = [
  'boss_proc',
  'boss_login',
  'uia3',
  'screenshot',
  'anomaly',
  'secondary_display',
  'config',
  'cloud_jobs',
  'boss_published_jobs',
] as const;

export function createDefaultSelfCheckSteps(): SelfCheckProgressItem[] {
  return [
    {
      id: 'boss_proc',
      key: 'boss_proc',
      title: 'BOSS 官方客户端进程',
      label: 'BOSS 官方客户端进程',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'boss_login',
      key: 'boss_login',
      title: 'BOSS 工作台登录状态',
      label: 'BOSS 工作台登录状态',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'uia3',
      key: 'uia3',
      title: 'Win32 UIA3 文档读取',
      label: 'Win32 UIA3 文档读取',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'screenshot',
      key: 'screenshot',
      title: 'PrintWindow 画面捕获',
      label: 'PrintWindow 画面捕获',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'anomaly',
      key: 'anomaly',
      title: '页面异常 / 人机验证',
      label: '页面异常 / 人机验证',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'secondary_display',
      key: 'secondary_display',
      title: '副屏 / 虚拟副屏检测',
      label: '副屏 / 虚拟副屏检测',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'config',
      key: 'config',
      title: 'AI 复盘与云端 RAG 凭据',
      label: 'AI 复盘与云端 RAG 凭据',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'cloud_jobs',
      key: 'cloud_jobs',
      title: '拉取云端岗位',
      label: '拉取云端岗位',
      status: 'pending',
      detail: '等待检查',
      will_navigate: false,
    },
    {
      id: 'boss_published_jobs',
      key: 'boss_published_jobs',
      title: '拉取 BOSS 岗位',
      label: '拉取 BOSS 岗位',
      status: 'pending',
      detail: '等待检查',
      will_navigate: true,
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

export function createSettledVisualQueue(
  items: SelfCheckProgressItem[],
): SelfCheckVisualQueueState {
  const failedIndex = items.findIndex((it) => it.status === 'failed');
  const allPassed = items.length > 0 && items.every((it) => it.status === 'passed');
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
      ? initialItems.map((it) => ({ ...it }))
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
 * 2) Pacing budget (`stepDurationMs`, default 460ms) so fast back-to-back passes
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
      ? backendItems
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

  // Only advance when backend actually passed this item AND the minimum animation step dwell has elapsed.
  if (currentTruth.status === 'passed' && elapsed >= stepDurationMs) {
    const nextCursor = cursor + 1;
    // Check if the newly entered item has already failed on the backend.
    if (nextCursor < items.length && items[nextCursor].status === 'failed') {
      return {
        ...prev,
        animating: false,
        settled: false,
        backendItems: items,
        cursor: nextCursor,
        stepEnteredAt: nowMs,
        failedIndex: nextCursor,
        visualAllPassed: false,
        allPassedAt: null,
      };
    }
    if (nextCursor >= items.length) {
      return {
        ...prev,
        animating: false,
        settled: false,
        backendItems: items,
        cursor: items.length,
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
      backendItems: items,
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
