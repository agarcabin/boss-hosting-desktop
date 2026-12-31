import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';

import {
  formatGreetingRecordsSummary,
  formatLogEntriesForCopy,
  sanitizeLogText,
} from '../src/lib/logTools.ts';
import { createLogFeed } from '../src/lib/logFeed.ts';
import type { GreetingRecordItem, LogEntry } from '../src/types/ipc.ts';

describe('0.0.1-beta.4 log copy/export sanitization, record summary & icon unification', () => {
  it('redacts secrets, tokens, API keys, PII and non-loopback IPs while preserving loopback', () => {
    const fakeSk = 'sk-' + 'beta4frontendsecret1234';
    const fakeRag = 'rag_' + 'beta4ragsecret123456';
    const fakePhone = '139' + '00139000';
    const input = `Authorization: Bearer tok_abc123456789 ${fakeSk} ${fakeRag} password=TopSecret123 phone=${fakePhone} email=demo@example.com ip=198.51.100.77 local=127.0.0.1`;
    const out = sanitizeLogText(input);

    assert.ok(!out.includes('tok_abc123456789'));
    assert.ok(!out.includes(fakeSk));
    assert.ok(!out.includes(fakeRag));
    assert.ok(!out.includes('TopSecret123'));
    assert.ok(!out.includes(fakePhone));
    assert.ok(!out.includes('demo@example.com'));
    assert.ok(!out.includes('198.51.100.77'));
    assert.ok(out.includes('127.0.0.1'));
  });

  it('formats running logs cleanly as [时间] [模块] 内容', () => {
    const entries: LogEntry[] = [
      { id: '1', timestamp: '20:13:49', level: 'info', stage: 'greeting', message: '已跳过同事近7天沟通候选人' },
      { id: '2', timestamp: '20:14:01', level: 'warn', stage: 'updater', message: 'token=secret_val_999 检查完成' },
    ];
    const formatted = formatLogEntriesForCopy(entries);
    assert.ok(formatted.includes('[20:13:49] [greeting] 已跳过同事近7天沟通候选人'));
    assert.ok(formatted.includes('[20:14:01] [updater] [WARN]'));
    assert.ok(!formatted.includes('secret_val_999'));
  });

  it('formats greeting decision records into concise copyable summary', () => {
    const items: GreetingRecordItem[] = [
      {
        id: 'r1',
        run_id: 'run1',
        timestamp: '2026-12-11T12:13:49+00:00',
        candidate_alias: '张**',
        job_title: '装配+检验复合岗位',
        decision: 'skipped',
        score: null,
        hits: [],
        negative_hits: [],
        reason_code: 'coworker_within_or_exactly_7_days',
        reason_zh: '同事近期已沟通（7_days 内），自动跳过',
        duration_seconds: 1.5,
        ai_decision: '',
      },
      {
        id: 'r2',
        run_id: 'run1',
        timestamp: '2026-12-11T12:14:10+00:00',
        candidate_alias: '王**',
        job_title: '装配+检验复合岗位',
        decision: 'sent',
        score: 80,
        hits: ['装配'],
        negative_hits: [],
        reason_code: 'hr_job_eligible',
        reason_zh: '命中电子简历正向词库且分值达标，符合要求',
        duration_seconds: 8.4,
        ai_decision: '',
      },
    ];
    const summary = formatGreetingRecordsSummary(items, '本次/今日');
    assert.ok(summary.includes('本次/今日'));
    assert.ok(summary.includes('已招呼 1 / 已跳过 1 / 转人工 0'));
    assert.ok(summary.includes('张**'));
    assert.ok(summary.includes('80分'));
  });

  it('unifies favicon, BrandCloudIcon, tray icon and tauri bundle icons', () => {
    const html = readFileSync(resolve(process.cwd(), 'index.html'), 'utf-8');
    assert.ok(html.includes('brand-cloud.svg'));

    const trayRs = readFileSync(resolve(process.cwd(), 'src-tauri/src/tray.rs'), 'utf-8');
    assert.ok(trayRs.includes('icons/32x32.png'));

    const conf = JSON.parse(readFileSync(resolve(process.cwd(), 'src-tauri/tauri.conf.json'), 'utf-8'));
    assert.equal(conf.version, '1.6.115');
    assert.ok(Array.isArray(conf.bundle.icon));
    assert.ok(conf.bundle.icon.includes('icons/icon.ico'));
    assert.ok(conf.bundle.icon.includes('icons/32x32.png'));
  });
});

describe('running log feed', () => {
  const entry = (n: number): LogEntry => ({
    id: 'log-' + n, timestamp: '09:10:11', level: 'info', stage: 'jobs', message: '记录 ' + n,
  });

  it('keeps events received during startup without duplicating the initial snapshot', () => {
    const feed = createLogFeed();
    feed.append(entry(2));
    feed.append(entry(3));
    feed.seed([entry(1), entry(2)]);
    assert.deepEqual(feed.recent().map(e => e.id), ['log-1', 'log-2', 'log-3']);
    feed.recent().pop();
    assert.equal(feed.recent().length, 3);
  });

  it('isolates subscriptions and keeps the disconnected copy buffer bounded', () => {
    const feed = createLogFeed();
    let notifications = 0;
    const stop = feed.subscribe(() => { notifications++; });
    feed.append(entry(1));
    stop();
    for (let n = 2; n <= 5000; n++) feed.append(entry(n));
    assert.equal(notifications, 1);
    assert.equal(feed.recent().length, 120);
    assert.equal(feed.recent()[0].id, 'log-4881');
    assert.equal(feed.recent().at(-1)?.id, 'log-5000');
  });
});
