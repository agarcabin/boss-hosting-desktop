import React, { useLayoutEffect, useRef, useState } from 'react';
import { MessageSquarePlus, Paperclip, Send, X } from 'lucide-react';
import { ipc } from '../lib/ipc';
import { createFeedbackSender, feedbackError } from '../lib/logFeedback';
import { FocusSafeInput, FocusSafeTextarea } from './FocusSafeField';
import './LogFeedback.css';

interface Props {
  username: string;
  online: boolean;
  disabled: boolean;
  onNotify: (message: string, level: 'info') => void;
}

export function LogFeedback({ username, online, disabled, onNotify }: Props): React.JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const [account, setAccount] = useState(username);
  const [message, setMessage] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [submit] = useState(() => createFeedbackSender(ipc.logsFeedback));

  useLayoutEffect(() => {
    const node = dialog.current;
    if (!open || !node) return;
    node.showModal();
    node.querySelector('textarea')?.focus();
    return () => node.close();
  }, [open]);

  function close() {
    setOpen(false);
    setMessage('');
    setAccount(username);
    setError('');
  }

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending || !online || !account.trim() || !message.trim()) return;
    setSending(true);
    setError('');
    try {
      const notice = await submit(account, message);
      if (notice) {
        close();
        onNotify(notice, 'info');
      }
    } catch (err) {
      setError(feedbackError(err));
    } finally {
      setSending(false);
    }
  }

  return (
    <>
      <button type="button" className="btn btn-primary full-width" disabled={disabled}
        aria-haspopup="dialog" onClick={() => setOpen(true)}>
        <MessageSquarePlus size={14} aria-hidden="true" /> 一键反馈
      </button>
      {open && (
        <dialog className="modal-card log-feedback" ref={dialog} aria-labelledby="log-feedback-title"
          aria-describedby="log-feedback-note"
          onCancel={(event) => { event.preventDefault(); if (!sending) close(); }}>
          <header className="modal-card__head">
            <div className="modal-card__title-wrap">
              <MessageSquarePlus size={16} className="text-brand" aria-hidden="true" />
              <h2 className="modal-card__title" id="log-feedback-title">一键反馈</h2>
            </div>
            <button type="button" className="icon-btn" disabled={sending} onClick={close} aria-label="关闭反馈窗口">
              <X size={14} aria-hidden="true" />
            </button>
          </header>
          <form className="modal-card__body" onSubmit={onSubmit} aria-busy={sending}>
            <div className="field-group">
              <label htmlFor="log-feedback-account" className="field-label">账号</label>
              <FocusSafeInput id="log-feedback-account" className="text-input" autoComplete="off"
                required maxLength={80} value={account} disabled={sending}
                onChange={(e) => { setAccount(e.target.value); setError(''); }} />
            </div>
            <div className="field-group">
              <div className="field-label">
                <label htmlFor="log-feedback-message">留言</label>
                <span className="log-feedback__count">{message.length} / 1000</span>
              </div>
              <FocusSafeTextarea id="log-feedback-message" className="textarea-input" rows={5}
                required maxLength={1000} placeholder="请填写发现的 bug 内容" value={message} disabled={sending}
                onChange={(e) => { setMessage(e.target.value); setError(''); }} />
            </div>
            <div id="log-feedback-note" className="privacy-assurance-note">
              <Paperclip size={14} aria-hidden="true" />
              <span>发送时会附上近期脱敏运行日志（TXT）。小八将把登录用户的姓名、账号、留言和附件发给负责人。</span>
            </div>
            {!online && <div className="modal-card__error" role="alert">请先登录平台并保持联网，再发送反馈。</div>}
            {online && error && <div className="modal-card__error" role="alert">{error}</div>}
            <div className="modal-card__actions">
              <button type="button" className="btn btn-secondary" disabled={sending} onClick={close}>取消</button>
              <button type="submit" className="btn btn-primary"
                disabled={sending || !online || !account.trim() || !message.trim()}>
                <Send size={13} aria-hidden="true" /> {sending ? '发送中…' : '发送'}
              </button>
            </div>
          </form>
        </dialog>
      )}
    </>
  );
}
