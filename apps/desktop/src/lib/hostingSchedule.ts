import type { HostingScheduleSlot, HostingScheduleStatus } from '../types/ipc';

const HHMM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

export function parseScheduleTimeMinutes(raw: string): number | null {
  const m = HHMM_RE.exec(String(raw || '').trim());
  if (!m) return null;
  return Number(m[1]) * 60 + Number(m[2]);
}

export function formatScheduleModeLabel(greetEnabled: boolean, replyEnabled: boolean): string {
  if (greetEnabled && replyEnabled) return '打招呼 + 回复';
  if (greetEnabled) return '仅打招呼';
  if (replyEnabled) return '仅回复';
  return '未勾选';
}

export function validateScheduleSlot(slot: HostingScheduleSlot): string | null {
  const startMin = parseScheduleTimeMinutes(slot.start_time);
  const endMin = parseScheduleTimeMinutes(slot.end_time);
  if (startMin === null || endMin === null) {
    return '时间格式不正确，请使用 24 小时制（如 09:00）';
  }
  if (startMin === endMin) {
    return `开始时间与结束时间不能相同（${slot.start_time}）`;
  }
  if (!slot.greet_enabled && !slot.reply_enabled) {
    return '请至少勾选「打招呼」或「回复」中的一项';
  }
  return null;
}

export function validateScheduleSlots(slots: HostingScheduleSlot[]): string | null {
  for (let i = 0; i < slots.length; i += 1) {
    const err = validateScheduleSlot(slots[i]);
    if (err) {
      return `第 ${i + 1} 个时段：${err}`;
    }
  }
  return null;
}

export function createDefaultScheduleSlot(existing: HostingScheduleSlot[]): HostingScheduleSlot {
  const presets: Array<[string, string]> = [
    ['09:00', '12:00'],
    ['14:00', '18:00'],
    ['19:00', '21:00'],
  ];
  const used = new Set(existing.map((s) => `${s.start_time}-${s.end_time}`));
  const pick = presets.find(([st, et]) => !used.has(`${st}-${et}`)) ?? ['09:00', '12:00'];
  return {
    id: `slot-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
    enabled: true,
    start_time: pick[0],
    end_time: pick[1],
    greet_enabled: true,
    reply_enabled: true,
  };
}

export function computeLocalScheduleSummary(
  enabled: boolean,
  slots: HostingScheduleSlot[],
  serverStatus?: HostingScheduleStatus | null,
  now: Date = new Date(),
  scope: 'all_day' | 'slots' = 'slots',
): string {
  if (!enabled) return '定时运行未开启';
  if (serverStatus?.summary_text && serverStatus.enabled === enabled) {
    return serverStatus.summary_text;
  }
  const effective = scope === 'all_day' ? slots.map((slot) => ({ ...slot, reply_enabled: true })) : slots;
  const activeEnabledSlots = effective.filter((s) => s.enabled !== false && validateScheduleSlot(s) === null);
  if (activeEnabledSlots.length === 0) {
    return '已开启定时运行，请至少添加一个有效时段';
  }
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const matched = activeEnabledSlots.filter((s) => {
    const sm = parseScheduleTimeMinutes(s.start_time)!;
    const em = parseScheduleTimeMinutes(s.end_time)!;
    if (sm < em) return nowMin >= sm && nowMin < em;
    return nowMin >= sm || nowMin < em;
  });
  if (matched.length > 0) {
    const greet = matched.some((s) => s.greet_enabled);
    const reply = matched.some((s) => s.reply_enabled);
    const label =
      matched.length === 1
        ? `${matched[0].start_time}–${matched[0].end_time}`
        : `${matched[0].start_time}–${matched[0].end_time} 等 ${matched.length} 个时段`;
    return `当前定时运行中：${label}（${formatScheduleModeLabel(greet, reply)}）`;
  }
  if (scope === 'all_day') return '全天回复 · 仅在勾选的时段内打招呼';
  let bestDelta = Infinity;
  let bestSlot: HostingScheduleSlot | null = null;
  let bestTomorrow = false;
  for (const s of activeEnabledSlots) {
    const sm = parseScheduleTimeMinutes(s.start_time)!;
    const isTomorrow = sm <= nowMin;
    const delta = isTomorrow ? 1440 - nowMin + sm : sm - nowMin;
    if (delta < bestDelta) {
      bestDelta = delta;
      bestSlot = s;
      bestTomorrow = isTomorrow;
    }
  }
  if (bestSlot) {
    const modeLabel = formatScheduleModeLabel(bestSlot.greet_enabled, bestSlot.reply_enabled);
    return `等待下个时段：${bestTomorrow ? '明日 ' : ''}${bestSlot.start_time} 开始（${modeLabel}）`;
  }
  return '已开启定时运行，当前不在运行时段内';
}
