import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  describeActiveWordbookSource,
  formatWordbookVersionLabel,
  mappingWordbookLabel,
  normalizeWordbookVersionLabel,
  resolveWordbookVersionText,
} from '../src/lib/wordbookNotice.ts';
import { JOB_PAGING_RPC_TIMEOUT_MS, getRpcTimeoutMs } from '../src/lib/ipc.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '..', 'src');

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) walk(full, out);
    else if (/\.(ts|tsx)$/.test(name)) out.push(full);
  }
  return out;
}

describe('1.6.1 real website wordbook version labels', () => {
  it('normalizes web labels (v1.2@作者 -> v1.2) and rejects integer revisions', () => {
    assert.equal(normalizeWordbookVersionLabel('v1.2@张三'), 'v1.2');
    assert.equal(normalizeWordbookVersionLabel('1.0'), 'v1.0');
    assert.equal(normalizeWordbookVersionLabel('v1.0@系统生成'), 'v1.0');
    assert.equal(normalizeWordbookVersionLabel('v1.12'), 'v2.2');
    for (const bad of ['v2', '2', '', null, undefined, 'draft']) {
      assert.equal(normalizeWordbookVersionLabel(bad as string | null | undefined), '');
    }
  });

  it('never turns a database revision into v<n> anywhere in the UI helpers', () => {
    assert.equal(resolveWordbookVersionText({ published_version: 2 }), 'v1.0');
    assert.equal(resolveWordbookVersionText({ version: 2 }), 'v1.0');
    assert.equal(resolveWordbookVersionText({ published_version: 2, version_label: 'v2' }), 'v1.0');
    assert.equal(resolveWordbookVersionText({ published_version: 2, version_label: 'v1.3@示例' }), 'v1.3');
    assert.equal(resolveWordbookVersionText(null), '未同步');
    assert.equal(formatWordbookVersionLabel(undefined, 2), 'v1.0');
    assert.equal(
      mappingWordbookLabel({ id: 1, code: 'c', title: 't', version: 2 } as never),
      '词库 v1.0',
    );
  });

  it('describes the active wordbook source with real team / personal-draft labels', () => {
    assert.equal(
      describeActiveWordbookSource(
        { published_version: 2, version_label: 'v1.1@示例', is_personal_override: false },
        '兜底',
      ),
      '云端实时词库（正式版 v1.1）',
    );
    // Personal draft on the latest team version -> base is the same real label.
    assert.equal(
      describeActiveWordbookSource(
        { published_version: 3, version_label: 'v1.2', is_personal_override: true, override_base_version: 3 },
        '兜底',
      ),
      '云端实时词库（个人草稿 · 基 v1.2）',
    );
    // Stale base without a known label: no raw integer is leaked.
    const stale = describeActiveWordbookSource(
      { published_version: 3, version_label: 'v1.2', is_personal_override: true, override_base_version: 2 },
      '兜底',
    );
    assert.equal(stale, '云端实时词库（个人草稿）');
    assert.equal(
      describeActiveWordbookSource(
        {
          published_version: 3,
          version_label: 'v1.2',
          is_personal_override: true,
          override_base_version: 2,
          override_base_version_label: 'v1.1@示例',
        },
        '兜底',
      ),
      '云端实时词库（个人草稿 · 基 v1.1）',
    );
    assert.equal(describeActiveWordbookSource(null, '本机离线词库'), '本机离线词库');
  });

  it('no component renders a raw integer revision as v<n>', () => {
    const offenders: string[] = [];
    const bad = /`v\$\{[^}]*(?:wordbook\.version|override_base_version|published_version)[^}]*\}`/;
    for (const file of walk(SRC)) {
      const text = readFileSync(file, 'utf-8');
      if (bad.test(text)) offenders.push(path.relative(SRC, file));
    }
    assert.deepEqual(offenders, []);
    const mapping = readFileSync(path.join(SRC, 'components', 'BossJobMappingPanel.tsx'), 'utf-8');
    assert.ok(mapping.includes('resolveWordbookVersionText(job.wordbook'));
    const hosting = readFileSync(path.join(SRC, 'components', 'HostingTab.tsx'), 'utf-8');
    const greeting = readFileSync(path.join(SRC, 'components', 'GreetingTab.tsx'), 'utf-8');
    assert.ok(hosting.includes('describeActiveWordbookSource'));
    assert.ok(greeting.includes('describeActiveWordbookSource'));
  });
});

describe('1.6.1 job paging timeout budgets', () => {
  it('gives the paged BOSS read and the self-check an elastic budget', () => {
    assert.equal(getRpcTimeoutMs('boss.fetch_published_jobs'), JOB_PAGING_RPC_TIMEOUT_MS);
    assert.equal(getRpcTimeoutMs('system.self_check'), JOB_PAGING_RPC_TIMEOUT_MS);
    assert.equal(getRpcTimeoutMs('updater.download'), 1_800_000);
    assert.ok(JOB_PAGING_RPC_TIMEOUT_MS >= 240_000);
    assert.equal(getRpcTimeoutMs('system.health'), 30_000);
  });
});
