import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { formatPhaseStep, formatPauseReason } from '../src/lib/phaseLabel.ts';
import { createDefaultSelfCheckSteps } from '../src/lib/selfCheckQueue.ts';
import {
  WINDOW_LOST_NOTIFY_DETAIL,
  WINDOW_LOST_NOTIFY_TITLE,
  WindowLostNotificationTracker,
} from '../src/lib/windowLostNotify.ts';
import { normalizeRunStatus } from '../src/lib/ipc.ts';
import type { AnomalyAlertBanner } from '../src/components/AnomalyAlertBanner.tsx';
import type { CollapsibleCard } from '../src/components/CollapsibleCard.tsx';
import type { GreetingTab } from '../src/components/GreetingTab.tsx';
import type { HostingTab } from '../src/components/HostingTab.tsx';
import type { PlatformAuthGate } from '../src/components/PlatformAuthGate.tsx';
import type { ReplyTab } from '../src/components/ReplyTab.tsx';
import type { SettingsTab } from '../src/components/SettingsTab.tsx';
import type { ActiveAlert, RunStatusResult } from '../src/types/ipc.ts';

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

describe('0.3.1-beta.15 UI polish, window_lost notifications, minimalist headers & dashboard metrics', () => {
  it('Req 1: strips DPAPI, DPI, UIA3, PrintWindow, RAG, and raw snake_case pause codes from user-facing UI', async () => {
    // Phase / pause reason pure Chinese mapping
    assert.equal(formatPhaseStep('已暂停 (window_lost)'), '已暂停 · 窗口失联');
    assert.equal(formatPhaseStep('已暂停（window_lost）'), '已暂停 · 窗口失联');
    assert.equal(
      formatPhaseStep('已暂停 (overlay_stuck_same_candidate)'),
      '已暂停 · 上一张简历未关闭',
    );
    assert.equal(
      formatPhaseStep('已暂停 (foreground_input_deferred)'),
      '已暂停 · 前台操作避让',
    );
    assert.equal(formatPauseReason('captcha_required'), '已暂停 · 需完成人机验证');
    assert.equal(formatPhaseStep('已暂停 (unknown_internal_code)'), '已暂停');
    assert.doesNotMatch(formatPhaseStep('已暂停 (window_lost)'), /window_lost/i);

    // Self-check default step labels have no technical jargon
    const steps = createDefaultSelfCheckSteps();
    const joinedLabels = steps.map((s) => `${s.title} ${s.label} ${s.detail}`).join('\n');
    assert.match(joinedLabels, /启动自检程序/);
    assert.match(joinedLabels, /页面内容读取/);
    assert.match(joinedLabels, /简历画面读取/);
    assert.match(joinedLabels, /云端服务状态/);
    assert.doesNotMatch(joinedLabels, /Win32|UIA3|PrintWindow|RAG|DPAPI|Parsec/i);

    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { PlatformAuthGate: Gate } = (await vite.ssrLoadModule(
        '/src/components/PlatformAuthGate.tsx',
      )) as { PlatformAuthGate: typeof PlatformAuthGate };

      const authHtml = renderToStaticMarkup(
        createElement(Gate, {
          standalone: true,
          status: {
            authenticated: false,
            offline_mode: false,
            base_url: 'https://example.test/platform',
            base_url_masked: 'https://example.test/platform',
            token_masked: '',
            user: null,
            ai_profile: null,
            cloud_ai_ready: false,
            active_mapping: null,
            pending_queue_size: 0,
            login_prefs: {
              remember_password: true,
              auto_launch_boss: true,
              saved_username: 'hr_demo',
              has_saved_password: true,
            },
          },
          onAuthenticated: async () => {},
          onEnterOffline: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(authHtml, /已加密记住/);
      assert.doesNotMatch(authHtml, /DPAPI/i);
      // Standalone login window keeps BrandCloudIcon
      assert.match(authHtml, /auth-titlebar__mark-svg/);
    } finally {
      await vite.close();
    }
  });

  it('Req 2: deduplicates window_lost system notifications per outage, re-arms on recovery, and adapts alert banner copy', async () => {
    const tracker = new WindowLostNotificationTracker();
    const lostAlert: ActiveAlert = {
      severity: 'critical',
      code: 'window_lost',
      title: 'BOSS 客户端窗口已关闭或失联，已自动暂停托管',
      detail: '未检测到 BOSS 客户端运行，窗口可能已关闭，请打开后继续。',
      requires_manual_resume: true,
      play_sound: true,
      send_toast: true,
      boss_on_secondary_display: false,
      detected_at: '2026-12-19T10:00:00Z',
    };

    // First entry triggers notification once
    const r1 = tracker.observe(lostAlert);
    assert.ok(r1.notify);
    assert.equal(r1.notify.code, 'window_lost');
    assert.equal(r1.notify.title, WINDOW_LOST_NOTIFY_TITLE);
    assert.equal(r1.cleared, false);

    // Repeated poll in same outage is deduplicated
    const r2 = tracker.observe({ ...lostAlert, detected_at: '2026-12-19T10:00:05Z' });
    assert.equal(r2.notify, null);
    assert.equal(r2.cleared, false);

    // Recovery clears episode
    const r3 = tracker.observe(null);
    assert.equal(r3.notify, null);
    assert.equal(r3.cleared, true);

    // Subsequent outage triggers notification again
    const r4 = tracker.observe({
      ...lostAlert,
      detail: '未检测到 boss-zhipin.exe 进程',
      detected_at: '2026-12-19T10:05:00Z',
    });
    assert.ok(r4.notify);
    assert.equal(r4.notify.detail, WINDOW_LOST_NOTIFY_DETAIL);

    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { AnomalyAlertBanner: Banner } = (await vite.ssrLoadModule(
        '/src/components/AnomalyAlertBanner.tsx',
      )) as { AnomalyAlertBanner: typeof AnomalyAlertBanner };

      const lostHtml = renderToStaticMarkup(
        createElement(Banner, {
          alert: lostAlert,
          busyAction: null,
          resumeRejectedMessage: null,
          onRecallBoss: () => {},
          onResumeHosting: () => {},
          onAcknowledge: () => {},
          onReportIssue: () => {},
        }),
      );
      assert.match(lostHtml, /一键召回 BOSS 到主屏/);
      assert.match(lostHtml, />继续托管</);
      assert.match(lostHtml, /提交问题反馈/);
      assert.doesNotMatch(lostHtml, /绝不自动绕过验证/);
      assert.doesNotMatch(lostHtml, /我已完成验证/);

      // Captcha alert retains zero-bypass compliance copy
      const captchaHtml = renderToStaticMarkup(
        createElement(Banner, {
          alert: {
            ...lostAlert,
            code: 'human_verification_required',
            title: '检测到人机验证，已自动暂停托管',
          },
          busyAction: null,
          resumeRejectedMessage: null,
          onRecallBoss: () => {},
          onResumeHosting: () => {},
          onAcknowledge: () => {},
        }),
      );
      assert.match(captchaHtml, /绝不自动绕过验证/);
      assert.match(captchaHtml, /我已完成验证，继续托管/);
    } finally {
      await vite.close();
    }
  });

  it('Req 3: main sidebar top header omits BrandCloudIcon and displays only status dot + title', () => {
    const appSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/App.tsx'), 'utf-8');
    const headerStart = appSrc.indexOf('<header className="drawer-header">');
    const headerEnd = appSrc.indexOf('</header>', headerStart);
    assert.ok(headerStart > 0 && headerEnd > headerStart);
    const headerSlice = appSrc.slice(headerStart, headerEnd);
    assert.doesNotMatch(headerSlice, /BrandCloudIcon/);
    assert.match(headerSlice, /brand-dot brand-dot--\$\{healthLevel\}/);
    assert.match(headerSlice, /招呼托管/);
  });

  it('keeps the dock at the bottom through the retained tab wrapper and scopes toast clearance to hosting', () => {
    const app = readFileSync(resolve(DESKTOP_ROOT, 'src/App.tsx'), 'utf8');
    const css = readFileSync(resolve(DESKTOP_ROOT, 'src/styles/app.css'), 'utf8');
    assert.match(app, /<main className="drawer-body" data-active-tab=\{activeTab\}/);
    // display:contents still creates a DOM parent, so a direct-child selector cannot match.
    assert.match(css, /\.drawer-body\[data-active-tab="hosting"\]\s+\.hosting-flow-stack\s*\{[^}]*flex:\s*1 0 auto/);
    const dock = css.match(/\.hosting-actions\s*\{([^}]*)\}/)?.[1] ?? '';
    assert.match(dock, /position:\s*sticky/);
    assert.match(dock, /bottom:\s*0;/);
    assert.match(dock, /margin:\s*auto /);
    assert.match(css, /\[data-active-tab="hosting"\]\s*~\s*\.toast\s*\{[^}]*--hosting-actions-height/);
    assert.doesNotMatch(css, /\.drawer-body:has\(\.hosting-actions\)\s*~\s*\.toast/);
  });

  it('Req 4 + Req 5: all CollapsibleCard headers stay minimalist across tabs while dashboard clarifies 列表判断 / 消耗查看次数', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { CollapsibleCard: Card } = (await vite.ssrLoadModule(
        '/src/components/CollapsibleCard.tsx',
      )) as { CollapsibleCard: typeof CollapsibleCard };
      const { HostingTab: Host } = (await vite.ssrLoadModule(
        '/src/components/HostingTab.tsx',
      )) as { HostingTab: typeof HostingTab };
      const { GreetingTab: Greet } = (await vite.ssrLoadModule(
        '/src/components/GreetingTab.tsx',
      )) as { GreetingTab: typeof GreetingTab };
      const { ReplyTab: Reply } = (await vite.ssrLoadModule(
        '/src/components/ReplyTab.tsx',
      )) as { ReplyTab: typeof ReplyTab };
      const { SettingsTab: Settings } = (await vite.ssrLoadModule(
        '/src/components/SettingsTab.tsx',
      )) as { SettingsTab: typeof SettingsTab };

      // 1) CollapsibleCard places summary/actions inside body, NEVER inside header
      const cardHtml = renderToStaticMarkup(
        createElement(
          Card,
          {
            title: '测试标题',
            summary: '摘要胶囊',
            headerActions: createElement('button', { type: 'button' }, '工具按钮'),
            open: true,
          },
          createElement('div', null, '正文'),
        ),
      );
      const [singleHeader] = extractCollapsibleHeaders(cardHtml);
      assert.ok(singleHeader);
      assert.doesNotMatch(singleHeader, /collapsible-card__summary/);
      assert.doesNotMatch(singleHeader, /collapsible-card__actions/);
      assert.doesNotMatch(singleHeader, /摘要胶囊|工具按钮/);
      assert.match(cardHtml, /collapsible-card__body[\s\S]*摘要胶囊[\s\S]*工具按钮/);

      const runStatus: RunStatusResult = normalizeRunStatus(
        {
          phase: 'paused',
          pause_reason: 'window_lost',
          current_step: '已暂停 (window_lost)',
          stats: {
            judged: 9,
            list_judged: 9,
            viewed: 3,
            resume_views: 3,
            greeted: 2,
            skipped: 6,
            review: 1,
            replied: 1,
            takeover: 1,
            pending_takeover: 0,
          },
          metrics_by_scope: {
            session: {
              judged: 9,
              list_judged: 9,
              viewed: 3,
              resume_views: 3,
              greeted: 2,
              skipped: 6,
              review: 1,
              replied: 1,
              pending_takeover: 0,
            },
            today: {
              judged: 15,
              viewed: 5,
              greeted: 4,
              skipped: 10,
              review: 1,
              replied: 2,
              pending_takeover: 0,
            },
            total: {
              judged: 50,
              viewed: 18,
              greeted: 12,
              skipped: 35,
              review: 3,
              replied: 8,
              pending_takeover: 0,
            },
          },
        },
        {
          phase: 'idle',
          active_job_id: null,
          active_job_title: null,
          target_count: 25,
          completed_count: 0,
          current_step: '待机中',
          on_secondary_display: false,
          stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
        },
      );
      assert.equal(runStatus.stats.judged, 9);
      assert.equal(runStatus.stats.viewed, 3);

      const platformStatus: ComponentProps<typeof HostingTab>['platformStatus'] = {
        authenticated: true,
        offline_mode: false,
        base_url: 'https://example.test/platform',
        base_url_masked: 'https://example.test/platform',
        token_masked: 'tok****',
        user: {
          id: 1,
          username: 'hr_demo',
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
      };

      const hostingHtml = renderToStaticMarkup(
        createElement(Host, {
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
            dpi_scale: 1.75,
            boss_running: true,
            boss_visible: true,
            focus_input_mode: false,
            is_fullscreen_embedded: true,
          },
          runStatus,
          jobs: [],
          selectedJobId: '',
          platformStatus,
          selectorCatalog: null,
          publishedJobs: [
            {
              key: 'boss-id:1',
              boss_job_key: 'boss-id:1',
              title: '电子工程师',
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
        }),
      );

      // Dock status omits DPI annotation; current_step renders clean Chinese without window_lost
      assert.doesNotMatch(hostingHtml, /跟随 BOSS 窗口 · 已固定/);
      assert.doesNotMatch(hostingHtml, /DPI\s*175%/i);
      assert.match(hostingHtml, /data-phase="paused"[^>]*>[\s\S]*?已暂停<\/span>/);
      assert.match(hostingHtml, /class="dashboard-detail">窗口失联<\/p>/);
      const controlsIdx = hostingHtml.indexOf('data-testid="dashboard-controls-section"');
      assert.match(hostingHtml.slice(0, controlsIdx), /class="dashboard-elapsed"[^>]*>[\s\S]*已使用时长/);
      assert.match(hostingHtml.slice(controlsIdx), /剩余招呼[\s\S]*剩余时长/);
      assert.doesNotMatch(hostingHtml.slice(controlsIdx), /已使用/);
      assert.doesNotMatch(hostingHtml, /已暂停\s*\(window_lost\)/);

      // Dashboard clearly renders 列表判断 9 次 and 消耗查看次数 3 次, with NO ambiguous bare 已判断 / 已查看
      assert.match(hostingHtml, /列表判断/);
      assert.match(hostingHtml, /data-metric="judged">9</);
      assert.match(hostingHtml, /消耗查看次数/);
      assert.match(hostingHtml, /data-metric="viewed">3</);
      assert.doesNotMatch(hostingHtml, />已判断</);
      assert.doesNotMatch(hostingHtml, />已查看</);

      // Every CollapsibleCard header across Hosting, Greeting, Reply, Settings has zero pills/buttons/switches
      const greetingHtml = renderToStaticMarkup(
        createElement(Greet, {
          recordsAccount: '',
          initialSubTab: 'records',
          runStatus,
          jobs: [],
          selectedJobId: '',
          platformStatus,
          selectorCatalog: null,
          onSelectJobId: () => {},
          onJobUpdated: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      const replyHtml = renderToStaticMarkup(
        createElement(Reply, {
          recordsAccount: '',
          replyQueue: {
            pending_count: 0,
            silence_remaining_sec: 0,
            silence_total_sec: 30,
            active_candidate_label: null,
          },
          initialSubTab: 'settings',
          onNotify: () => {},
        }),
      );
      const settingsHtml = renderToStaticMarkup(
        createElement(Settings, {
          config: {
            configured: true,
            llm: {
              provider_preset: 'deepseek',
              base_url: 'https://api.deepseek.com/v1',
              model: 'deepseek-flash',
              api_key_masked: '',
              api_key_set: false,
            },
            rag: { base_url: '', username: '', api_key_masked: '', api_key_set: false },
            behavior: {
              human_mouse_trajectory: true,
              user_input_avoidance: true,
              auto_start_tray: false,
              check_beta_updates: false,
            },
          },
          logs: [],
          platformStatus,
          hostInfo: {
            app_version: '0.3.1-beta.15',
            release_channel: 'beta',
            sidecar_connected: true,
            legacy_conflicts: [],
            updater_pubkey_configured: false,
          },
          updateState: null,
          errorReportsPending: 0,
          onConfigUpdated: () => {},
          onPlatformStatusUpdated: () => {},
          onUpdateStateChange: () => {},
          onErrorPendingChange: () => {},
          onOpenAuthGate: () => {},
          onRefreshPermissions: async () => platformStatus,
          onLogout: () => {},
          onOpenErrorReport: () => {},
          onNotify: () => {},
        }),
      );

      for (const [label, html] of [
        ['HostingTab', hostingHtml],
        ['GreetingTab', greetingHtml],
        ['ReplyTab', replyHtml],
        ['SettingsTab', settingsHtml],
      ] as const) {
        const headers = extractCollapsibleHeaders(html);
        assert.ok(headers.length > 0, `${label} should render collapsible headers`);
        for (const h of headers) {
          if (label === 'HostingTab' && h.includes('step2-mapping-summary-pill')) {
            assert.match(h, /岗位映射/);
          } else assert.doesNotMatch(h, /collapsible-card__summary/, `${label} header must not contain summary pill`);
          assert.doesNotMatch(h, /collapsible-card__actions/, `${label} header must not contain action buttons`);
          assert.doesNotMatch(h, /dashboard-scope-switch/, `${label} header must not contain scope switch`);
          // Only one button (the collapse trigger itself) is allowed inside header
          const btnCount = (h.match(/<button\b/g) || []).length;
          assert.equal(btnCount, 1, `${label} header must contain only the collapse trigger button`);
        }
      }

      // Moved interactive controls remain rendered inside card bodies
      assert.match(hostingHtml, /刷新本地岗位/);
      assert.match(hostingHtml, /刷新云端岗位/);
      assert.match(hostingHtml, />本次<\/button>/);
      assert.match(hostingHtml, />今日<\/button>/);
      assert.match(hostingHtml, />累计<\/button>/);
      assert.match(greetingHtml, /复制摘要/);
      assert.match(settingsHtml, /打开网页平台/);
      assert.doesNotMatch(settingsHtml, /Parsec VDD|DPAPI|云端 RAG 知识库/);
    } finally {
      await vite.close();
    }
  });
});
