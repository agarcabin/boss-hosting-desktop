import { useEffect, useState } from 'react';
import { listen } from '@tauri-apps/api/event';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { ArrowDownToLine, CircleCheck, RefreshCw } from 'lucide-react';
import { ipc } from '../lib/ipc';
import type { UpdateCheckResult, UpdateProgress } from '../types/ipc';

export function UpdateWindow() {
  const [info, setInfo] = useState<UpdateCheckResult | null>(null);
  const [progress, setProgress] = useState<UpdateProgress>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const ready = !!info?.ready_to_restart;
  const version = info?.latest_version || info?.version;
  const downloading = !ready && !error && ['downloading', 'verifying'].includes(progress?.stage || '');
  const close = () => void getCurrentWindow().close();

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      const status = await ipc.updaterStatus();
      if (!active) return;
      const last = status.last_check;
      const prepared = status.prepared_update;
      if (prepared?.ready_to_restart && (!last?.has_update || last.latest_version === prepared.version)) {
        setInfo({ ...last, ...prepared, latest_version: prepared.version || prepared.latest_version,
          current_version: status.current_version });
      } else if (last?.has_update) {
        setInfo(last);
      } else {
        setInfo(null);
        setError('当前没有可用更新。');
        return;
      }
      setError('');
      setProgress(status.download_progress?.version === last?.latest_version ? status.download_progress : undefined);
    };
    const load = () => void refresh().catch(() => { if (active) setError('无法读取更新信息，请稍后重试。'); });
    const events = [
      listen('update:refresh', load),
      listen<UpdateCheckResult>('event:update_status', ({ payload }) => {
        if (!active) return;
        if (payload.progress) setProgress(payload.progress);
        if (payload.ready_to_restart || payload.status === 'update_available') load();
        if (payload.status === 'error') setError(payload.message || '更新失败');
      }),
    ];
    load();
    return () => {
      active = false;
      events.forEach(event => void event.then(stop => stop()));
    };
  }, []);

  async function proceed(useAlternate = false) {
    if (!info || busy || downloading) return;
    setBusy(true);
    setError('');
    try {
      if (!ready) {
        const result = await ipc.updaterDownload(info, useAlternate);
        if (!result.ok || !result.ready_to_restart) throw new Error(result.message || '下载失败，请重试。');
        setInfo({ ...info, ...result });
      } else {
        const state = await ipc.updaterStatus();
        if (!state.prepared_update?.ready_to_restart || !version || state.prepared_update.version !== version) throw new Error('安装包已变化，请重新检查更新。');
        const run = await ipc.runStatus();
        if (['running', 'paused', 'stopping'].includes(run.phase)) throw new Error('请先结束托管，再重启安装。');
        const result = await ipc.updaterApply({ launch: true });
        if (!result.ok) throw new Error(result.message || '安装失败，请重试。');
        if (result.restart_required) await ipc.safeExit();
      }
    } catch (err) {
      setProgress(undefined);
      setError(err instanceof Error ? err.message : '操作失败，请稍后重试。');
    } finally {
      setBusy(false);
    }
  }

  return <main className="update-notice">
    <header>
      {ready ? <CircleCheck size={28} /> : <ArrowDownToLine size={28} />}
      <div>
        <h1>{ready ? '更新已校验' : version ? '发现新版本' : '版本更新'} {version && 'v' + version}</h1>
        {info && <span>当前版本 v{info.current_version} · {info.target_channel === 'beta' ? '内测版' : '正式版'}</span>}
      </div>
    </header>
    <section aria-label="版本说明">{info?.release_notes?.replace(/\*\*/g, '') || (info ? '暂无版本说明' : error ? '暂无版本说明' : '正在读取版本信息…')}</section>
    <div role="status">
      {error ? <span className="update-error">{error}</span> : downloading ?
        <>{progress?.stage === 'verifying' ? '正在校验安装包' : progress?.selecting_route ? '正在选择最快线路…'
          : (progress?.switch_count ? '已换线 · ' : '') + (progress?.use_alternate ? '镜像下载中 ' : '正在下载 ') + (progress?.total_bytes ? Math.round(progress.percent) + '%' : ((progress?.downloaded_bytes || 0) / 1048576).toFixed(1) + ' MB')}
          <progress max={100} value={progress?.percent || 0} /></> :
        ready ? '安装将关闭并重启桌面端。' : '下载完成后将校验安装包，确认后再安装。'}
    </div>
    <footer>
      <button className="btn btn-secondary" onClick={close}>{downloading ? '后台下载' : '稍后再说'}</button>
      {info?.alternate_download_available && !ready && !downloading && (
        <button className="btn btn-secondary" disabled={busy} onClick={() => void proceed(true)}>备用下载链接</button>
      )}
      <button className="btn btn-primary" disabled={!info || busy || downloading} onClick={() => void proceed()}>
        {ready ? <RefreshCw size={15} /> : <ArrowDownToLine size={15} />}
        {ready ? '重启并安装' : downloading || busy ? '正在下载' : '立即下载'}
      </button>
    </footer>
  </main>;
}
