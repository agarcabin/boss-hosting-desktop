import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';

import { ipc } from '../src/lib/ipc.ts';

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
});
