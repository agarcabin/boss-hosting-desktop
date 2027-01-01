import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import {
  computeLocalScheduleSummary,
  createDefaultScheduleSlot,
  validateScheduleSlots,
} from '../src/lib/hostingSchedule.ts';
import { ipc } from '../src/lib/ipc.ts';
import type { GreetingTab } from '../src/components/GreetingTab.tsx';
import type { HostingTab } from '../src/components/HostingTab.tsx';
import type { HudBarApp } from '../src/components/HudBarApp.tsx';
import type { ReplyTab } from '../src/components/ReplyTab.tsx';
import type { HostingScheduleSlot, RunStatusResult } from '../src/types/ipc.ts';

const DESKTOP_ROOT = process.cwd();

function extractCollapsibleHeaders(html: string): string[] {
  const headers: string[] = [];
  const re = /<div class="collapsible-card__header">([\s\S]*?)<\/div>/g;
  let match: RegExpExecArray | null = null;
  while ((match = re.exec(html)) !== null) {
    headers.push(match[1]);
  }
  return headers;
}

describe('0.3.1-beta.16 multi-slot schedule, clear manual reminders, and UI guardrails', () => {
  it('validates multi-slot schedule rules and renders Chinese status lines cleanly', () => {
    const first = createDefaultScheduleSlot([]);
    assert.equal(first.greet_enabled, true);
    assert.equal(first.reply_enabled, true);
    assert.equal(validateScheduleSlots([first]), null);

    // Equal start & end time rejected
    assert.match(
      validateScheduleSlots([{ ...first, start_time: '09:00', end_time: '09:00' }]) ?? '',
      /不能相同/,
    );
    // Neither greet nor reply checked rejected
    assert.match(
      validateScheduleSlots([{ ...first, greet_enabled: false, reply_enabled: false }]) ?? '',
      /至少勾选/,
    );

    const slots: HostingScheduleSlot[] = [
      { id: 's1', enabled: true, start_time: '09:00', end_time: '12:00', greet_enabled: true, reply_enabled: true },
      { id: 's2', enabled: true, start_time: '14:00', end_time: '18:00', greet_enabled: false, reply_enabled: true },
    ];
    const activeLine = computeLocalScheduleSummary(true, slots, null, new Date(2026, 11, 19, 10, 0));
    assert.equal(activeLine, '当前定时运行中：09:00–12:00（打招呼 + 回复）');

    const waitingLine = computeLocalScheduleSummary(true, slots, null, new Date(2026, 11, 19, 12, 30));
    assert.equal(waitingLine, '等待下个时段：14:00 开始（仅回复）');
  });

  it('renders schedule panel above start button and clear-reminder buttons inside card bodies only', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab: Hosting } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTab;
      };
      const { GreetingTab: Greeting } = (await vite.ssrLoadModule('/src/components/GreetingTab.tsx')) as {
        GreetingTab: typeof GreetingTab;
      };
      const { ReplyTab: Reply } = (await vite.ssrLoadModule('/src/components/ReplyTab.tsx')) as {
        ReplyTab: typeof ReplyTab;
      };
      const { HudBarApp: Hud } = (await vite.ssrLoadModule('/src/components/HudBarApp.tsx')) as {
        HudBarApp: typeof HudBarApp;
      };

      const runStatus: RunStatusResult = {
        phase: 'idle',
        active_job_id: 'cloud:201',
        active_job_title: '数控车床操作工',
        target_count: 30,
        completed_count: 5,
        current_step: '待机中',
        on_secondary_display: false,
        stats: {
          judged: 12,
          viewed: 6,
          greeted: 5,
          replied: 2,
          takeover: 2,
          skipped: 5,
          review: 2,
          review_unread: 2,
          pending_takeover: 1,
        },
        metrics_by_scope: {
          session: { judged: 12, viewed: 6, greeted: 5, skipped: 5, review: 2, replied: 2, pending_takeover: 1 },
          today: { judged: 12, viewed: 6, greeted: 5, skipped: 5, review: 2, replied: 2, pending_takeover: 1 },
          total: { judged: 12, viewed: 6, greeted: 5, skipped: 5, review: 2, replied: 2, pending_takeover: 1 },
        },
      };

      const hostingProps: ComponentProps<typeof HostingTab> = {
        recordsAccount: 'acct-demo',
        bossWindow: {
          attached: true,
          hwnd: 1,
          pid: 1,
          title: 'BOSS直聘',
          mode: 'pinned_split',
          folded_inward: false,
          is_zoomed: true,
          is_foreground: true,
          dpi_scale: 1.5,
          boss_running: true,
          boss_visible: true,
          focus_input_mode: false,
          is_pinned: true,
        },
        runStatus,
        jobs: [],
        selectedJobId: '',
        platformStatus: {
          authenticated: true,
          offline_mode: false,
          base_url: 'https://example.test/platform',
          base_url_masked: 'https://example.test/platform',
          token_masked: '',
          user: { id: 1, username: 'hr_demo', role: 'recruiter' },
          is_guest: false,
          daily_mappings: [],
          active_mapping: null,
          active_wordbook: null,
        } as ComponentProps<typeof HostingTab>['platformStatus'],
        selectorCatalog: null,
        publishedJobs: [
          {
            key: 'boss-id:job-1',
            title: '测试岗位A',
            company: '测试企业A',
            city: '上海',
            salary: '10-15K',
            status: 'active',
            status_label: '开放中',
          },
        ],
        publishedJobsMeta: null,
        takeoverCount: 1,
        initialScheduleConfig: {
          ok: true,
          enabled: true,
          slots: [
            { id: 'slot-1', enabled: true, start_time: '09:00', end_time: '12:00', greet_enabled: true, reply_enabled: true },
          ],
          status: {
            enabled: true,
            active: true,
            in_window: true,
            manual_stopped_current: false,
            blocked_by_anomaly: false,
            managed_running: true,
            greet_enabled: true,
            reply_enabled: true,
            mode: 'combined',
            mode_label: '打招呼 + 回复',
            window_label: '09:00–12:00',
            active_slots: [],
            next_slot: null,
            summary_text: '当前定时运行中：09:00–12:00（打招呼 + 回复）',
          },
        },
        onPublishedJobsChange: () => {},
        onSelectJobId: () => {},
        onRunStatusChange: () => {},
        onRefreshSelectorCatalog: async () => {},
        onMappingConfirmed: () => {},
        onOpenAuthGate: () => {},
        onNotify: () => {},
      };

      const hostingHtml = renderToStaticMarkup(createElement(Hosting, hostingProps));
      const draftHtml = renderToStaticMarkup(createElement(Hosting, {
        ...hostingProps,
        initialScheduleConfig: { ...hostingProps.initialScheduleConfig!, reply_scope: 'slots', status: undefined },
      }));
      const options = draftHtml.match(/class="hosting-preferences">([\s\S]*?)<\/div>/)?.[1] ?? '';
      assert.match(options, /托管时禁止息屏[\s\S]*托管时禁止锁屏[\s\S]*智能后台[\s\S]*启动后台托管/);
      const switches = options.match(/<input[^>]*>/g) ?? [];
      assert.match(options, /智能后台[\s\S]*启动后台托管/);
      assert.equal(switches.length, 4);
      assert.match(switches[0], /\schecked/);
      assert.match(switches[1], /\schecked/);
      assert.match(switches[2], /\schecked/);
      const changeJob = draftHtml.match(/<input[^>]*>\s*切换岗位时提醒/)?.[0];
      assert.ok(changeJob);
      assert.doesNotMatch(changeJob, /\schecked/);
      assert.doesNotMatch(switches[3], /\schecked/);
      assert.doesNotMatch(draftHtml, /默认在前台启动|自动隐藏 BOSS 窗口和任务栏图标。点击|启动自检时，如果|运行满 5 分钟|schedule-notice-hint/);
      const stopButton = draftHtml.match(/<button[^>]*class="btn btn-danger hosting-stop"[^>]*>[\s\S]*?终止<\/button>/)?.[0];
      assert.ok(stopButton);
      assert.match(stopButton, /\sdisabled/);
      assert.match(draftHtml, /尚未启动，点击「开始托管」后生效/);
      assert.doesNotMatch(draftHtml, /schedule-slot-(greet|reply)-|等待下个时段|当前定时运行中/);
      const footer = draftHtml.slice(draftHtml.indexOf('step2-start-footer'), draftHtml.indexOf('hosting-schedule-panel'));
      const other = draftHtml.slice(draftHtml.indexOf('hosting-schedule-panel'), draftHtml.indexOf('step2-start-btn'));
      assert.match(other, /托管选项.*托管时禁止息屏.*小八提醒.*定时招呼进度与结束提醒.*收到联系方式时提醒我.*运行异常时立即提醒我/s);
      assert.doesNotMatch(footer, /收到联系方式时提醒我|托管时禁止息屏/);
      assert.doesNotMatch(footer, /xiaoba-hint|重新检查/);
      // Independent sections must remain available even when the job editor is collapsed.
      assert.match(draftHtml, /托管配置.*岗位映射.*step2-start-footer.*定时招呼.*跟进回复.*托管选项/s);
      assert.match(draftHtml, /hosting-options"[^>]*data-open="false"/);
      assert.match(draftHtml, /followup-reply-card"[^>]*data-open="false"/);
      assert.match(draftHtml, /schedule-timeline/);
      const schedIdx = hostingHtml.indexOf('data-testid="hosting-schedule-panel"');
      const startBtnIdx = hostingHtml.indexOf('step2-start-btn');
      assert.ok(schedIdx > 0 && startBtnIdx > schedIdx, 'schedule panel must render above step2-start-btn');
      assert.match(hostingHtml, /定时运行/);
      assert.match(hostingHtml, /添加时段/);
      assert.doesNotMatch(hostingHtml, /schedule-slot-(greet|reply)-|schedule-slot-row__checks/);
      assert.match(hostingHtml, /aria-pressed="true"[^>]*>全天回复/);
      assert.match(hostingHtml, /时段内回复/);
      assert.doesNotMatch(hostingHtml, /boss-schedule/);
      assert.match(hostingHtml, /定时招呼[^]*?schedule-greet-row[^]*?schedule-reply-scope/);
      assert.match(hostingHtml, /当前定时运行中：09:00–12:00（打招呼 \+ 回复）/);
      assert.match(hostingHtml, /data-testid="hosting-clear-reminders-btn"/);
      assert.match(hostingHtml, /清空提醒/);

      // No technical jargon in rendered UI
      assert.doesNotMatch(hostingHtml, /NameError|schedule_id|window_lost|\bRPC\b|\bIPC\b/i);

      // Minimalist collapsible card headers preserved (no buttons/inputs/toggles inside header)
      const hostingHeaders = extractCollapsibleHeaders(hostingHtml);
      assert.ok(hostingHeaders.length >= 3);
      for (const hdr of hostingHeaders) {
        assert.doesNotMatch(hdr, /<input\b|清空提醒|定时运行|添加时段/);
      }

      const greetingHtml = renderToStaticMarkup(
        createElement(Greeting, {
          recordsAccount: 'acct-demo',
          initialSubTab: 'records',
          runStatus,
          jobs: [],
          selectedJobId: '',
          platformStatus: hostingProps.platformStatus,
          selectorCatalog: null,
          onSelectJobId: () => {},
          onJobUpdated: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(greetingHtml, /data-testid="greeting-clear-reminders-btn"/);
      assert.match(greetingHtml, /待处理转人工提醒：2 条/);

      const replyHtml = renderToStaticMarkup(
        createElement(Reply, {
          recordsAccount: 'acct-demo',
          initialSubTab: 'records',
          replyQueue: { pending_count: 0, silence_remaining_sec: 0, silence_total_sec: 30, active_candidate_label: null },
          onNotify: () => {},
        }),
      );
      assert.match(replyHtml, /data-testid="reply-clear-reminders-btn"/);
      assert.match(replyHtml, /清空提醒/);

      const hudHtml = renderToStaticMarkup(
        createElement(Hud, {
          initialExpanded: true,
          initialRunStatus: runStatus,
        }),
      );
      assert.match(hudHtml, /data-testid="hud-clear-reminders-btn"/);
      assert.match(hudHtml, /清空提醒/);
    } finally {
      await vite.close();
    }
  });

  it('supports preview IPC for schedule save/get and reminder clearing, with zero transition:all in CSS', async () => {
    const saved = await ipc.scheduleConfigSave({
      enabled: true,
      slots: [
        { id: 'p1', enabled: true, start_time: '09:00', end_time: '12:00', greet_enabled: true, reply_enabled: false },
      ],
    });
    assert.equal(saved.ok, true);
    assert.equal(saved.enabled, true);
    assert.equal(saved.slots.length, 1);

    assert.equal(saved.reply_scope, 'all_day');
    await ipc.scheduleConfigSave({ reply_scope: 'slots' });
    const loaded = await ipc.scheduleConfigGet();
    assert.equal(loaded.reply_scope, 'slots');
    assert.equal(loaded.enabled, true);
    assert.equal(loaded.slots[0]?.start_time, '09:00');

    const cleared = await ipc.remindersClearManual('all');
    assert.equal(cleared.ok, true);
    assert.equal(cleared.remaining_greeting_reminders, 0);
    assert.equal(cleared.remaining_reply_takeovers, 0);

    const css = readFileSync(resolve(DESKTOP_ROOT, 'src/styles/app.css'), 'utf8');
    assert.doesNotMatch(css.match(/\.step2-start-footer\s*\{[^}]*\}/)?.[0] ?? '', /position:\s*(sticky|fixed)/);
    assert.doesNotMatch(css, /transition\s*:\s*all\b/i, 'app.css must not use transition: all');
  });
});
