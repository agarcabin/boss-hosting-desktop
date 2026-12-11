import React from 'react';

interface BrandCloudIconProps {
  size?: number;
  className?: string;
}

/**
 * Unified desktop brand mark: rounded emerald-green square (#0F8A6D / #0D9488)
 * with centered crisp white outline cloud (matches icon.ico / tray 32x32 / favicon).
 */
export function BrandCloudIcon({ size = 20, className = '' }: BrandCloudIconProps): React.JSX.Element {
  return (
    <span
      className={`brand-mark-icon ${className}`.trim()}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <svg viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="bossHostingBrandBg" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#0F9B82" />
            <stop offset="50%" stopColor="#0D9488" />
            <stop offset="100%" stopColor="#0F766E" />
          </linearGradient>
        </defs>
        <rect x="1" y="1" width="62" height="62" rx="14" fill="url(#bossHostingBrandBg)" />
        <g transform="translate(11.5 11.5) scale(1.7083)">
          <path
            d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"
            stroke="#FFFFFF"
            strokeWidth="2.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>
      </svg>
    </span>
  );
}
