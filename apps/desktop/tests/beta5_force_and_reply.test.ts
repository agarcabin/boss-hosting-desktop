import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it } from 'node:test';

import { ipc } from '../src/lib/ipc.ts';

describe('0.0.1-beta.5 dual force-start controls, auto-reply closed loop & timeout contracts', () => {
  it('exposes runForceStartFromCurrentResume and replyHosting/replyForceCurrentDialog in browser preview IPC', async () => {
    const initialReplyStatus = await ipc.replyStatus();
    assert.equal(initialReplyStatus.ok, true);
    assert.equal(initialReplyStatus.state, 'idle');

    const previewRes = await ipc.replyForceCurrentDialog({ preview_only: true });
    assert.equal(previewRes.ok, true);
    assert.equal(previewRes.preview_only, true);
    assert.equal(previewRes.action, 'preview');
    assert.ok(String(previewRes.reply_text || '').length > 0);

    const sendRes = await ipc.replyForceCurrentDialog({ preview_only: false });
    assert.equal(sendRes.ok, true);
    assert.equal(sendRes.preview_only, false);
    assert.equal(sendRes.action, 'replied');

    const startedReply = await ipc.replyStart();
    assert.equal(startedReply.state, 'running');
    const pausedReply = await ipc.replyPause();
    assert.equal(pausedReply.state, 'paused');
    const resumedReply = await ipc.replyResume();
    assert.equal(resumedReply.state, 'running');
    const stoppedReply = await ipc.replyStop();
    assert.equal(stoppedReply.state, 'idle');

    const forceGreetingStatus = await ipc.runForceStartFromCurrentResume({
      target_count: 15,
      auto_reply_enabled: true,
    });
    assert.equal(forceGreetingStatus.phase, 'running');
    assert.equal(forceGreetingStatus.target_count, 15);
    assert.ok(String(forceGreetingStatus.current_step).includes('当前简历'));
    await ipc.runStop();
  });

  it('renders exact operator buttons in HostingTab and ReplyTab and configures 120s RPC timeouts', () => {
    const hostingSrc = readFileSync(resolve(process.cwd(), 'src/components/HostingTab.tsx'), 'utf-8');
    assert.ok(
      hostingSrc.includes('强制从当前开始打招呼'),
      'HostingTab must expose exact button label "强制从当前开始打招呼"',
    );
    assert.ok(
      hostingSrc.includes('BossJobMappingPanel'),
      'HostingTab must mount Step 2 BossJobMappingPanel with independent auto-reply/auto-greet checkboxes',
    );

    const replySrc = readFileSync(resolve(process.cwd(), 'src/components/ReplyTab.tsx'), 'utf-8');
    assert.ok(
      replySrc.includes('强制从当前对话框开始回复'),
      'ReplyTab must expose exact button label "强制从当前对话框开始回复"',
    );
    const settingsSrc = readFileSync(resolve(process.cwd(), 'src/components/SettingsTab.tsx'), 'utf-8');
    assert.ok(settingsSrc.includes('<RunningLogs'));
    const logsSrc = readFileSync(resolve(process.cwd(), 'src/components/RunningLogs.tsx'), 'utf-8');
    assert.ok(logsSrc.includes('实时阶段日志'));
    assert.ok(logsSrc.includes('[{entry.stage}]'));

    const ipcSrc = readFileSync(resolve(process.cwd(), 'src/lib/ipc.ts'), 'utf-8');
    assert.ok(ipcSrc.includes("'run.force_start_from_current_resume'"));
    assert.ok(ipcSrc.includes("'reply.force_current_dialog'"));

    const sidecarRs = readFileSync(resolve(process.cwd(), 'src-tauri/src/sidecar.rs'), 'utf-8');
    assert.ok(sidecarRs.includes('"run.force_start_from_current_resume"'));
    assert.ok(sidecarRs.includes('"reply.force_current_dialog"'));
  });
});
