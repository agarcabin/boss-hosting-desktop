import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { StartupSession } from '../src/lib/startupCheck.ts';
import type { SelfCheckProgressEvent } from '../src/types/ipc.ts';

test('only verified current cloud results can restore the mapping editor', async t => {
  const vite = await createServer({
    server: { middlewareMode: true, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => vite.close());
  const { canApplyCloudRecovery, CloudReferencePanel } =
    await vite.ssrLoadModule('/src/components/HostingTab.tsx') as typeof import('../src/components/HostingTab.tsx');

  await t.test('late sessions, wrong check ids, pending and incomplete results stay blocked', () => {
    const session = new StartupSession();
    const pending = { id: 'check-1', read: session.beginRead(true) };
    const event: SelfCheckProgressEvent = {
      running: false, ok: true, checked_at: '',
      items: [{ key: 'cloud_jobs', id: 'cloud_jobs', title: '', label: '', detail: '', status: 'passed' }],
      cloud_recovery: {
        id: 'check-1',
        selector_catalog: { items: [], job_count: 0, company_count: 0 },
        daily_mappings: { ok: true, source: 'cloud', items: [], count: 0, active_mapping: null, mapping_date: '' },
      },
    };
    assert.equal(canApplyCloudRecovery(pending, event), true);
    assert.equal(canApplyCloudRecovery(null, event), false);
    assert.equal(canApplyCloudRecovery({ ...pending, id: 'check-2' }, event), false);
    assert.equal(canApplyCloudRecovery(pending, { ...event, running: true }), false);
    assert.equal(canApplyCloudRecovery(pending, { ...event, items: [] }), false);
    assert.equal(canApplyCloudRecovery(pending, {
      ...event, cloud_recovery: { ...event.cloud_recovery!, daily_mappings: undefined },
    }), false);
    session.mappingChanged();
    assert.equal(pending.read.accept(event.cloud_recovery!).daily_mappings, undefined);
    session.reset();
    assert.equal(canApplyCloudRecovery(pending, event), false);
  });

  await t.test('reference contains names only and cannot be edited or submitted', () => {
    const html = renderToStaticMarkup(createElement(CloudReferencePanel, { reference: {
      saved_at: '', items: [{ boss_published_title: '本地岗位', company_name: '<示例企业>', job_title: '已核实岗位' }],
    } }));
    assert.match(html, /云端岗位待确认/);
    assert.match(html, /仅供查看/);
    assert.match(html, /本地岗位/);
    assert.match(html, /&lt;示例企业&gt; · 已核实岗位/);
    assert.doesNotMatch(html, /<input|<form|<select|<textarea|type="submit"/);
    const empty = renderToStaticMarkup(createElement(CloudReferencePanel, {}));
    assert.doesNotMatch(empty, /<details/);
    assert.match(empty, /暂不可托管/);
  });

  await t.test('mapping controls are hidden while the cloud is not verified', async () => {
    const { BossJobMappingPanel } = await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx') as typeof import('../src/components/BossJobMappingPanel.tsx');
    const props: ComponentProps<typeof BossJobMappingPanel> = {
      platformStatus: {
        authenticated: true, offline_mode: false, base_url: '', base_url_masked: '', token_masked: '',
        user: null, ai_profile: null, cloud_ai_ready: true, active_mapping: null, pending_queue_size: 0,
      },
      publishedJobs: [], publishedJobsMeta: null, catalog: null, open: true,
      onFetchPublishedJobs: async () => {}, onWakeBoss: async () => {}, onRefreshCatalog: async () => {},
      onStartHosting: async () => {}, onNotify: () => {},
    };
    assert.equal(renderToStaticMarkup(createElement(BossJobMappingPanel, { ...props, cloudBlocked: true })), '');
    assert.match(renderToStaticMarkup(createElement(BossJobMappingPanel, props)), /托管配置/);
  });
});
