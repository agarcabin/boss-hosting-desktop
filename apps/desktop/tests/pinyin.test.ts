import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  filterPinyinItems,
  scorePinyinMatch,
  toFullPinyin,
  toPinyinInitials,
} from '../src/lib/pinyin.ts';

interface DemoCompany {
  id: number;
  name: string;
  city: string;
}

const DEMO_COMPANIES: DemoCompany[] = [
  { id: 1, name: '合达电子', city: '苏州' },
  { id: 2, name: '秋水半导体', city: '无锡' },
  { id: 3, name: '美康科技', city: '昆山' },
  { id: 4, name: '重庆精密制造', city: '重庆' },
  { id: 5, name: '示例智造科技', city: '常州' },
];

describe('offline pinyin search engine', () => {
  it('computes accurate pinyin initials and full pinyin', () => {
    assert.equal(toPinyinInitials('合达电子'), 'hddz');
    assert.equal(toFullPinyin('合达电子'), 'hedadianzi');
    assert.equal(toPinyinInitials('秋水半导体'), 'qsbdt');
    assert.equal(toFullPinyin('秋水半导体'), 'qiushuibandaoti');
    assert.equal(toPinyinInitials('美康'), 'mk');
    assert.equal(toFullPinyin('美康'), 'meikang');
    assert.equal(toPinyinInitials('SMT 质检员'), 'smtzjy');
  });

  it('filters companies by pinyin initials (hd / qs / mk)', () => {
    const hd = filterPinyinItems(DEMO_COMPANIES, 'hd', (c) => c.name, (c) => [c.city]);
    assert.equal(hd.length, 1);
    assert.equal(hd[0].name, '合达电子');

    const qs = filterPinyinItems(DEMO_COMPANIES, 'QS', (c) => c.name, (c) => [c.city]);
    assert.equal(qs.length, 1);
    assert.equal(qs[0].name, '秋水半导体');

    const mk = filterPinyinItems(DEMO_COMPANIES, 'mk', (c) => c.name, (c) => [c.city]);
    assert.equal(mk.length, 1);
    assert.equal(mk[0].name, '美康科技');
  });

  it('supports full pinyin, mixed syllable chains, Chinese substrings, and city extra keywords', () => {
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'heda', (c) => c.name)[0]?.name,
      '合达电子',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'qiushui', (c) => c.name)[0]?.name,
      '秋水半导体',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'hedadz', (c) => c.name)[0]?.name,
      '合达电子',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, '半导体', (c) => c.name)[0]?.name,
      '秋水半导体',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'wx', (c) => c.name, (c) => [c.city])[0]?.name,
      '秋水半导体',
    );
  });

  it('supports polyphone initials and multi-token queries', () => {
    // 重庆 matches both cq (Chongqing) and zq (Zhong)
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'cq', (c) => c.name)[0]?.name,
      '重庆精密制造',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'zq', (c) => c.name)[0]?.name,
      '重庆精密制造',
    );
    // Multi-token AND match (pinyin + Chinese)
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'qs 无锡', (c) => c.name, (c) => [c.city])[0]?.name,
      '秋水半导体',
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'qs 苏州', (c) => c.name, (c) => [c.city]).length,
      0,
    );
  });

  it('ranks direct matches higher and handles empty/unmatched queries gracefully', () => {
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, '', (c) => c.name).length,
      DEMO_COMPANIES.length,
    );
    assert.equal(
      filterPinyinItems(DEMO_COMPANIES, 'zzzz_nomatch', (c) => c.name).length,
      0,
    );
    assert.ok(scorePinyinMatch('合达电子', '合达电子') > scorePinyinMatch('hd', '合达电子'));
    assert.ok(scorePinyinMatch('hd', '合达电子') > scorePinyinMatch('dz', '合达电子'));
  });
});
