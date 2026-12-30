import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { LoaderCircle, TriangleAlert } from 'lucide-react';
import { ipc, isTauriRuntime } from '../lib/ipc';
import type { BossRestartWaitState } from '../types/ipc';
import './BossRestartWait.css';

export function BossRestartWait({ wait }: { wait: BossRestartWaitState }) {
  const [fallback, setFallback] = useState(!isTauriRuntime());
  useEffect(() => {
    if (!isTauriRuntime()) return;
    const id = wait.wait_id;
    let active = true;
    let started = false;
    const close = () => void ipc.closeRestartWindow(id).catch(() => {});
    // Coalesce a StrictMode effect replay and very short waits. Scope all
    // cleanup to this wait ID, even if creation finishes after the QR appears.
    const timer = window.setTimeout(() => {
      started = true;
      void ipc.openRestartWindow(id).then(() => {
        if (!active) close();
      }).catch(() => {
        if (active) setFallback(true);
      });
    }, 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
      if (started) close();
    };
  }, [wait.wait_id]);
  return fallback ? <RestartPanel wait={wait} /> : null;
}

// A separate WebView never mounts App, signs in, starts self-check or launches
// BOSS. It only reflects an existing, verified restart in the shared sidecar.
export function RestartWindow() {
  const id = new URLSearchParams(window.location.search).get('wait') ?? '';
  const [wait, setWait] = useState<BossRestartWaitState | null>(null);
  useEffect(() => {
    let active = true;
    let timer = 0;
    async function sync() {
      try {
        const current = await ipc.systemSelfCheckStatus();
        if (!active) return;
        if (!current.running || !current.restart_wait || current.restart_wait.wait_id !== id) {
          void ipc.closeRestartWindow(id).catch(() => {});
          return;
        }
        setWait(current.restart_wait);
      } catch {
        // Do not leave a disconnected process obscuring a login prompt.
        if (active) void ipc.closeRestartWindow(id).catch(() => {});
        return;
      }
      if (active) timer = window.setTimeout(sync, 400);
    }
    void sync();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [id]);
  return wait ? <RestartPanel wait={wait} detached /> : null;
}

function RestartPanel({ wait, detached = false }: { wait: BossRestartWaitState; detached?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const started = useRef(performance.now() - wait.elapsed_ms);
  const [seconds, setSeconds] = useState(Math.floor(wait.elapsed_ms / 1000));
  const [pending, setPending] = useState<'open' | 'cancel' | null>(null);
  const [error, setError] = useState('');
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    const el = dialog.current;
    if (!el || expired) return;
    el.showModal();
    // Renew the host lease while this wait is still active. The native dock
    // resumes automatically if the view is lost or self-check finishes.
    const hold = (visible: boolean) => {
      void ipc.setRestartWaitVisible(wait.wait_id, visible).catch(() => {});
    };
    hold(true);
    const renew = window.setInterval(() => hold(true), 3000);
    const timer = window.setInterval(() => {
      setSeconds(Math.floor((performance.now() - started.current) / 1000));
    }, 250);
    return () => {
      window.clearInterval(timer);
      window.clearInterval(renew);
      el.close();
      hold(false);
    };
  }, [expired, wait.wait_id]);

  async function act(action: 'open' | 'cancel') {
    if (pending === 'cancel' || (action === 'open' && (!wait.can_open || pending))) return;
    setPending(action);
    setError('');
    try {
      const result = await ipc.restartWaitAction(wait.wait_id, action);
      if (result.reason === 'expired' || (action === 'cancel' && result.ok)) {
        setExpired(true);
        if (detached) void ipc.closeRestartWindow(wait.wait_id).catch(() => {});
      } else if (!result.ok) {
        setPending(prev => prev === action ? null : prev);
        setError('正在更新启动状态，请稍后重试');
      }
    } catch {
      setPending(prev => prev === action ? null : prev);
      setError('暂时无法连接内核，请重试');
    }
  }
  if (expired) return null;
  return createPortal(
    <dialog ref={dialog} className="boss-restart-wait" data-detached={detached}
      data-timeout={!!wait.timed_out} aria-labelledby="restart-wait-title"
      onCancel={event => { event.preventDefault(); void act('cancel'); }}>
      <div className="boss-restart-wait__icon">
        {wait.timed_out ? <TriangleAlert size={24} aria-hidden /> : <LoaderCircle size={24} aria-hidden />}
      </div>
      <h2 id="restart-wait-title">{wait.timed_out ? 'BOSS 重启超时' : '等待 BOSS 重启中，请稍后……'}</h2>
      {!wait.timed_out && <p>出现 BOSS 登录窗口后，请在该窗口完成登录。<br />登录成功后会自动继续自检。</p>}
      {wait.timed_out && <p role="alert">重启后 10 秒仍未检测到主窗口或登录窗口。请手动打开 BOSS，或取消本次自检。</p>}
      <p role="timer">已等待 <strong>{seconds}</strong> 秒</p>
      {error && <p role="alert">{error}</p>}
      <footer>
        <button type="button" className="btn" disabled={pending === 'cancel'}
          onClick={() => void act('cancel')}>{pending === 'cancel' ? '取消中…' : '取消'}</button>
        <button type="button" className="btn" disabled={!wait.can_open || wait.requested || !!pending}
          onClick={() => void act('open')}>{pending === 'open' || wait.requested ? '正在打开…' : '手动打开'}</button>
      </footer>
    </dialog>, document.body,
  );
}
