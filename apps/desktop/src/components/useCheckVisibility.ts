import { useLayoutEffect, useRef } from 'react';

// Scroll only the drawer. The sticky controls cover part of its client area.
export function useCheckVisibility(open: boolean, running: boolean, current: string | undefined) {
  const list = useRef<HTMLDivElement>(null);
  const following = useRef(false);

  useLayoutEffect(() => {
    const root = list.current;
    const drawer = root?.closest<HTMLElement>('.drawer-body');
    if (!open || !root || !drawer) {
      following.current = false;
      return;
    }
    if (!running && !following.current) return;
    following.current = running;
    const dock = drawer.querySelector<HTMLElement>('.hosting-actions');
    const card = root.closest('.collapsible-card');
    const align = () => {
      // Keep the drawer stable while a job card owns pointer capture.
      if (drawer.querySelector('.boss-mapping-list.is-sorting, .boss-map-drag-handle:active')) return;
      const row = root.querySelector<HTMLElement>('[data-check-current="true"]')
        ?? root.querySelector<HTMLElement>('[data-status="running"]')
        ?? root.querySelector<HTMLElement>('[data-status="failed"]')
        ?? root.querySelector<HTMLElement>('.selfcheck-all-passed-banner')
        ?? root.lastElementChild;
      if (!row || !drawer.clientHeight) return;
      const view = drawer.getBoundingClientRect();
      const top = view.top + 8;
      const bottom = Math.min(view.bottom, dock?.getBoundingClientRect().top ?? view.bottom) - 8;
      if (bottom <= top) return;
      const rect = row.getBoundingClientRect();
      const delta = rect.top < top || rect.height > bottom - top ? rect.top - top
        : Math.max(0, rect.bottom - bottom);
      if (Math.abs(delta) > 0.5) drawer.scrollTop += Math.round(delta);
    };
    align();
    const observer = new ResizeObserver(align);
    for (const node of [root, drawer, card, dock]) if (node) observer.observe(node);
    return () => observer.disconnect();
  }, [open, running, current]);
  return list;
}
