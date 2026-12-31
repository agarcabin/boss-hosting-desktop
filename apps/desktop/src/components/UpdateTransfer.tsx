import { useEffect, useState } from 'react';
import { Clock3, Gauge, Network, Package } from 'lucide-react';
import type { UpdateProgress } from '../types/ipc';

export function formatBytes(bytes: number) {
  if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + ' MB';
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return Math.floor(bytes) + ' B';
}

export function formatEta(seconds?: number | null) {
  if (!seconds || seconds < 0 || !Number.isFinite(seconds)) return '—';
  if (seconds < 60) return seconds + ' 秒';
  if (seconds >= 3600) return Math.floor(seconds / 3600) + ' 小时 ' + Math.floor(seconds % 3600 / 60) + ' 分';
  return Math.floor(seconds / 60) + ' 分' + (seconds % 60 ? ' ' + seconds % 60 + ' 秒' : '');
}

function routeLabel(p: UpdateProgress) {
  if (p.selecting_route) return '自动测速中';
  if (p.route === 'mirror' || p.use_alternate) return p.mirror_host || 'GitHub 镜像';
  if (p.route === 'github') return 'GitHub 直连';
  return p.route === 'platform' ? '平台直连' : '正在连接';
}

export function UpdateTransfer({ progress: p, size = 0, ready = false }: {
  progress?: UpdateProgress; size?: number; ready?: boolean;
}) {
  const [stale, setStale] = useState(false);
  const active = !ready && p?.stage === 'downloading';
  useEffect(() => {
    setStale(false);
    if (!active || p?.selecting_route) return;
    const timer = window.setTimeout(() => setStale(true), 3500);
    return () => window.clearTimeout(timer);
  }, [active, p]);
  const total = p?.total_bytes || size;
  if (!p || ready || (!active && p.stage !== 'verifying')) {
    return total > 0 ? <span className="update-package"><Package size={14} aria-hidden />安装包 {formatBytes(total)}</span> : null;
  }
  const speed = p.bytes_per_second || 0;
  const waiting = p.selecting_route || stale;
  const percent = Math.max(0, Math.min(100, p.percent || 0));
  const stage = !active ? '正在校验安装包' : p.selecting_route ? '正在选择最快线路…'
    : stale ? '等待网络响应…' : p.switch_count ? '已换线 · 下载中' : '正在下载';
  return <div className="update-transfer" aria-label="更新下载进度">
    <div className="update-transfer__title">
      <strong>{stage}</strong>
      <span>{formatBytes(p.downloaded_bytes)}{total > 0 && <> / {formatBytes(total)} <b>{percent}%</b></>}</span>
    </div>
    <div className="update-progress-track" role="progressbar" aria-label="下载进度"
      aria-valuenow={total ? percent : undefined} aria-valuemin={0} aria-valuemax={100}>
      <div className="update-progress-fill" style={{ width: (total ? percent : 0) + '%' }} />
    </div>
    <dl>
      <div><dt><Gauge size={13} />实时速度</dt><dd>{!active || waiting ? '—' : speed ? formatBytes(speed) + '/s' : '测速中'}</dd></div>
      <div><dt><Clock3 size={13} />预计剩余</dt><dd>{active && !waiting && total && speed ? formatEta(p.eta_seconds) : '—'}</dd></div>
      <div><dt><Network size={13} />当前线路</dt><dd>{routeLabel(p)}</dd></div>
    </dl>
  </div>;
}
