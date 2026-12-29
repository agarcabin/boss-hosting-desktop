import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import { ipc, normalizeRunStatus } from '../src/lib/ipc.ts';
import {
  advanceVisualQueue,
  createActiveVisualQueue,
  createDefaultSelfCheckSteps,
  deriveVisualSelfCheckItems,
  ORDERED_SELF_CHECK_STEP_IDS,
  SELF_CHECK_STEP_ANIMATION_MS,
} from '../src/lib/selfCheckQueue.ts';
import type {
  getPositionedHighlights,
  PositionedResumeHighlight,
  ResumeScreenshotModal,
} from '../src/components/ResumeScreenshotModal.tsx';
import type {
  BossJobMappingPanel,
  isValidFollowupTime as ValidTimeFn,
} from '../src/components/BossJobMappingPanel.tsx';
import type { HostingTab } from '../src/components/HostingTab.tsx';
import type { ReplyTab } from '../src/components/ReplyTab.tsx';
import type { GreetingRecordItem, SelfCheckProgressItem } from '../src/types/ipc.ts';

const DESKTOP_ROOT = process.cwd();

describe('Wave 2a UI features: resume modal, narrow CSS, self-check queue, followup UI', () => {
  it('Self-check visual stepping queue paces bootstrap at 1000ms and remaining steps at ~460ms/step, never fakes green, halts on failure', () => {
    const defaults = createDefaultSelfCheckSteps();
    assert.deepEqual(
      defaults.map((it) => it.id),
      [...ORDERED_SELF_CHECK_STEP_IDS],
    );
    assert.equal(defaults.length, 11);
    assert.equal(defaults[10].id, 'monthly_data');
    assert.equal(defaults[0].id, 'bootstrap_self_check');
    assert.equal(defaults[8].id, 'cloud_jobs');
    assert.equal(defaults[9].id, 'boss_published_jobs');

    // 1) Start active queue at t=0 -> item 0 running, items 1..9 pending
    let q = createActiveVisualQueue(0, defaults);
    let view = deriveVisualSelfCheckItems(q);
    assert.equal(view[0].status, 'running');
    assert.ok(view.slice(1).every((it) => it.status === 'pending'));

    // 2) Even if backend passes ALL 10 items instantaneously at t=100ms, UI must NOT jump to all green
    const allPassedBackend: SelfCheckProgressItem[] = defaults.map((it) => ({
      ...it,
      status: 'passed',
      detail: '已通过',
    }));
    q = advanceVisualQueue(q, allPassedBackend, 100, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.cursor, 0);
    assert.equal(q.visualAllPassed, false);
    assert.equal(deriveVisualSelfCheckItems(q)[0].status, 'running');

    // 3) Bootstrap step takes 1000ms, then remaining steps advance one per 460ms tick cleanly
    let t = 1000;
    q = advanceVisualQueue(q, allPassedBackend, t, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.cursor, 1);
    assert.equal(deriveVisualSelfCheckItems(q)[0].status, 'passed');
    assert.equal(deriveVisualSelfCheckItems(q)[1].status, 'running');

    for (let step = 1; step < defaults.length - 1; step += 1) {
      t += SELF_CHECK_STEP_ANIMATION_MS;
      q = advanceVisualQueue(q, allPassedBackend, t, SELF_CHECK_STEP_ANIMATION_MS);
      assert.equal(q.cursor, step + 1);
      assert.equal(q.visualAllPassed, false);
      const curView = deriveVisualSelfCheckItems(q);
      assert.equal(curView[step].status, 'passed');
      assert.equal(curView[step + 1].status, 'running');
    }
    t += SELF_CHECK_STEP_ANIMATION_MS;
    q = advanceVisualQueue(q, allPassedBackend, t, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(q.visualAllPassed, true);
    assert.equal(q.animating, false);
    assert.ok(deriveVisualSelfCheckItems(q).every((it) => it.status === 'passed'));

    // 4) Reality-backed wait: if backend item 1 (boss_proc) is still running at t=5000ms, never turn green!
    let waitingQ = createActiveVisualQueue(0, defaults);
    const slowBackend: SelfCheckProgressItem[] = defaults.map((it, idx) => ({
      ...it,
      status: idx === 0 ? 'passed' : idx === 1 ? 'running' : 'pending',
    }));
    waitingQ = advanceVisualQueue(waitingQ, slowBackend, 1000, SELF_CHECK_STEP_ANIMATION_MS);
    waitingQ = advanceVisualQueue(waitingQ, slowBackend, 5000, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(waitingQ.cursor, 1);
    assert.equal(waitingQ.visualAllPassed, false);
    assert.equal(deriveVisualSelfCheckItems(waitingQ)[1].status, 'running');

    // 5) Failure halts immediately on the failing step in red
    let failQ = createActiveVisualQueue(0, defaults);
    const failedBackend: SelfCheckProgressItem[] = defaults.map((it, idx) => ({
      ...it,
      status: idx === 0 ? 'passed' : idx === 1 ? 'failed' : 'pending',
      detail: idx === 1 ? 'BOSS 未登录' : it.detail,
    }));
    failQ = advanceVisualQueue(failQ, failedBackend, 1000, SELF_CHECK_STEP_ANIMATION_MS);
    assert.equal(failQ.animating, false);
    assert.equal(failQ.failedIndex, 1);
    assert.equal(failQ.visualAllPassed, false);
    const failView = deriveVisualSelfCheckItems(failQ);
    assert.equal(failView[0].status, 'passed');
    assert.equal(failView[1].status, 'failed');
    assert.equal(failView[2].status, 'pending');
  });

  it('CSS enforces zero transition: all, neutral pending states, and flex-wrap anti-clipping for narrow sidebars', () => {
    const cssSrc = readFileSync(resolve(DESKTOP_ROOT, 'src/styles/app.css'), 'utf-8');
    assert.doesNotMatch(cssSrc, /transition\s*:\s*all\b/i, 'CSS must contain zero transition: all');

    // Use the shared neutral palette while a check is waiting.
    assert.match(cssSrc, /\.selfcheck-light-row--pending\s*\{[^}]*var\(--bg-surface\)/i);
    assert.match(cssSrc, /\.selfcheck-light--pending\s*\{[^}]*var\(--border-strong\)/i);
    assert.match(cssSrc, /\.selfcheck-status-pill--pending\s*\{[^}]*var\(--bg-subtle\)[^}]*var\(--text-secondary\)/i);
    assert.match(cssSrc, /\.selfcheck-all-passed-banner\s*\{/);

    // Narrow sidebar anti-clipping rules (minimalist single-row header + wrapping body toolbar)
    assert.match(cssSrc, /\.collapsible-card__header\s*\{[^}]*flex-wrap:\s*nowrap/i);
    assert.match(cssSrc, /\.card-body-toolbar,\s*\.collapsible-card__toolbar\s*\{[^}]*flex-wrap:\s*wrap/i);
    assert.match(cssSrc, /\.collapsible-card__actions\s*\{[^}]*flex-wrap:\s*wrap/i);
    assert.match(cssSrc, /\.btn-inline\s*\{[^}]*flex-wrap:\s*wrap/i);
    assert.match(cssSrc, /\.card-row\s*\{[^}]*flex-wrap:\s*wrap/i);
  });

  it('ResumeScreenshotModal renders red/green highlight boxes, local>cloud>fallback priority, and legacy summary strip', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const mod = (await vite.ssrLoadModule('/src/components/ResumeScreenshotModal.tsx')) as {
        ResumeScreenshotModal: typeof ResumeScreenshotModal;
        getPositionedHighlights: typeof getPositionedHighlights;
        resolveResumeImageSource: (
          rec: Pick<GreetingRecordItem, 'resume_image_url'>,
          localDataUrl: string | null,
          imageLoadFailed?: boolean,
        ) => { src: string | null; source: 'local' | 'cloud' | 'none' };
      };
      const { ResumeScreenshotModal: Modal, getPositionedHighlights: positionHighlights, resolveResumeImageSource } = mod;

      // Priority: local WebP > cloud COS > none
      assert.deepEqual(
        resolveResumeImageSource(
          { resume_image_url: 'https://cos.example.com/resume.webp' },
          'data:image/webp;base64,AAAA',
        ),
        { src: 'data:image/webp;base64,AAAA', source: 'local' },
      );
      assert.deepEqual(
        resolveResumeImageSource({ resume_image_url: 'https://cos.example.com/resume.webp' }, null),
        { src: 'https://cos.example.com/resume.webp', source: 'cloud' },
      );
      assert.deepEqual(resolveResumeImageSource({ resume_image_url: null }, null), {
        src: null,
        source: 'none',
      });

      const baseRecord: GreetingRecordItem = {
        id: 'rec-1',
        run_id: 'run-1',
        timestamp: '2026-12-18T17:30:00+08:00',
        candidate_display_name: '林测试',
        candidate_name: '林测试',
        candidate_alias: '林测试',
        job_title: '数控操作工',
        decision: 'sent',
        score: 75,
        hits: ['数控车床', '加工中心'],
        negative_hits: ['兼职'],
        reason_code: 'hr_job',
        reason_zh: '命中电子简历正向词库，分值 75 分达标',
        duration_seconds: 8.2,
        ai_decision: 'pass',
        resume_image_path: 'C:\\cache\\resume_1.webp',
        resume_highlights: {
          version: 1,
          image_width: 800,
          image_height: 1000,
          items: [
            {
              keyword: '数控车床',
              kind: 'positive',
              score_delta: 20,
              label: '+20',
              source_text: '3年数控车床操作经验',
              x: 80,
              y: 120,
              w: 220,
              h: 36,
            },
            {
              keyword: '兼职',
              kind: 'negative',
              score_delta: -15,
              label: '-15',
              source_text: '仅考虑周末兼职',
              x: 100,
              y: 340,
              w: 180,
              h: 32,
            },
          ],
        },
      };

      // 1) Local image + red/green vector boxes
      const htmlWithBoxes = renderToStaticMarkup(
        createElement(Modal, {
          record: baseRecord,
          initialLocalDataUrl: 'data:image/webp;base64,AAAA',
          onClose: () => {},
        }),
      );
      assert.match(htmlWithBoxes, /林测试/);
      assert.match(htmlWithBoxes, /本地简历截图/);
      assert.match(htmlWithBoxes, /data-testid="resume-highlight-layer"/);
      assert.match(htmlWithBoxes, /resume-hl-box--positive/);
      assert.match(htmlWithBoxes, /resume-hl-box--negative/);
      assert.match(htmlWithBoxes, /\+20/);
      assert.match(htmlWithBoxes, /-15/);
      assert.match(htmlWithBoxes, /aria-pressed="true"[^>]*data-testid="resume-highlight-toggle"/);

      // 2) Legacy record without coordinates -> top keyword summary bar + cloud COS fallback
      const legacyHtml = renderToStaticMarkup(
        createElement(Modal, {
          record: {
            ...baseRecord,
            resume_image_path: null,
            resume_image_url: 'https://cos.example.com/legacy.webp',
            resume_highlights: null,
          },
          onClose: () => {},
        }),
      );
      assert.match(legacyHtml, /云端简历截图/);
      assert.match(legacyHtml, /data-testid="resume-legacy-summary"/);
      assert.match(legacyHtml, /\+数控车床/);
      assert.match(legacyHtml, /-兼职/);

      // 3) No image at all -> graceful structured fallback panel
      const noImgHtml = renderToStaticMarkup(
        createElement(Modal, {
          record: {
            ...baseRecord,
            resume_image_path: null,
            resume_image_url: null,
            resume_highlights: null,
            resume_summary: '5年机械加工经验，熟悉法兰克系统',
          },
          onClose: () => {},
        }),
      );
      assert.match(noImgHtml, /data-testid="resume-fallback-panel"/);
      assert.match(noImgHtml, /5年机械加工经验/);

      // 4) Normalized [0.0, 1.0] coordinates from real engine/resume_ocr.py output must map to exact percentages (not / image_width!)
      const normalizedRecord: GreetingRecordItem = {
        ...baseRecord,
        id: 'rec-normalized',
        resume_highlights: {
          version: 1,
          image_width: 1140,
          image_height: 1460,
          items: [
            {
              keyword: '普工',
              kind: 'positive',
              score_delta: 60,
              label: '+60',
              source_text: '抚州丨普工/操作工丨行业不限丨5-8K',
              x: 0.2866,
              y: 0.3356,
              w: 0.0548,
              h: 0.0199,
            },
            {
              keyword: '兼职',
              kind: 'negative',
              score_delta: -10,
              label: '-10',
              source_text: '在此期间兼职开叉车多',
              x: 0.7768,
              y: 0.012,
              w: 0.0504,
              h: 0.0212,
            },
          ],
        },
      };
      const normPositioned: PositionedResumeHighlight[] = positionHighlights(normalizedRecord.resume_highlights);
      assert.equal(normPositioned.length, 2);
      assert.ok(Math.abs(normPositioned[0].leftPct - 28.66) < 0.01);
      assert.ok(Math.abs(normPositioned[0].topPct - 33.56) < 0.01);
      assert.ok(Math.abs(normPositioned[0].widthPct - 5.48) < 0.01);
      assert.ok(Math.abs(normPositioned[0].heightPct - 1.99) < 0.01);

      // Backward-compatible pixel coordinates (> 1.0) still scale via image_width / image_height
      const pixelPositioned = positionHighlights(baseRecord.resume_highlights);
      assert.equal(pixelPositioned.length, 2);
      assert.ok(Math.abs(pixelPositioned[0].leftPct - 10) < 0.01);
      assert.ok(Math.abs(pixelPositioned[0].topPct - 12) < 0.01);
      assert.ok(Math.abs(pixelPositioned[0].widthPct - 27.5) < 0.01);
      assert.ok(Math.abs(pixelPositioned[0].heightPct - 3.6) < 0.01);

      const htmlNormalized = renderToStaticMarkup(
        createElement(Modal, {
          record: normalizedRecord,
          initialLocalDataUrl: 'data:image/webp;base64,AAAA',
          onClose: () => {},
        }),
      );
      assert.match(htmlNormalized, /aria-pressed="true"[^>]*data-testid="resume-highlight-toggle"/);
      assert.match(htmlNormalized, /data-testid="resume-highlight-layer"/);
      assert.match(htmlNormalized, /left:28\.66%/);
      assert.match(htmlNormalized, /top:33\.56%/);
      assert.match(htmlNormalized, /resume-hl-corner--inside/);

      // Ensure CSS highlight layer stacking & zero transition: all
      const cssAfter = readFileSync(resolve(DESKTOP_ROOT, 'src/styles/app.css'), 'utf-8');
      assert.doesNotMatch(cssAfter, /transition\s*:\s*all\b/i);
      assert.match(cssAfter, /\.resume-hl-layer\s*\{[^}]*z-index:\s*2/i);
    } finally {
      await vite.close();
    }
  });

  it('Hosting followup card, Step 2 followup triggers, HostingTab all-passed banner, and preview IPC contracts work cleanly', async () => {
    const vite = await createServer({
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { ReplyTab: RTab } = (await vite.ssrLoadModule('/src/components/ReplyTab.tsx')) as {
        ReplyTab: typeof ReplyTab;
      };
      // Req 4: Follow-up card MUST live ONLY in Reply -> Settings, never in Reply -> Records
      const replyRecordsHtml = renderToStaticMarkup(
        createElement(RTab, {
          recordsAccount: '',
          initialSubTab: 'records',
          initialSentRecords: [
            {
              id: 'rep-1',
              timestamp: '2026-12-18 10:00:00',
              candidate_alias: '张测试',
              candidate_name: '张测试',
              job_title: '装配普工',
              question_summary: '白班还是夜班',
              reply_text: '白班为主',
              knowledge_track: '公开轨 (external)',
              wechat_exchanged: true,
              phone_exchanged: true,
              resume_exchanged: true,
              greeted: true,
              greeted_at: '2026-12-18 09:00:00',
              greet_job_title: '装配普工',
              greet_score: 88,
            },
          ],
          replyQueue: {
            pending_count: 0,
            silence_remaining_sec: 0,
            silence_total_sec: 30,
            active_candidate_label: null,
          },
          onNotify: () => {},
        }),
      );
      assert.doesNotMatch(replyRecordsHtml, /data-testid="followup-reply-card"/);
      assert.match(replyRecordsHtml, /已换微信/);
      assert.match(replyRecordsHtml, /已换电话/);
      assert.match(replyRecordsHtml, /已换简历/);
      assert.match(replyRecordsHtml, /已打招呼/);

      const replySettingsHtml = renderToStaticMarkup(
        createElement(RTab, {
          recordsAccount: '',
          initialSubTab: 'settings',
          replyQueue: {
            pending_count: 0,
            silence_remaining_sec: 0,
            silence_total_sec: 30,
            active_candidate_label: null,
          },
          onNotify: () => {},
        }),
      );
      assert.doesNotMatch(replySettingsHtml, /data-testid="followup-reply-card"/);
      const { JobsTab: CloudJobs } = await vite.ssrLoadModule('/src/components/JobsTab.tsx');
      const pausedHtml = renderToStaticMarkup(createElement(CloudJobs, {
        platformStatus: { authenticated: true, offline_mode: false },
        jobs: [], selectedJobId: '', onNotify: () => {},
        selectorCatalog: { items: [{ company_id: 11, company_name: '测试企业',
          jobs: [{ job_id: 22, title: '待恢复岗位', status: 'paused', rag_sync: { rag_ready: false } }] }] },
      }));
      assert.match(pausedHtml, /待恢复岗位<\/span>.*cloud-pill--warn">临时停招/s);
      assert.doesNotMatch(pausedHtml, /sselect__value">待恢复岗位/);

      const { FollowupPanel } = await vite.ssrLoadModule('/src/components/FollowupPanel.tsx');
      const followupHtml = renderToStaticMarkup(createElement(FollowupPanel, {
        isGuestOnline: false, onNotify: () => {},
      }));
      assert.match(followupHtml, /在招呼前进行一轮跟进.*在招呼结束后进行一轮跟进/s);
      assert.match(followupHtml, /data-testid="followup-reply-card"/);
      assert.match(followupHtml, /data-testid="reply-followup-triggers"/);
      assert.match(followupHtml, /跟进回复/);
      assert.match(followupHtml, />今日<\/button>/);
      assert.match(followupHtml, />近三日<\/button>/);
      assert.match(followupHtml, />所有<\/button>/);
      assert.match(followupHtml, /对方已读未回/);
      assert.match(followupHtml, /我方未回/);
      assert.match(followupHtml, /在招呼结束后进行一轮跟进/);
      assert.doesNotMatch(followupHtml, /启动跟进回复|自动跳过【送达】|自动向下翻页扫描|card-body-toolbar/);
      assert.doesNotMatch(followupHtml, /仅只读补抓手机聊天记录/);

      const panelMod = (await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx')) as {
        BossJobMappingPanel: typeof BossJobMappingPanel;
        isValidFollowupTime: typeof ValidTimeFn;
      };
      assert.equal(panelMod.isValidFollowupTime('18:00'), true);
      assert.equal(panelMod.isValidFollowupTime('09:30'), true);
      assert.equal(panelMod.isValidFollowupTime('23:59'), true);
      assert.equal(panelMod.isValidFollowupTime('24:00'), false);
      assert.equal(panelMod.isValidFollowupTime('18:60'), false);
      assert.equal(panelMod.isValidFollowupTime('abc'), false);

      // Req 4: HostingTab / BossJobMappingPanel must NOT render duplicate followup triggers
      const panelHtml = renderToStaticMarkup(
        createElement(panelMod.BossJobMappingPanel, {
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: '',
            base_url_masked: '',
            token_masked: '',
            user: null,
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
            pending_queue_size: 0,
          },
          catalog: null,
          publishedJobs: [
            { key: 'boss-id:1', boss_job_key: 'boss-id:1', title: '电子工程师', status: 'active', status_label: '开放中' },
          ],
          publishedJobsMeta: null,
          open: true,
          onFetchPublishedJobs: async () => {},
          onWakeBoss: async () => {},
          onRefreshCatalog: async () => {},
          onStartHosting: async () => {},
          onNotify: () => {},
        }),
      );
      assert.doesNotMatch(panelHtml, /data-testid="step2-followup-triggers"/);
      assert.doesNotMatch(panelHtml, /在招呼结束后跟进回复/);

      // Req 7: GreetingTab renders 已沟通 + exchange badges when linked
      const { GreetingTab: GTab } = (await vite.ssrLoadModule('/src/components/GreetingTab.tsx')) as {
        GreetingTab: typeof import('../src/components/GreetingTab.tsx').GreetingTab;
      };
      const greetingHtml = renderToStaticMarkup(
        createElement(GTab, {
          recordsAccount: '',
          initialSubTab: 'records',
          initialItems: [
            {
              id: 'run1:abc',
              run_id: 'run1',
              timestamp: '2026-12-18 09:00:00',
              candidate_display_name: '张测试',
              candidate_name: '张测试',
              candidate_alias: '张测试',
              job_title: '装配普工',
              decision: 'sent',
              score: 88,
              hits: ['装配'],
              negative_hits: [],
              reason_code: 'score_pass',
              reason_zh: '符合要求',
              duration_seconds: 1.5,
              ai_decision: 'sent',
              replied: true,
              reply_count: 2,
              wechat_exchanged: true,
              phone_exchanged: false,
              resume_exchanged: true,
            },
          ],
          runStatus: {
            run_id: 'run1',
            phase: 'idle',
            active_job_id: null,
            active_job_title: null,
            target_count: 10,
            stats: { viewed: 1, judged: 1, greeted: 1, skipped: 0, review: 0, takeover: 0, replied: 0, pending_takeover: 0 },
            active_alert: null,
          },
          jobs: [],
          selectedJobId: '',
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: '',
            base_url_masked: '',
            token_masked: '',
            user: null,
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
            pending_queue_size: 0,
          },
          selectorCatalog: null,
          onSelectJobId: () => {},
          onJobUpdated: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(greetingHtml, /已沟通/);
      assert.match(greetingHtml, /已换微信/);
      assert.match(greetingHtml, /已换简历/);
      assert.doesNotMatch(greetingHtml, /已换电话/);

      // HostingTab renders green "自检全部通过" banner when Step 1 is expanded and all items passed
      const hostingMod = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTab;
      };
      const all9 = createDefaultSelfCheckSteps().map((it) => ({
        ...it,
        status: 'passed' as const,
        detail: '正常',
      }));
      const hostingHtml = renderToStaticMarkup(
        createElement(hostingMod.HostingTab, {
          recordsAccount: '',
          bossWindow: {
            attached: true,
            hwnd: 1,
            pid: 1,
            title: 'BOSS',
            mode: 'docked_drawer',
            folded_inward: false,
            is_zoomed: false,
            is_foreground: true,
            dpi_scale: 1,
            boss_running: true,
            boss_visible: true,
            focus_input_mode: false,
          },
          runStatus: {
            phase: 'idle',
            active_job_id: null,
            active_job_title: null,
            target_count: 0,
            completed_count: 0,
            current_step: '待机',
            on_secondary_display: false,
            stats: { viewed: 0, judged: 0, greeted: 0, replied: 0, takeover: 0 },
          },
          jobs: [],
          selectedJobId: '',
          platformStatus: {
            authenticated: true,
            offline_mode: false,
            base_url: '',
            base_url_masked: '',
            token_masked: '',
            user: null,
            ai_profile: null,
            cloud_ai_ready: true,
            active_mapping: null,
            pending_queue_size: 0,
          },
          selectorCatalog: null,
          publishedJobs: [],
          publishedJobsMeta: null,
          // The completion banner is shown only after the backend finishes.
          initialSelfCheckProgress: {
            ok: true,
            running: false,
            checked_at: '19:00:00',
            items: all9,
          },
          onPublishedJobsChange: () => {},
          onSelectJobId: () => {},
          onRunStatusChange: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(hostingHtml, /data-testid="selfcheck-all-passed-banner"/);
      assert.match(hostingHtml, /全部自检项已通过/);
    } finally {
      await vite.close();
    }

    const secondary = normalizeRunStatus({display_revision: 10, display_target: 'secondary'}, await ipc.runStatus());
    const recalled = normalizeRunStatus({display_revision: 11, on_secondary_display: false}, secondary);
    assert.equal(recalled.display_target, 'primary');
    assert.equal(normalizeRunStatus({...secondary}, recalled).on_secondary_display, false);
    assert.equal(normalizeRunStatus({display_revision: 12, display_target: 'secondary'}, recalled).on_secondary_display, true);
    // Preview IPC followup & resume image contracts
    const cfg0 = await ipc.followupConfigGet();
    assert.equal(cfg0.ok, true);
    assert.equal(cfg0.date_range, 'today');
    assert.equal(cfg0.followup_before_greeting, false);
    assert.equal(cfg0.followup_after_greeting, true);
    const pre = await ipc.followupConfigSave({ followup_before_greeting: true });
    assert.equal(pre.config.followup_before_greeting, true);

    const saved = await ipc.followupConfigSave({
      date_range: 'recent_3d',
      followup_at_time_enabled: true,
      followup_at_time: '19:15',
    });
    assert.equal(saved.date_range, 'recent_3d');
    assert.equal(saved.followup_at_time_enabled, true);
    assert.equal(saved.followup_at_time, '19:15');

    const started = await ipc.followupStart({ date_range: 'recent_3d' });
    assert.equal(started.state, 'running');
    const stopped = await ipc.followupStop();
    assert.equal(stopped.state, 'stopped');

    const imgRes = await ipc.runResumeImage('C:\\cache\\resume_demo.webp');
    assert.equal(imgRes.ok, true);
    assert.ok(String(imgRes.data_url || '').startsWith('data:image/'));
  });
});
