import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import type {
  ErrorReportModal as ErrorReportModalType,
  buildErrorReportPrefillFromToast as BuildPrefillFn,
  sanitizeErrorReportPrefillMessage as SanitizePrefillFn,
} from '../src/components/ErrorReportModal.tsx';
import type { HostingTab as HostingTabType } from '../src/components/HostingTab.tsx';
import type { PendingReceiptCard as PendingReceiptCardType } from '../src/components/PendingReceiptCard.tsx';
import type { SettingsTab as SettingsTabType } from '../src/components/SettingsTab.tsx';
import { ipc, normalizeRunStatus } from '../src/lib/ipc.ts';
import type {
  AppConfigResult,
  BossPublishedJob,
  PendingGreetingReceipt,
  PlatformStatusResult,
  RunStatusResult,
  SelfCheckProgressEvent,
} from '../src/types/ipc.ts';

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

function makePlatformStatus(): PlatformStatusResult {
  return {
    authenticated: true,
    offline_mode: false,
    base_url: 'https://example.test/platform',
    default_base_url: 'https://example.test/platform',
    base_url_masked: 'https://example.test/platform',
    token_masked: 'tok_****',
    user: { id: 1, username: 'hr_demo', display_name: '测试专员', role: 'recruiter' },
    ai_profile: null,
    cloud_ai_ready: true,
    cloud_rag_ready: true,
    active_mapping: null,
    pending_queue_size: 0,
  };
}

describe('0.3.1-beta.21 PendingReceiptCard & ErrorReportModal sanitization', () => {
  it('renders one-click dual-button pending receipt card in body (never in collapsible header) and resolves via IPC', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { PendingReceiptCard } = (await vite.ssrLoadModule(
        '/src/components/PendingReceiptCard.tsx',
      )) as { PendingReceiptCard: typeof PendingReceiptCardType };
      const { HostingTab } = (await vite.ssrLoadModule(
        '/src/components/HostingTab.tsx',
      )) as { HostingTab: typeof HostingTabType };

      const samplePending: PendingGreetingReceipt[] = [
        {
          token: 'demo-token-0233',
          day: '2026-12-20',
          opened_at: '2026-12-20T02:33:56.149968+08:00',
          opened_time: '02:33',
          job_title: null,
        },
      ];

      // 1) Standalone PendingReceiptCard renders exact HR-friendly prompt & both buttons
      const cardHtml = renderToStaticMarkup(
        createElement(PendingReceiptCard, {
          pendingReceipts: samplePending,
          busyResolution: null,
          onResolve: () => {},
        }),
      );
      assert.match(cardHtml, /<details class="pending-receipt-card" data-testid="pending-receipt-card">/);
      assert.match(cardHtml, /02:33/);
      assert.match(cardHtml, /已跳过 1 条回执未确认的招呼 · 不影响托管/);
      assert.match(cardHtml, /data-testid="pending-receipt-confirm-sent"[^>]*>.*已发出，记为已招呼/);
      assert.match(cardHtml, /data-testid="pending-receipt-confirm-not-sent"[^>]*>.*未发出，释放名额/);
      assert.doesNotMatch(cardHtml, /greeting_receipt_pending/i);

      // 2) Mounted inside HostingTab (idle with pending receipt -> visible in dashboard body, never in collapsible header)
      const idleWithPending: RunStatusResult = normalizeRunStatus(
        {
          phase: 'idle',
          active_job_id: null,
          active_job_title: null,
          target_count: 10,
          completed_count: 0,
          current_step: '待机中',
          on_secondary_display: false,
          pending_receipts: samplePending,
          pending_receipt_count: 1,
          stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
        },
        {
          phase: 'idle',
          active_job_id: null,
          active_job_title: null,
          target_count: 10,
          completed_count: 0,
          current_step: '待机中',
          on_secondary_display: false,
          stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
        },
      );

      const hostingHtml = renderToStaticMarkup(
        createElement(HostingTab, {
          recordsAccount: 'acc-demo',
          bossWindow: {
            attached: true,
            mode: 'docked_drawer',
            boss_visible: true,
            boss_running: true,
            boss_hwnd: 1001,
            dock_side: 'right',
          },
          runStatus: idleWithPending,
          jobs: [],
          selectedJobId: '',
          platformStatus: makePlatformStatus(),
          selectorCatalog: null,
          publishedJobs: [] as BossPublishedJob[],
          publishedJobsMeta: null,
          onPublishedJobsChange: () => {},
          onSelectJobId: () => {},
          onRunStatusChange: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(hostingHtml, /data-testid="pending-receipt-card"/);
      assert.match(hostingHtml, /已发出，记为已招呼/);
      assert.match(hostingHtml, /未发出，释放名额/);
      assert.doesNotMatch(hostingHtml, /greeting_receipt_pending/i);

      // Must NOT appear inside any collapsible-card__header
      const headerMatches = hostingHtml.match(/<button[^>]*class="collapsible-card__header"[\s\S]*?<\/button>/g) ?? [];
      for (const hdr of headerMatches) {
        assert.doesNotMatch(hdr, /打招呼结果待确认|pending-receipt-card/);
      }

      // 3) Preview IPC round-trip for runPendingReceipts & resolvePendingReceipt
      const listed = await ipc.runPendingReceipts();
      assert.equal(listed.ok, true);
      assert.ok(Array.isArray(listed.pending_receipts));

      const resolvedSent = await ipc.resolvePendingReceipt('sent');
      assert.equal(resolvedSent.ok, true);
      assert.equal(resolvedSent.resolution, 'sent');
      assert.equal(resolvedSent.pending_count, 0);

      const resolvedNotSent = await ipc.resolvePendingReceipt('not_sent');
      assert.equal(resolvedNotSent.ok, true);
      assert.equal(resolvedNotSent.resolution, 'not_sent');
      assert.equal(resolvedNotSent.pending_count, 0);

      // 4) CSS guarantees zero transition: all in pending receipt card styles
      const cssText = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'styles', 'app.css'), 'utf8');
      const cardCss = cssText.slice(cssText.indexOf('.pending-receipt-card'));
      assert.doesNotMatch(cardCss, /transition\s*:\s*all/i);
    } finally {
      await vite.close();
    }
  });

  it('never prefills raw English error codes like greeting_receipt_pending into ErrorReportModal textarea', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const mod = (await vite.ssrLoadModule('/src/components/ErrorReportModal.tsx')) as {
        ErrorReportModal: typeof ErrorReportModalType;
        buildErrorReportPrefillFromToast: typeof BuildPrefillFn;
        sanitizeErrorReportPrefillMessage: typeof SanitizePrefillFn;
      };

      // 1) Toast prefill keeps visible message empty while preserving raw_error in context_json
      const toastPrefill = mod.buildErrorReportPrefillFromToast({
        text: '已尝试打招呼，请人工确认是否发出后再继续托管',
        rawDetail: 'greeting_receipt_pending',
      });
      assert.equal(toastPrefill.title, '已尝试打招呼，请人工确认是否发出后再继续托管');
      assert.equal(toastPrefill.message, '');
      assert.deepEqual(toastPrefill.context_json, { raw_error: 'greeting_receipt_pending' });

      // 2) Even if a caller passes raw English code directly in prefill.message, modal strips it from visible textarea
      const sanitized = mod.sanitizeErrorReportPrefillMessage('greeting_receipt_pending');
      assert.equal(sanitized.visibleMessage, '');
      assert.equal(sanitized.silentDetail, 'greeting_receipt_pending');

      const naturalChinese = mod.sanitizeErrorReportPrefillMessage('点击开始托管后未弹出推荐列表');
      assert.equal(naturalChinese.visibleMessage, '点击开始托管后未弹出推荐列表');

      const modalHtml = renderToStaticMarkup(
        createElement(mod.ErrorReportModal, {
          open: true,
          appVersion: '0.3.1-beta.21',
          releaseChannel: 'beta',
          prefill: {
            title: '已尝试打招呼，请人工确认是否发出后再继续托管',
            message: 'greeting_receipt_pending',
            trigger_stage: 'manual_feedback',
            error_type: 'manual_report',
            severity: 'error',
          },
          onClose: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(modalHtml, /id="err-report-message"[^>]*><\/textarea>/);
      assert.doesNotMatch(modalHtml, /greeting_receipt_pending/i);
    } finally {
      await vite.close();
    }
  });

  it('defaults all 8 SettingsTab cards to collapsed and enforces 3-stage progressive disclosure in HostingTab', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { SettingsTab } = (await vite.ssrLoadModule('/src/components/SettingsTab.tsx')) as {
        SettingsTab: typeof SettingsTabType;
      };
      const { HostingTab } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTabType;
      };

      const cfg: AppConfigResult = {
        configured: true,
        llm: {
          provider_preset: 'deepseek',
          base_url: 'https://api.deepseek.com/v1',
          model: 'deepseek-flash',
          api_key_masked: 'sk-****1234',
          api_key_set: true,
        },
        rag: {
          base_url: 'https://example.test/rag',
          username: 'hr_demo',
          api_key_masked: 'rag_****1234',
          api_key_set: true,
        },
        behavior: {
          human_mouse_trajectory: false,
          user_input_avoidance: true,
          boss_window_lost_check_enabled: true,
          auto_start_tray: false,
          check_beta_updates: true,
        },
      };

      const settingsHtml = renderToStaticMarkup(
        createElement(SettingsTab, {
          config: cfg,
          logs: [],
          platformStatus: makePlatformStatus(),
          hostInfo: {
            app_version: '0.3.1-beta.21',
            release_channel: 'beta',
            sidecar_connected: true,
            legacy_conflicts: [],
            updater_pubkey_configured: true,
          },
          updateState: null,
          errorReportsPending: 0,
          onConfigUpdated: () => {},
          onPlatformStatusUpdated: () => {},
          onUpdateStateChange: () => {},
          onErrorPendingChange: () => {},
          onOpenAuthGate: () => {},
          onRefreshPermissions: async () => makePlatformStatus(),
          onLogout: () => {},
          onOpenErrorReport: () => {},
          onNotify: () => {},
        }),
      );

      // All 7 CollapsibleCards in SettingsTab default to collapsed (data-open="false")
      for (const testId of [
        'settings-account-card',
        'settings-cloud-card',
        'settings-safety-card',
        'settings-advanced-card',
        'settings-display-queue-card',
        'settings-updater-card',
        'settings-feedback-card',
      ]) {
        assert.match(
          settingsHtml,
          new RegExp(`data-testid="${testId}"[^>]*data-open="false"`),
          `Expected ${testId} to be collapsed by default`,
        );
      }
      // 8th card (<details class="card settings-diagnostics">) is also collapsed (no open attribute)
      assert.match(settingsHtml, /<details class="card settings-diagnostics">/);
      assert.doesNotMatch(settingsHtml, /<details[^>]*settings-diagnostics[^>]*\bopen\b/);

      const baseHostingProps = {
        recordsAccount: 'acc-demo',
        bossWindow: {
          attached: true,
          mode: 'docked_drawer' as const,
          boss_visible: true,
          boss_running: true,
          boss_hwnd: 1001,
          dock_side: 'right' as const,
        },
        jobs: [],
        selectedJobId: '',
        platformStatus: makePlatformStatus(),
        selectorCatalog: null,
        publishedJobs: [] as BossPublishedJob[],
        publishedJobsMeta: null,
        onPublishedJobsChange: () => {},
        onSelectJobId: () => {},
        onRunStatusChange: () => {},
        onRefreshSelectorCatalog: async () => {},
        onMappingConfirmed: () => {},
        onOpenAuthGate: () => {},
        onNotify: () => {},
      };

      const idleRun: RunStatusResult = {
        phase: 'idle',
        active_job_id: null,
        active_job_title: null,
        target_count: 10,
        completed_count: 0,
        current_step: '待机中',
        on_secondary_display: false,
        stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
      };

      // Stage 1 (cold start): ONLY Step 1 open; Step 2, Dashboard, Outcomes all collapsed
      const stage1Html = renderToStaticMarkup(
        createElement(HostingTab, {
          ...baseHostingProps,
          runStatus: idleRun,
        }),
      );
      assert.match(stage1Html, /data-testid="step1-self-check-card"[^>]*data-open="true"/);
      assert.match(stage1Html, /data-testid="step2-job-mapping-card"[^>]*data-open="false"/);
      assert.match(stage1Html, /data-testid="workbench-dashboard-card"[^>]*data-open="false"/);
      assert.match(stage1Html, /data-testid="workbench-outcomes-card"[^>]*data-open="false"/);

      // Stage 2 (self-check all passed): ONLY Step 2 open; Step 1, Dashboard, Outcomes all collapsed
      const allPassedProgress: SelfCheckProgressEvent = {
        ok: true,
        running: false,
        checked_at: '2026-12-20T03:00:00+08:00',
        items: [
          {
            id: 'boot',
            key: 'boot',
            title: '启动自检程序',
            label: '启动自检程序',
            status: 'passed',
            detail: '已就绪',
          },
          {
            id: 'boss',
            key: 'boss',
            title: 'BOSS 客户端状态',
            label: 'BOSS 客户端状态',
            status: 'passed',
            detail: '正常',
          },
        ],
      };
      const stage2Html = renderToStaticMarkup(
        createElement(HostingTab, {
          ...baseHostingProps,
          runStatus: idleRun,
          initialSelfCheckProgress: allPassedProgress,
        }),
      );
      assert.match(stage2Html, /data-testid="step1-self-check-card"[^>]*data-open="false"/);
      assert.match(stage2Html, /data-testid="step2-job-mapping-card"[^>]*data-open="true"/);
      assert.match(stage2Html, /data-testid="workbench-dashboard-card"[^>]*data-open="false"/);
      assert.match(stage2Html, /data-testid="workbench-outcomes-card"[^>]*data-open="false"/);

      // Stage 3 (running): ONLY Step 3 (运行看板) and Step 4 (候选人判断摘要) open; Step 1 & 2 collapsed
      const stage3Html = renderToStaticMarkup(
        createElement(HostingTab, {
          ...baseHostingProps,
          runStatus: { ...idleRun, phase: 'running', current_step: '托管运行中' },
          initialSelfCheckProgress: allPassedProgress,
        }),
      );
      assert.match(stage3Html, /data-testid="step1-self-check-card"[^>]*data-open="false"/);
      assert.match(stage3Html, /data-testid="step2-job-mapping-card"[^>]*data-open="false"/);
      assert.match(stage3Html, /data-testid="workbench-dashboard-card"[^>]*data-open="true"/);
      assert.match(stage3Html, /data-testid="workbench-outcomes-card"[^>]*data-open="true"/);

      // Pending receipt card renders directly at the top before Step 1 (never buried inside a collapsed card)
      const stage1WithPendingHtml = renderToStaticMarkup(
        createElement(HostingTab, {
          ...baseHostingProps,
          runStatus: {
            ...idleRun,
            pending_receipts: [
              {
                token: 'tok-top-0233',
                day: '2026-12-20',
                opened_at: '2026-12-20T02:33:56.149968+08:00',
                opened_time: '02:33',
              },
            ],
            pending_receipt_count: 1,
          },
        }),
      );
      const pendingIdx = stage1WithPendingHtml.indexOf('data-testid="pending-receipt-card"');
      const step1Idx = stage1WithPendingHtml.indexOf('data-testid="step1-self-check-card"');
      assert.ok(pendingIdx > 0 && step1Idx > pendingIdx, 'PendingReceiptCard must render at top before Step 1');
    } finally {
      await vite.close();
    }
  });
});
