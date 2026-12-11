import { PINYIN_SYLLABLE_GROUPS } from './pinyinData.ts';

/**
 * Common polyphones in Chinese enterprise names, cities, and job titles.
 * First reading is primary; secondary readings are also indexed for matching.
 */
const POLYPHONES: Readonly<Record<string, readonly string[]>> = {
  重: ['zhong', 'chong'],
  长: ['chang', 'zhang'],
  行: ['hang', 'xing'],
  乐: ['le', 'yue'],
  厦: ['sha', 'xia'],
  调: ['tiao', 'diao'],
  传: ['chuan', 'zhuan'],
  校: ['xiao', 'jiao'],
  会: ['hui', 'kuai'],
  率: ['lv', 'shuai'],
  模: ['mo', 'mu'],
  差: ['cha', 'chai'],
  参: ['can', 'shen'],
  单: ['dan', 'shan'],
  朝: ['chao', 'zhao'],
  省: ['sheng', 'xing'],
  藏: ['cang', 'zang'],
  盛: ['sheng', 'cheng'],
  秘: ['mi', 'bi'],
  区: ['qu', 'ou'],
  解: ['jie', 'xie'],
  查: ['cha', 'zha'],
  泊: ['bo', 'po'],
  绿: ['lv', 'lu'],
  陆: ['lu', 'liu'],
  六: ['liu', 'lu'],
  给: ['gei', 'ji'],
  数: ['shu'],
  合: ['he'],
  和: ['he'],
  角: ['jiao', 'jue'],
  着: ['zhe', 'zhao'],
};

let charToPinyinMap: Map<string, string> | null = null;

function ensureMap(): Map<string, string> {
  if (charToPinyinMap) return charToPinyinMap;
  const map = new Map<string, string>();
  for (const [syllable, chars] of Object.entries(PINYIN_SYLLABLE_GROUPS)) {
    for (const ch of chars) {
      if (!map.has(ch)) {
        map.set(ch, syllable);
      }
    }
  }
  charToPinyinMap = map;
  return map;
}

/** Return lowercase pinyin reading(s) for a single character (ASCII letters/digits pass through). */
export function getCharPinyins(ch: string): string[] {
  if (!ch) return [];
  const poly = POLYPHONES[ch];
  if (poly) {
    return [...poly];
  }
  const found = ensureMap().get(ch);
  if (found) {
    return [found];
  }
  if (/[A-Za-z0-9]/.test(ch)) {
    return [ch.toLowerCase()];
  }
  return [];
}

/** Convert text to primary Mandarin pinyin initials (e.g. "合达电子" -> "hddz"). */
export function toPinyinInitials(text: string): string {
  const out: string[] = [];
  for (const ch of text) {
    const readings = getCharPinyins(ch);
    if (readings.length > 0) {
      out.push(readings[0][0]);
    }
  }
  return out.join('');
}

/** Convert text to primary full Mandarin pinyin (e.g. "合达电子" -> "hedadianzi"). */
export function toFullPinyin(text: string): string {
  const out: string[] = [];
  for (const ch of text) {
    const readings = getCharPinyins(ch);
    if (readings.length > 0) {
      out.push(readings[0]);
    }
  }
  return out.join('');
}

export interface PinyinSearchIndex {
  rawLower: string;
  compactLower: string;
  initialsVariants: string[];
  fullVariants: string[];
  syllableSeq: string[][];
}

const MAX_VARIANTS = 8;

/** Build searchable Chinese + full pinyin + pinyin-initial variants (including polyphones). */
export function buildPinyinIndex(text: string): PinyinSearchIndex {
  const rawLower = (text || '').trim().toLowerCase();
  const compactLower = rawLower.replace(/\s+/g, '');
  const syllableSeq: string[][] = [];
  let initialsVariants = [''];
  let fullVariants = [''];

  for (const ch of rawLower) {
    const readings = getCharPinyins(ch);
    if (readings.length === 0) {
      continue;
    }
    syllableSeq.push(readings);
    if (readings.length === 1) {
      const syl = readings[0];
      const init = syl[0];
      initialsVariants = initialsVariants.map((v) => v + init);
      fullVariants = fullVariants.map((v) => v + syl);
    } else {
      const nextInit: string[] = [];
      const nextFull: string[] = [];
      for (const base of initialsVariants) {
        for (const syl of readings) {
          const cand = base + syl[0];
          if (!nextInit.includes(cand) && nextInit.length < MAX_VARIANTS) {
            nextInit.push(cand);
          }
        }
      }
      for (const base of fullVariants) {
        for (const syl of readings) {
          const cand = base + syl;
          if (!nextFull.includes(cand) && nextFull.length < MAX_VARIANTS) {
            nextFull.push(cand);
          }
        }
      }
      initialsVariants = nextInit;
      fullVariants = nextFull;
    }
  }

  return {
    rawLower,
    compactLower,
    initialsVariants,
    fullVariants,
    syllableSeq,
  };
}

/**
 * Check whether an ASCII query matches a contiguous subsequence of syllables where each
 * syllable can contribute either its initial letter or a prefix / full syllable
 * (e.g. "hedadz" -> "合达电子", "qsb" -> "秋水半导体").
 */
function matchesSyllableChain(query: string, syllableSeq: string[][]): boolean {
  if (!query || syllableSeq.length === 0) return false;
  const qLen = query.length;
  const n = syllableSeq.length;

  for (let start = 0; start < n; start++) {
    // DFS with memoization from (start, 0)
    const visited = new Set<number>();
    const stack: Array<[number, number]> = [[start, 0]];
    while (stack.length > 0) {
      const [idx, pos] = stack.pop()!;
      if (pos === qLen) return true;
      if (idx >= n) continue;
      const stateKey = idx * (qLen + 1) + pos;
      if (visited.has(stateKey)) continue;
      visited.add(stateKey);

      const remaining = query.slice(pos);
      for (const syl of syllableSeq[idx]) {
        // Option 1: match full syllable
        if (remaining.startsWith(syl)) {
          stack.push([idx + 1, pos + syl.length]);
        }
        // Option 2: match single initial letter
        if (remaining[0] === syl[0]) {
          stack.push([idx + 1, pos + 1]);
        }
        // Option 3: final token matches prefix of current syllable
        if (syl.startsWith(remaining)) {
          return true;
        }
      }
    }
  }
  return false;
}

function scoreSingleToken(token: string, index: PinyinSearchIndex): number {
  if (!token) return 1;
  if (index.rawLower === token || index.compactLower === token) return 120;
  if (index.rawLower.startsWith(token) || index.compactLower.startsWith(token)) return 100;
  if (index.rawLower.includes(token) || index.compactLower.includes(token)) return 85;

  // ASCII / pinyin matching
  if (/^[a-z0-9]+$/.test(token)) {
    for (const init of index.initialsVariants) {
      if (init === token) return 96;
      if (init.startsWith(token)) return 82;
    }
    for (const full of index.fullVariants) {
      if (full === token) return 94;
      if (full.startsWith(token)) return 78;
    }
    for (const init of index.initialsVariants) {
      if (init.includes(token)) return 64;
    }
    for (const full of index.fullVariants) {
      if (full.includes(token)) return 58;
    }
    if (matchesSyllableChain(token, index.syllableSeq)) {
      return 52;
    }
  }

  return 0;
}

/**
 * Score how well `query` matches `primaryText` (and optional `extraTexts` like city/code).
 * Supports Chinese substrings, English case-insensitive substrings, full pinyin,
 * pinyin initials, mixed syllable prefixes, and whitespace-separated multi-token queries.
 * Returns 0 when not matched; higher numbers rank first.
 */
export function scorePinyinMatch(
  query: string,
  primaryText: string,
  extraTexts?: readonly string[],
): number {
  const trimmed = (query || '').trim().toLowerCase();
  if (!trimmed) return 1;

  const primaryIndex = buildPinyinIndex(primaryText);
  const extraIndexes = (extraTexts || [])
    .filter((t) => Boolean(t && t.trim()))
    .map((t) => buildPinyinIndex(t));

  const tokens = trimmed.split(/\s+/).filter(Boolean);
  let totalScore = 0;

  for (const token of tokens) {
    let bestTokenScore = scoreSingleToken(token, primaryIndex);
    for (const extraIdx of extraIndexes) {
      const s = Math.floor(scoreSingleToken(token, extraIdx) * 0.75);
      if (s > bestTokenScore) {
        bestTokenScore = s;
      }
    }
    if (bestTokenScore <= 0) {
      return 0;
    }
    totalScore += bestTokenScore;
  }

  return Math.round(totalScore / tokens.length);
}

/** Filter and rank items by Chinese, full pinyin, and pinyin initials. */
export function filterPinyinItems<T>(
  items: readonly T[],
  query: string,
  getPrimary: (item: T) => string,
  getExtra?: (item: T) => readonly string[],
): T[] {
  const trimmed = (query || '').trim();
  if (!trimmed) {
    return [...items];
  }
  const scored: Array<{ item: T; score: number; order: number }> = [];
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const score = scorePinyinMatch(trimmed, getPrimary(item), getExtra ? getExtra(item) : undefined);
    if (score > 0) {
      scored.push({ item, score, order: i });
    }
  }
  scored.sort((a, b) => b.score - a.score || a.order - b.order);
  return scored.map((entry) => entry.item);
}
