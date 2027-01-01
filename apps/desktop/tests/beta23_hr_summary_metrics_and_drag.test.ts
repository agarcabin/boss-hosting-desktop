import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import type {
  BossJobMappingPanel as BossJobMappingPanelType,
  computePointerDropSlot as ComputeDropSlotFn,
  mergeOrderedOpenJobs as MergeOrderedJobsFn,
  reorderItemsBySlot as ReorderBySlotFn,
} from '../src/components/BossJobMappingPanel.tsx';
import type { GreetingTab as GreetingTabType } from '../src/components/GreetingTab.tsx';
import type { HostingTab as HostingTabType } from '../src/components/HostingTab.tsx';
import type { ReplyTab as ReplyTabType } from '../src/components/ReplyTab.tsx';
import type { ResumeScreenshotModal as ResumeScreenshotModalType } from '../src/components/ResumeScreenshotModal.tsx';
import { normalizeRunStatus } from '../src/lib/ipc.ts';
import type {
  BossPublishedJob,
  HrSummaryRecordItem,
  JobConfigItem,
  PlatformStatusResult,
  RunStatusResult,
} from '../src/types/ipc.ts';

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

function makePlatformStatus(): PlatformStatusResult {
  return {
    authenticated: true,
    is_guest: false,
    offline_mode: false,
    base_url: 'https://example.test/platform',
    default_base_url: 'https://example.test/platform',
    using_default_base_url: true,
    base_url_masked: 'https://example.test/platform',
    token_masked: 'tok_****',
    user: {
      id: 1,
      username: 'hr_demo',
      display_name: '测试专员',
      role: 'recruiter',
      team_id: null,
      team_name: '招聘组',
      is_active: true,
    },
    ai_profile: null,
    cloud_ai_ready: true,
    rag_profile: null,
    cloud_rag_ready: true,
    active_mapping: null,
    active_wordbook: null,
    pending_queue_size: 0,
  };
}

describe('0.3.1-beta.23 HR 10-item summary, session defaults, real-time metrics & Pointer Events job drag', () => {
  it('defaults HostingTab, GreetingTab, and ReplyTab to 本次 (session/recent) with clean empty state and zero transition:all', async () => {
    const cssSrc = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'styles', 'app.css'), 'utf-8');
    assert.doesNotMatch(cssSrc, /transition\s*:\s*all\b/i, 'app.css must maintain zero transition: all');

    const greetingSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'GreetingTab.tsx'),
      'utf-8',
    );
    const replySrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'ReplyTab.tsx'),
      'utf-8',
    );
    const resumeModalSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'ResumeScreenshotModal.tsx'),
      'utf-8',
    );
    assert.match(greetingSrc, /useState<RecordScope>\(savedView\?\.scope \?\? 'recent'\)/);
    assert.match(replySrc, /useState<RecordScope>\('recent'\)/);
    assert.match(
      resumeModalSrc,
      /const \[showHighlights, setShowHighlights\] = useState<boolean>\(true\)/,
      'ResumeScreenshotModal must default keyword highlight overlay to checked (true)',
    );

    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTabType;
      };
      const { GreetingTab } = (await vite.ssrLoadModule('/src/components/GreetingTab.tsx')) as {
        GreetingTab: typeof GreetingTabType;
      };
      const { ReplyTab } = (await vite.ssrLoadModule('/src/components/ReplyTab.tsx')) as {
        ReplyTab: typeof ReplyTabType;
      };

      const idleRun: RunStatusResult = {
        phase: 'running',
        records_account: 'acc-1',
        active_job_id: 'cloud:11',
        active_job_title: '电子测试工程师',
        target_count: 10,
        completed_count: 0,
        current_step: '待机中',
        on_secondary_display: false,
        stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0, skipped: 0, review: 0 },
        metrics_by_scope: {
          session: { viewed: 0, judged: 0, greeted: 0, skipped: 0, review: 0, replied: 0, pending_takeover: 0 },
          today: { viewed: 8, judged: 12, greeted: 3, skipped: 5, review: 1, replied: 4, pending_takeover: 1 },
          total: { viewed: 30, judged: 45, greeted: 12, skipped: 18, review: 2, replied: 15, pending_takeover: 1 },
        },
        recent_hr_records_by_scope: { session: [], today: [], total: [] },
      };

      const hostingIdleHtml = renderToStaticMarkup(
        createElement(HostingTab, {
          recordsAccount: 'acc-1',
          bossWindow: {
            attached: true,
            hwnd: 100,
            pid: 200,
            title: 'BOSS直聘',
            mode: 'docked_drawer',
            folded_inward: false,
            is_zoomed: true,
            is_foreground: true,
            dpi_scale: 1.75,
            boss_running: true,
            boss_visible: true,
            focus_input_mode: false,
            is_pinned: true,
            is_fullscreen_embedded: true,
            dock_side: 'right_external',
          },
          runStatus: idleRun,
          jobs: [],
          selectedJobId: '',
          platformStatus: makePlatformStatus(),
          selectorCatalog: { items: [] },
          publishedJobs: [],
          publishedJobsMeta: null,
          onPublishedJobsChange: () => {},
          onSelectJobId: () => {},
          onRunStatusChange: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(hostingIdleHtml, /data-scope="session"/);
      assert.match(hostingIdleHtml, /data-metric="judged">0</);
      assert.match(hostingIdleHtml, /data-metric="viewed">0</);
      assert.match(hostingIdleHtml, /最近 10 条 · 暂无/);

      const greetingHtml = renderToStaticMarkup(
        createElement(GreetingTab, {
          recordsAccount: 'acc-1',
          runStatus: idleRun,
          jobs: [],
          selectedJobId: '',
          platformStatus: makePlatformStatus(),
          selectorCatalog: { items: [] },
          onSelectJobId: () => {},
          onJobUpdated: () => {},
          onRefreshSelectorCatalog: async () => {},
          onRefreshEffectiveWordbook: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );
      assert.match(greetingHtml, /aria-pressed="true"[^>]*>本次</);

      const replyHtml = renderToStaticMarkup(
        createElement(ReplyTab, {
          recordsAccount: 'acc-1',
          replyQueue: {
            pending_count: 0,
            silence_remaining_sec: 0,
            silence_total_sec: 30,
            active_candidate_label: null,
          },
          onNotify: () => {},
        }),
      );
      assert.match(replyHtml, /aria-pressed="true"[^>]*>本次</);
    } finally {
      await vite.close();
    }
  });

  it('renders 10 mixed greeting + reply HR summary records in HostingTab with minimal header and jump links', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { HostingTab } = (await vite.ssrLoadModule('/src/components/HostingTab.tsx')) as {
        HostingTab: typeof HostingTabType;
      };
      const { ResumeScreenshotModal } = (await vite.ssrLoadModule(
        '/src/components/ResumeScreenshotModal.tsx',
      )) as { ResumeScreenshotModal: typeof ResumeScreenshotModalType };

      const mixedTen: HrSummaryRecordItem[] = Array.from({ length: 10 }, (_, idx) => {
        const isReply = idx % 2 === 0;
        const n = idx + 1;
        return isReply
          ? {
              id: `reply:r-${n}`,
              kind: 'reply',
              type_label: '回复',
              status_code: idx === 0 ? 'followup_replied' : idx === 2 ? 'takeover' : 'replied',
              status_label: idx === 0 ? '跟进回复' : idx === 2 ? '待接管' : '已回复',
              status_tone: idx === 2 ? 'review' : 'sent',
              candidate_name: `合成候选人${n}号`,
              job_title: '硬件测试工程师',
              timestamp: '2026-12-20T10:20:00+08:00',
              time_label: `10:${20 + idx}`,
              summary_zh: idx === 0 ? '已换微信｜您好，已发送岗位详情' : '您好，双休五险一金齐全',
              exchange_badges: idx === 0 ? ['已换微信'] : [],
              reply_record: {
                id: `r-${n}`,
                timestamp: '2026-12-20T10:20:00+08:00',
                candidate_alias: `合成候选人${n}号`,
                candidate_name: `合成候选人${n}号`,
                job_title: '硬件测试工程师',
                question_summary: '请问福利待遇？',
                reply_text: '您好，双休五险一金齐全',
                knowledge_track: '公开轨 (external)',
              },
            }
          : {
              id: `greet:g-${n}`,
              kind: 'greeting',
              type_label: '招呼',
              status_code: 'sent',
              status_label: '已招呼',
              status_tone: 'sent',
              candidate_name: `合成牛人${n}号`,
              job_title: '电子测试工程师',
              timestamp: '2026-12-20T10:15:00+08:00',
              time_label: `10:${10 + idx}`,
              summary_zh: '命中电子简历正向词库且分值达标，符合要求',
              exchange_badges: [],
              greeting_record: {
                id: `g-${n}`,
                run_id: 'run-1',
                timestamp: '2026-12-20T10:15:00+08:00',
                candidate_alias: `合成牛人${n}号`,
                candidate_name: `合成牛人${n}号`,
                candidate_display_name: `合成牛人${n}号`,
                job_title: '电子测试工程师',
                decision: 'sent',
                score: 88,
                hits: ['示波器', '万用表'],
                negative_hits: [],
                reason_code: 'hr_job_eligible',
                reason_zh: '命中电子简历正向词库且分值达标，符合要求',
                duration_seconds: 3.2,
                ai_decision: 'suitable',
                resume_highlights: {
                  version: 1,
                  image_width: 800,
                  image_height: 1000,
                  items: [
                    {
                      keyword: '示波器',
                      kind: 'positive',
                      score_delta: 20,
                      label: '+20',
                      source_text: '示波器',
                      x: 100,
                      y: 200,
                      w: 80,
                      h: 24,
                    },
                  ],
                },
              },
            };
      });

      const normalized = normalizeRunStatus(
        {
          phase: 'running',
          records_account: 'acc-1',
          active_job_id: 'cloud:11',
          active_job_title: '电子测试工程师',
          target_count: 20,
          completed_count: 5,
          current_step: '正在查看候选人简历（已打招呼 5/20）',
          on_secondary_display: false,
          stats: { judged: 9, viewed: 7, greeted: 5, replied: 5, takeover: 1, skipped: 2, review: 1, pending_takeover: 1 },
          recent_hr_records_by_scope: {
            session: mixedTen,
            today: mixedTen,
            total: mixedTen,
          },
        },
        {
          phase: 'idle',
          active_job_id: null,
          active_job_title: null,
          target_count: 25,
          completed_count: 0,
          current_step: '待机中',
          on_secondary_display: false,
          stats: { judged: 0, viewed: 0, greeted: 0, replied: 0, takeover: 0 },
        },
      );

      const html = renderToStaticMarkup(
        createElement(HostingTab, {
          recordsAccount: 'acc-1',
          bossWindow: {
            attached: true,
            hwnd: 100,
            pid: 200,
            title: 'BOSS直聘',
            mode: 'docked_drawer',
            folded_inward: false,
            is_zoomed: true,
            is_foreground: true,
            dpi_scale: 1.75,
            boss_running: true,
            boss_visible: true,
            focus_input_mode: false,
            is_pinned: true,
            is_fullscreen_embedded: true,
            dock_side: 'right_external',
          },
          runStatus: normalized,
          jobs: [],
          selectedJobId: '',
          platformStatus: makePlatformStatus(),
          selectorCatalog: { items: [] },
          publishedJobs: [],
          publishedJobsMeta: null,
          onOpenGreetingRecords: () => {},
          onOpenReplyRecords: () => {},
          onPublishedJobsChange: () => {},
          onSelectJobId: () => {},
          onRunStatusChange: () => {},
          onRefreshSelectorCatalog: async () => {},
          onMappingConfirmed: () => {},
          onOpenAuthGate: () => {},
          onNotify: () => {},
        }),
      );

      assert.match(html, /最近 10 条/);
      assert.match(html, /data-testid="hosting-open-greeting-records-link"[^>]*>招呼记录/);
      assert.match(html, /data-testid="hosting-open-reply-records-link"[^>]*>回复记录/);
      assert.equal((html.match(/data-record-kind="reply"/g) ?? []).length, 5);
      assert.equal((html.match(/data-record-kind="greeting"/g) ?? []).length, 5);
      assert.match(html, /跟进回复/);
      assert.match(html, /待接管/);
      assert.match(html, /已换微信/);
      assert.match(html, /合成候选人1号/);
      assert.match(html, /合成牛人2号/);

      const skipped = renderToStaticMarkup(createElement(ResumeScreenshotModal, {
        record: { ...mixedTen[1]!.greeting_record!, decision: 'skipped', score: null,
          reason_code: 'resume_card_reacquire_unverified', reason_zh: '推荐页候选人卡片滚动重定位未确认，已跳过',
          resume_image_path: null, resume_image_url: null, resume_summary: null, duration_seconds: 3.75 },
        onClose: () => {},
      }));
      assert.match(skipped, /卡片定位失败/);
      assert.match(skipped, /3.75 秒/);
      assert.match(skipped, /未进入简历评分/);
      assert.doesNotMatch(skipped, /结构化摘要模式|转人工复核/);
      // ResumeScreenshotModal renders with keyword highlights enabled (checked) by default
      const modalHtml = renderToStaticMarkup(
        createElement(ResumeScreenshotModal, {
          record: mixedTen[1]!.greeting_record!,
          initialLocalDataUrl: 'data:image/webp;base64,UklGRh4AAABXRUJQVlA4TBEAAAAvAAAAAAfQ//73v/+BiOh/AAA=',
          onClose: () => {},
        }),
      );
      assert.match(modalHtml, /aria-pressed="true"[^>]*data-testid="resume-highlight-toggle"/);
      assert.match(modalHtml, /data-testid="resume-highlight-layer"/);
    } finally {
      await vite.close();
    }
  });

  it('keeps previous cards editable on failed or partial scans without replacing a different listing', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT, server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const { compareSavedJobs, restoredBinding, BossJobMappingPanel } =
        await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx');
      const meta = { ok: true, boss_account_id: 'a', account_label: '示例账号' };
      const jobs = [{ key: 'boss-id:1', title: '合成改名' }, { key: 'boss-id:3', title: '合成乙' }];
      const items = [{ key: 'boss-id:1', title: '合成甲', id: '1' },
        { key: 'boss-id:2', title: '合成丙', id: '2', display: '本机旧岗位', mapped:true }];
      const lists = [{ account_id: 'a', account_label: meta.account_label, items, saved_at: '' }];
      const compare = (changes = {}) => compareSavedJobs(jobs, { ...meta, ...changes }, lists);
      assert.deepEqual([...compare().badges], [['boss-id:3', '本次新增']]);
      assert.equal(compareSavedJobs(jobs, meta, []).badges.size, 0);
      assert.equal(compareSavedJobs([{key:'new',title:'合成 丙'}], meta, lists).badges.size, 0);
      assert.deepEqual(compareSavedJobs([], meta, lists).missing, [items[1]]);
      assert.equal(compareSavedJobs(jobs, {...meta,previous_job_list:lists[0]}, []).badges.get('boss-id:3'), '本次新增');
      assert.deepEqual(compare().missing, [items[1]]);
      assert.deepEqual(compare({boss_account_id:'b'}).missing, []);
      assert.equal(compare({daily_cached:true}).badges.size, 0);
      assert.equal(compare({scope_unverified:true}).badges.size, 0);
      const duplicate = compareSavedJobs([{key:'x', title:'合成丙'}, {key:'y', title:'合成丙'}], meta, lists);
      assert.equal(duplicate.badges.size, 0);
      const platformStatus = { ...makePlatformStatus(), saved_job_lists: lists };
      const render = (publishedJobs: unknown[], publishedJobsMeta: unknown) => renderToStaticMarkup(
        createElement(BossJobMappingPanel, { platformStatus, publishedJobs, publishedJobsMeta, open:true }));
      const html = render(jobs, meta);
      assert.match(html, /本次未识别 1 岗/);
      assert.match(html, /本机旧岗位/);
      assert.match(html, /<details class="job-history">/);
      assert.match(html, /aria-label="还原 本机旧岗位"[^>]*>还原<\/button>/);
      const prior = {...items[1], company:'示例企业', position:'测试岗位'};
      const companies = [{company_id:5,company_name:prior.company,jobs:[{job_id:8,title:prior.position}]}];
      const original = {boss_job_id:'2',boss_account_id:'a',company_id:5,job_id:7};
      assert.deepEqual(restoredBinding(prior, companies, [], lists[0]), {companyId:5,jobId:8});
      assert.deepEqual(restoredBinding(prior, companies, [original], lists[0]), {companyId:5,jobId:7});
      assert.equal(restoredBinding(prior, [], [{...original,boss_account_id:'b'}], lists[0]), null);
      assert.equal(restoredBinding(prior, [], [{...original,boss_job_id:'1'}], lists[0]), null);
      assert.equal(restoredBinding(prior, companies, [original,{...original,job_id:8}], lists[0]), null);
      assert.equal(restoredBinding(prior, [...companies,{...companies[0],company_id:6}], [], lists[0]), null);
      assert.equal((html.match(/data-job-key=/g) || []).length, 2);
      const offline = render([], null);
      assert.equal((offline.match(/data-origin="上次保存"/g) || []).length, 1);
      assert.equal((html.match(/data-origin="本次新增"/g) || []).length, 1);
      assert.doesNotMatch(html, /boss-map-row__pair"><span class="job-origin"/);
      assert.equal((offline.match(/data-job-key=/g) || []).length, 2);
      assert.match(offline, /本机旧岗位/);
      assert.doesNotMatch(render([], {...meta, ok:false, boss_account_id:'b'}), /data-job-key=/);
      const partial = render(jobs.slice(0,1), {...meta, partial:true});
      assert.equal((partial.match(/data-job-key=/g) || []).length, 2);
      assert.match(partial, /data-origin="上次保存"/);
      assert.equal((render(jobs, {...meta, partial:true}).match(/data-job-key=/g) || []).length, 3);
    } finally {
      await vite.close();
    }
  });

  it('restores unbound drafts as normal manual cards only for the original platform user', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT, server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    try {
      const { BossJobMappingPanel } = await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx');
      const account = makePlatformStatus();
      const key = 'unbound-job-titles:' + JSON.stringify([account.base_url, account.user!.id, account.user!.username]);
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
        getItem: (k: string) => k === key ? JSON.stringify(['合成岗位草稿', '合成岗位草稿', 4, '']) : null,
      }});
      const render = (platformStatus: PlatformStatusResult) => renderToStaticMarkup(createElement(
        BossJobMappingPanel, { platformStatus, open: true, publishedJobs: [], jobConfigs: [] },
      ));
      const result = render(account);
      assert.doesNotMatch(result, /data-origin=/);
      assert.match(result, /合成岗位草稿/);
      assert.match(result, /data-job-key="manual:/);
      assert.match(result, /boss-map-drag-handle/);
      assert.doesNotMatch(render({ ...account, user: { ...account.user!, id: 25 } }), /合成岗位草稿/);
    } finally {
      if (original) Object.defineProperty(globalThis, 'localStorage', original);
      else Reflect.deleteProperty(globalThis, 'localStorage');
      await vite.close();
    }
  });

  it('reorders job mapping cards via Pointer Events drag helpers without HTML5 draggable and preserves order on refresh', async () => {
    const panelSrc = fs.readFileSync(
      path.join(DESKTOP_ROOT, 'src', 'components', 'BossJobMappingPanel.tsx'),
      'utf-8',
    );
    assert.doesNotMatch(
      panelSrc,
      /\bdraggable\s*=/,
      'BossJobMappingPanel must NOT use HTML5 draggable (conflicts with Tauri/WebView2)',
    );
    assert.match(panelSrc, /onPointerDown=/);
    assert.match(panelSrc, /onPointerMove=/);
    assert.match(panelSrc, /onPointerUp=/);

    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const {
        BossJobMappingPanel,
        reorderItemsBySlot,
        computePointerDropSlot,
        mergeOrderedOpenJobs,
      } = (await vite.ssrLoadModule('/src/components/BossJobMappingPanel.tsx')) as {
        BossJobMappingPanel: typeof BossJobMappingPanelType;
        reorderItemsBySlot: typeof ReorderBySlotFn;
        computePointerDropSlot: typeof ComputeDropSlotFn;
        mergeOrderedOpenJobs: typeof MergeOrderedJobsFn;
      };

      assert.deepEqual(reorderItemsBySlot(['A', 'B', 'C'], 2, 0), ['C', 'A', 'B']);
      assert.deepEqual(reorderItemsBySlot(['A', 'B', 'C'], 0, 3), ['B', 'C', 'A']);
      assert.deepEqual(reorderItemsBySlot(['A', 'B', 'C'], 1, 1), ['A', 'B', 'C']);
      assert.deepEqual(reorderItemsBySlot(['A', 'B', 'C'], 1, 2), ['A', 'B', 'C']);

      assert.equal(computePointerDropSlot(90, [120, 220, 320]), 0);
      assert.equal(computePointerDropSlot(175, [120, 220, 320]), 1);
      assert.equal(computePointerDropSlot(360, [120, 220, 320]), 3);

      const rawFetched: BossPublishedJob[] = [
        { key: 'boss-id:1', boss_job_key: 'boss-id:1', title: '岗位甲', status: 'active',
          company: '示例公司...', city: '示例市', salary: '5-6K', metrics_available: true,
          viewed_me_count: 34, chatted_count: 29, interested_count: 0 },
        { key: 'boss-id:4', boss_job_key: 'boss-id:4', title: '新拉取岗位丁', status: 'active' },
        { key: 'boss-id:2', boss_job_key: 'boss-id:2', title: '岗位乙', status: 'active' },
        { key: 'boss-id:3', boss_job_key: 'boss-id:3', title: '岗位丙', status: 'active' },
      ];
      const savedConfigs: JobConfigItem[] = [
        {
          boss_job_key: 'boss-id:3',
          boss_published_title: '岗位丙',
          company_id: 1,
          cloud_job_id: 301,
          auto_reply: true,
          auto_greet: true,
          greet_target: 15,
        },
        {
          boss_job_key: 'boss-id:1',
          boss_published_title: '岗位甲',
          company_id: 1,
          cloud_job_id: 101,
          auto_reply: true,
          auto_greet: true,
          greet_target: 10,
        },
        {
          boss_job_key: 'boss-id:2',
          boss_published_title: '岗位乙',
          company_id: 1,
          cloud_job_id: 201,
          auto_reply: false,
          auto_greet: true,
          greet_target: 5,
        },
      ];
      const merged = mergeOrderedOpenJobs(rawFetched, savedConfigs, []);
      assert.deepEqual(
        merged.map((j) => j.title),
        ['岗位丙', '岗位甲', '岗位乙', '新拉取岗位丁'],
      );

      const panelHtml = renderToStaticMarkup(
        createElement(BossJobMappingPanel, {
          platformStatus: makePlatformStatus(),
          catalog: { items: [{ company_id: 1, company_name: '合成企业', company_code: 'demo', company_color: '#60A493', jobs: [] }] },
          publishedJobs: rawFetched,
          publishedJobsMeta: {
            ok: true,
            total_count: 4,
            active_count: 4,
            account_label: '测试账号',
          },
          jobConfigs: savedConfigs,
          open: true,
          onFetchPublishedJobs: async () => {},
          onWakeBoss: async () => {},
          onRefreshCatalog: async () => {},
          onStartHosting: async () => {},
          onNotify: () => {},
        }),
      );
      assert.match(panelHtml, /待映射岗位优先显示/);
      assert.deepEqual([...panelHtml.matchAll(/--company-color:(#[0-9A-F]{6})/g)].map(m => m[1]).sort(),
        ['#60A493', '#60A493', '#60A493', '#95A6B6']);
      assert.doesNotMatch(panelHtml, /data-tint=/);
      assert.doesNotMatch(panelHtml, /本机企业|示例公司|示例市|5-6K/);
      assert.match(panelHtml, /看过我 34，沟通过 29，感兴趣 0/);
      assert.match(panelHtml, /刷新本地岗位.*刷新云端岗位.*手动添加岗位/s);
      assert.equal((panelHtml.match(/class="boss-map-drag-handle"/g) ?? []).length, 4);
      assert.match(panelHtml, /⋮⋮/);
      const title = panelHtml.indexOf('class="boss-map-row__title"');
      const mapping = panelHtml.indexOf('class="mapping-toggle"');
      const handle = panelHtml.indexOf('class="boss-map-drag-handle"');
      assert.ok(title >= 0 && title < mapping && mapping < handle);
      assert.equal((panelHtml.match(/class="mapping-toggle" aria-expanded="false"/g) ?? []).length, 4);
      assert.equal((panelHtml.match(/class="greet-stepper__input"/g) ?? []).length, 4);
      assert.doesNotMatch(panelHtml, /role="combobox"/);
    } finally {
      await vite.close();
    }
  });
});
