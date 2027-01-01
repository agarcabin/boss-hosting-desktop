import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

import type { HudBarApp as HudBarAppType, resolveHudStatus as ResolveHudStatusFn } from '../src/components/HudBarApp.tsx';
import type { ReplyTab as ReplyTabType } from '../src/components/ReplyTab.tsx';
import type {
  formatReplySource as FormatReplySourceFn,
  resolveExchangedInfo as ResolveExchangedInfoFn,
} from '../src/lib/recordMeta.ts';
import type { ActiveAlert, RunStatusResult } from '../src/types/ipc.ts';

const DESKTOP_ROOT = path.resolve(import.meta.dirname, '..');

function makeRun(phase: RunStatusResult['phase']): RunStatusResult {
  return {
    phase,
    active_job_id: 'job-1',
    active_job_title: '数控工',
    target_count: 32,
    completed_count: 5,
    current_step: phase === 'running' ? '正在筛选推荐候选人' : phase === 'paused' ? '已手动暂停' : '待机中',
    on_secondary_display: true,
    stats: { judged: 6, viewed: 8, greeted: 5, replied: 2, takeover: 1, skipped: 2, review: 1 },
  };
}

function makeAlert(code: ActiveAlert['code'] = 'human_verification_required'): ActiveAlert {
  return {
    severity: 'critical',
    code,
    title: '检测到人机验证，已冻结托管',
    detail: '请召回主屏完成安全验证后再恢复',
    requires_manual_resume: true,
    play_sound: true,
    send_toast: true,
    boss_on_secondary_display: true,
    detected_at: '2026-12-19T00:10:00Z',
  };
}

describe('0.3.1-beta.13 HUD auto-collapse hairline + 3-color status & reply UI updates', () => {
  it('resolves HUD 3-color status tones and renders collapsed hairline & expanded capsule modes', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const hudMod = (await vite.ssrLoadModule('/src/components/HudBarApp.tsx')) as {
        HudBarApp: typeof HudBarAppType;
        resolveHudStatus: typeof ResolveHudStatusFn;
      };

      const { greetingEstimate } = await vite.ssrLoadModule('/src/lib/greetingEstimate.ts');
      const run = { ...makeRun('running'), run_id: 'progress', target_count: 100 };
      const start = greetingEstimate({ ...run, completed_count: 0 });
      assert.equal(start.completed, 0);
      assert.equal(start.percent, 6);
      const halfway = greetingEstimate({ ...run, completed_count: 50 });
      assert.equal(halfway.percent, 53);
      assert.equal(halfway.percent, greetingEstimate({ ...run, completed_count: 50, active_seconds: 900,
        greeting_eta_seconds: 10 }).percent);
      assert.ok(greetingEstimate({ ...run, completed_count: 99 }).percent < 100);
      const done = greetingEstimate({ ...run, completed_count: 100 });
      assert.equal(done.percent, 100);
      assert.equal(done.sweeping, false);
      assert.equal(greetingEstimate({ ...run, phase: 'paused' }).sweeping, false);
      const replyRun = { ...run, hosting_mode: 'reply_only', run_id: null, target_count: 0 };
      const { describeHud } = await vite.ssrLoadModule('/src/components/HudBarApp.tsx');
      assert.equal(describeHud(replyRun, null, null, true).detail, '会话末尾有系统提示，已跳过');
      assert.equal(describeHud({ ...replyRun, reply_processing: true }, null, null, true).detail, '正在回复');
      assert.equal(describeHud(replyRun, null).detail, '等待新消息');
      assert.doesNotMatch(describeHud(replyRun, makeAlert(), null, true).detail, /已跳过/);
      assert.equal(greetingEstimate(replyRun).percent, 100);
      const leftover = { ...replyRun, total_greet_target: 6, remaining_count: 0,
        reply_handoff: { reason: 'max_views_reached', max_views: 300, target: 20 } };
      const balance = greetingEstimate(leftover);
      assert.equal(balance.left, 6);
      assert.equal(balance.completed, 14);
      assert.equal(balance.percent, 70);
      assert.match(balance.label, /300 人查看上限.*剩余招呼 6 人/);
      assert.equal(greetingEstimate({ ...leftover, reply_processing: true }).left, 6);
      assert.equal(greetingEstimate({ ...leftover, total_greet_target: 0 }).reason, '');
      assert.equal(greetingEstimate({ ...replyRun, remaining_count: 6 }).left, 6);
      assert.equal(greetingEstimate(replyRun).replyState, 'waiting');
      assert.equal(greetingEstimate({ ...replyRun, reply_processing: true }).replyState, 'busy');
      assert.equal(greetingEstimate({ ...replyRun, reply_processing: false }).replyState, 'waiting');
      assert.equal(greetingEstimate({ ...replyRun, phase: 'paused' }), null);
      for (const expanded of [false, true]) {
        const html = renderToStaticMarkup(createElement(hudMod.HudBarApp, {
          initialExpanded: expanded, initialRunStatus: { ...run, completed_count: 0 }, initialAlert: null,
        }));
        assert.match(html, /data-sweeping="true"/);
        assert.match(html, /width:6%/);
        for (const processing of [false, true, false]) {
          const replyHtml = renderToStaticMarkup(createElement(hudMod.HudBarApp, {
            initialExpanded: expanded, initialRunStatus: { ...replyRun, reply_processing: processing }, initialAlert: null,
          }));
          assert.match(replyHtml, /width:100%/);
          assert.match(replyHtml, processing ? /data-reply="busy"/ : /data-reply="waiting"/);
          assert.doesNotMatch(replyHtml, /data-sweeping="true"/);
        }
      }

      // A stale pause reason or unrecognized step must never masquerade as the phase.
      for (const expanded of [true, false]) {
        for (const phase of ['running', 'paused', 'running'] as const) {
          const paused = phase === 'paused';
          const html = renderToStaticMarkup(createElement(hudMod.HudBarApp, {
            initialExpanded: expanded, initialRunStatus: {
              ...run, phase, hosting_mode: 'combined', target_count: 36, completed_count: 9,
              current_step: paused ? '正在筛选推荐候选人' : 'read_resume', pause_reason: 'manual',
              greeting_eta_seconds: 1380, active_seconds: 3723,
            },
          }));
          assert.match(html, new RegExp('data-hud-tone="' + phase + '"'));
          assert.match(html, new RegExp('title="' + (paused ? '已暂停' : '运行中') + '.*剩余 27 人 · 预计剩余 23 分钟'));
          assert.match(html, new RegExp('data-sweeping="' + !paused + '"'));
          assert.match(html, /width:29.5%/);
          assert.match(html, /预计剩余 23 分钟 · 已运行 1:02:03/);
          if (expanded) assert.match(html, /role="timer"[^>]*>已运行 <b>1:02:03<\/b>/);
          if (expanded) {
            assert.match(html, new RegExp('hud-led--' + phase));
            assert.match(html, paused ? /title="继续托管"/ : /title="暂停托管"/);
            assert.match(html, paused ? />继续<\/span>/ : />暂停<\/span>/);
          }
          assert.doesNotMatch(html, paused ? /正在筛选推荐候选人|运行中/ : /已暂停|已手动暂停/);
        }
      }
      const next = { start_time: '06:00', is_tomorrow: true, mode_label: '打招呼 + 回复' };
      const plan = { enabled: true, active: false, next_slot: next, next_greet: next };
      const renderPlan = (run: RunStatusResult, overrides: object = {}, alert: ActiveAlert | null = null) =>
        renderToStaticMarkup(createElement(hudMod.HudBarApp, {
          initialExpanded: true,
          initialRunStatus: run,
          initialAlert: alert,
          initialScheduleStatus: { ...plan, ...overrides } as import('../src/types/ipc.ts').HostingScheduleStatus,
        }));
      const pausedReply = renderPlan({ ...makeRun('paused'), hosting_mode: 'reply_only' });
      assert.match(pausedReply, /data-reply="paused"/);
      assert.match(pausedReply, /继续托管/);
      assert.doesNotMatch(pausedReply, /正在回复|等待消息/);
      const noEta = renderPlan({ ...run, phase: 'paused', current_step: '正在筛选推荐候选人' });
      assert.doesNotMatch(noEta, /正在估算|正在筛选/);
      assert.match(noEta, /已暂停 · 剩余 95 人/);
      const waiting = renderPlan(makeRun('idle'));
      assert.doesNotMatch(waiting, /已运行|role="timer"/);
      assert.match(renderPlan({ ...makeRun('paused'), active_seconds: 65 }), /已运行 <b>01:05/);
      assert.match(renderPlan({ ...makeRun('running'), active_seconds: 0, hosting_mode: 'reply_only' }), /已运行 <b>00:00/);
      assert.match(waiting, /定时待机/);
      assert.match(waiting, /明日 06:00 开始/);
      assert.doesNotMatch(waiting, /未选定岗位|数控工/);
      const replying = renderPlan({ ...makeRun('running'), hosting_mode: 'reply_only' },
        { active: true, reply_scope: 'all_day' });
      assert.match(replying, /全天回复中/);
      assert.match(replying, /明日 06:00 打招呼/);
      assert.match(renderPlan({ ...makeRun('running'), hosting_mode: 'combined' }), /招呼 \+ 回复/);
      assert.match(renderPlan(makeRun('idle'), { manual_stopped_current: true }), /已手动停止/);
      assert.match(renderPlan({ ...makeRun('paused'), pause_reason: 'login_expired' }), /登录失效/);
      assert.match(renderPlan(makeRun('idle'), {}, makeAlert()), /异常告警/);
      assert.doesNotMatch(renderPlan(makeRun('idle'), {}, makeAlert()), /定时待机/);

      // Green: running
      assert.deepEqual(hudMod.resolveHudStatus(makeRun('running'), null), {
        tone: 'running',
        label: '托管中',
        isCriticalAlert: false,
      });
      // Yellow: paused & idle/waiting
      assert.deepEqual(hudMod.resolveHudStatus(makeRun('paused'), null), {
        tone: 'paused',
        label: '已暂停',
        isCriticalAlert: false,
      });
      assert.deepEqual(hudMod.resolveHudStatus(makeRun('idle'), null), {
        tone: 'paused',
        label: '待机中',
        isCriticalAlert: false,
      });
      // Red: error/frozen/captcha phase & critical/captcha alert
      assert.equal(hudMod.resolveHudStatus(makeRun('error'), null).tone, 'alert');
      assert.equal(hudMod.resolveHudStatus({ phase: 'frozen' as RunStatusResult['phase'] }, null).tone, 'alert');
      assert.equal(hudMod.resolveHudStatus({ phase: 'captcha' as RunStatusResult['phase'] }, null).tone, 'alert');
      assert.equal(hudMod.resolveHudStatus(makeRun('running'), makeAlert()).tone, 'alert');
      assert.equal(hudMod.resolveHudStatus(makeRun('running'), makeAlert()).label, '异常告警');

      // Collapsed hairline renders left 3-color indicator and hides expanded buttons
      for (const [phase, alert, expectedTone] of [
        ['running', null, 'running'],
        ['paused', null, 'paused'],
        ['running', makeAlert(), 'alert'],
      ] as const) {
        const collapsedHtml = renderToStaticMarkup(
          createElement(hudMod.HudBarApp, {
            initialExpanded: false,
            initialRunStatus: makeRun(phase),
            initialAlert: alert,
          }),
        );
        assert.match(collapsedHtml, /data-hud-mode="collapsed"/);
        assert.match(collapsedHtml, new RegExp(`data-hud-tone="${expectedTone}"`));
        assert.match(collapsedHtml, new RegExp(`hud-strip__status--${expectedTone}`));
        assert.doesNotMatch(collapsedHtml, /切回主屏/);
      }

      // Expanded mode renders full capsule with matching left 3-color LED and actions
      const expandedRunningHtml = renderToStaticMarkup(
        createElement(hudMod.HudBarApp, {
          initialExpanded: true,
          initialRunStatus: makeRun('running'),
          initialAlert: null,
        }),
      );
      assert.match(expandedRunningHtml, /data-hud-mode="expanded"/);
      assert.match(expandedRunningHtml, /hud-led--running/);
      assert.match(expandedRunningHtml, /托管中/);
      assert.match(expandedRunningHtml, /暂停/);
      assert.match(expandedRunningHtml, /切回主屏/);

      const expandedAlertHtml = renderToStaticMarkup(
        createElement(hudMod.HudBarApp, {
          initialExpanded: true,
          initialRunStatus: makeRun('paused'),
          initialAlert: makeAlert(),
        }),
      );
      assert.match(expandedAlertHtml, /data-hud-mode="expanded"/);
      assert.match(expandedAlertHtml, /hud-led--alert/);
      assert.match(expandedAlertHtml, /召回主屏处理/);

      // CSS guarantees red alert indicator, yellow paused indicator, green running indicator
      const cssText = fs.readFileSync(path.join(DESKTOP_ROOT, 'src', 'styles', 'app.css'), 'utf8');
      assert.ok(cssText.includes('.hud-strip .hud-strip__status--running[data-sweeping="true"]::after'));
      assert.ok(cssText.includes('.hud-estimate .greeting-fill[data-sweeping="true"]::after'));
      assert.match(cssText, /\.greeting-fill, \.hud-strip__status\s*\{[^}]*position: relative;[^}]*overflow: hidden;/);
      assert.doesNotMatch(cssText, /(?:\.hud-strip|\.hosting-progress):has\([^)]*data-sweeping[^)]*\)::after/);
      assert.ok(cssText.includes('animation: hud-greeting-sweep 10s linear infinite'));
      assert.match(cssText, /\.hud-strip\s*\{/);
      assert.match(cssText, /\.hud-strip__status--running\s*\{[^}]*#22c55e/i);
      assert.match(cssText, /\.hud-strip__status--paused\s*\{[^}]*#f59e0b/i);
      assert.match(cssText, /\.hud-strip__status--alert\s*\{[^}]*#ef4444/i);
      assert.match(cssText, /\.hud-capsule\[data-hud-tone="paused"\] \.greeting-fill,[^{]*\{[^}]*#f59e0b/i);
      assert.match(cssText, /\.hud-capsule\[data-hud-tone="running"\] \.greeting-fill,[^{]*\{[^}]*#22c55e/i);
      assert.match(cssText, /\.hud-led--alert\s*\{[^}]*#ef4444/i);
    } finally {
      await vite.close();
    }
  });

  it('renames reply source labels to 托管回复/人工回复 and displays exchanged info with fallback & empty states', async () => {
    const vite = await createServer({
      root: DESKTOP_ROOT,
      server: { middlewareMode: true, ws: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    try {
      const metaMod = (await vite.ssrLoadModule('/src/lib/recordMeta.ts')) as {
        formatReplySource: typeof FormatReplySourceFn;
        resolveExchangedInfo: typeof ResolveExchangedInfoFn;
      };

      // Reply source normalization
      assert.equal(metaMod.formatReplySource('auto_rag').label, '托管回复');
      assert.equal(metaMod.formatReplySource('auto_followup').label, '托管回复');
      assert.equal(metaMod.formatReplySource('自动 RAG').label, '托管回复');
      assert.equal(metaMod.formatReplySource('自动RAG').label, '托管回复');
      assert.equal(metaMod.formatReplySource('fallback').label, '托管回复');
      assert.equal(metaMod.formatReplySource(undefined).label, '托管回复');
      assert.equal(metaMod.formatReplySource('manual').label, '人工回复');
      assert.equal(metaMod.formatReplySource('manual_takeover').label, '人工回复');
      assert.equal(metaMod.formatReplySource('人工接管').label, '人工回复');
      assert.equal(metaMod.formatReplySource('人工回复').label, '人工回复');

      // Exchanged info resolution: plaintext > legacy aliases > boolean fallback > 暂无
      const fullEx = metaMod.resolveExchangedInfo({
        exchanged_wechat: 'wx_demo_001',
        exchanged_phone: '138****1234',
        exchanged_resume: '数控工简历.pdf',
      });
      assert.equal(fullEx.isEmpty, false);
      assert.equal(fullEx.summaryText, '微信: wx_demo_001 · 手机: 138****1234 · 简历: 数控工简历.pdf');

      const aliasEx = metaMod.resolveExchangedInfo({
        wechat_id: 'wx_alias_02',
        phone: '139-0000-5678',
        resume_name: '操作工附件.pdf',
      });
      assert.equal(aliasEx.summaryText, '微信: wx_alias_02 · 手机: 139-0000-5678 · 简历: 操作工附件.pdf');

      const boolOnlyEx = metaMod.resolveExchangedInfo({
        wechat_exchanged: true,
        phone_exchanged: true,
        resume_exchanged: true,
      });
      assert.equal(boolOnlyEx.summaryText, '微信(已交换) · 手机(已交换) · 简历');

      // Backend status placeholder strings (e.g. exchanged_resume='已交换简历') degrade cleanly without redundant labels
      const placeholderEx = metaMod.resolveExchangedInfo({
        exchanged_wechat: '已交换微信',
        exchanged_phone: '已交换电话',
        exchanged_resume: '已交换简历',
        wechat_exchanged: true,
        phone_exchanged: true,
        resume_exchanged: true,
      });
      assert.equal(placeholderEx.summaryText, '微信(已交换) · 手机(已交换) · 简历');

      const emptyEx = metaMod.resolveExchangedInfo({});
      assert.equal(emptyEx.isEmpty, true);
      assert.equal(emptyEx.summaryText, '暂无');

      // Render ReplyTab records list and verify UI output
      const { ReplyTab: RTab } = (await vite.ssrLoadModule('/src/components/ReplyTab.tsx')) as {
        ReplyTab: typeof ReplyTabType;
      };
      const html = renderToStaticMarkup(
        createElement(RTab, {
          recordsAccount: '',
          initialSubTab: 'records',
          initialSentRecords: [
            {
              id: 'rep-hosting-full',
              timestamp: '2026-12-19 00:05:00',
              candidate_alias: '王测试',
              candidate_name: '王测试',
              conversation_key: 'conv-1',
              job_title: '数控工',
              question_summary: '薪资怎么算',
              reply_text: '综合薪资 6500-8000',
              knowledge_track: '公开轨 (external)',
              reply_source: 'auto_rag',
              exchanged_wechat: 'wx_demo_001',
              exchanged_phone: '138****1234',
              exchanged_resume: '王测试简历.pdf',
            },
            {
              id: 'rep-manual-bool',
              timestamp: '2026-12-19 00:06:00',
              candidate_alias: '李测试',
              candidate_name: '李测试',
              conversation_key: 'conv-2',
              job_title: '装配普工',
              question_summary: '包吃住吗',
              reply_text: '厂区包住有餐补',
              knowledge_track: '公开轨 (external)',
              reply_source: 'manual',
              wechat_exchanged: true,
              phone_exchanged: false,
              resume_exchanged: true,
            },
            {
              id: 'rep-empty-ex',
              timestamp: '2026-12-19 00:07:00',
              candidate_alias: '赵测试',
              candidate_name: '赵测试',
              conversation_key: 'conv-3',
              job_title: '质检员',
              question_summary: '几班倒',
              reply_text: '两班倒',
              knowledge_track: '公开轨 (external)',
              reply_source: '自动 RAG',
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

      assert.doesNotMatch(html, /托管回复/);
      assert.doesNotMatch(html, /人工回复/);
      assert.doesNotMatch(html, /自动\s*RAG/);
      assert.match(html, /微信: wx_demo_001/);
      assert.match(html, /手机: 138\*\*\*\*1234/);
      assert.match(html, /简历: 王测试简历\.pdf/);
      assert.match(html, /微信\(已交换\)/);
      assert.match(html, /已交换信息：.*暂无/);
      // Handoff queue section preserves 待人工 workflow wording
      assert.match(html, /当前待人工/);
    } finally {
      await vite.close();
    }
  });
});
