import React from 'react';

interface BrandCloudIconProps {
  size?: number;
  className?: string;
}

/**
 * Unified desktop brand mark: rounded BOSS teal square (#54BCB7)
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
        <rect x="1" y="1" width="62" height="62" rx="14" fill="#54BCB7" />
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
