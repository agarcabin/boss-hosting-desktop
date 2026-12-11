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
          <h3 className="onboarding-title">云端 RAG 与 AI 引擎待就绪</h3>
          <p className="onboarding-desc">
            登录云端一体化平台即可自动启用平台默认的云端 RAG 知识库与 DeepSeek
            引擎（一般无需手动配置）；离线使用时可前往「设置 → 高级设置」补充本机凭据。
          </p>
        </div>
      </div>
      <button
        type="button"
        className="btn btn-primary btn-sm onboarding-cta"
        onClick={onGoToSettings}
      >
        前往「设置与诊断」配置
        <ArrowRight size={14} />
      </button>
    </section>
  );
}
