import type { BossWindowEvent } from '../types/ipc';

export const BOSS_DESKTOP_DOWNLOAD_URL = 'https://www.zhipin.com/desktop/';

export class BossClientMissingError extends Error {
  constructor() {
    super('未检测到 BOSS 直聘桌面版。请安装并打开后重新登录。');
  }
}

export async function waitForBossWindow(
  host: {
    getDockStatus: () => Promise<BossWindowEvent>;
    findBoss?: () => Promise<{ found: boolean }>;
    wakeBossClient: (startup?: boolean) => Promise<string>;
  },
  // Only login may hand an existing instance to the guarded startup check.
  // Explicit wake actions must still prove that the window is visible.
  autoLaunch: boolean | 'startup',
  timeoutMs = 15000,
  pollMs = 200,
): Promise<BossWindowEvent> {
  let expired = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      expired = true;
      reject(new Error('等待 BOSS 窗口超时。请手动打开 BOSS 主窗口后重试。'));
    }, timeoutMs);
  });
  const wait = async () => {
    let dock = await host.getDockStatus();
    // A hidden window, a failed RPC or a failed launch alone cannot prove the client is missing.
    const checkInstallation = async () => {
      if (expired || dock.boss_running || dock.boss_visible || !host.findBoss) return;
      const installation = await host.findBoss().catch(() => null);
      if (expired || installation?.found !== false) return;
      dock = await host.getDockStatus();
      if (!expired && !dock.boss_running && !dock.boss_visible) throw new BossClientMissingError();
    };
    // With manual launch, check immediately instead of waiting for the window timeout.
    if (!autoLaunch) await checkInstallation();
    if (!expired && autoLaunch && !(dock.boss_running && dock.boss_visible && dock.is_foreground)) {
      try {
        // A tray instance must remain hidden until the self-check pins its identity.
        const result = await host.wakeBossClient(autoLaunch === 'startup');
        if (autoLaunch === 'startup' && (
          result === 'waiting_for_boss_window' ||
          /^(?:restoring_boss_hwnd|reused_existing_boss_hwnd):\d+$/.test(result)
        )) {
          // The dock snapshot may be stale or have no HWND. Self-check owns
          // the three-second wake deadline and all decisions about restarting.
          return dock;
        }
      } catch {
        // Keep the normal login path fast. Native wake already tries installed clients first.
        if (autoLaunch === 'startup') await checkInstallation();
        if (dock.boss_running && dock.boss_visible) return dock;
        throw new Error('无法自动打开 BOSS。请确认客户端已安装，手动打开主窗口后重试。');
      }
    }
    while (!expired) {
      if (dock.boss_running && dock.boss_visible) return dock;
      await new Promise<void>((resolve) => setTimeout(resolve, pollMs));
      if (!expired) dock = await host.getDockStatus();
    }
    return timeout;
  };
  try {
    return await Promise.race([wait(), timeout]);
  } finally {
    clearTimeout(timer);
  }
}
