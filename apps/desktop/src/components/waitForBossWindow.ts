import type { BossWindowEvent } from '../types/ipc';

export async function waitForBossWindow(
  host: {
    getDockStatus: () => Promise<BossWindowEvent>;
    wakeBossClient: () => Promise<string>;
  },
  autoLaunch: boolean,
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
    if (!expired && autoLaunch && !(dock.boss_running && dock.boss_visible && dock.is_foreground)) {
      try {
        await host.wakeBossClient();
      } catch {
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
