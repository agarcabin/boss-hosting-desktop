import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { ipc } from '../src/lib/ipc.ts';
import type { BossJobMappingPanel } from '../src/components/BossJobMappingPanel.tsx';
import type { HostingTab } from '../src/components/HostingTab.tsx';

it('disables BOSS self-check and job fetching during hosting and re-enables both after pause', async () => {
  const vite = await createServer({
    server: { middlewareMode: true, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  try {
    const { HostingTab: Tab } = await vite.ssrLoadModule('/src/components/HostingTab.tsx');
    const render = (phase: 'running' | 'paused') => {
      const props: ComponentProps<typeof HostingTab> = {
        recordsAccount: '',
        bossWindow: {
          attached: true, hwnd: 0, pid: 0, title: '', mode: 'docked_drawer',
          folded_inward: false, is_zoomed: false, is_foreground: false, dpi_scale: 1,
          boss_running: true, boss_visible: true, focus_input_mode: false,
        },
        runStatus: {
          phase, active_job_id: null, active_job_title: null, current_step: '',
          target_count: 0, completed_count: 0, on_secondary_display: false,
          stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
        },
        jobs: [], selectedJobId: '', selectorCatalog: null,
        platformStatus: {
          authenticated: true, offline_mode: false, base_url: '', base_url_masked: '',
          token_masked: '', user: null, ai_profile: null, cloud_ai_ready: false,
          active_mapping: null, pending_queue_size: 0,
        },
        publishedJobs: [], publishedJobsMeta: null,
        onPublishedJobsChange: () => {}, onSelectJobId: () => {}, onRunStatusChange: () => {},
        onRefreshSelectorCatalog: async () => {}, onMappingConfirmed: () => {},
        onOpenAuthGate: () => {}, onNotify: () => {},
      };
      return renderToStaticMarkup(createElement(Tab, props));
    };
    const running = render('running');
    const paused = render('paused');
    // When running/paused, Step 1 & Step 2 are collapsed by default; verify Step 1/2 triggers & boss navigation lock
    assert.match(running, /data-testid="step1-self-check-card"[^>]*data-open="false"/);
    assert.match(running, /data-testid="step2-job-mapping-card"[^>]*data-open="false"/);
    assert.match(paused, /data-testid="step1-self-check-card"[^>]*data-open="false"/);
    assert.match(running, /刷新本地岗位/);
    const fetchBtn = /<button([^>]*)>(?:(?!<\/button>)[\s\S])*刷新本地岗位<\/button>/;
    assert.match(running.match(fetchBtn)?.[1] ?? '', /\bdisabled=""/);
    assert.doesNotMatch(running.match(fetchBtn)?.[0] ?? '', /\bspin\b/);
    assert.ok(paused.match(fetchBtn), '刷新本地岗位');
    assert.doesNotMatch(paused.match(fetchBtn)?.[1] ?? '', /\bdisabled=""/);
    assert.doesNotMatch(running, /正在读取 BOSS 岗位/);
  } finally {
    await vite.close();
  }
});

describe('per-job daily greeting quota contracts', () => {
  it('mounts GreetingQuotaField and starts the desktop run in daily-quota mode', () => {
    const hostingSrc = readFileSync(resolve(process.cwd(), 'src/components/HostingTab.tsx'), 'utf-8');
    assert.ok(hostingSrc.includes('<GreetingQuotaField'), 'HostingTab must mount the per-job quota field');
    assert.ok(
      hostingSrc.includes('ipc.runStart(undefined, undefined,') || hostingSrc.includes('ipc.runStart(jobId, undefined,'),
      'HostingTab must start the loop without a legacy single-run target_count',
    );
    assert.ok(
      hostingSrc.includes('当前岗位或轮转岗位均无剩余招呼额度'),
      'Zero remaining quota must be surfaced instead of claiming the run started',
    );

    const fieldSrc = readFileSync(resolve(process.cwd(), 'src/components/GreetingQuotaField.tsx'), 'utf-8');
    assert.ok(fieldSrc.includes('今日剩余 {quota.remaining} 人 · 已完成 {quota.completed} 人'));
    assert.ok(fieldSrc.includes('String(quota.target)'));
    assert.ok(!fieldSrc.includes('修改总目标'));
    assert.ok(fieldSrc.includes("event.key === 'Enter' && validTarget"));
    assert.ok(fieldSrc.includes('目标达到或低于已完成人数时，本岗位停止发起新的招呼'));
    assert.ok(fieldSrc.includes('ipc.resolveGreetingReceipt'));
    assert.ok(fieldSrc.includes('useId()'));
    const mappingSrc = readFileSync(resolve(process.cwd(), 'src/components/BossJobMappingPanel.tsx'), 'utf-8');
    assert.ok(mappingSrc.includes('自动回复'));
    assert.ok(mappingSrc.includes('自动招呼'));
    assert.ok(mappingSrc.includes('剩余目标'));
  });

  it('wires the greeting quota RPCs and exposes the read-only preview shape', async () => {
    const ipcSrc = readFileSync(resolve(process.cwd(), 'src/lib/ipc.ts'), 'utf-8');
    for (const method of ['run.greeting_quota', 'run.set_greeting_quota', 'run.resolve_greeting_receipt']) {
      assert.ok(ipcSrc.includes(`'${method}'`), `ipc.ts must call ${method}`);
    }
    assert.ok(ipcSrc.includes('daily_quota: true'), 'RPC start payloads must opt into daily quotas');

    const typesSrc = readFileSync(resolve(process.cwd(), 'src/types/ipc.ts'), 'utf-8');
    assert.ok(typesSrc.includes('export interface GreetingQuota'));

    const preview = await ipc.greetingQuota('local:demo', '');
    assert.deepEqual(
      { target: preview.target, completed: preview.completed, remaining: preview.remaining, pending: preview.pending },
      { target: 0, completed: 0, remaining: 0, pending: null },
    );
  });

  it('renders Step 2 open jobs with independent auto-reply/auto-greet checkboxes and target stepper without yesterday 8 metrics', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { BossJobMappingPanel: Panel } = await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx');
      const action = async () => {};
      const props: ComponentProps<typeof BossJobMappingPanel> = {
        platformStatus: {
          authenticated: true, offline_mode: false, base_url: '', base_url_masked: '',
          token_masked: '', user: null, ai_profile: null, cloud_ai_ready: false,
          active_mapping: null, pending_queue_size: 0,
        },
        catalog: null, publishedJobs: [], publishedJobsMeta: null, open: true,
        onFetchPublishedJobs: action, onWakeBoss: action,
        onRefreshCatalog: action, onStartHosting: async () => {}, onNotify: () => {},
      };
      const render = (patch: Partial<typeof props>) => renderToStaticMarkup(createElement(Panel, { ...props, ...patch }));
      assert.match(render({}), /请先完成「一键自检」/);
      const loading = render({ publishedJobsLoading: true });
      assert.match(loading, /正在读取 BOSS 岗位/);

      const publishedJobs: typeof props.publishedJobs = [
        { key: 'a', title: '测试岗位甲', status: 'active', status_label: '开放中' },
        { key: 'b', title: '测试岗位乙', title_aliases: ['旧测试岗位乙'], status: 'active', status_label: '开放中' },
      ];
      const rendered = render({ publishedJobs });
      assert.match(rendered, /自动回复/);
      assert.match(rendered, /自动招呼/);
      assert.match(rendered, /剩余目标/);
      assert.doesNotMatch(rendered, /开始托管/); // Single shared button in HostingTab.
      assert.doesNotMatch(rendered, /昨日业绩/);

      const ambiguous = render({
        publishedJobs: [publishedJobs[0], { ...publishedJobs[0], key: 'other' }],
      });
      assert.match(ambiguous, /同名岗位需人工核对/);
    } finally {
      await vite.close();
    }
  });
});
