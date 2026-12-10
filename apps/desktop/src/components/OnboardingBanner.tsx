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
          <h3 className="onboarding-title">首次使用：完成本机安全凭据配置</h3>
          <p className="onboarding-desc">
            公开安装包不包含任何默认账号或密钥。请填写复盘模型 API 与云端知识库
            RAG 凭据（统一经 Windows DPAPI 加密存于本机）。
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
