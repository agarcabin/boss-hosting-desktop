import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { ipc } from '../src/lib/ipc.ts';
import type { BossJobMappingPanel } from '../src/components/BossJobMappingPanel.tsx';

describe('per-job daily greeting quota contracts', () => {
  it('mounts GreetingQuotaField and starts the desktop run in daily-quota mode', () => {
    const hostingSrc = readFileSync(resolve(process.cwd(), 'src/components/HostingTab.tsx'), 'utf-8');
    assert.ok(hostingSrc.includes('<GreetingQuotaField'), 'HostingTab must mount the per-job quota field');
    assert.ok(
      hostingSrc.includes('ipc.runStart(jobId, undefined,'),
      'HostingTab must start the loop without a legacy single-run target_count',
    );
    assert.ok(
      hostingSrc.includes("当前岗位或轮转岗位均无剩余招呼额度"),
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
    assert.ok(mappingSrc.includes('jobId={`cloud:${savedRecord.job_id}`}'));
    assert.ok(mappingSrc.includes('jobTitle={savedRecord.boss_published_title}'));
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

  it('renders mapped job quotas and all eight yesterday metrics, preserving zero and missing', async () => {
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
        catalog: null, publishedJobs: [], publishedJobsMeta: null, performanceSync: null,
        onFetchPublishedJobs: action, onSyncPerformance: action, onWakeBoss: action,
        onRefreshCatalog: action, onMappingConfirmed: () => {}, onNotify: () => {},
      };
      const render = (patch: Partial<typeof props>) => renderToStaticMarkup(createElement(Panel, { ...props, ...patch }));
      assert.match(render({}), /读取 BOSS 岗位，再确认云端映射以设置今日总目标/);
      assert.match(render({ publishedJobsLoading: true }), /正在读取 BOSS 岗位/);

      const publishedJobs: typeof props.publishedJobs = [
        { key: 'a', title: '测试岗位甲', status: 'active', status_label: '开放中' },
        { key: 'b', title: '测试岗位乙', title_aliases: ['旧测试岗位乙'], status: 'active', status_label: '开放中' },
      ];
      const unmapped = render({ publishedJobs });
      assert.match(unmapped, /请确认云端企业和岗位映射/);
      assert.doesNotMatch(unmapped, /inputMode="numeric"/i);

      const active = {
        id: 1, mapping_date: '2026-01-01', boss_account_label: '测试账号',
        boss_published_title: publishedJobs[0].title, company_id: 1, job_id: 1,
        wordbook_id: null, reply_enabled: true,
      };
      const platformStatus = {
        ...props.platformStatus,
        active_mapping: active,
        daily_mappings: [{ ...active, id: 2, job_id: 2, boss_published_title: '旧测试岗位乙' }],
      };
      const running = render({ publishedJobs, platformStatus, isHostingRunning: true });
      assert.equal((running.match(/inputMode="numeric"/gi) ?? []).length, 2);
      assert.equal((running.match(/正在读取今日额度/g) ?? []).length, 2);

      const metrics = {
        viewed_by_me: 1, viewed_me: 0, greeted_by_me: 3, candidate_new_greetings: 4,
        chatted_by_me: 5, resumes_received: 6, exchanged_contact: 7, interview_accepted: null,
      };
      const snapshot = render({
        performanceSync: { ok: true, synced: true, stat_date: '2026-01-01', all_jobs_metrics: metrics },
      });
      assert.match(snapshot, /我看过 1 · 看过我 0 · 我打招呼 3 · 牛人新招呼 4 · 我沟通 5 · 收获简历 6 · 交换电话微信 7 · 接受面试 未采集/);
      assert.doesNotMatch(render({ performanceSync: null }), /看过我 0/);

      const ambiguous = render({
        publishedJobs: [publishedJobs[0], { ...publishedJobs[0], key: 'other' }],
        platformStatus,
      });
      assert.match(ambiguous, /请先核对同名岗位/);
      assert.doesNotMatch(ambiguous, /inputMode="numeric"/i);
    } finally {
      await vite.close();
    }
  });
});
