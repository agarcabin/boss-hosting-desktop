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

it('keeps job mapping locked through pause and stopping until the run ends', async () => {
  const vite = await createServer({
    server: { middlewareMode: true, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  try {
    const { HostingTab: Tab } = await vite.ssrLoadModule('/src/components/HostingTab.tsx');
    const render = (phase: 'running' | 'paused' | 'idle' | 'stopping') => {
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
    for (const html of [paused, render('stopping')]) {
      assert.match(html.match(fetchBtn)?.[1] ?? '', /\bdisabled=""/);
      assert.match(html, /终止托管后可修改/);
    }
    const idle = render('idle');
    assert.ok(idle.match(fetchBtn));
    assert.doesNotMatch(idle.match(fetchBtn)?.[1] ?? '', /\bdisabled=""/);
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

  it('checks both saved IDs against the catalog and separates expired mappings from unverified ones', async () => {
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
        catalog: null, publishedJobsMeta: null, open: true,
        publishedJobs: ['a', 'b', 'c'].map(key => ({
          key, title: '测试岗位' + key, status: 'active', status_label: '开放中',
        })),
        jobConfigs: ['a', 'b', 'c'].map((key, index) => ({
          boss_job_key: key, boss_published_title: '测试岗位' + key,
          company_id: index === 2 ? 20 : 10, cloud_job_id: index + 1,
          company_name: '保存企业' + key, cloud_job_name: '保存岗位' + key,
          auto_reply: true, auto_greet: true, greet_target: 7,
        })),
        onFetchPublishedJobs: action, onWakeBoss: action, onRefreshCatalog: action,
        onStartHosting: action, onNotify: () => {},
      };
      const company = (company_id: number, ids: number[]) => ({
        company_id, company_name: '企业' + company_id, company_code: '', city: '', status: 'active',
        jobs: ids.map(job_id => ({
          job_id, job_code: '', title: '云端岗位' + job_id, salary_structure: '', work_location: '',
          status: 'active', content_sha256: '',
          wordbook: { id: 12, code: '', title: '词库', version: 1 },
          rag_sync: { active_slices: 1, last_synced_at: null, rag_ready: true },
        })),
      });
      const render = (catalog: typeof props.catalog) => renderToStaticMarkup(createElement(Panel, { ...props, catalog }));
      const waiting = render(null);
      assert.match(waiting, /待核验/);
      assert.doesNotMatch(waiting, /映射失效/);
      const empty = render({ items: [], company_count: 0, job_count: 0 });
      assert.equal(empty.match(/映射失效/g)?.length, 3);
      // A job with a matching ID at a different company cannot silently replace the saved pair.
      const stale = render({ items: [company(10, [1, 3])], company_count: 1, job_count: 2 });
      assert.match(stale, /已映射 1\/3 · 待处理 2/);
      assert.deepEqual([...stale.matchAll(/data-job-key="(.)"/g)].map(m => m[1]), ['b', 'c', 'a']);
      assert.match(stale, /当前目录未找到该岗位，请重新配置/);
      assert.match(stale, /当前目录未找到该企业，请重新配置/);
      assert.match(stale, /保存企业c.*保存岗位c/s);
      assert.equal(stale.match(/映射失效<b>配置/g)?.length, 2);
      const pending = stale.slice(stale.indexOf('data-job-key="b"'), stale.indexOf('data-job-key="a"'));
      assert.equal(pending.match(/type="checkbox"[^>]*disabled=""/g)?.length, 6);
      assert.equal(pending.match(/title="跟进回复"/g)?.length, 2);
      assert.match(stale, /aria-label="测试岗位a 跟进"[^>]*checked=""/);
      assert.doesNotMatch(pending, /已映射|checked=""/);
      assert.match(stale, /自动招呼 <strong>1<\/strong> 岗，剩余 <strong>7<\/strong>/);
      const restored = render({ items: [company(10, [1, 2]), company(20, [3])], company_count: 2, job_count: 3 });
      assert.match(restored, /已映射 3\/3/);
      assert.doesNotMatch(restored, /映射失效|待核验/);
      assert.match(restored, /自动回复 <strong>3<\/strong> 岗/);
    } finally {
      await vite.close();
    }
  });

  it('enables greeting on a positive edit and clears it on zero, after clamping', async () => {
    const vite = await createServer({ server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true } });
    try {
      const { editedGreetingTarget } = await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx');
      for (const [value, target] of [[1, 1], [50, 50], [501, 500], [0, 0], [-1, 0], [0.5, 0]]) {
        assert.deepEqual(editedGreetingTarget(value), { greetTarget: target, autoGreet: target > 0 });
      }
    } finally {
      await vite.close();
    }
  });

  it('restores card choices only for the same user and binding, retaining live remaining counts', async () => {
    const vite = await createServer({ server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true } });
    const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    try {
      const { BossJobMappingPanel: Panel } = await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx');
      const base = 'https://demo.test';
      const saved = { jobId: 1, companyId: 10, autoReply: false, autoGreet: false, autoFollowup: true, greetTarget: 75 };
      const key = 'card-settings:mapping-v2:' + JSON.stringify([base, 1, 'tester', null, null]);
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
        getItem: (k: string) => k === key ? JSON.stringify({ 'key:card': saved }) : null,
      } });
      const render = (id = 1, jobId = 1, running = false) => renderToStaticMarkup(createElement(Panel, {
        platformStatus: { authenticated: true, base_url: base, user: {id, username: 'tester'} },
        open: true, isHostingRunning: running,
        publishedJobs: [{key:'card', title:'合成岗位', status:'active'}],
        jobConfigs: [{boss_job_key:'card', boss_published_title:'合成岗位', company_id:10,
          cloud_job_id:jobId, auto_reply:true, auto_followup:false, auto_greet:true, greet_target:68}],
        catalog: {items:[{ company_id:10, company_name:'示例', jobs:[{ job_id:jobId, title:'示例岗位',
          wordbook:{id:3}, rag_ready:true }] }]},
      }));
      const off = render();
      assert.match(off, /aria-label="合成岗位 跟进"[^>]*checked=""/);
      assert.match(off, /aria-label="合成岗位 招呼次数"[^>]*value="75"/);
      assert.match(off, /暂未启用有效任务/);
      const target = (html: string) => html.match(/<input[^>]*aria-label="合成岗位 招呼次数"[^>]*>/)?.[0] ?? '';
      assert.doesNotMatch(target(off), /disabled/);
      for (const label of ['增加', '减少']) {
        const button = off.match(new RegExp('<button[^>]*aria-label="' + label + ' 合成岗位 招呼次数"[^>]*>'))?.[0];
        assert.ok(button && !button.includes('disabled'));
      }
      const active = render(1, 1, true);
      assert.match(target(active), /disabled/);
      assert.match(active, /class="boss-map-row__edit-title"[^>]*disabled/);
      assert.match(active, /class="mapping-toggle"[^>]*disabled/);
      assert.match(active, /lucide-lock-keyhole/);
      assert.match(active, /class="boss-map-drag-handle"[^>]*disabled/);
      assert.doesNotMatch(off, /lucide-lock-keyhole/);
      for (const page of [render(2), render(1, 2), render(1, 1, true)]) {
        assert.match(page, /aria-label="合成岗位 招呼次数"[^>]*value="68"/);
        assert.doesNotMatch(page, /aria-label="合成岗位 跟进"[^>]*checked=""/);
      }
    } finally {
      if (original) Object.defineProperty(globalThis, 'localStorage', original);
      else Reflect.deleteProperty(globalThis, 'localStorage');
      await vite.close();
    }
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
      assert.match(rendered, />回复<\/span>.*>招呼<\/span>.*>招呼次数<\/label>/s);
      assert.match(rendered, /本轮剩余目标/);
      assert.doesNotMatch(rendered, /开始托管/); // Single shared button in HostingTab.
      assert.doesNotMatch(rendered, /昨日业绩|保存配置|目标次数/);
      const locked = render({ publishedJobs, mappingLocked: true });
      assert.match(locked, /终止托管后可修改/);
      for (const input of locked.match(/<input\b[^>]*>/g) ?? []) {
        assert.match(input, /\bdisabled=""/);
      }

      const ambiguous = render({
        publishedJobs: [publishedJobs[0], { ...publishedJobs[0], key: 'other' }],
      });
      assert.equal((ambiguous.match(/<span>同名岗位<\/span>/g) ?? []).length, 2);
      assert.match(ambiguous, /共 2 岗/);
      for (const other of [
        { ...publishedJobs[1], title_aliases: [publishedJobs[0].title] },
        { ...publishedJobs[0], key: 'saved', source: 'retained' },
        { ...publishedJobs[0], key: 'closed', status: 'inactive' as const },
      ]) {
        assert.doesNotMatch(render({ publishedJobs: [publishedJobs[0], other] }), /class="job-duplicate"/);
      }
      assert.doesNotMatch(render({ publishedJobs: [
        { ...publishedJobs[0], boss_job_id: 'same' }, { ...publishedJobs[0], key: 'again', boss_job_id: 'same' },
      ] }), /class="job-duplicate"/);
      assert.equal((ambiguous.match(/class="mapping-toggle"[^>]*>/g) ?? []).filter(tag => !tag.includes('disabled')).length, 2);
    } finally {
      await vite.close();
    }
  });
});
