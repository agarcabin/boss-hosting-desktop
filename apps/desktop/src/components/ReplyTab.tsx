import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Clock,
  FolderOpen,
  MessageSquareText,
  MessageSquareWarning,
  RefreshCw,
  Save,
  ShieldCheck,
  Sliders,
  UserCheck,
} from 'lucide-react';
import type {
  JobSummary,
  ReplyMappingRow,
  ReplyQueueEvent,
  ReplyRecordsResult,
  TakeoverItem,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

type ReplySubTab = 'settings' | 'records';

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
  const [subTab, setSubTab] = useState<ReplySubTab>('settings');
  const [saving, setSaving] = useState(false);
  const [records, setRecords] = useState<ReplyRecordsResult | null>(null);
  const [loadingRecords, setLoadingRecords] = useState(false);

  const jobOptions: SearchableSelectOption[] = useMemo(
    () =>
      jobs.map((j) => ({
        value: j.id,
        label: j.title,
        sublabel: j.company,
        keywords: [j.company, j.title],
      })),
    [jobs],
  );

  const loadReplyRecords = useCallback(async () => {
    setLoadingRecords(true);
    try {
      const res = await ipc.replyRecordsList({ limit: 80 });
      setRecords(res);
    } catch {
      // Fall back cleanly to live props
    } finally {
      setLoadingRecords(false);
    }
  }, []);

  useEffect(() => {
    if (subTab === 'records') {
      void loadReplyRecords();
    }
  }, [subTab, loadReplyRecords]);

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

  const effectiveTakeovers = records?.takeovers ?? takeovers;
  const sentRecords = records?.sent_records ?? [];

  return (
    <div className="tab-stack">
      {/* Sub-navigation: 回复设置 / 回复记录 */}
      <div className="subtab-bar" role="tablist" aria-label="回复子功能切换">
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'settings'}
          className={`subtab-btn ${subTab === 'settings' ? 'is-active' : ''}`}
          onClick={() => setSubTab('settings')}
        >
          <Sliders size={12} />
          <span>回复设置</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subTab === 'records'}
          className={`subtab-btn ${subTab === 'records' ? 'is-active' : ''}`}
          onClick={() => setSubTab('records')}
        >
          <MessageSquareText size={12} />
          <span>回复记录</span>
          {(replyQueue.pending_count > 0 || effectiveTakeovers.length > 0) && (
            <span className="subtab-badge subtab-badge--warn">
              {replyQueue.pending_count + effectiveTakeovers.length}
            </span>
          )}
        </button>
      </div>

      {subTab === 'settings' ? (
        <>
          {/* Cloud Three-Track External RAG Guard & Reply Policy */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">云端三轨 RAG 与回复策略</div>
              <span className="cloud-pill cloud-pill--ok">
                <ShieldCheck size={11} />
                公开轨已锁死
              </span>
            </div>
            <div className="kv-list">
              <div className="kv-row">
                <span className="kv-label">知识库轨道隔离</span>
                <span className="kv-val kv-val--ok">仅检索公开轨（channel=external），严禁外泄内部机密</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">未命中知识兜底</span>
                <span className="kv-val">未答问题自动标记人工接管并回流业务员</span>
              </div>
              <div className="kv-row">
                <span className="kv-label">回复风格 / 静默时长</span>
                <span className="kv-val">自然亲切 · 静默等待 {replyQueue.silence_total_sec || 30} 秒后回复</span>
              </div>
            </div>
          </section>

          {/* Embedded Daily Job Mapping & Whitelist Table */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">各映射岗位自动回复开关</div>
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={saving}
                onClick={() => void handleSaveMappings()}
              >
                <Save size={12} />
                {saving ? '保存中...' : '保存映射'}
              </button>
            </div>

            {mappings.length === 0 ? (
              <div className="empty-hint">暂未检测到今日 BOSS 岗位列表，打开消息页或完成映射后自动同步。</div>
            ) : (
              <div className="mapping-table">
                <div className="mapping-head">
                  <span>自动回复</span>
                  <span>BOSS 岗位</span>
                  <span>绑定规则</span>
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
                    <SearchableSelect
                      compact
                      clearable
                      ariaLabel={`为 ${row.boss_job_name} 选择绑定规则`}
                      value={row.config_job_id}
                      options={jobOptions}
                      placeholder="不绑定"
                      searchPlaceholder="搜索岗位 / 首字母..."
                      onChange={(val) => updateRow(idx, { config_job_id: val })}
                    />
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      ) : (
        <>
          {/* Pending Reply Queue & Silence Countdown */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">静默等待队列</div>
              <div className="btn-inline">
                <span className="badge badge--neutral">待处理 {replyQueue.pending_count}</span>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  disabled={loadingRecords}
                  onClick={() => void loadReplyRecords()}
                >
                  <RefreshCw size={11} className={loadingRecords ? 'spin' : ''} />
                  刷新
                </button>
              </div>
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

          {/* Manual Takeover Alerts */}
          <section className="card">
            <div className="card-row">
              <div className="card-header-mini">人工接管待处理 ({effectiveTakeovers.length})</div>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                onClick={() => void handleOpenReplyReport()}
              >
                <FolderOpen size={12} />
                打开沟通报告
              </button>
            </div>

            {effectiveTakeovers.length === 0 ? (
              <div className="empty-hint empty-hint--ok">
                <UserCheck size={14} />
                <span>暂无待人工接管会话</span>
              </div>
            ) : (
              <div className="takeover-list">
                {effectiveTakeovers.map((item) => (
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

          {/* Sent Auto-Reply Records */}
          <section className="card card-grow">
            <div className="card-row">
              <div className="card-header-mini">已发送自动回复明细 ({sentRecords.length})</div>
              <span className="badge badge--neutral">公开轨 external</span>
            </div>

            {sentRecords.length === 0 ? (
              <div className="empty-hint">
                暂无已发送的自动回复记录，开启岗位自动回复并进入消息监听后将在此实时记录。
              </div>
            ) : (
              <div className="record-list">
                {sentRecords.map((rec) => (
                  <article key={rec.id} className="record-card">
                    <div className="record-card__top">
                      <div className="record-card__who">
                        <span className="decision-pill decision-pill--sent">已回复</span>
                        <span className="record-card__alias">{rec.candidate_alias}</span>
                      </div>
                      <span className="record-card__time">{rec.timestamp}</span>
                    </div>
                    {rec.job_title && (
                      <div className="record-card__job">
                        岗位：{rec.job_title} · 命中：{rec.knowledge_track}
                      </div>
                    )}
                    {rec.question_summary && (
                      <div className="record-card__q">问：{rec.question_summary}</div>
                    )}
                    <div className="record-card__reason">答：{rec.reply_text}</div>
                  </article>
                ))}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
