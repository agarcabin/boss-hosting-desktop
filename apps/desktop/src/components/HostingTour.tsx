import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const steps = [
  ['[data-testid="step1-self-check-card"] .collapsible-card__header', '先确认 BOSS 已就绪', '软件启动时会自动检查登录和在招岗位。遇到异常，展开「启动自检」，再点击「一键自检」。'],
  ['.boss-mapping-card .collapsible-card__header', '将本机岗位对应到云端', '展开「岗位映射」，点击「配置」选择云端企业和岗位。勾选自动招呼后，填入这次要招呼的人数。'],
  ['.hosting-options .collapsible-card__header', '设置时段和提醒', '展开「托管选项」设置亮屏和小八提醒。绑定企微后，可分别接收招呼进度与结果、联系方式和异常提醒。'],
  ['.step2-start-btn', '准备好再开始', '确认岗位和数量后点击「开始托管」。如果设置了定时，点击后计划才会生效。'],
  ['.hosting-actions', '随时控制托管', '底部可以暂停、继续或终止。切到副屏后，可通过悬浮看板查看招呼进度。'],
] as const;

export function tourKey(id: number | string) {
  return 'boss.hosting.onboarding.v1.' + id;
}
const dismissed = new Set<string>();
export function resetTour(id: number | string) {
  dismissed.delete(tourKey(id));
  try { localStorage.removeItem(tourKey(id)); } catch { /* session only */ }
}

type Props = {
  account: string | number;
  ready: boolean;
  openMapping: (open: boolean) => void;
  mappingOpen: boolean;
};

export function HostingTour({ account, ready, openMapping, mappingOpen }: Props) {
  const key = tourKey(account);
  const [index, setIndex] = useState(-1);
  const original = useRef(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const ring = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const latestOpen = useRef(mappingOpen);
  latestOpen.current = mappingOpen;
  useEffect(() => {
    if (!ready) { setIndex(-1); return; }
    if (dismissed.has(key)) return;
    try { if (localStorage.getItem(key) === 'done') return; } catch { /* session only */ }
    const id = window.setTimeout(() => {
      original.current = latestOpen.current;
      setIndex(0);
    }, 700);
    return () => window.clearTimeout(id);
  }, [key, ready]);

  function finish() {
    dismissed.add(key);
    try { localStorage.setItem(key, 'done'); } catch { /* session only */ }
    setIndex(-1);
    openMapping(original.current);
    requestAnimationFrame(() => document.querySelector(original.current
      ? '.boss-mapping-card' : '[data-testid="step1-self-check-card"]')?.scrollIntoView({block:'start'}));
  }

  const active = ready && index >= 0;
  useLayoutEffect(() => {
    if (!active || !dialog.current) return;
    const node = dialog.current;
    node.showModal();
    return () => node.close();
  }, [active]);

  useLayoutEffect(() => {
    if (!active || !panel.current || !ring.current) return;
    const box = panel.current, highlight = ring.current;
    if (index >= 1 && index <= 3) openMapping(true);
    const position = () => {
      const el = document.querySelector<HTMLElement>(steps[index][0]);
      if (el && index < 4) el.scrollIntoView({block:'center', behavior:'instant'});
      const rect = el?.getBoundingClientRect();
      const height = box.offsetHeight;
      const usable = rect && rect.height > 0 && rect.top >= 0 && rect.bottom <= window.innerHeight &&
        (rect.top >= height + 22 || rect.bottom + height + 22 <= window.innerHeight);
      highlight.hidden = !usable;
      dialog.current?.classList.toggle('tour-dim', !usable);
      if (usable && rect) {
        Object.assign(highlight.style, { left: rect.left - 2 + 'px', top: rect.top - 2 + 'px',
          width: rect.width + 4 + 'px', height: rect.height + 4 + 'px' });
      }
      box.style.top = (usable && rect ? (rect.bottom + height + 22 <= innerHeight
        ? rect.bottom + 12 : rect.top - height - 12) : Math.max(6, (innerHeight - height) / 2)) + 'px';
    };
    position();
    const timer = window.setTimeout(position, 350);
    const observer = new ResizeObserver(position);
    observer.observe(box);
    const card = document.querySelector('.boss-mapping-card');
    if (card) observer.observe(card);
    window.addEventListener('resize', position);
    box.querySelector<HTMLButtonElement>('.btn-primary')?.focus({preventScroll:true});
    return () => {
      observer.disconnect();
      window.clearTimeout(timer);
      window.removeEventListener('resize', position);
    };
  }, [active, index, openMapping, mappingOpen]);

  if (!active) return null;
  return (
    <dialog ref={dialog} className="hosting-tour" aria-labelledby="tour-title"
      onCancel={event => {event.preventDefault(); finish();}}>
      <div ref={ring} className="tour-highlight" aria-hidden="true" />
      <div ref={panel} className="tour-panel">
        <div className="tour-line">
          <strong>新手教程　{index + 1} / {steps.length}</strong>
          <button className="btn btn-ghost" type="button" onClick={finish}>跳过教程</button>
        </div>
        <div className="tour-steps" aria-hidden="true">
          {steps.map((step, i) => <span key={step[0]} className={i <= index ? 'complete' : ''} />)}
        </div>
        <h2 id="tour-title">{steps[index][1]}</h2>
        <p>{steps[index][2]}</p>
        <div className="tour-line">
          {index > 0 ? <button type="button" className="btn btn-secondary" onClick={() => setIndex(index - 1)}>上一步</button> : <span />}
          <button type="button" className="btn btn-primary" onClick={() => index + 1 === steps.length ? finish() : setIndex(index + 1)}>
            {index + 1 === steps.length ? '完成教程' : '下一步'}
          </button>
        </div>
      </div>
    </dialog>
  );
}
