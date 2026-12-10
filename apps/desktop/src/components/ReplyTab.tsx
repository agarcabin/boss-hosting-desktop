import React, { useState } from 'react';
import { Clock, FolderOpen, Save, UserCheck, MessageSquareWarning } from 'lucide-react';
import type {
  JobSummary,
  ReplyMappingRow,
  ReplyQueueEvent,
  TakeoverItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';

interface ReplyTabProps {
  mappings: ReplyMappingRow[];
  jobs: JobSummary[];
  replyQueue: ReplyQueueEvent;
  takeovers: TakeoverItem[];
  onMappingsChange: (rows: ReplyMappingRow[]) => void;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}

export function ReplyTab({
  mappings,
  jobs,
  replyQueue,
  takeovers,
  onMappingsChange,
  onNotify,
}: ReplyTabProps): React.JSX.Element {
  const [saving, setSaving] = useState(false);

  const updateRow = (index: number, patch: Partial<ReplyMappingRow>) => {
    const next = mappings.map((row, i) => (i === index ? { ...row, ...patch } : row));
    onMappingsChange(next);
  };

  const handleSaveMappings = async () => {
    setSaving(true);
    try {
      const saved = await ipc.replyMappingsSave(mappings);
      onMappingsChange(saved);
      onNotify('当日岗位映射与回复白名单已保存', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleOpenReplyReport = async () => {
    try {
      await ipc.openDesktopDir('03 回复记录');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    }
  };

  const silencePct =
    replyQueue.silence_total_sec > 0
      ? Math.round((replyQueue.silence_remaining_sec / replyQueue.silence_total_sec) * 100)
      : 0;

  return (
    <div className="tab-stack">
      {/* Pending Reply Queue & 30s Silence Countdown */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">待回复队列与 30 秒静默倒计时</div>
          <span className="badge badge--neutral">待处理 {replyQueue.pending_count}</span>
        </div>

        <div className="silence-box">
          <div className="silence-meta">
            <Clock size={13} />
            <span>
              {replyQueue.silence_remaining_sec > 0
                ? `静默等待 ${replyQueue.silence_remaining_sec}s / ${replyQueue.silence_total_sec || 30}s`
                : '当前无静默等待会话'}
            </span>
          </div>
          {replyQueue.active_candidate_label && (
            <div className="silence-sub">当前会话：{replyQueue.active_candidate_label}</div>
          )}
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${silencePct}%` }} />
          </div>
        </div>
      </section>

      {/* Embedded Daily Job Mapping & Whitelist Table */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">当日岗位映射与回复白名单</div>
          <button
            type="button"
            className="btn btn-primary btn-xs"
            disabled={saving}
            onClick={handleSaveMappings}
          >
            <Save size={12} />
            {saving ? '保存中...' : '保存映射'}
          </button>
        </div>

        {mappings.length === 0 ? (
          <div className="empty-hint">暂未检测到今日 BOSS 岗位列表，打开消息页后自动同步。</div>
        ) : (
          <div className="mapping-table">
            <div className="mapping-head">
              <span>白名单</span>
              <span>BOSS 岗位</span>
              <span>绑定本地规则</span>
            </div>
            {mappings.map((row, idx) => (
              <div key={`${row.boss_job_name}-${idx}`} className="mapping-row">
                <label className="checkbox-cell">
                  <input
                    type="checkbox"
                    checked={row.reply_enabled}
                    onChange={(e) => updateRow(idx, { reply_enabled: e.target.checked })}
                  />
                </label>
                <div className="mapping-job-name" title={row.boss_job_name}>
                  <span>{row.boss_job_name}</span>
                  {row.pending_count > 0 && (
                    <span className="mini-count">{row.pending_count}</span>
                  )}
                </div>
                <select
                  className="select-input select-input--compact"
                  value={row.config_job_id}
                  onChange={(e) => updateRow(idx, { config_job_id: e.target.value })}
                >
                  <option value="">不绑定</option>
                  {jobs.map((j) => (
                    <option key={j.id} value={j.id}>
                      {j.title}
                    </option>
                  ))}
                </select>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Manual Takeover Alerts */}
      <section className="card">
        <div className="card-row">
          <div className="card-header-mini">需人工介入提醒</div>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={handleOpenReplyReport}
          >
            <FolderOpen size={12} />
            打开沟通报告
          </button>
        </div>

        {takeovers.length === 0 ? (
          <div className="empty-hint empty-hint--ok">
            <UserCheck size={14} />
            <span>暂无待人工接管会话</span>
          </div>
        ) : (
          <div className="takeover-list">
            {takeovers.map((item) => (
              <div key={item.id} className="takeover-card">
                <div className="takeover-top">
                  <MessageSquareWarning size={14} className="text-warn" />
                  <span className="takeover-title">
                    {item.candidate_alias} · {item.job_title}
                  </span>
                  <span className="takeover-time">{item.created_at}</span>
                </div>
                <div className="takeover-reason">{item.reason}</div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
