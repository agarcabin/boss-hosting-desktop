import type { ipc } from './ipc';

type Request = Parameters<typeof ipc.logsFeedback>[0];

/** This state lives only in one form and is discarded when its owner changes. */
export function createFeedbackSender(send: typeof ipc.logsFeedback) {
  let pending = false;
  let previous: Request | undefined;
  return async (rawAccount: string, rawMessage: string): Promise<string | undefined> => {
    if (pending) return;
    const account = rawAccount.trim();
    const message = rawMessage.trim();
    if (!account || !message) throw new Error('请填写账号和留言。');
    if (account.length > 80 || message.length > 1000) throw new Error('账号限 80 字，留言限 1000 字。');
    if (!previous || previous.account !== account || previous.message !== message) {
      previous = { account, message, request_id: crypto.randomUUID() };
    }
    pending = true;
    try {
      const result = await send(previous);
      if (!result?.ok || (!result.delivered && !result.queued)) {
        throw new Error('暂时无法确认发送结果，请重试。');
      }
      previous = undefined;
      return result.delivered ? '小八已送达反馈和日志附件。' : '反馈和日志已提交服务器，等待小八投递。';
    } finally {
      pending = false;
    }
  };
}

export function feedbackError(err: unknown): string {
  const text = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
  return text.trim() || '反馈发送失败，留言已保留，请稍后重试。';
}
