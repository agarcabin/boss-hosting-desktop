import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import {
  formatDisplayTimestamp,
  formatTakeoverTimestamp,
  greetingRecordView,
  replyRecordView,
  resolveExactCandidateName,
} from '../src/lib/recordMeta.ts';
import { ipc, normalizeRunStatus } from '../src/lib/ipc.ts';
import type {
  BossJobMappingPanel,
  validateJobConfigsBeforeStart as ValidateFn,
} from '../src/components/BossJobMappingPanel.tsx';
import type { CollapsibleCard } from '../src/components/CollapsibleCard.tsx';
import type {
  HostingTab,
  isSelfCheckAllPassed as AllPassedFn,
  resolveDashboardMetrics as ResolveDashFn,
} from '../src/components/HostingTab.tsx';
import type { ReplyTab } from '../src/components/ReplyTab.tsx';
import type { JobConfigItem, RunStatusResult } from '../src/types/ipc.ts';

const DESKTOP_ROOT = process.cwd();

function makeBaseRunStatus(patch: Partial<RunStatusResult> = {}): RunStatusResult {
  return {
    phase: 'idle',
    active_job_id: null,
    active_job_title: null,
    target_count: 0,
    completed_count: 0,
    current_step: '待机中',
    on_secondary_display: false,
    stats: {
      viewed: 12,
      judged: 12,
      greeted: 5,
      skipped: 6,
      review: 1,
      takeover: 1,
      replied: 3,
      pending_takeover: 1,
    },
    metrics_by_scope: {
      session: {
        viewed: 12,
        judged: 12,
        greeted: 5,
        skipped: 6,
        review: 1,
        replied: 3,
        exchanged: 1,
        pending_takeover: 1,
      },
      today: {
        viewed: 28,
        judged: 28,
        greeted: 11,
        skipped: 14,
        review: 3,
        replied: 6,
        exchanged: 2,
        pending_takeover: 2,
      },
      total: {
        viewed: 340,
        judged: 340,
        greeted: 125,
        skipped: 190,
        review: 25,
        replied: 48,
        exchanged: 13,
        pending_takeover: 2,
      },
    },
    ...patch,
  };
}

describe('0.3.1-beta.6 Stage 2 frontend UI & contract suite', () => {
  it('Req 5: CollapsibleCard renders big clickable header, summary capsule when collapsed, and CSS has zero transition: all', async () => {
    const cssSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/styles/app.css'), 'utf-8');
    assert.doesNotMatch(cssSrc, /transition\s*:\s*all\b/i, 'CSS must never use transition: all');

    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { CollapsibleCard: Card } = (await vite.ssrLoadModule(
        '/src/components/CollapsibleCard.tsx',
      )) as { CollapsibleCard: typeof CollapsibleCard };

      const expandedHtml = renderToStaticMarkup(
        createElement(
          Card,
          {
            title: '一键自检',
            stepBadge: '第一步',
            summary: '已通过',
            summaryTone: 'ok',
            open: true,
          },
          createElement('div', null, '自检正文内容'),
        ),
      );
      assert.match(expandedHtml, /aria-expanded="true"/);
      assert.match(expandedHtml, /data-open="true"/);
      assert.match(expandedHtml, /第一步/);
      assert.match(expandedHtml, /一键自检/);
      assert.match(expandedHtml, /自检正文内容/);

      const collapsedHtml = renderToStaticMarkup(
        createElement(
          Card,
          {
            title: '一键自检',
            stepBadge: '第一步',
            summary: '已通过',
            summaryTone: 'ok',
            open: false,
          },
          createElement('div', null, '自检正文内容'),
        ),
      );
      assert.match(collapsedHtml, /aria-expanded="false"/);
      assert.match(collapsedHtml, /data-open="false"/);
      assert.match(collapsedHtml, /已通过/);
      assert.match(collapsedHtml, /collapsible-card__collapse is-collapsed/);
      assert.match(collapsedHtml, /aria-hidden="true"/);
      assert.match(collapsedHtml, /\binert=""/);
      assert.match(cssSrc, /\.collapsible-card__collapse\s*\{[^}]*grid-template-rows:\s*0fr/i);
      assert.match(cssSrc, /\.collapsible-card__collapse\.is-open\s*\{[^}]*grid-template-rows:\s*1fr/i);
    } finally {
      await vite.close();
    }
  });

  it('Req 7 + Req 8 + Req 4: HostingTab 3-step auto-flow, traffic-light indicators, strict workbench 3-card order, no 8 yesterday metrics, and 3-scope dashboard switcher', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const hostingMod = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTab;
        isSelfCheckAllPassed: typeof AllPassedFn;
        resolveDashboardMetrics: typeof ResolveDashFn;
      };
      const { HostingTab: Tab, isSelfCheckAllPassed, resolveDashboardMetrics } = hostingMod;

      assert.equal(
        isSelfCheckAllPassed([
          { id: 'a', key: 'a', title: 'A', label: 'A', status: 'passed', detail: '' },
          { id: 'b', key: 'b', title: 'B', label: 'B', status: 'passed', detail: '' },
        ]),
        true,
      );
      assert.equal(
        isSelfCheckAllPassed([
          { id: 'a', key: 'a', title: 'A', label: 'A', status: 'passed', detail: '' },
          { id: 'b', key: 'b', title: 'B', label: 'B', status: 'running', detail: '' },
        ]),
        false,
      );

      const baseRun = makeBaseRunStatus({
        recent_outcomes: [
          {
            id: 'out-1',
            run_id: 'run-1',
            timestamp: '2026-12-18T16:00:00+08:00',
            candidate_display_name: '欧阳测试',
            candidate_name: '欧阳测试',
            candidate_alias: '欧阳测试',
            candidate_name_state: 'source_full',
            job_title: '电子工程师',
            decision: 'sent',
            score: 88,
            hits: [],
            negative_hits: [],
            reason_code: 'hr_job_eligible',
            reason_zh: '符合条件，已打招呼',
            duration_seconds: 6.2,
            ai_decision: '',
          },
          {
            id: 'out-2',
            run_id: 'run-1',
            timestamp: '2026-12-18T16:01:00+08:00',
            candidate_display_name: '张*',
            candidate_name: '张*',
            candidate_alias: '张*',
            candidate_name_state: 'source_full',
            job_title: '电子工程师',
            decision: 'skipped',
            score: 40,
            hits: [],
            negative_hits: [],
            reason_code: 'coworker_communicated_within_4_days',
            reason_zh: '同事 4 天内已沟通，跳过',
            duration_seconds: 1.5,
            ai_decision: '',
          },
        ],
      });

      const baseProps: ComponentProps<typeof HostingTab> = {
        recordsAccount: '',
        bossWindow: {
          attached: true,
          hwnd: 1,
          pid: 1,
          title: 'BOSS',
          mode: 'docked_drawer',
          folded_inward: false,
          is_zoomed: false,
          is_foreground: true,
          dpi_scale: 1,
          boss_running: true,
          boss_visible: true,
          focus_input_mode: false,
        },
        runStatus: baseRun,
        jobs: [],
        selectedJobId: '',
        platformStatus: {
          authenticated: true,
          offline_mode: false,
          base_url: 'https://example.test/platform',
          base_url_masked: 'https://example.test/platform',
          token_masked: 'tok****',
          user: {
            id: 1,
            username: 'recruiter_demo',
            display_name: '测试专员',
            role: 'recruiter',
            team_id: 't1',
            team_name: '一组',
            is_active: true,
          },
          ai_profile: null,
          cloud_ai_ready: true,
          cloud_rag_ready: true,
          active_mapping: null,
          pending_queue_size: 0,
        },
        selectorCatalog: {
          company_count: 1,
          job_count: 1,
          items: [
            {
              company_id: 12,
              company_code: 'C12',
              company_name: '示例制造科技',
              city: '深圳',
              status: 'active',
              jobs: [
                {
                  job_id: 501,
                  job_code: 'J501',
                  title: '硬件电子工程师',
                  salary_structure: '12-18K',
                  work_location: '深圳',
                  status: 'active',
                  content_sha256: 'abc',
                  wordbook: { id: 88, code: 'W88', title: '电子词库', version: 2 },
                  rag_sync: { active_slices: 3, last_synced_at: null, rag_ready: true },
                },
              ],
            },
          ],
        },
        publishedJobs: [
          {
            key: 'boss-id:bj-100',
            boss_job_key: 'boss-id:bj-100',
            boss_job_id: 'bj-100',
            title: '电子工程师',
            boss_published_title: '电子工程师',
            city: '深圳',
            salary: '12-18K',
            status: 'active',
            status_label: '开放中',
          },
        ],
        publishedJobsMeta: null,
        onPublishedJobsChange: () => {},
        onSelectJobId: () => {},
        onRunStatusChange: () => {},
        onRefreshSelectorCatalog: async () => {},
        onMappingConfirmed: () => {},
        onOpenAuthGate: () => {},
        onNotify: () => {},
      };

      // 1) Initial idle with running/failed/passed lights -> Step 1 expanded, Step 2 collapsed
      const inProgressHtml = renderToStaticMarkup(
        createElement(Tab, {
          ...baseProps,
          initialSelfCheckProgress: {
            ok: null,
            running: true,
            checked_at: '',
            items: [
              { id: 'boss_proc', key: 'boss_proc', title: 'BOSS 进程', label: 'BOSS 进程', status: 'passed', detail: '正常' },
              { id: 'uia3', key: 'uia3', title: 'UIA3 文档', label: 'UIA3 文档', status: 'running', detail: '检查中' },
              { id: 'anomaly', key: 'anomaly', title: '页面异常', label: '页面异常', status: 'failed', detail: '检测到滑块验证' },
              { id: 'config', key: 'config', title: '云端凭据', label: '云端凭据', status: 'pending', detail: '待检查' },
            ],
          },
        }),
      );
      assert.match(inProgressHtml, /data-testid="step1-self-check-card"[^>]*data-open="true"/);
      assert.match(inProgressHtml, /data-testid="step2-job-mapping-card"[^>]*data-open="false"/);
      assert.match(inProgressHtml, /selfcheck-light--passed/);
      assert.match(inProgressHtml, /selfcheck-light--running/);
      assert.match(inProgressHtml, /selfcheck-light--failed/);
      assert.match(inProgressHtml, /selfcheck-light--pending/);
      assert.match(inProgressHtml, /检测到滑块验证/);

      // 2) All-green self-check -> Step 1 auto-collapsed ("已通过"), Step 2 auto-expanded
      const allGreenHtml = renderToStaticMarkup(
        createElement(Tab, {
          ...baseProps,
          initialSelfCheckProgress: {
            ok: true,
            running: false,
            checked_at: '16:20:05',
            items: [
              { id: 'boss_proc', key: 'boss_proc', title: 'BOSS 进程', label: 'BOSS 进程', status: 'passed', detail: '正常' },
              { id: 'uia3', key: 'uia3', title: 'UIA3 文档', label: 'UIA3 文档', status: 'passed', detail: '正常' },
            ],
          },
        }),
      );
      assert.match(allGreenHtml, /data-testid="step1-self-check-card"[^>]*data-open="false"/);
      // Render before the separate account-bound network check returns.
      assert.doesNotMatch(allGreenHtml, /data-testid="xiaoba-check"/);
      assert.match(allGreenHtml, /已检测到 BOSS Electron 客户端进程/);
      assert.match(allGreenHtml, /data-testid="step2-job-mapping-card"[^>]*data-open="true"/);

      // 3) Unified workbench 2-card top-to-bottom order (beta.17 Req 2): 运行看板 (merged controls) -> 候选人判断摘要
      const idxDashboard = allGreenHtml.indexOf('data-testid="workbench-dashboard-card"');
      const idxControlsSection = allGreenHtml.indexOf('data-testid="dashboard-controls-section"');
      const idxOutcomes = allGreenHtml.indexOf('data-testid="workbench-outcomes-card"');
      assert.equal(allGreenHtml.indexOf('data-testid="workbench-controls-card"'), -1);
      assert.ok(idxDashboard > 0 && idxOutcomes > idxDashboard && idxControlsSection > idxOutcomes);
      const footer = allGreenHtml.slice(idxControlsSection);
      assert.match(footer, /control-grid[\s\S]*终止[\s\S]*hosting-tools[\s\S]*后台运行[\s\S]*看板数据[\s\S]*强制继续/);
      const idleDashboard = allGreenHtml.slice(idxDashboard, idxOutcomes);
      assert.equal((idleDashboard.match(/待机/g) ?? []).length, 1);
      assert.doesNotMatch(idleDashboard, /dashboard-elapsed|dashboard-summary-pill/);
      assert.equal((idleDashboard.match(/data-metric="(?:greeted|replied)"/g) ?? []).length, 2);
      const detailButtons = idleDashboard.match(/<button[^>]+aria-haspopup="dialog"[^>]*>[\s\S]*?<\/button>/g) ?? [];
      assert.deepEqual(detailButtons.map(b => b.match(/data-metric="([^"]+)"/)?.[1]),
        ['judged', 'viewed', 'greeted', 'replied', 'exchanged', 'review', 'pending_takeover']);
      assert.ok(detailButtons.every(b => b.includes('查看明细')));

      // 4) Zero 8-metric yesterday performance card; exact candidate names shown; no 来源已脱敏
      assert.doesNotMatch(allGreenHtml, /当前 BOSS 会话 · 昨日业绩/);
      assert.doesNotMatch(allGreenHtml, /我看过/);
      assert.doesNotMatch(allGreenHtml, /牛人新招呼/);
      assert.doesNotMatch(allGreenHtml, /来源已脱敏/);
      assert.match(allGreenHtml, /欧阳测试/);
      assert.match(allGreenHtml, /张\*/);

      // 5) Dashboard 3-scope switch (本次 / 今日 / 累计) & accurate 已回复
      assert.match(allGreenHtml, />本次<\/button>/);
      assert.match(allGreenHtml, />今日<\/button>/);
      assert.match(allGreenHtml, />累计<\/button>/);
      assert.deepEqual(resolveDashboardMetrics(baseRun, 'session', 0), {
        viewed: 12,
        judged: 12,
        greeted: 5,
        skipped: 6,
        review: 1,
        replied: 3,
        exchanged: 1,
        pendingTakeover: 1,
      });
      assert.deepEqual(resolveDashboardMetrics(baseRun, 'today', 0), {
        viewed: 28,
        judged: 28,
        greeted: 11,
        skipped: 14,
        review: 3,
        replied: 6,
        exchanged: 2,
        pendingTakeover: 2,
      });
      assert.deepEqual(resolveDashboardMetrics(baseRun, 'total', 0), {
        viewed: 340,
        judged: 340,
        greeted: 125,
        skipped: 190,
        review: 25,
        replied: 48,
        exchanged: 13,
        pendingTakeover: 2,
      });
      const totalScopeHtml = renderToStaticMarkup(
        createElement(Tab, { ...baseProps, initialDashboardScope: 'total' }),
      );
      assert.match(totalScopeHtml, /data-scope="total"/);
      assert.match(totalScopeHtml, /data-metric="replied">48</);
      assert.match(totalScopeHtml, /data-metric="exchanged">13</);
      assert.match(totalScopeHtml, /已换微/);
      assert.doesNotMatch(totalScopeHtml, /data-metric="skipped"/);
      assert.match(totalScopeHtml, /data-metric="greeted">125</);
    } finally {
      await vite.close();
    }
  });

  it('Req 7 Step 2: multi-job independent checkboxes, disabled target stepper when auto-greet unchecked, and validation', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const mod = (await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx')) as {
        BossJobMappingPanel: typeof BossJobMappingPanel;
        validateJobConfigsBeforeStart: typeof ValidateFn;
      };
      const { BossJobMappingPanel: Panel, validateJobConfigsBeforeStart } = mod;

      const jobs: JobConfigItem[] = [
        {
          boss_job_key: 'boss-id:1',
          boss_published_title: '电子工程师',
          company_id: 12,
          cloud_job_id: 501,
          auto_reply: true,
          auto_greet: true,
          greet_target: 15,
          greet_completed: 5,
        },
        {
          boss_job_key: 'boss-id:2',
          boss_published_title: '测试工程师',
          company_id: 12,
          cloud_job_id: 502,
          auto_reply: true,
          auto_greet: false,
          greet_target: 0,
          greet_completed: 0,
        },
      ];

      // Validation cases
      assert.equal(validateJobConfigsBeforeStart(jobs).ok, true);
      const shared = '白班+半导体封测操作+7-8K';
      assert.equal(validateJobConfigsBeforeStart(jobs.map(j => ({ ...j, boss_published_title: shared }))).ok, true);
      assert.equal(
        validateJobConfigsBeforeStart(
          [{ ...jobs[1], auto_reply: true, auto_greet: false, greet_target: 0 }],
        ).ok,
        true,
        'Reply-only selection must be valid',
      );
      assert.equal(
        validateJobConfigsBeforeStart(
          [{ ...jobs[0], auto_reply: false, auto_greet: true, greet_target: 0 }],
        ).ok,
        false,
        'Auto-greet with 0 target and no auto-reply must be rejected',
      );
      assert.equal(
        validateJobConfigsBeforeStart(
          [{ ...jobs[0], cloud_job_id: null, auto_reply: true }],
        ).ok,
        false,
        'Checked job without cloud_job_id must be rejected',
      );

      // SSR render verifies stepper buttons & disabled linkage when auto_greet is unchecked
      const html = renderToStaticMarkup(
        createElement(Panel, {
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: '',
            base_url_masked: '',
            token_masked: '',
            user: null,
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
            pending_queue_size: 0,
          },
          catalog: null,
          publishedJobs: [
            { key: 'boss-id:1', boss_job_key: 'boss-id:1', title: '电子工程师', status: 'active', status_label: '开放中' },
          ],
          publishedJobsMeta: null,
          jobConfigs: [{ ...jobs[1], boss_job_key: 'boss-id:1', boss_published_title: '电子工程师' }],
          open: true,
          onFetchPublishedJobs: async () => {},
          onWakeBoss: async () => {},
          onRefreshCatalog: async () => {},
          onStartHosting: async () => {},
          onNotify: () => {},
        }),
      );
      assert.match(html, />招呼次数<\/label>/);
      assert.match(html, /aria-label="增加 [^"]+ 招呼次数"[^>]*>.*?lucide-chevron-up/);
      assert.match(html, /aria-label="减少 [^"]+ 招呼次数"[^>]*>.*?lucide-chevron-down/);
      // When auto_greet is unchecked by default on SSR initial state, numeric input and stepper buttons are disabled
      assert.match(html, /class="greet-stepper__input"[^>]*disabled=""/);
      assert.match(html, /class="greet-stepper__btn"[^>]*disabled=""/);
      assert.doesNotMatch(html, /设为打招呼目标/);
      assert.doesNotMatch(html, /当前打招呼目标/);
    } finally {
      await vite.close();
    }
  });

  it('Req 3 + Req 9 + Timestamp: unmasked exact names, formatted takeover timestamps, and removed legacy reply mapping card', async () => {
    // 1) Exact name resolution & no masking
    assert.equal(resolveExactCandidateName('欧阳测试', '欧**'), '欧阳测试');
    assert.equal(resolveExactCandidateName('', '张*', '姓名未获取'), '张*');
    assert.equal(resolveExactCandidateName('姓名未获取', ''), '');

    const gView = greetingRecordView({
      candidate_display_name: '王先生',
      candidate_name: '王*',
      candidate_alias: '王**',
      candidate_name_state: 'source_masked',
      chat_link_state: 'unlinked',
    });
    assert.equal(gView.displayName, '王先生');
    assert.equal(gView.maskedSource, false);

    const rView = replyRecordView({
      candidate_display_name: '张*',
      candidate_name: '张*',
      candidate_alias: '张*',
      source_name_masked: true,
      conversation_key: 'conv-1',
      sent_at: '2026-12-18 15:00:00',
      timestamp: '2026-12-18 15:00:00',
    });
    assert.equal(rView.displayName, '张*');
    assert.equal(rView.maskedSource, false);

    // 2) Takeover float-epoch timestamp formatting
    const formattedEpoch = formatDisplayTimestamp('1797577006.4067767');
    assert.match(formattedEpoch, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
    assert.doesNotMatch(formattedEpoch, /1797577006/);

    assert.equal(
      formatTakeoverTimestamp({
        created_at: '2026-12-18 15:00:00',
        created_at_iso: '2026-12-18T15:00:00+08:00',
        updated_at_ts: 1797577006.4067767,
      }),
      '2026-12-18 15:00:00',
    );
    assert.match(
      formatTakeoverTimestamp({
        created_at: '1797577006.4067767',
      }),
      /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/,
    );

    // 3) Old reply mapping card & RPC calls completely removed
    const replySrc = readFileSync(resolve(DESKTOP_ROOT, 'src/components/ReplyTab.tsx'), 'utf-8');
    const appSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/App.tsx'), 'utf-8');
    const ipcSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/lib/ipc.ts'), 'utf-8');
    assert.doesNotMatch(replySrc, /各映射岗位自动回复开关/);
    assert.doesNotMatch(replySrc, /replyMappingsSave|reply\.mappings/);
    assert.doesNotMatch(appSrc, /replyMappingsGet|ReplyMappingRow/);
    assert.doesNotMatch(ipcSrc, /reply\.mappings\.get|reply\.mappings\.save/);
    assert.doesNotMatch(replySrc, /来源已脱敏/);

    // 4) Preview IPC supports new Stage-1/Stage-2 & beta.7 8-item self-check RPCs cleanly
    const previewSc = await ipc.systemSelfCheck({
      include_screenshot: true,
      fetch_jobs: true,
      check_updates: true,
    });
    const previewIds = (previewSc.check_items ?? []).map((it) => it.id);
    assert.deepEqual(previewIds, [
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
    ]);
    assert.equal(previewIds.includes('yesterday_performance'), false);
    assert.equal(previewIds.includes('desktop_update'), false);

    const cached = await ipc.bossCachedPublishedJobs();
    assert.equal(cached.ok, true);
    assert.ok(cached.cached_open_jobs.length > 0);
    const cfgSnap = await ipc.platformJobConfigsGet();
    assert.equal(cfgSnap.ok, true);
    assert.ok(cfgSnap.items.length > 0);

    const normalized = normalizeRunStatus(
      {
        state: 'running',
        metrics_by_scope: makeBaseRunStatus().metrics_by_scope,
        stats: { viewed: 12, judged: 12, greeted: 5, replied: 3, takeover: 1 },
      },
      makeBaseRunStatus(),
    );
    assert.equal(normalized.metrics_by_scope?.today.replied, 6);
    assert.equal(normalized.stats.replied, 3);

    // 5) SSR ReplyTab mounts cleanly without old mapping props
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { ReplyTab: RTab } = (await vite.ssrLoadModule('/src/components/ReplyTab.tsx')) as {
        ReplyTab: typeof ReplyTab;
      };
      const html = renderToStaticMarkup(
        createElement(RTab, {
          recordsAccount: '',
          replyQueue: {
            pending_count: 0,
            silence_remaining_sec: 0,
            silence_total_sec: 30,
            active_candidate_label: null,
          },
          onNotify: () => {},
        }),
      );
      assert.match(html, /已发送自动回复明细/);
      assert.match(html, /当前待人工/);
      assert.doesNotMatch(html, /各映射岗位自动回复开关/);
    } finally {
      await vite.close();
    }
  });
});
