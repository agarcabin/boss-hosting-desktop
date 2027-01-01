import { FocusSafeInput } from './FocusSafeField';
import { useEffect, useState } from 'react';
import { Square, Send } from 'lucide-react';
import type { FollowupConfig, FollowupDateRange, FollowupStatusResult } from '../types/ipc';
import { ipc } from '../lib/ipc';
import { CollapsibleCard } from './CollapsibleCard';

export function isValidFollowupTime(raw: string): boolean {
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(String(raw || '').trim());
}
const FOLLOWUP_DATE_RANGES: ReadonlyArray<{ key: FollowupDateRange; label: string }> = [
  { key: 'today', label: '今日' },
  { key: 'recent_3d', label: '近三日' },
  { key: 'all', label: '所有' },
];

const DEFAULT_FOLLOWUP_CONFIG: FollowupConfig = {
  date_range: 'today',
  reply_peer_read_unreplied: true,
  reply_we_unreplied: true,
  followup_before_greeting: false,
  followup_after_greeting: true,
  followup_at_time_enabled: false,
  followup_at_time: '18:00',
  followup_interval_enabled: false,
  followup_interval_hours: 2,
};

function followupStageLabel(stage: string): string {
  switch (stage) {
    case 'scanning':
      return '扫描会话列表';
    case 'scrolling':
      return '向下翻页扫描';
    case 'opening':
      return '打开目标会话';
    case 'syncing_history':
      return '同步全量聊天';
    case 'replying':
      return '生成并发送跟进';
    case 'finished':
      return '本轮已完成';
    case 'stopped':
      return '已手动停止';
    case 'frozen':
      return '异常已冻结';
    case 'error':
      return '执行异常';
    default:
      return '待机';
  }
}

function followupStateBadge(state: string): { label: string; tone: 'neutral' | 'ok' | 'warn' | 'err' } {
  switch (state) {
    case 'running':
      return { label: '跟进中', tone: 'ok' };
    case 'stopping':
      return { label: '停止中', tone: 'warn' };
    case 'completed':
      return { label: '已完成', tone: 'ok' };
    case 'stopped':
      return { label: '已停止', tone: 'neutral' };
    case 'frozen':
      return { label: '已冻结', tone: 'err' };
    case 'error':
      return { label: '异常', tone: 'err' };
    default:
      return { label: '待机', tone: 'neutral' };
  }
}

export function FollowupPanel({ isGuestOnline, onNotify }: {
  isGuestOnline: boolean;
  onNotify: (msg: string, level?: 'info' | 'warn' | 'error') => void;
}) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [followupConfig, setFollowupConfig] = useState<FollowupConfig>(DEFAULT_FOLLOWUP_CONFIG);
  const [followupStatus, setFollowupStatus] = useState<FollowupStatusResult | null>(null);
  const [followupOpen, setFollowupOpen] = useState(false);
  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;

    void Promise.allSettled([ipc.followupConfigGet(), ipc.followupStatus()]).then(
      ([cfgRes, stRes]) => {
        if (!active) return;
        if (cfgRes.status === 'fulfilled' && cfgRes.value?.ok) {
          setLoaded(true);
          setFollowupConfig({
            ...DEFAULT_FOLLOWUP_CONFIG,
            ...(cfgRes.value.config ?? cfgRes.value),
          });
        }
        if (stRes.status === 'fulfilled' && stRes.value?.ok) {
          setFollowupStatus(stRes.value);
          if (stRes.value.config) {
            setLoaded(true);
            setFollowupConfig((prev) => ({ ...prev, ...stRes.value.config }));
          }
        }
      },
    );

    void ipc
      .onFollowupProgress((payload) => {
        if (!active || !payload) return;
        setFollowupStatus(payload);
        if (payload.config) {
          setFollowupConfig((prev) => ({ ...prev, ...payload.config }));
        }
      })
      .then((stop) => {
        if (active) unlisten = stop;
        else stop();
      })
      .catch(() => {});

    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const [hoursDraft, setHoursDraft] = useState<string | null>(null);
  const handleFollowupConfigPatch = async (patch: Partial<FollowupConfig>) => {
    const next = { ...followupConfig, ...patch };
    setFollowupConfig(next);
    const toSave: Partial<FollowupConfig> = { ...patch };
    if (
      toSave.followup_at_time !== undefined &&
      !isValidFollowupTime(toSave.followup_at_time)
    ) {
      delete toSave.followup_at_time;
    }
    if (Object.keys(toSave).length === 0) return;
    try {
      setSaving(true);
      const saved = await ipc.followupConfigSave(toSave);
      if (saved?.ok && saved.config) {
        setFollowupConfig((prev) => ({
          ...prev,
          ...saved.config,
          ...(patch.followup_at_time !== undefined && !isValidFollowupTime(patch.followup_at_time)
            ? { followup_at_time: patch.followup_at_time }
            : {}),
        }));
      }
    } catch (err) {
      setFollowupConfig(followupConfig);
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleFollowupStop = async () => {
    setBusyAction('followup_stop');
    try {
      const res = await ipc.followupStop();
      setFollowupStatus(res);
      onNotify(res.message || '已请求停止跟进回复', 'info');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const followupState = followupStatus?.state || 'idle';
  const followupRunning = followupState === 'running' || followupState === 'stopping';
  const followupBadge = followupStateBadge(followupState);
  const followupStats = followupStatus?.stats;
  const followupRepliedTotal =
    (followupStats?.replied_we_unreplied ?? 0) + (followupStats?.replied_peer_read ?? 0);

  return (
    <CollapsibleCard
      title="跟进回复"
      headerStatus={<span className="config-meta">
        {followupRunning || followupBadge.tone === 'err' || followupBadge.tone === 'warn'
          ? followupBadge.label
          : !loaded ? '读取中' : [
            followupConfig.followup_before_greeting && '招呼前',
            followupConfig.followup_after_greeting && '招呼后',
            followupConfig.followup_at_time_enabled && followupConfig.followup_at_time,
            followupConfig.followup_interval_enabled && '每' + followupConfig.followup_interval_hours + '小时',
          ].filter(Boolean).join('、') || '未开启'}
      </span>}
      icon={<Send size={15} className="text-brand" />}
      open={followupOpen}
      onToggle={setFollowupOpen}
      className="followup-card"
      ariaLabel="跟进回复面板"
      testId="followup-reply-card"
    >
      <div className="followup-trigger-box" data-testid="reply-followup-triggers">
        <label className="job-action-check followup-trigger-row">
          <input
            type="checkbox"
            checked={followupConfig.followup_before_greeting}
            disabled={followupRunning || !loaded || saving || isGuestOnline}
            onChange={(e) =>
              void handleFollowupConfigPatch({ followup_before_greeting: e.target.checked })
            }
          />
          <span>在招呼前进行一轮跟进</span>
        </label>
        <label className="job-action-check followup-trigger-row">
          <input
            type="checkbox"
            checked={followupConfig.followup_after_greeting}
            disabled={followupRunning || !loaded || saving || isGuestOnline}
            onChange={(e) =>
              void handleFollowupConfigPatch({ followup_after_greeting: e.target.checked })
            }
          />
          <span>在招呼结束后进行一轮跟进</span>
        </label>
        <div className="followup-trigger-time-row">
          <label className="job-action-check">
            <input
              type="checkbox"
              checked={followupConfig.followup_at_time_enabled}
              disabled={followupRunning || !loaded || saving || isGuestOnline}
              onChange={(e) =>
                void handleFollowupConfigPatch({ followup_at_time_enabled: e.target.checked })
              }
            />
            <span>每日定时跟进</span>
          </label>
          <FocusSafeInput
            type="text"
            inputMode="numeric"
            className={`followup-time-input ${
              followupConfig.followup_at_time_enabled &&
              !isValidFollowupTime(followupConfig.followup_at_time)
                ? 'is-invalid'
                : ''
            }`}
            aria-label="每日定时跟进时间"
            placeholder="18:00"
            maxLength={5}
            disabled={followupRunning || !loaded || saving || isGuestOnline}
            value={followupConfig.followup_at_time}
            onChange={(e) =>
              void handleFollowupConfigPatch({ followup_at_time: e.target.value })
            }
          />

        </div>
        {followupConfig.followup_at_time_enabled &&
          !isValidFollowupTime(followupConfig.followup_at_time) && (
            <div className="followup-time-error" role="alert">
              请输入有效 24 小时制时间（HH:MM，如 18:00）
            </div>
          )}
        <div className="followup-trigger-time-row">
          <label className="job-action-check">
            <input
              type="checkbox"
              checked={followupConfig.followup_interval_enabled}
              disabled={followupRunning || !loaded || saving || isGuestOnline}
              onChange={(e) => void handleFollowupConfigPatch({ followup_interval_enabled: e.target.checked })}
            />
            <span title="仅在托管期间按间隔跟进已勾选的岗位">循环跟进</span>
          </label>
          <label className="followup-hours">
            每
            <FocusSafeInput
              aria-label="循环跟进间隔（小时）"
              type="number" min={1} max={168} step={1} inputMode="numeric"
              disabled={followupRunning || !loaded || saving || isGuestOnline}
              value={hoursDraft ?? String(followupConfig.followup_interval_hours)}
              onChange={(e) => setHoursDraft(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }}
              onBlur={(e) => {
                const hours = Number(e.currentTarget.value);
                setHoursDraft(null);
                if (!Number.isInteger(hours) || hours < 1 || hours > 168) {
                  onNotify('循环跟进间隔请填 1 至 168 的整数小时', 'error');
                } else if (hours !== followupConfig.followup_interval_hours) {
                  void handleFollowupConfigPatch({ followup_interval_hours: hours });
                }
              }}
            />
            小时
          </label>
        </div>
      </div>
      <div className="followup-range-row">
        <span className="field-label">日期范围</span>
        <div className="dashboard-scope-switch followup-range-switch" role="group" aria-label="跟进回复日期范围">
          {FOLLOWUP_DATE_RANGES.map((opt) => (
            <button
              key={opt.key}
              type="button"
              aria-pressed={followupConfig.date_range === opt.key}
              disabled={followupRunning || !loaded || saving || isGuestOnline}
              className={`dashboard-scope-btn ${
                followupConfig.date_range === opt.key ? 'is-active' : ''
              }`}
              onClick={() => void handleFollowupConfigPatch({ date_range: opt.key })}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      <div className="followup-checks-row">
        <label className="job-action-check">
          <input
            type="checkbox"
            checked={followupConfig.reply_peer_read_unreplied}
            disabled={followupRunning || !loaded || saving || isGuestOnline}
            onChange={(e) =>
              void handleFollowupConfigPatch({ reply_peer_read_unreplied: e.target.checked })
            }
          />
          <span>对方已读未回</span>
        </label>
        <label className="job-action-check">
          <input
            type="checkbox"
            checked={followupConfig.reply_we_unreplied}
            disabled={followupRunning || !loaded || saving || isGuestOnline}
            onChange={(e) =>
              void handleFollowupConfigPatch({ reply_we_unreplied: e.target.checked })
            }
          />
          <span>我方未回</span>
        </label>
      </div>
      <div className="followup-status-msg">对话中已明确不合适的岗位会暂停主动跟进。候选人发来新消息时仍会处理。</div>

      {followupRunning && (
        <div className="followup-action-row">
          <button
            type="button"
            className="btn btn-danger btn-sm full-width"
            disabled={busyAction !== null || followupState === 'stopping'}
            onClick={() => void handleFollowupStop()}
          >
            <Square size={12} />
            {followupState === 'stopping' || busyAction === 'followup_stop'
              ? '正在停止跟进...'
              : '停止跟进'}
          </button>
        </div>
      )}

      {followupStatus && (
        <div className="followup-status-box" data-testid="followup-status-box">
          <div className="followup-status-head">
            <span className="followup-status-stage">
              阶段：{followupStageLabel(followupStatus.current_stage)}
            </span>
            {followupStatus.current_candidate && (
              <span className="followup-status-candidate" title={followupStatus.current_candidate}>
                当前：{followupStatus.current_candidate}
                {followupStatus.current_job_title ? `（${followupStatus.current_job_title}）` : ''}
              </span>
            )}
          </div>
          {followupStatus.message && (
            <div className="followup-status-msg">{followupStatus.message}</div>
          )}
          {Object.keys(followupStatus.context_skips ?? {}).length > 0 && (
            <details className="followup-status-msg">
              <summary>本轮未回复原因（{Object.values(followupStatus.context_skips ?? {}).reduce((a, b) => a + b, 0)} 条）</summary>
              {Object.entries(followupStatus.context_skips ?? {}).map(([reason, count]) => (
                <div key={reason}>{reason} · {count} 条</div>
              ))}
              <div>在「运行日志」中搜索“跳过跟进”查看逐条记录。</div>
            </details>
          )}
          <div className="followup-stats-grid">
            <span className="followup-stat-chip">
              已翻页 <strong>{followupStats?.pages_scanned ?? 0}</strong>
            </span>
            <span className="followup-stat-chip">
              已扫描 <strong>{followupStats?.scanned ?? 0}</strong>
            </span>
            <span className="followup-stat-chip">
              已同步聊天 <strong>{followupStats?.history_synced ?? 0}</strong>
            </span>
            <span className="followup-stat-chip followup-stat-chip--ok">
              已跟进 <strong>{followupRepliedTotal}</strong>
            </span>
            <span className="followup-stat-chip">
              跳过送达 <strong>{followupStats?.skipped_sent_unread ?? 0}</strong>
            </span>
            <span className="followup-stat-chip followup-stat-chip--brand">
              触发加微 <strong>{followupStats?.exchange_triggered ?? 0}</strong>
            </span>
          </div>
        </div>
      )}
    </CollapsibleCard>
  );
}
