import React, { useState } from 'react';
import { ChevronDown } from 'lucide-react';

export type CollapsibleSummaryTone = 'neutral' | 'ok' | 'warn' | 'err' | 'brand';

export interface CollapsibleCardProps {
  title: string;
  stepBadge?: string;
  headerStatus?: React.ReactNode;
  icon?: React.ReactNode;
  summary?: React.ReactNode;
  summaryTone?: CollapsibleSummaryTone;
  alwaysShowSummary?: boolean;
  headerActions?: React.ReactNode;
  open?: boolean;
  defaultOpen?: boolean;
  onToggle?: (nextOpen: boolean) => void;
  className?: string;
  bodyClassName?: string;
  ariaLabel?: string;
  testId?: string;
  children: React.ReactNode;
}

/**
 * Shared desktop card with a prominent clickable header that collapses/expands the card body.
 * Supports both controlled (`open` + `onToggle`) and uncontrolled (`defaultOpen`) usage.
 */
export function CollapsibleCard({
  title,
  stepBadge,
  headerStatus,
  icon,
  summary,
  summaryTone = 'neutral',
  alwaysShowSummary: _alwaysShowSummary = false,
  headerActions,
  open,
  defaultOpen = true,
  onToggle,
  className = '',
  bodyClassName = '',
  ariaLabel,
  testId,
  children,
}: CollapsibleCardProps): React.JSX.Element {
  const [internalOpen, setInternalOpen] = useState<boolean>(defaultOpen);
  const isControlled = typeof open === 'boolean';
  const isOpen = isControlled ? open : internalOpen;

  const handleToggle = () => {
    const next = !isOpen;
    if (!isControlled) {
      setInternalOpen(next);
    }
    onToggle?.(next);
  };

  const hasBodyToolbar = Boolean(
    (summary !== undefined && summary !== null) || headerActions,
  );

  return (
    <section
      className={`card collapsible-card ${isOpen ? 'is-open' : 'is-collapsed'} ${className}`.trim()}
      aria-label={ariaLabel || title}
      data-testid={testId}
      data-open={isOpen ? 'true' : 'false'}
    >
      <div className="collapsible-card__header">
        <button
          type="button"
          className="collapsible-card__trigger"
          aria-expanded={isOpen}
          onClick={handleToggle}
        >
          <span className="collapsible-card__title-group">
            {stepBadge && <span className="collapsible-card__step">{stepBadge}</span>}
            {icon && <span className="collapsible-card__icon" aria-hidden="true">{icon}</span>}
            <span className="collapsible-card__title" title={title}>{title}</span>
          </span>
          <span className="collapsible-card__meta">
            {headerStatus}
            <ChevronDown
              size={16}
              className={`collapsible-card__chevron ${isOpen ? 'is-open' : ''}`}
              aria-hidden="true"
            />
          </span>
        </button>
      </div>
      <div
        className={`collapsible-card__collapse ${isOpen ? 'is-open' : 'is-collapsed'}`}
        aria-hidden={!isOpen}
        inert={!isOpen}
        data-collapsed={isOpen ? 'false' : 'true'}
      >
        <div className="collapsible-card__collapse-inner">
          <div className={`collapsible-card__body ${bodyClassName}`.trim()}>
            {hasBodyToolbar && (
              <div className="collapsible-card__toolbar">
                {summary !== undefined && summary !== null && (
                  <span
                    className={`collapsible-card__summary collapsible-card__summary--${summaryTone}`}
                  >
                    {summary}
                  </span>
                )}
                {headerActions && (
                  <div className="collapsible-card__actions">{headerActions}</div>
                )}
              </div>
            )}
            {children}
          </div>
        </div>
      </div>
    </section>
  );
}
