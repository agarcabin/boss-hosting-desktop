import type { greetingEstimate } from '../lib/greetingEstimate';

type Estimate = NonNullable<ReturnType<typeof greetingEstimate>>;

export function GreetingProgress({ estimate }: { estimate: Estimate }) {
  const { completed, target, percent, sweeping, label } = estimate;
  return (
    <div className="hosting-progress" role="progressbar" aria-label="招呼完成进度"
      aria-valuemin={0} aria-valuemax={target} aria-valuenow={completed}
      aria-valuetext={`已完成 ${completed}/${target} 人，${label}`}>
      <span className="greeting-fill" data-sweeping={sweeping} style={{ width: percent + '%' }} />
    </div>
  );
}
