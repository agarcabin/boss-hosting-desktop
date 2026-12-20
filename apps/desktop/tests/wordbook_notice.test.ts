import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  buildPlatformWordbooksUrl,
  formatWordbookVersionLabel,
  resolveWordbookVersionNotice,
} from '../src/lib/wordbookNotice.ts';
import { DEFAULT_WEB_PLATFORM_BASE_URL } from '../src/lib/authLinks.ts';
import type { EffectiveWordbookInfo, SyncedWordbookItem } from '../src/types/ipc.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP_ROOT = path.resolve(HERE, '..');

function makeEffectiveWordbook(
  overrides: Partial<EffectiveWordbookInfo> = {},
): EffectiveWordbookInfo {
  return {
    job_id: 101,
    wordbook_id: 501,
    title: '数控车床筛选词库',
    company_name: '示例智造科技有限公司',
    job_title: '数控车床操作工',
    source: 'team_published',
    effective_source: 'team_published',
    is_personal_override: false,
    has_personal_override: false,
    published_version: 3,
    version_label: 'v1.2',
    version_changed: false,
    override_base_version: null,
    has_newer_team_version: false,
    display_label: '云端实时词库（正式版 v1.2）',
    ...overrides,
  };
}

describe('cloud wordbook version-change notice helper & UI wiring', () => {
  it('formats version labels cleanly and builds safe web platform wordbook URLs', () => {
    assert.equal(formatWordbookVersionLabel('2.1', 2), 'v2.1');
    assert.equal(formatWordbookVersionLabel('v3.4', 3), 'v3.4');
    assert.equal(formatWordbookVersionLabel('', 5), 'v1.0');
    assert.equal(formatWordbookVersionLabel('v5', 5), 'v1.0');

    assert.equal(
      buildPlatformWordbooksUrl('https://platform.example.com/platform', 501),
      'https://platform.example.com/platform/?tab=wordbooks&wordbook_id=501',
    );
    assert.equal(
      buildPlatformWordbooksUrl('javascript:alert(1)', null),
      `${DEFAULT_WEB_PLATFORM_BASE_URL}/?tab=wordbooks`,
    );
  });

  it('returns null when no version upgrade or draft conflict is present', () => {
    const notice = resolveWordbookVersionNotice({
      activeWordbook: makeEffectiveWordbook(),
      syncedWordbooks: [],
    });
    assert.equal(notice, null);
  });

  it('produces concise team upgrade reminder when version_changed is true and respects dismissal per version', () => {
    const wbV4 = makeEffectiveWordbook({
      published_version: 4,
      version_label: 'v4.2',
      version_changed: true,
      has_personal_override: false,
    });
    const notice = resolveWordbookVersionNotice({ activeWordbook: wbV4 });
    assert.ok(notice);
    assert.equal(
      notice.message,
      '团队词库已更新至 v4.2（若你有未提交个人草稿，可前往网页端合并）',
    );
    assert.equal(notice.key, 'wb:501:v4.2');

    // Dismissing v4.2 hides v4.2
    const dismissed = resolveWordbookVersionNotice({
      activeWordbook: wbV4,
      dismissedKeys: [notice.key],
    });
    assert.equal(dismissed, null);

    // Subsequent upgrade to v4.3 surfaces again
    const wbV43 = makeEffectiveWordbook({
      published_version: 4,
      version_label: 'v4.3',
      version_changed: true,
    });
    const nextNotice = resolveWordbookVersionNotice({
      activeWordbook: wbV43,
      dismissedKeys: [notice.key],
    });
    assert.ok(nextNotice);
    assert.equal(nextNotice.versionText, 'v4.3');
  });

  it('triggers reminder when personal draft overrides an older team version', () => {
    const synced: SyncedWordbookItem[] = [
      {
        wordbook_id: 302,
        code: 'WB-302',
        title: 'SMT 质检词库',
        job_id: 202,
        company_name: '示例智造科技有限公司',
        job_title: 'SMT 质检员',
        effective_source: 'local_override',
        published_version: 2,
        version_label: 'v2.0',
        version_changed: false,
        has_personal_override: true,
        override_base_version: 1,
        has_newer_team_version: true,
      },
    ];
    const notice = resolveWordbookVersionNotice({ syncedWordbooks: synced });
    assert.ok(notice);
    assert.equal(notice.wordbookId, 302);
    assert.equal(
      notice.message,
      '团队词库已更新至 v2.0（若你有未提交个人草稿，可前往网页端合并）',
    );
  });

  it('mounts WordbookVersionNotice in both BossJobMappingPanel and CloudJobSelectorCard', () => {
    const mappingPanel = readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'BossJobMappingPanel.tsx'),
      'utf-8',
    );
    const selectorCard = readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'CloudJobSelectorCard.tsx'),
      'utf-8',
    );
    assert.ok(mappingPanel.includes('<WordbookVersionNotice'));
    assert.ok(selectorCard.includes('<WordbookVersionNotice'));
  });
});

import { mappingWordbookLabel } from '../src/lib/wordbookNotice.ts';

it('displays the selected publication label and keeps personal drafts separate', () => {
  const first = { id: 1, code: 'sample-1', title: '岗位甲', version: 2 };
  const second = { id: 2, code: 'sample-2', title: '岗位乙', version: 2 };
  assert.equal(mappingWordbookLabel({ ...first, version_label: 'v1.2' }), '词库 v1.2');
  assert.equal(mappingWordbookLabel({ ...second, version_label: 'v1.4@示例' }), '词库 v1.4');
  assert.equal(mappingWordbookLabel({ ...first, effective_source: 'personal_override', version_label: 'v1.2' }), '词库 · 个人草稿');
  assert.equal(mappingWordbookLabel(first), '词库 v1.0');
});

import { resolveWordbookVersionText } from '../src/lib/wordbookNotice.ts';

it('prefers real cloud version_label over numeric published_version and never fakes v2 when unsynced', () => {
  assert.equal(
    resolveWordbookVersionText({ published_version: 2, version_label: 'v1.1@示例' }),
    'v1.1',
  );
  assert.equal(
    resolveWordbookVersionText({ published_version: 2, active_version: '1.0' }),
    'v1.0',
  );
  assert.equal(resolveWordbookVersionText(null), '未同步');
  assert.equal(resolveWordbookVersionText(undefined, '—'), '—');
  assert.equal(resolveWordbookVersionText({ version_label: '', published_version: null }, '未同步'), '未同步');
});
