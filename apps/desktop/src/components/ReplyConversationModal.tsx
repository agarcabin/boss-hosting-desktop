import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  FileImage,
  MessageSquareText,
  RefreshCw,
  X,
} from 'lucide-react';
import type {
  GreetingRecordItem,
  ReplyConversationDetailRequest,
  ReplyConversationDetailResult,
  ReplyConversationMessage,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import {
  formatDisplayTimestamp,
  formatReplySource,
  resolveExchangedInfo,
  resolveExactCandidateName,
} from '../lib/recordMeta';
import { formatFriendlyError } from '../lib/friendlyError';

export interface ReplyConversationTarget {
  request: ReplyConversationDetailRequest;
  displayName: string;
  jobTitle: string;
  fallbackMessages?: ReplyConversationMessage[];
  fallbackExchanged?: {
    wechat_exchanged?: boolean;
    phone_exchanged?: boolean;
    resume_exchanged?: boolean;
    exchanged_wechat?: string | boolean | null;
    exchanged_phone?: string | boolean | null;
    exchanged_resume?: string | boolean | null;
  };
  fallbackResumeRecord?: GreetingRecordItem | null;
}

export interface ReplyConversationModalProps {
  target: ReplyConversationTarget | null;
  onClose: () => void;
  onOpenResume?: (record: GreetingRecordItem) => void;
}

export function ReplyConversationModal({
  target,
  onClose,
  onOpenResume,
}: ReplyConversationModalProps): React.JSX.Element | null {
  const [detail, setDetail] = useState<ReplyConversationDetailResult | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [errorText, setErrorText] = useState<string>('');
  const [reloadNonce, setReloadNonce] = useState<number>(0);

  useEffect(() => {
    if (!target) {
      setDetail(null);
      setLoading(false);
      setErrorText('');
      return;
    }
    let active = true;
    setLoading(true);
    setErrorText('');
    void ipc
      .replyConversationDetail(target.request)
      .then((res) => {
        if (!active) return;
        if (res && res.ok) {
          setDetail(res);
        } else {
          setErrorText(formatFriendlyError(res?.message || '暂未读取到完整聊天记录'));
        }
      })
      .catch((err) => {
        if (!active) return;
        setErrorText(formatFriendlyError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [target, reloadNonce]);

  useEffect(() => {
    if (!target) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [target, onClose]);

  if (!target) return null;

  const displayName =
    resolveExactCandidateName(detail?.candidate_name, target.displayName) || '候选人';
  const jobTitle = detail?.job_title || target.jobTitle || '';
  const messages: ReplyConversationMessage[] =
    detail && detail.messages.length > 0
      ? detail.messages
      : target.fallbackMessages || [];
  const exchanged = resolveExchangedInfo({
    ...(target.fallbackExchanged || {}),
    ...(detail
      ? {
          wechat_exchanged: detail.wechat_exchanged,
          phone_exchanged: detail.phone_exchanged,
          resume_exchanged: detail.resume_exchanged,
          exchanged_wechat: detail.exchanged_wechat,
          exchanged_phone: detail.exchanged_phone,
          exchanged_resume: detail.exchanged_resume,
        }
      : {}),
  });
  const resumeRecord = detail?.resume_record || target.fallbackResumeRecord || null;
  const canOpenResume = Boolean(
    onOpenResume && resumeRecord && (detail?.has_resume_image || resumeRecord.resume_image_path || resumeRecord.resume_image_url || resumeRecord.resume_summary),
  );

  return (
    <div
      className="modal-backdrop chat-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`${displayName} 的完整聊天记录`}
      data-testid="reply-conversation-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card chat-modal-card">
        <div className="modal-head chat-modal-head">
          <div className="chat-modal-title-wrap">
            <div className="chat-modal-title-row">
              <MessageSquareText size={15} className="text-brand" />
              <span className="chat-modal-name">{displayName}</span>
              <span className="collapsible-card__summary collapsible-card__summary--neutral">
                共 {messages.length} 条消息
              </span>
            </div>
            {jobTitle && <div className="chat-modal-subtitle">沟通岗位：{jobTitle}</div>}
          </div>
          <button
            type="button"
            className="chat-modal-close"
            title="关闭"
            aria-label="关闭聊天记录弹窗"
            onClick={onClose}
          >
            <X size={16} strokeWidth={2} aria-hidden="true" />
          </button>
        </div>

        <div className="chat-modal-meta-bar">
          <div className="chat-modal-exchange">
            <span className="record-card__exchange-label">已交换信息：</span>
            {exchanged.isEmpty ? (
              <span className="record-card__exchange-empty">暂无</span>
            ) : (
              <span className="record-card__exchange-items">
                {exchanged.items.map((ex) => (
                  <span
                    key={ex.kind}
                    className={`exchange-detail-chip exchange-detail-chip--${ex.kind}`}
                  >
                    {ex.label}
                  </span>
                ))}
              </span>
            )}
          </div>
          <div className="chat-modal-actions">
            {canOpenResume && resumeRecord && onOpenResume && (
              <button
                type="button"
                className="btn btn-primary btn-xs"
                data-testid="chat-modal-open-resume-btn"
                onClick={() => onOpenResume(resumeRecord)}
              >
                <FileImage size={12} />
                查看简历截图
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              disabled={loading}
              onClick={() => setReloadNonce((n) => n + 1)}
            >
              <RefreshCw size={11} className={loading ? 'spin' : ''} />
              刷新
            </button>
          </div>
        </div>

        <div className="chat-modal-body" data-testid="reply-conversation-messages">
          {loading && messages.length === 0 ? (
            <div className="empty-hint" role="status">
              正在读取完整聊天记录…
            </div>
          ) : errorText && messages.length === 0 ? (
            <div className="empty-hint" role="status">
              {errorText}
            </div>
          ) : messages.length === 0 ? (
            <div className="empty-hint" role="status">
              暂未记录到该候选人的对话消息，后续打开或自动回复该会话后会自动保存完整聊天记录。
            </div>
          ) : (
            <div className="chat-bubble-list">
              {messages.map((msg) => {
                const isRecruiter = msg.direction === 'recruiter';
                const isSystem = msg.direction === 'system';
                const timeText = formatDisplayTimestamp(msg.sent_at || msg.timestamp) || msg.timestamp;
                if (isSystem) {
                  return (
                    <div key={msg.id} className="chat-bubble-row chat-bubble-row--system">
                      <div className="chat-bubble chat-bubble--system">
                        <span>{msg.content}</span>
                        {timeText && <span className="chat-bubble__time">{timeText}</span>}
                      </div>
                    </div>
                  );
                }
                const sourceMeta = isRecruiter ? formatReplySource(msg.reply_source) : null;
                return (
                  <div
                    key={msg.id}
                    className={`chat-bubble-row ${
                      isRecruiter ? 'chat-bubble-row--recruiter' : 'chat-bubble-row--candidate'
                    }`}
                  >
                    <div className="chat-bubble-meta">
                      {isRecruiter && sourceMeta ? (
                        <span
                          className={`reply-source-pill ${sourceMeta.pillClass}`}
                          data-reply-source={sourceMeta.kind}
                        >
                          {sourceMeta.label}
                        </span>
                      ) : (
                        <span className="chat-bubble__sender">{displayName}</span>
                      )}
                      {timeText && <span className="chat-bubble__time">{timeText}</span>}
                    </div>
                    <div
                      className={`chat-bubble ${
                        isRecruiter ? 'chat-bubble--recruiter' : 'chat-bubble--candidate'
                      }`}
                    >
                      {msg.content}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {detail?.handoff?.reason && (
            <div className="chat-modal-handoff-banner" role="status">
              <AlertTriangle size={13} className="text-warn" />
              <span>当前待人工跟进：{detail.handoff.reason}</span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
