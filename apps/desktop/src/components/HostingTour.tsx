import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const steps = [
  {
    id: 'check', title: '启动自检', target: '[data-testid="step1-self-check-card"] .collapsible-card__header',
    text: '启动时会检查 BOSS 登录状态和在招岗位。若有异常，展开「启动自检」，按提示处理后点「一键自检」。',
  },
  {
    id: 'config', title: '托管配置', target: '.hosting-config > .collapsible-card__header',
    text: '先在「岗位映射」选岗位。「定时招呼」设置时段，「跟进回复」设置跟进规则，「托管选项」管理亮屏和提醒。',
  },
  {
    id: 'jobs', title: '岗位设置', target: '.boss-mapping-list .boss-map-row',
    fallback: '.boss-mapping-card .card-body-toolbar',
    text: '待映射岗位排在前面。点「配置」选择云端企业和岗位。映射后，在卡片上勾选自动招呼或自动回复，修改剩余目标，拖动右侧手柄调整顺序。',
    empty: '先点「刷新本地岗位」获取在招岗位，或手动添加岗位。点「配置」完成映射后，就能在岗位卡上调整顺序、开关和招呼人数。',
  },
  {
    id: 'start', title: '开始托管', target: '.step2-start-btn',
    text: '核对岗位、开关和人数后，点「开始托管」。启用定时招呼后，也要先点这里，计划才会生效。',
  },
  {
    id: 'metrics', title: '进度看板', target: '.stats-dashboard',
    text: '切换本次、今日或累计，点数字看明细。「已换微」按聊天统计微信、电话或简历交换。招呼复核看「转人工」，回复待办看「待接管」。',
  },
  {
    id: 'controls', title: '托管控制', target: '.hosting-actions .control-grid',
    text: '托管启动后，主屏也会显示进度悬浮窗。在底部暂停、继续或终止托管，终止后悬浮窗会关闭。完成教程不会启动托管。',
  },
] as const;

export type TourStep = typeof steps[number]['id'];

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
  onStep: (step: TourStep | null) => void;
};

export function HostingTour({ account, ready, onStep }: Props) {
  const key = tourKey(account);
  const [index, setIndex] = useState(-1);
  const [empty, setEmpty] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const ring = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!ready) { setIndex(-1); return; }
    if (dismissed.has(key)) return;
    try { if (localStorage.getItem(key) === 'done') return; } catch { /* session only */ }
    const id = window.setTimeout(() => {
      setIndex(0);
    }, 700);
    return () => window.clearTimeout(id);
  }, [key, ready]);

  function finish() {
    dismissed.add(key);
    try { localStorage.setItem(key, 'done'); } catch { /* session only */ }
    setIndex(-1);
  }

  const active = ready && index >= 0;
  const step = steps[index];
  useLayoutEffect(() => {
    const node = dialog.current;
    if (!active || !node) return;
    const scroller = node.closest<HTMLElement>('.drawer-body');
    const previous = scroller?.scrollTop ?? 0;
    node.showModal();
    return () => {
      node.close();
      onStep(null);
      if (scroller) scroller.scrollTop = previous;
    };
  }, [active, onStep]);

  useLayoutEffect(() => {
    if (!active || !panel.current || !ring.current) return;
    const box = panel.current, highlight = ring.current;
    const root = box.closest<HTMLElement>('.hosting-flow-stack');
    if (!root) return;
    onStep(step.id);
    const scroller = root.closest<HTMLElement>('.drawer-body');
    const controls = root.querySelector<HTMLElement>('.hosting-actions');
    const position = () => {
      let el = root.querySelector<HTMLElement>(step.target);
      if ('fallback' in step) {
        setEmpty(!el);
        el ??= root.querySelector<HTMLElement>(step.fallback);
      }
      const button = step.id === 'start' || step.id === 'controls';
      const height = box.offsetHeight;
      const area = scroller?.getBoundingClientRect();
      const top = Math.max(0, area?.top ?? 0);
      const bottom = Math.min(innerHeight, area?.bottom ?? innerHeight,
        !button && controls ? controls.getBoundingClientRect().top : innerHeight);
      if (el && !button) {
        const bounds = el.getBoundingClientRect();
        if (scroller) {
          // Leave room for the hint on one side and keep the sticky controls clear.
          const above = step.id === 'metrics' && bottom > bounds.height + height + 32;
          const y = above ? bottom - bounds.height - 8 : top + 8;
          scroller.scrollTop += bounds.top - y;
        } else el.scrollIntoView({ block: 'nearest', behavior: 'instant' });
      }
      let rect = el?.getBoundingClientRect();
      if (rect && rect.height + height + 28 > innerHeight) {
        const compact = el?.querySelector<HTMLElement>('.boss-map-row__head, .stats-grid--secondary');
        if (compact) rect = compact.getBoundingClientRect();
      }
      const usable = rect && rect.height > 0 && rect.width > 0 && rect.top >= top - 1 &&
        rect.bottom <= bottom + 1 && (rect.top >= height + 20 || rect.bottom + height + 20 <= innerHeight);
      highlight.hidden = !usable;
      dialog.current?.classList.toggle('tour-dim', !usable);
      if (usable && rect) {
        Object.assign(highlight.style, { left: rect.left - 2 + 'px', top: rect.top - 2 + 'px',
          width: rect.width + 4 + 'px', height: rect.height + 4 + 'px' });
      }
      box.style.top = (usable && rect ? (rect.bottom + height + 20 <= innerHeight
        ? rect.bottom + 12 : rect.top - height - 12) : Math.max(6, (innerHeight - height) / 2)) + 'px';
    };
    let frame = 0;
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(position);
    };
    const observer = new ResizeObserver(schedule);
    [box, root, controls, scroller, ...root.querySelectorAll('.hosting-config, .boss-mapping-card, [data-testid="workbench-dashboard-card"]')]
      .forEach(el => { if (el) observer.observe(el); });
    const changes = new MutationObserver(schedule);
    const mapping = root.querySelector('.boss-mapping-card');
    if (step.id === 'jobs' && mapping) changes.observe(mapping, { childList: true, subtree: true });
    schedule();
    window.addEventListener('resize', schedule);
    box.scrollTop = 0;
    box.querySelector<HTMLButtonElement>('.btn-primary')?.focus({preventScroll:true});
    return () => {
      observer.disconnect();
      changes.disconnect();
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', schedule);
    };
  }, [active, step, onStep]);

  if (!active) return null;
  return (
    <dialog ref={dialog} className="hosting-tour" data-step={step.id} aria-labelledby="tour-title" aria-describedby="tour-help"
      onCancel={event => {event.preventDefault(); finish();}}>
      <div ref={ring} className="tour-highlight" aria-hidden="true" />
      <div ref={panel} className="tour-panel">
        <div className="tour-line">
          <strong>新手教程　{index + 1} / {steps.length}</strong>
          <button className="btn btn-ghost" type="button" onClick={finish}>跳过教程</button>
        </div>
        <div className="tour-steps" aria-hidden="true">
          {steps.map((step, i) => <span key={step.id} className={i <= index ? 'complete' : ''} />)}
        </div>
        <h2 id="tour-title" aria-live="polite">{step.title}</h2>
        <p id="tour-help">{empty && 'empty' in step ? step.empty : step.text}</p>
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
