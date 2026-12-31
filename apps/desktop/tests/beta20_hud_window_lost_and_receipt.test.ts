import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import type { HudBarApp as HudBarAppType } from '../src/components/HudBarApp.tsx';
import type { HostingTab as HostingTabType } from '../src/components/HostingTab.tsx';
import type { SettingsTab as SettingsTabType } from '../src/components/SettingsTab.tsx';
import { formatFriendlyError } from '../src/lib/friendlyError.ts';
import { ipc, normalizeRunStatus } from '../src/lib/ipc.ts';
import { describeInterruption, formatPauseReason, formatPhaseStep } from '../src/lib/phaseLabel.ts';
import { formatRecordReason } from '../src/lib/recordReasons.ts';
import type { AppConfigResult, PlatformStatusResult, RunStatusResult } from '../src/types/ipc.ts';

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

function makeConfig(windowLostEnabled?: boolean): AppConfigResult {
  return {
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
      ...(windowLostEnabled === undefined ? {} : { boss_window_lost_check_enabled: windowLostEnabled }),
      auto_start_tray: false,
      check_beta_updates: true,
    },
  };
}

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

describe('0.3.1-beta.20 HudBar rendering, BOSS window-lost toggle & greeting_receipt_pending i18n', () => {
  it('keeps pause and stop causes through partial display updates and clears them on resume or a new run', async () => {
    const initial = await ipc.runStatus();
    const at = '2026-12-31T09:41:30+08:00';
    const manual = normalizeRunStatus({
      run_id: 'first', phase: 'paused', pause_reason: 'manual_pause',
      hosting_interruption: { kind: 'paused', manual: true, reason: '你点击了暂停托管', at },
    }, initial);
    const displayed = normalizeRunStatus({ display_target: 'primary', display_revision: 33 }, manual);
    assert.deepEqual(describeInterruption(displayed), manual.hosting_interruption);
    assert.equal(describeInterruption(normalizeRunStatus({ phase: 'running' }, displayed)), null);
    const passive = normalizeRunStatus({ pause_reason: 'login_expired' }, displayed);
    assert.equal(describeInterruption(passive)?.reason, '登录失效');
    const unknown = normalizeRunStatus({ phase: 'paused', pause_reason: 'unmapped_legacy_code',
      active_alert: { code: 'window_lost', detail: '未找到 BOSS 工作台，请先恢复窗口' },
    }, initial);
    assert.equal(describeInterruption(unknown)?.reason, '未找到 BOSS 工作台，请先恢复窗口');
    const stopped = normalizeRunStatus({
      phase: 'idle', run_id: null,
      hosting_interruption: { kind: 'stopped', manual: false, reason: '当前定时招呼时段已结束', at },
    }, manual);
    assert.equal(stopped.pause_reason, null);
    assert.deepEqual(describeInterruption(normalizeRunStatus({ phase: 'idle' }, stopped)), stopped.hosting_interruption);
    assert.equal(describeInterruption(normalizeRunStatus({ hosting_interruption: null }, stopped)), null);
    assert.equal(describeInterruption(normalizeRunStatus({ run_id: 'next', phase: 'running' }, stopped)), null);
    assert.equal(describeInterruption(normalizeRunStatus({ run_id: 'next', phase: 'idle' }, stopped)), null);
  });

  it('shows the cause and time once in the fixed controls, including a collapsed idle dashboard and the paused HUD', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab } = await vite.ssrLoadModule('/src/components/HostingTab.tsx');
      const { HudBarApp } = await vite.ssrLoadModule('/src/components/HudBarApp.tsx');
      const initial = await ipc.runStatus();
      const at = '2026-12-31T09:41:30+08:00';
      for (const event of [
        { kind: 'paused', reason: '你点击了暂停托管', manual: true, at },
        { kind: 'paused', reason: 'BOSS 登录已失效，请重新登录', manual: false, at },
        { kind: 'stopped', reason: '当前定时招呼时段已结束', manual: false, at },
        { kind: 'stopped', reason: '你点击了终止', manual: true, at },
      ] as const) {
        const paused = event.kind === 'paused';
        const runStatus = normalizeRunStatus({
          phase: paused ? 'paused' : 'idle', hosting_interruption: event, current_step: event.reason,
        }, initial);
        const html = renderToStaticMarkup(createElement(HostingTab, {
          runStatus, platformStatus: makePlatformStatus(), bossWindow: {}, publishedJobs: [], jobs: [],
        }));
        const controls = html.slice(html.indexOf('data-testid="dashboard-controls-section"'));
        assert.match(controls, paused ? /暂停原因/ : /终止原因/);
        assert.match(controls, /<time [^>]*>\d\d:\d\d:\d\d<\/time>/);
        assert.ok(controls.includes(event.reason));
        assert.equal(html.split(event.reason).length, 2);
        if (paused) {
          const hud = renderToStaticMarkup(createElement(HudBarApp, {
            initialExpanded: true, initialRunStatus: runStatus, initialViewportHeight: 70,
          }));
          assert.ok(hud.includes(event.reason));
        } else {
          assert.match(html, /data-testid="workbench-dashboard-card" data-open="false"/);
        }
      }
    } finally {
      await vite.close();
    }
  });

  it('renders pure text-free collapsed HudBar, enforces <=24px viewport guard, and eliminates duplicate 待机中', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HudBarApp } = (await vite.ssrLoadModule('/src/components/HudBarApp.tsx')) as {
        HudBarApp: typeof HudBarAppType;
      };

      const idleRun: RunStatusResult = {
        phase: 'idle',
        active_job_id: null,
        active_job_title: null,
        target_count: 25,
        completed_count: 0,
        current_step: '待机中',
        on_secondary_display: false,
        stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0, skipped: 0, review: 0 },
      };

      // 1) Collapsed mode: pure dark hairline + status bar, ZERO text/numbers/buttons
      const collapsedHtml = renderToStaticMarkup(
        createElement(HudBarApp, {
          initialExpanded: false,
          initialRunStatus: idleRun,
          initialViewportHeight: 7,
        }),
      );
      assert.match(collapsedHtml, /data-hud-mode="collapsed"/);
      assert.match(collapsedHtml, /hud-strip__status--paused/);
      assert.doesNotMatch(collapsedHtml, /hud-capsule/);
      assert.doesNotMatch(collapsedHtml, /待机中<\/span>/);
      assert.doesNotMatch(collapsedHtml, /切回主屏/);
      assert.doesNotMatch(collapsedHtml, /<button/);

      // 2) Viewport <=24px safety fallback: even if React expanded=true lags, renders pure collapsed strip
      const shortViewportHtml = renderToStaticMarkup(
        createElement(HudBarApp, {
          initialExpanded: true,
          initialRunStatus: idleRun,
          initialViewportHeight: 16,
        }),
      );
      assert.match(shortViewportHtml, /data-hud-mode="collapsed"/);
      assert.doesNotMatch(shortViewportHtml, /hud-capsule/);
      assert.doesNotMatch(shortViewportHtml, /<button/);

      // 3) Expanded idle mode: 待机中 appears strictly once (no duplicate right-side 待机中)
      const expandedIdleHtml = renderToStaticMarkup(
        createElement(HudBarApp, {
          initialExpanded: true,
          initialRunStatus: idleRun,
          initialViewportHeight: 44,
        }),
      );
      assert.match(expandedIdleHtml, /data-hud-mode="expanded"/);
      const idleMatches = expandedIdleHtml.match(/待机中/g) ?? [];
      assert.equal(idleMatches.length, 1, `Expected 待机中 once, got ${idleMatches.length}`);
      assert.doesNotMatch(expandedIdleHtml, /hud-capsule__stage/);
      assert.match(expandedIdleHtml, /切回前台/);
      for (const [visible, hidden, want] of [
        [true, false, '后台运行'], [false, false, '切回前台'], [true, true, '切回前台'],
      ] as const) {
        const html = renderToStaticMarkup(createElement(HudBarApp, {
          initialExpanded: true, initialViewportHeight: 66, initialBossVisible: visible,
          initialRunStatus: { ...idleRun, phase: 'running', background_hidden: hidden },
        }));
        assert.ok(html.includes('<span>' + want + '</span>'));
      }
      assert.match(expandedIdleHtml, /微<\/span><strong>0<\/strong>/);
      const contacts = renderToStaticMarkup(createElement(HudBarApp, {
        initialExpanded: true, initialViewportHeight: 66,
        initialRunStatus: { ...idleRun, stats: { ...idleRun.stats, contact_exchanged: 3, exchanged: 6, review_unread: 9 } },
      }));
      assert.match(contacts, /微<\/span><strong>3<\/strong>/);
      assert.match(contacts, /hud-clear-reminders-btn/);
      assert.doesNotMatch(expandedIdleHtml, /收起悬浮/);
      const coldStart = renderToStaticMarkup(createElement(HudBarApp, {
        initialExpanded: false, initialViewportHeight: 66,
        initialRunStatus: { ...idleRun, phase: 'paused', hosting_mode: 'reply_only' },
      }));
      assert.match(coldStart, /data-hud-mode="expanded"/);
      assert.doesNotMatch(coldStart, /data-hud-mode="collapsed"/);
      assert.doesNotMatch(expandedIdleHtml, /前台运行/);
      const secondaryHtml = renderToStaticMarkup(createElement(HudBarApp, {
        initialExpanded: true, initialViewportHeight: 44,
        initialBossVisible: true, initialRunStatus: { ...idleRun, phase: 'running', on_secondary_display: true },
      }));
      assert.match(secondaryHtml, /切回前台/);
      assert.doesNotMatch(secondaryHtml, /收起悬浮/);

      // 4) CSS guarantees @media (max-height: 24px) guard, flex-nowrap/overflow-hidden, and zero transition: all
      const cssText = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'styles', 'app.css'), 'utf8');
      assert.match(cssText, /@media\s*\(max-height:\s*24px\)/);
      assert.match(cssText, /\.hud-capsule\s*\{[^}]*flex-wrap:\s*nowrap/s);
      assert.match(cssText, /\.hud-capsule\s*\{[^}]*overflow:\s*hidden/s);
      assert.match(cssText, /\.hud-status-label\s*\{[^}]*flex-shrink:\s*0/s);
      const hudSection = cssText.slice(cssText.indexOf('html.is-hud-window'), cssText.indexOf('0.0.1-beta.4'));
      assert.doesNotMatch(hudSection, /transition\s*:\s*all/i);
    } finally {
      await vite.close();
    }
  });

  it('renders BOSS 窗口丢失判断 checked by default in SettingsTab and persists toggling', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { SettingsTab } = (await vite.ssrLoadModule('/src/components/SettingsTab.tsx')) as {
        SettingsTab: typeof SettingsTabType;
      };

      const renderSettings = (cfg: AppConfigResult) =>
        renderToStaticMarkup(
          createElement(SettingsTab, {
            config: cfg,
            logs: [],
            platformStatus: makePlatformStatus(),
            hostInfo: {
              app_version: '0.3.1-beta.20',
              release_channel: 'beta',
              sidecar_connected: true,
              install_mode: 'portable',
              os: 'windows',
              arch: 'x86_64',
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

      // Default (field omitted -> defaults to checked=true)
      const defaultHtml = renderSettings(makeConfig(undefined));
      assert.match(defaultHtml, /BOSS 窗口丢失判断/);
      assert.match(
        defaultHtml,
        /开启后，检测到 BOSS 窗口关闭或不可见时会自动暂停并提醒；关闭后不再检测与提醒窗口丢失，也不会因此暂停（可用于测试后台运行）/,
      );
      assert.match(defaultHtml, /data-testid="settings-window-lost-check-input"[^>]*checked=""/);

      // Explicit false -> unchecked
      const disabledHtml = renderSettings(makeConfig(false));
      const inputMatch = disabledHtml.match(/<input[^>]*data-testid="settings-window-lost-check-input"[^>]*>/);
      assert.ok(inputMatch);
      assert.doesNotMatch(inputMatch[0], /checked/);

      // Preview IPC configSave persists false and restores true
      const savedOff = await ipc.configSave({ behavior: { boss_window_lost_check_enabled: false } });
      assert.equal(savedOff.behavior.boss_window_lost_check_enabled, false);
      const fetchedOff = await ipc.configGet();
      assert.equal(fetchedOff.behavior.boss_window_lost_check_enabled, false);
      const savedOn = await ipc.configSave({ behavior: { boss_window_lost_check_enabled: true } });
      assert.equal(savedOn.behavior.boss_window_lost_check_enabled, true);
    } finally {
      await vite.close();
    }
  });

  it('translates greeting_receipt_pending to natural Chinese everywhere with zero raw English leaks', async () => {
    for (const rendered of [
      formatPhaseStep('已暂停 (greeting_receipt_pending)'),
      formatPhaseStep('greeting_receipt_pending', 'greeting_receipt_pending'),
      formatPauseReason('greeting_receipt_pending'),
      formatFriendlyError('greeting_receipt_pending'),
      formatFriendlyError('RPC conflict: greeting_receipt_pending'),
      formatRecordReason('greeting_receipt_pending', '待确认'),
      formatRecordReason('greeting_receipt_unconfirmed', '待确认'),
      formatRecordReason('greeting_receipt_identity_unconfirmed', '待确认'),
    ]) {
      assert.match(rendered, /打招呼/);
      assert.doesNotMatch(rendered, /greeting_receipt_pending|greeting_receipt_unconfirmed/i);
    }

    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTabType;
      };
      const pausedRun = normalizeRunStatus(
        {
          phase: 'paused',
          pause_reason: 'greeting_receipt_pending',
          current_step: '已暂停 (greeting_receipt_pending)',
          active_job_id: 'job-1',
          active_job_title: '数控工',
          target_count: 10,
          completed_count: 2,
          on_secondary_display: false,
          stats: { judged: 3, viewed: 4, greeted: 2, replied: 0, takeover: 0 },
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
          bossWindow: {
            attached: true,
            mode: 'pinned_split',
            boss_visible: true,
            boss_hwnd: 1001,
            dock_side: 'right_embedded',
          },
          config: makeConfig(true),
          platformStatus: makePlatformStatus(),
          publishedJobs: [],
          publishedJobsMeta: null,
          runStatus: pausedRun,
          jobs: [],
          selectedJobId: 'job-1',
          activeAlert: null,
          logs: [],
          hudVisible: false,
          onSelectJob: () => {},
          onRunStatusChange: () => {},
          onPublishedJobsChange: () => {},
          onPlatformStatusUpdated: () => {},
          onUpdateStateChange: () => {},
          onOpenGreetingRecords: () => {},
          onOpenSettings: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(hostingHtml, /打招呼结果待确认/);
      assert.doesNotMatch(hostingHtml, /greeting_receipt_pending/i);
    } finally {
      await vite.close();
    }
  });
});
