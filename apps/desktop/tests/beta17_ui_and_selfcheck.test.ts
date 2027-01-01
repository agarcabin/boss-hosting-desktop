import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { checkPresentation, displayChecks, reminderCheck } from '../src/lib/checkPresentation.ts';
import { formatFriendlyError } from '../src/lib/friendlyError.ts';
import {
  advanceVisualQueue,
  acceptsCheckProgress,
  createActiveVisualQueue,
  createSettledVisualQueue,
  createDefaultSelfCheckSteps,
  deriveVisualSelfCheckItems,
  interruptedCheck,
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
    assert.match(formatFriendlyError('quota_job_mapping_unavailable'), /招呼次数.*岗位.*映射/);
    assert.match(formatFriendlyError('ambiguous_boss_job_title'), /同名岗位/);
    assert.match(formatFriendlyError('greeting_target_changed'), /次数/);
    assert.match(formatFriendlyError('boss_job_list_changed'), /刷新本地岗位/);
    const schedTimeout = formatFriendlyError('RPC `schedule.config.save` timed out after 30s');
    assert.match(schedTimeout, /定时运行/);
    assert.doesNotMatch(schedTimeout, /RPC|timed out|schedule\.config/i);

    const switchTimeout = formatFriendlyError('RPC `run.switch_display` timed out after 30s');
    assert.match(switchTimeout, /后台运行/);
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

      const renderHosting = (runStatus: RunStatusResult) => renderToStaticMarkup(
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

      const hostingHtml = renderHosting(runStatus);
      assert.match(hostingHtml, /隐藏 BOSS 窗口和任务栏图标/);
      assert.match(renderHosting({ ...runStatus, background_hidden: true }), /前台运行/);
      assert.match(renderHosting({ ...runStatus, background_hidden: true, on_secondary_display: true }), /召回主屏/);
      // Req 1: Zero 第一步 / 第二步
      assert.doesNotMatch(hostingHtml, /第一步|第二步/);

      // Req 2: Unified 运行看板, zero standalone 托管操作 card
      assert.equal(hostingHtml.indexOf('data-testid="workbench-controls-card"'), -1);
      assert.doesNotMatch(hostingHtml, />托管操作</);
      const dashIdx = hostingHtml.indexOf('data-testid="workbench-dashboard-card"');
      const dashControlsIdx = hostingHtml.indexOf('data-testid="dashboard-controls-section"');
      const outcomesIdx = hostingHtml.indexOf('data-testid="workbench-outcomes-card"');
      assert.ok(dashIdx > 0 && outcomesIdx > dashIdx && dashControlsIdx > outcomesIdx);
      assert.match(hostingHtml, /打开悬浮看板/);
      const idleControls = hostingHtml.slice(dashControlsIdx);
      assert.match(idleControls, /自动招呼.*剩余.*人.*自动回复.*开始托管.*终止.*后台运行.*看板数据.*强制继续.*悬浮看板/s);
      assert.doesNotMatch(idleControls, /剩余时长|剩余招呼/);
      assert.match(idleControls, /hosting-stop"[^>]*disabled/);
      for (const phase of ['running', 'paused', 'stopping'] as const) {
        const html = renderHosting({ ...runStatus, phase, run_id: 'test-run' });
        const controls = html.slice(html.indexOf('data-testid="dashboard-controls-section"'));
        assert.match(controls, /剩余招呼.*剩余时长/s);
        assert.equal(/hosting-stop"[^>]*disabled/.test(controls), phase === 'stopping');
        assert.doesNotMatch(controls, /hosting-job-summary/);
      }
      assert.equal(hostingHtml.match(/step2-start-btn/g)?.length, 1);

      // The only start button lives in the sticky controls below the configuration.
      const mapIdx = hostingHtml.indexOf('data-testid="step2-job-mapping-card"');
      const schedIdx = hostingHtml.indexOf('data-testid="hosting-schedule-panel"');
      const startBtnIdx = hostingHtml.indexOf('step2-start-btn');
      assert.ok(mapIdx > 0 && schedIdx > mapIdx && startBtnIdx > schedIdx && startBtnIdx > dashControlsIdx);

      // Diagnostic terms are intentional only in self-check subtitles.
      const generalUI = hostingHtml.replace(/<div class="selfcheck-light-row__detail[^"]*">[^<]*<\/div>/g, '');
      for (const banned of ['已吸附', '全屏内嵌固定', '虚拟副屏驱动', 'Bug', 'RPC', 'IPC', 'Sidecar', '凭据', '缓存', '句柄']) {
        assert.ok(!generalUI.includes(banned), `HostingTab must not contain "${banned}"`);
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


it('shows a verified WeCom chat only when notification status is available', () => {
  const ready = {enabled: true, online: true, bound: true, reachable: true};
  assert.equal(reminderCheck(ready)?.status, 'passed');
  assert.equal(reminderCheck({...ready, last_failed:true})?.status, 'passed');
  assert.equal(reminderCheck({...ready, enabled:false}), null);
  assert.equal(reminderCheck(null), null);
  for (const key of ['bound', 'online', 'reachable']) {
    assert.equal(reminderCheck({...ready, [key]:false})?.status, 'failed');
  }
});

it('keeps the instructions for failures, optional displays and dynamic job counts', () => {
  const steps = createDefaultSelfCheckSteps();
  const check = (id: string, detail: string, status: 'passed'|'failed' = 'passed') =>
    checkPresentation({...steps.find(step => step.id === id)!, detail, status});
  assert.equal(check('boss_login','请登录','failed').detail,'请登录');
  assert.match(check('secondary_display','暂未安装虚拟副屏').detail,/暂未安装/);
  assert.match(check('secondary_display','副屏环境正常（2 块屏幕）').detail,/准备就绪.*2/);
  assert.equal(check('boss_published_jobs','已读取 6 个岗位').detail,'已读取 6 个岗位');
  assert.match(check('boss_proc','').detail,/Electron/);
  assert.doesNotMatch(check('boss_proc','').title,/Electron/);
});

it('shows measured diagnostics and preserves live status in the compact self-check', () => {
  const steps = createDefaultSelfCheckSteps();
  const detail = (id: string, text: string, status: 'passed'|'running' = 'passed') =>
    checkPresentation({...steps.find(step => step.id === id)!, detail: text, status}).detail;
  assert.doesNotMatch(detail('bootstrap_self_check', '自检程序已就绪'), /握手成功/);
  assert.match(detail('bootstrap_self_check', '托管内核已连接，JSON-RPC 2.0 握手成功'), /JSON-RPC 2.0/);
  assert.equal(detail('boss_proc', '已识别 Electron 主窗口，进程 PID 4040'), '已识别 Electron 主窗口，进程 PID 4040');
  assert.doesNotMatch(detail('boss_proc', '正常'), /PID/);
  assert.doesNotMatch(detail('screenshot', '正常'), /PrintWindow|×/);
  assert.equal(detail('screenshot', 'PrintWindow 已捕获有效帧，1680 × 900'), 'PrintWindow 已捕获有效帧，1680 × 900');
  assert.equal(detail('boss_login', '正常'), '登录会话有效，已识别 BOSS 工作台');
  assert.equal(detail('config', '已挂载 Ds API 以及云端 RAG 授权'), '已挂载 Ds API 以及云端 RAG 授权');
  assert.equal(detail('config', '已加载云端知识库授权'), '已加载云端知识库授权');
  assert.match(detail('uia3', '正在检查页面内容读取...', 'running'), /UIA3/);
  assert.equal(detail('boss_proc', '等待 BOSS 登录，登录后将自动继续…', 'running'), '等待 BOSS 登录，登录后将自动继续…');
  assert.equal(detail('boss_published_jobs', '正在同步昨日及历史业绩…', 'running'), '正在同步昨日及历史业绩…');
});

it('keeps an early reminder gray until smart services have been checked and never serializes the RPCs', () => {
  const steps = createDefaultSelfCheckSteps();
  const before = steps.map(x => x.id);
  const status = reminderCheck({enabled:false,job_switch_enabled:true,bound:true,online:true,reachable:true});
  for (const pending of [true,false]) {
    const items = displayChecks(steps,status,pending);
    const index = items.findIndex(item => item.title === '智能服务');
    assert.ok(index > 0);
    assert.equal(items[index + 1].id,'xiaoba');
    assert.equal(items[index + 1].title, '小八提醒');
    assert.equal(items[index + 1].status,'pending');
    assert.equal(items[index + 1].detail, '等待检查');
    const running = steps.map((step, i) => i <= index ?
      {...step, status: i === index ? 'running' as const : 'passed' as const} : step);
    assert.equal(displayChecks(running,status,pending)[index + 1].status, 'pending');
    const checked = steps.map((step, i) => i <= index ? {...step, status: 'passed' as const} : step);
    const shown = displayChecks(checked,status,pending);
    assert.equal(shown[index + 1].status,pending ? 'running' : 'passed');
    assert.equal(shown[index + 2].status,'pending');
    const failed = reminderCheck({enabled:true,bound:true,online:false,reachable:false});
    assert.equal(displayChecks(checked, failed, false)[index + 1].status, 'failed');
    assert.equal(displayChecks(steps, failed, false)[index + 1].status, 'pending');
    assert.equal(items[index + 2].id,'cloud_jobs');
    assert.deepEqual(items.filter(it => it.id !== 'xiaoba').map(x => x.id),before);
  }
  assert.deepEqual(displayChecks(steps,null,false).map(x => x.id),before);
});

it('applies the newest snapshot instantly, holds a slow monthly read, rejects late polls and prior runs', () => {
  const items = createDefaultSelfCheckSteps().map(x => ({...x,
    status: x.id === 'monthly_data' ? 'running' as const : 'passed' as const}));
  const slow = {check_id:'this', sequence:12, running:true, checked_at:'', ok:null, items};
  const end = {...slow, sequence:15, running:false, ok:true,
    items: items.map(x => ({...x,status:'passed' as const}))};
  assert.equal(acceptsCheckProgress('this', slow, {...slow,sequence:11}),false);
  assert.equal(acceptsCheckProgress('this', slow, {...end,check_id:'old'}),false);
  assert.equal(acceptsCheckProgress('this', slow, end),true);
  assert.equal(acceptsCheckProgress('this', end, {...slow,sequence:16}),false);
  assert.equal(acceptsCheckProgress(null, end, slow),false);
  assert.equal(deriveVisualSelfCheckItems(createSettledVisualQueue(slow.items)).at(-1)?.status,'running');
  assert.equal(createSettledVisualQueue(end.items).visualAllPassed,true);
  const monthly = end.items.find(item => item.id === 'monthly_data')!;
  assert.equal(createSettledVisualQueue([{...monthly,monthly_outcome:'cached'}]).visualAllPassed,true);
  assert.equal(createSettledVisualQueue([{...monthly,monthly_outcome:'partial'}]).visualAllPassed,false);
  assert.equal(createSettledVisualQueue([{...monthly,scope_unverified:true}]).visualAllPassed,false);
  const stopped = interruptedCheck(slow);
  assert.equal(stopped.running,false);
  assert.equal(stopped.restart_wait,null);
  assert.equal(stopped.items.at(-1)?.status,'failed');
  assert.equal(createSettledVisualQueue(stopped.items).visualAllPassed,false);
});
