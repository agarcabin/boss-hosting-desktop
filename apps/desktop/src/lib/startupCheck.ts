import type { FrontendTiming, SelfCheckResult } from '../types/ipc';

export interface LoginStart {
  submitted: number;
  rpcStarted: number;
}

export interface LoginMilestones {
  login?: LoginStart;
  authenticated: number;
  dockReady: number;
}

// Only durations and the wall-clock instant used to measure IPC queueing cross the pipe.
export function frontendTiming(
  marks?: LoginMilestones,
  now = performance.now(),
  dispatch = Date.now(),
): FrontendTiming {
  const elapsed = (from: number, to: number) => Math.max(0, Math.round(to - from));
  return {
    dispatch_at_ms: dispatch,
    ...(marks && {
      boss_wait_ms: elapsed(marks.authenticated, marks.dockReady),
      mount_ms: elapsed(marks.dockReady, now),
    }),
    ...(marks?.login && {
      prefs_ms: elapsed(marks.login.submitted, marks.login.rpcStarted),
      login_rpc_ms: elapsed(marks.login.rpcStarted, marks.authenticated),
      login_to_dispatch_ms: elapsed(marks.login.submitted, now),
    }),
  };
}

export type StartupData = Pick<SelfCheckResult, 'selector_catalog' | 'daily_mappings'>;

// A delayed result may still be useful for one part of the UI. A catalog refresh
// invalidates only the old catalog, while a mapping edit invalidates its configs too.
export class StartupSession {
  private epoch = 0;
  private lastCheckDay = '';

  noteCheckStart(now = new Date()) {
    this.lastCheckDay = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(now);
  }

  previousMonthDue(now = new Date()) {
    const day = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(now);
    return Boolean(this.lastCheckDay && day.endsWith('-01') && this.lastCheckDay < day);
  }
  private catalog = 0;
  private mappings = 0;
  marks?: LoginMilestones;

  reset(marks?: LoginMilestones) {
    this.epoch++;
    this.lastCheckDay = '';
    this.marks = marks;
  }

  mappingChanged() {
    this.mappings++;
  }

  beginRead(includeMappings: boolean) {
    const epoch = this.epoch;
    const catalog = ++this.catalog;
    const mappings = includeMappings ? ++this.mappings : null;
    return {
      current: () => epoch === this.epoch,
      accept: (data: StartupData): StartupData => {
        if (epoch !== this.epoch) return {};
        return {
          selector_catalog: catalog === this.catalog ? data.selector_catalog : undefined,
          daily_mappings: mappings === this.mappings ? data.daily_mappings : undefined,
        };
      },
    };
  }
}
