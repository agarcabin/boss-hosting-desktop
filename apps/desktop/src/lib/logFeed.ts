import type { LogEntry } from '../types/ipc';

// Keep only a short fallback for copying while disconnected. The sidecar owns
// searchable history. A closed log view never needs to render on log events.
export function createLogFeed() {
  const listeners = new Set<() => void>();
  let tail: LogEntry[] = [];
  return {
    seed(entries: LogEntry[]) {
      // Events can arrive before the startup snapshot.
      tail = [...new Map([...entries, ...tail].map(entry => [entry.id, entry])).values()].slice(-120);
      listeners.forEach(notify => notify());
    },
    append(entry: LogEntry) {
      tail.push(entry);
      if (tail.length > 120) tail.shift();
      listeners.forEach(notify => notify());
    },
    recent: () => tail.slice(),
    subscribe(notify: () => void) {
      listeners.add(notify);
      return () => { listeners.delete(notify); };
    },
  };
}

export type LogFeed = ReturnType<typeof createLogFeed>;
