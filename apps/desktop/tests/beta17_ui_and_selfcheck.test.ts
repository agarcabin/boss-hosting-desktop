import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { formatFriendlyError } from '../src/lib/friendlyError.ts';
import {
  advanceVisualQueue,
  createActiveVisualQueue,
  createDefaultSelfCheckSteps,
  deriveVisualSelfCheckItems,
  SELF_CHECK_BOOTSTRAP_STEP_ID,
  SELF_CHECK_BOOTSTRAP_STEP_MS,
  SELF_CHECK_STEP_ANIMATION_MS,
} from '../src/lib/selfCheckQueue.ts';
import type { HostingTab } from '../src/components/HostingTab.tsx';
import type { SettingsTab } from '../src/components/SettingsTab.tsx';
import type { BossWindowEvent, RunStatusResult, SelfCheckProgressItem } from '../src/types/ipc.ts';

const DESKTOP_ROOT = process.cwd();

describe('0.3.1-beta.17 UI consolidation, de-jargonizing, schedule placement & 1s bootstrap step', () => {
  it('Req 4: translates raw RPC timeout and transport errors into HR-friendly Chinese', () => {
    const schedTimeout = formatFriendlyError('RPC `schedule.config.save` timed out after 30s');
    assert.match(schedTimeout, /定时运行/);
    assert.doesNotMatch(schedTimeout, /RPC|timed out|schedule\.config/i);

    const switchTimeout = formatFriendlyError('RPC `run.switch_display` timed out after 30s');
    assert.match(switchTimeout, /切换副屏/);
    assert.doesNotMatch(switchTimeout, /RPC|timed out/i);

    const pipeClosed = formatFriendlyError('sidecar transport channel closed');
    assert.match(pipeClosed, /重连/);
    assert.doesNotMatch(pipeClosed, /sidecar|transport|pipe/i);
  });

  it('Req 7: starts self-check with 1.0s bootstrap_self_check (启动自检程序) before stepping remaining items', () => {
    const steps = createDefaultSelfCheckSteps();
    assert.equal(steps[0].id, SELF_CHECK_BOOTSTRAP_STEP_ID);
    assert.equal(steps[0].title, '启动自检程序');
    assert.equal(SELF_CHECK_BOOTSTRAP_STEP_MS, 1000);

    const allPassed: SelfCheckProgressItem[] = steps.map((s) => ({
      ...s,
      status: 'passed',
      detail: s.id === SELF_CHECK_BOOTSTRAP_STEP_ID ? '自检程序已就绪' : '正常',
    }));

    let q = createActiveVisualQueue(0, steps);
    // At t=500ms and t=999ms, item 0 must still be running (yellow)
    q = advanceVisualQueue(q, allPassed, 500, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.cursor, 0);
    assert.equal(deriveVisualSelfCheckItems(q)[0].status, 'running');

    q = advanceVisualQueue(q, allPassed, 999, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.cursor, 0);
    assert.equal(deriveVisualSelfCheckItems(q)[0].status, 'running');

    // At t=1000ms, item 0 turns green (passed) and item 1 starts running
    q = advanceVisualQueue(q, allPassed, 1000, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.cursor, 1);
    const view1 = deriveVisualSelfCheckItems(q);
    assert.equal(view1[0].status, 'passed');
    assert.equal(view1[0].detail, '自检程序已就绪');
    assert.equal(view1[1].status, 'running');
  });

  it('Req 1, 2, 3, 6: removes step badges, merges 运行看板, moves 定时运行 above 开始托管, cleans header & moves feedback to Settings', async () => {
    const appSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/App.tsx'), 'utf-8');
    // Top header omits 已吸附 and Bug icon
    assert.doesNotMatch(appSrc, /已吸附/);
    assert.doesNotMatch(appSrc, /<Bug\b/);

    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab: Hosting } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTab;
      };
      const { SettingsTab: Settings } = (await vite.ssrLoadModule('/src/components/SettingsTab.tsx')) as {
        SettingsTab: typeof SettingsTab;
      };

      const bossWindow: BossWindowEvent = {
        attached: true,
        hwnd: 1,
        pid: 1,
        title: 'BOSS',
        mode: 'docked_drawer',
        folded_inward: false,
        is_zoomed: true,
        is_foreground: true,
        dpi_scale: 1.5,
        boss_running: true,
        boss_visible: true,
        focus_input_mode: false,
        is_pinned: true,
        is_fullscreen_embedded: true,
        dock_side: 'right_external',
      };

      const runStatus: RunStatusResult = {
        phase: 'idle',
        active_job_id: null,
        active_job_title: '前端工程师',
        target_count: 10,
        completed_count: 0,
        current_step: '待机中',
        on_secondary_display: false,
        stats: { judged: 8, viewed: 3, greeted: 2, skipped: 5, review: 1, replied: 2, takeover: 1 },
      };

      const hostingHtml = renderToStaticMarkup(
        createElement(Hosting, {
          recordsAccount: 'acct-b17',
          bossWindow,
          runStatus,
          jobs: [],
          selectedJobId: '',
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: 'https://example.test/platform',
            base_url_masked: 'https://example.test/platform',
            token_masked: '',
            user: { id: 1, username: 'hr', role: 'recruiter' },
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
          },
          selectorCatalog: null,
          publishedJobs: [
            {
              key: 'boss-id:1',
              title: '前端工程师',
              company: '示例企业',
              city: '上海',
              salary: '15-25K',
              status: 'active',
              status_label: '开放中',
            },
          ],
          publishedJobsMeta: null,
          initialSelfCheckProgress: {
            ok: true,
            running: false,
            checked_at: '10:00:00',
            items: createDefaultSelfCheckSteps().map((s) => ({ ...s, status: 'passed', detail: '正常' })),
          },
          onToggleHudBar: async () => {},
          onPublishedJobsChange: () => {},
          onSelectJobId: () => {},
          onRunStatusChange: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );

      // Req 1: Zero 第一步 / 第二步
      assert.doesNotMatch(hostingHtml, /第一步|第二步/);

      // Req 2: Unified 运行看板, zero standalone 托管操作 card
      assert.equal(hostingHtml.indexOf('data-testid="workbench-controls-card"'), -1);
      assert.doesNotMatch(hostingHtml, />托管操作</);
      const dashIdx = hostingHtml.indexOf('data-testid="workbench-dashboard-card"');
      const dashControlsIdx = hostingHtml.indexOf('data-testid="dashboard-controls-section"');
      const outcomesIdx = hostingHtml.indexOf('data-testid="workbench-outcomes-card"');
      assert.ok(dashIdx > 0 && dashControlsIdx > dashIdx && outcomesIdx > dashControlsIdx);
      assert.match(hostingHtml, /打开悬浮看板/);

      // Req 3: 定时运行 is inside 岗位映射 card directly above 开始托管 button
      const mapIdx = hostingHtml.indexOf('data-testid="step2-job-mapping-card"');
      const schedIdx = hostingHtml.indexOf('data-testid="hosting-schedule-panel"');
      const startBtnIdx = hostingHtml.indexOf('step2-start-btn');
      assert.ok(mapIdx > 0 && schedIdx > mapIdx && startBtnIdx > schedIdx && dashIdx > startBtnIdx);

      // Req 6: Zero technical jargon in rendered HostingTab
      for (const banned of ['已吸附', '全屏内嵌固定', '虚拟副屏驱动', 'Bug', 'RPC', 'IPC', 'Sidecar', '凭据', '缓存', '句柄']) {
        assert.ok(!hostingHtml.includes(banned), `HostingTab must not contain "${banned}"`);
      }

      // Req 6: SettingsTab contains standalone 问题反馈 section with natural Chinese
      const settingsHtml = renderToStaticMarkup(
        createElement(Settings, {
          config: {
            configured: true,
            llm: { provider_preset: 'deepseek', base_url: '', model: '', api_key_masked: '', api_key_set: true },
            rag: { base_url: '', username: '', api_key_masked: '', api_key_set: true },
            behavior: {
              human_mouse_trajectory: true,
              user_input_avoidance: true,
              auto_start_tray: false,
              check_beta_updates: true,
            },
          },
          logs: [],
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: 'https://example.test/platform',
            base_url_masked: 'https://example.test/platform',
            token_masked: '',
            user: { id: 1, username: 'hr', role: 'recruiter' },
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
          },
          hostInfo: { app_version: '0.3.1-beta.17', release_channel: 'beta', sidecar_version: '0.3.1-beta.17' },
          updateState: null,
          errorReportsPending: 0,
          onConfigUpdated: () => {},
          onPlatformStatusUpdated: () => {},
          onUpdateStateChange: () => {},
          onErrorPendingChange: () => {},
          onOpenAuthGate: () => {},
          onRefreshPermissions: async () => ({
            authenticated: true,
            offline_mode: false,
            base_url: 'https://example.test/platform',
            base_url_masked: 'https://example.test/platform',
            token_masked: '',
            user: { id: 1, username: 'hr', role: 'recruiter' },
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
          }),
          onOpenErrorReport: () => {},
          onLogout: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(settingsHtml, /data-testid="settings-feedback-card"/);
      assert.match(settingsHtml, /提交异常反馈/);
      assert.doesNotMatch(settingsHtml, /Bug|提交错误报告/);
    } finally {
      await vite.close();
    }
  });
});
