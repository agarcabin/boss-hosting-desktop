import { useLayoutEffect, useRef, type PointerEvent, type KeyboardEvent } from 'react';
import { flushSync } from 'react-dom';

const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

function scrollParent(node: HTMLElement) {
  for (let parent = node.parentElement; parent; parent = parent.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(parent).overflowY)) return parent;
  }
  return document.documentElement;
}

function settle(el: HTMLElement, from: number, lifted: boolean) {
  const delta = from - el.getBoundingClientRect().top;
  if (reduced() || (!lifted && Math.abs(delta) < 1)) return;
  el.animate([
    { transform: 'translateY(' + delta + 'px) scale(' + (lifted ? .98 : 1) + ')',
      ...(lifted && { boxShadow: '0 14px 32px #113a5040', borderColor: '#4eb5a9' }) },
    { transform: 'none' },
  ], { duration: lifted ? 285 : 195, easing: 'cubic-bezier(.2,.78,.25,1)' });
}

function reveal(el: HTMLElement, pane: HTMLElement) {
  const target = el.getBoundingClientRect();
  const view = pane.getBoundingClientRect();
  const footer = el.closest('.boss-mapping-card')?.querySelector('.step2-start-footer');
  const bottom = Math.min(view.bottom, footer?.getBoundingClientRect().top ?? view.bottom);
  const correction = target.top < view.top || target.height > bottom - view.top - 16
    ? target.top - view.top - 8 : Math.max(0, target.bottom - bottom + 8);
  if (correction) pane.scrollBy({ top: correction, behavior: reduced() ? 'instant' : 'smooth' });
}

type Session = { pointer: number; move: (y: number) => void; end: (save: boolean) => void };

// Leave the React tree in its original order until drop, so capture and form state
// survive every preview. Only the inert copy escapes the scrolling viewport.
export function useJobCardSort(
  order: string, disabled: boolean, commit: (from: number, slot: number) => void,
) {
  const session = useRef<Session | null>(null);
  const finish = (save = false) => {
    const current = session.current;
    session.current = null;
    current?.end(save);
  };
  useLayoutEffect(() => {
    const cancel = () => finish();
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') cancel();
    };
    window.addEventListener('blur', cancel);
    window.addEventListener('resize', cancel);
    window.addEventListener('keydown', escape);
    return () => {
      window.removeEventListener('blur', cancel);
      window.removeEventListener('resize', cancel);
      window.removeEventListener('keydown', escape);
      cancel();
    };
  }, [order, disabled]);

  function start(event: PointerEvent<HTMLButtonElement>, from: number) {
    if (disabled || session.current || event.button !== 0 || !event.isPrimary) return;
    const handle = event.currentTarget;
    const el = handle.closest<HTMLElement>('.boss-map-row')!;
    const list = el.parentElement!;
    const cards = Array.from(list.children) as HTMLElement[];
    if (cards[from] !== el) return;
    const pane = scrollParent(el);
    const pointer = event.pointerId;
    handle.setPointerCapture(pointer);
    event.preventDefault();
    const startY = event.clientY;
    const gap = parseFloat(getComputedStyle(list).rowGap) || 0;
    const sizes = cards.map(card => card.getBoundingClientRect().height + gap);
    const initialScroll = pane.scrollTop;
    const box = el.getBoundingClientRect();
    let y = startY, target = from, frame = 0, last = performance.now();
    let ghost: HTMLElement | null = null;
    function position() {
      if (!ghost) return;
      const dy = y - startY + pane.scrollTop - initialScroll;
      const top = Math.max(5, Math.min(box.top + y - startY, innerHeight - box.height - 5));
      ghost.style.transform = 'translateY(' + top + 'px) scale(' + (reduced() ? 1 : .98) + ')';
      let next = from, shift = 0;
      while (next < cards.length - 1 && dy > shift + sizes[next + 1] / 2) shift += sizes[++next];
      while (next > 0 && dy < shift - sizes[next - 1] / 2) shift -= sizes[--next];
      if (target === next) return;
      target = next;
      cards.forEach((card, i) => {
        const offset = i === from ? shift : i > from && i <= next ? -sizes[from]
          : i < from && i >= next ? sizes[from] : 0;
        card.style.transform = offset ? 'translateY(' + offset + 'px)' : '';
      });
    }
    function scroll(now: number) {
      const bounds = pane.getBoundingClientRect();
      const edge = Math.min(76, bounds.height / 5);
      const speed = Math.min(1, Math.max(0, (y - bounds.bottom + edge) / edge))
        - Math.min(1, Math.max(0, (bounds.top + edge - y) / edge));
      if (speed) pane.scrollTop += speed * Math.max(0, Math.min(32, now - last)) * .7;
      last = now;
      position();
      frame = requestAnimationFrame(scroll);
    }
    session.current = {
      pointer,
      move(clientY) {
        y = clientY;
        if (!ghost) {
          if (Math.abs(y - startY) < 5) return;
          ghost = el.cloneNode(true) as HTMLElement;
          ghost.inert = true;
          ghost.setAttribute('aria-hidden', 'true');
          ghost.querySelectorAll('[id]').forEach(node => node.removeAttribute('id'));
          ghost.classList.add('boss-sort-preview');
          Object.assign(ghost.style, { left: box.left + 'px', width: box.width + 'px' });
          document.body.appendChild(ghost);
          list.classList.add('is-sorting');
          el.classList.add('boss-sort-slot');
          frame = requestAnimationFrame(scroll);
        }
        position();
      },
      end(save) {
        if (handle.hasPointerCapture(pointer)) handle.releasePointerCapture(pointer);
        cancelAnimationFrame(frame);
        if (!ghost) return;
        const tops = cards.map(card => (card === el ? ghost! : card).getBoundingClientRect().top);
        ghost.remove();
        list.classList.remove('is-sorting');
        el.classList.remove('boss-sort-slot');
        cards.forEach(card => card.style.removeProperty('transform'));
        if (save && target !== from) flushSync(() => commit(from, target > from ? target + 1 : target));
        if (!el.isConnected) return;
        cards.forEach((card, i) => settle(card, tops[i], card === el));
        if (save) reveal(el, pane);
      },
    };
  }
  function key(event: KeyboardEvent<HTMLButtonElement>, from: number) {
    if (disabled || session.current || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    const el = event.currentTarget.closest<HTMLElement>('.boss-map-row')!;
    const cards = [...el.parentElement!.children] as HTMLElement[];
    const tops = cards.map(card => card.getBoundingClientRect().top);
    flushSync(() => commit(from, event.key === 'ArrowUp' ? from - 1 : from + 2));
    cards.forEach((card, i) => settle(card, tops[i], false));
    event.currentTarget.focus({ preventScroll: true });
    reveal(el, scrollParent(el));
  }
  return {
    start, key,
    move: (e: PointerEvent) => { if (session.current?.pointer === e.pointerId) session.current.move(e.clientY); },
    drop: (e: PointerEvent) => { if (session.current?.pointer === e.pointerId) finish(true); },
    cancel: (e: PointerEvent) => { if (session.current?.pointer === e.pointerId) finish(); },
  };
}
