import React from 'react';
import { KeyRound, ArrowRight } from 'lucide-react';

interface OnboardingBannerProps {
  onGoToSettings: () => void;
}

/**
 * First-run zero-credential onboarding card displayed whenever `config.get().configured === false`.
 * Never embeds any default credentials, internal domains, or pre-filled secrets.
 */
export function OnboardingBanner({
  onGoToSettings,
}: OnboardingBannerProps): React.JSX.Element {
  return (
    <section className="onboarding-card" aria-label="首次启动引导">
      <div className="onboarding-head">
        <span className="onboarding-icon">
          <KeyRound size={16} />
        </span>
        <div>
          <h3 className="onboarding-title">云端知识库与智能服务待就绪</h3>
          <p className="onboarding-desc">
            登录云端平台即可自动启用默认知识库与智能分析服务（一般无需手动配置）；离线使用时可前往「设置 → 高级设置」补充本机配置。
          </p>
        </div>
      </div>
      <button
        type="button"
        className="btn btn-primary btn-sm onboarding-cta"
        onClick={onGoToSettings}
      >
        前往「设置」配置
        <ArrowRight size={14} />
      </button>
    </section>
  );
}
