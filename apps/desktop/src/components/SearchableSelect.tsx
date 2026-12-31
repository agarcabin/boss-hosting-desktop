import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, Search, X } from 'lucide-react';
import { filterPinyinItems } from '../lib/pinyin';
import { ipc } from '../lib/ipc';

// Only accept plain RGB from the catalog. Older cached entries stay neutral.
export function companyColor(value?: string): string {
  return value && /^#[0-9a-f]{6}$/i.test(value) ? value : '#95A6B6';
}

export function CompanyDot({ color }: { color: string }) {
  return <span className="company-dot" aria-hidden="true" style={{ backgroundColor: companyColor(color) }} />;
}

export interface SearchableSelectOption {
  dotColor?: string;
  value: string;
  label: string;
  sublabel?: string;
  badge?: string;
  badgeTone?: 'brand' | 'ok' | 'warn' | 'muted';
  keywords?: string[];
  disabled?: boolean;
}

export interface SearchableSelectProps {
  id?: string;
  value: string;
  options: readonly SearchableSelectOption[];
  placeholder?: string;
  searchPlaceholder?: string;
  emptyText?: string;
  disabled?: boolean;
  clearable?: boolean;
  compact?: boolean;
  ariaLabel?: string;
  onChange: (value: string) => void;
}

/**
 * Offline Chinese + full-pinyin + pinyin-initials searchable combobox.
 * Focus-safe for Tauri Win32 `WS_EX_NOACTIVATE` sidebars and fully keyboard navigable.
 */
export function SearchableSelect({
  id,
  value,
  options,
  placeholder = '请选择',
  searchPlaceholder = '搜索中文 / 拼音 / 首字母...',
  emptyText = '无匹配项',
  disabled = false,
  clearable = false,
  compact = false,
  ariaLabel,
  onChange,
}: SearchableSelectProps): React.JSX.Element {
  const autoId = useId();
  const listboxId = `${id || autoId}-listbox`;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [highlightIndex, setHighlightIndex] = useState(0);
  const [flipUp, setFlipUp] = useState(false);

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  const selectedOption = useMemo(
    () => options.find((opt) => opt.value === value) ?? null,
    [options, value],
  );

  const filtered = useMemo(
    () =>
      filterPinyinItems(
        options,
        query,
        (opt) => opt.label,
        (opt) => [opt.sublabel || '', opt.badge || '', ...(opt.keywords || [])],
      ),
    [options, query],
  );

  const closeDropdown = useCallback(() => {
    setOpen(false);
    setQuery('');
    void ipc.setInputFocusMode(false);
  }, []);

  const openDropdown = useCallback(() => {
    if (disabled) return;
    if (rootRef.current) {
      const rect = rootRef.current.getBoundingClientRect();
      const panel = rootRef.current.closest('.collapsible-card');
      const drawer = rootRef.current.closest('.drawer-body');
      const viewport = drawer?.getBoundingClientRect();
      const footer = drawer?.querySelector(':scope[data-active-tab="hosting"] .hosting-actions')?.getBoundingClientRect();
      const top = Math.max(0, viewport?.top ?? 0, panel?.getBoundingClientRect().top ?? 0);
      const bottom = Math.min(window.innerHeight, viewport?.bottom ?? Infinity, footer?.top ?? Infinity,
        panel?.classList.contains('boss-mapping-card') ? panel.getBoundingClientRect().bottom : Infinity);
      const above = rect.top - top;
      const below = bottom - rect.bottom;
      const up = below < 248 && above > below;
      setFlipUp(up);
      rootRef.current.style.setProperty('--select-space', Math.max(90, (up ? above : below) - 10) + 'px');
    }
    setOpen(true);
    setQuery('');
    const currentIdx = options.findIndex((o) => o.value === value && !o.disabled);
    setHighlightIndex(currentIdx >= 0 ? currentIdx : 0);
    void ipc.setInputFocusMode(true);
  }, [disabled, options, value]);

  useEffect(() => {
    if (open && disabled) closeDropdown();
  }, [open, disabled, closeDropdown]);

  // Focus search input when opening
  useEffect(() => {
    if (!open) return;
    const raf = window.requestAnimationFrame(() => {
      searchInputRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [open]);

  // Reset highlight index when filtered list shrinks
  useEffect(() => {
    if (highlightIndex >= filtered.length) {
      setHighlightIndex(filtered.length > 0 ? 0 : -1);
    }
  }, [filtered.length, highlightIndex]);

  // Keep highlighted option scrolled into view
  useEffect(() => {
    if (!open || highlightIndex < 0 || !listRef.current) return;
    const el = listRef.current.querySelector<HTMLElement>(
      `[data-option-index="${highlightIndex}"]`,
    );
    el?.scrollIntoView({ block: 'nearest' });
  }, [open, highlightIndex]);

  // Close on click outside
  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (ev: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(ev.target as Node)) {
        closeDropdown();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [open, closeDropdown]);

  // Ensure focus mode is released on unmount
  useEffect(() => {
    return () => {
      void ipc.setInputFocusMode(false);
    };
  }, []);

  const commitOption = useCallback(
    (opt: SearchableSelectOption) => {
      if (opt.disabled) return;
      onChange(opt.value);
      closeDropdown();
      triggerRef.current?.focus({ preventScroll: true });
    },
    [onChange, closeDropdown],
  );

  const moveHighlight = useCallback(
    (delta: 1 | -1) => {
      if (filtered.length === 0) return;
      let next = highlightIndex;
      for (let step = 0; step < filtered.length; step++) {
        next = (next + delta + filtered.length) % filtered.length;
        if (!filtered[next].disabled) {
          setHighlightIndex(next);
          return;
        }
      }
    },
    [filtered, highlightIndex],
  );

  const handleTriggerKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      openDropdown();
    }
  };

  const handleSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      moveHighlight(1);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      moveHighlight(-1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (highlightIndex >= 0 && highlightIndex < filtered.length) {
        commitOption(filtered[highlightIndex]);
      } else if (filtered.length === 1 && !filtered[0].disabled) {
        commitOption(filtered[0]);
      }
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeDropdown();
      triggerRef.current?.focus({ preventScroll: true });
    } else if (e.key === 'Tab') {
      closeDropdown();
    }
  };

  return (
    <div
      ref={rootRef}
      className={`sselect ${compact ? 'sselect--compact' : ''} ${open ? 'is-open' : ''} ${
        disabled ? 'is-disabled' : ''
      }`}
    >
      <div className="sselect__trigger-wrap">
        <button
          ref={triggerRef}
          id={id}
          type="button"
          role="combobox"
          aria-expanded={open}
          aria-controls={listboxId}
          aria-haspopup="listbox"
          aria-label={ariaLabel}
          className="sselect__trigger"
          disabled={disabled}
          onClick={() => (open ? closeDropdown() : openDropdown())}
          onKeyDown={handleTriggerKeyDown}
        >
          <span
            className={`sselect__value ${!selectedOption ? 'sselect__value--placeholder' : ''}`}
            title={
              selectedOption
                ? selectedOption.sublabel
                  ? `${selectedOption.label}（${selectedOption.sublabel}）`
                  : selectedOption.label
                : placeholder
            }
          >
            {selectedOption?.dotColor && <CompanyDot color={selectedOption.dotColor} />}
            {selectedOption ? selectedOption.label : placeholder}
          </span>
          {selectedOption?.badge && (!compact || selectedOption.badgeTone === 'warn') && (
            <span className={`sselect__inline-badge sselect__inline-badge--${selectedOption.badgeTone || 'muted'}`}>
              {selectedOption.badge}
            </span>
          )}
          <ChevronDown size={compact ? 12 : 14} className={`sselect__chevron ${open ? 'is-open' : ''}`} />
        </button>

        {clearable && value && !disabled && (
          <button
            type="button"
            className="sselect__clear"
            aria-label="清空已选项"
            title="清空"
            onClick={(e) => {
              e.stopPropagation();
              onChange('');
              setQuery('');
            }}
          >
            <X size={11} />
          </button>
        )}
      </div>

      {open && (
        <div
          className={`sselect__popover ${flipUp ? 'sselect__popover--up' : ''}`}
          role="presentation"
        >
          <div className="sselect__search-row">
            <Search size={12} className="sselect__search-icon" aria-hidden="true" />
            <input
              ref={searchInputRef}
              type="text"
              className="sselect__search-input"
              placeholder={searchPlaceholder}
              value={query}
              aria-label="搜索下拉选项"
              aria-controls={listboxId}
              aria-activedescendant={filtered[highlightIndex] ? listboxId + '-' + highlightIndex : undefined}
              autoComplete="off"
              onFocus={() => void ipc.setInputFocusMode(true)}
              onChange={(e) => {
                setQuery(e.target.value);
                setHighlightIndex(0);
              }}
              onKeyDown={handleSearchKeyDown}
            />
            {query && (
              <button
                type="button"
                className="sselect__search-clear"
                aria-label="清空搜索词"
                onClick={() => {
                  setQuery('');
                  setHighlightIndex(0);
                  searchInputRef.current?.focus();
                }}
              >
                <X size={11} />
              </button>
            )}
          </div>

          <div
            ref={listRef}
            id={listboxId}
            role="listbox"
            className="sselect__list"
          >
            {filtered.length === 0 ? (
              <div className="sselect__empty">{emptyText}</div>
            ) : (
              filtered.map((opt, idx) => {
                const isSelected = opt.value === value;
                const isHighlighted = idx === highlightIndex;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="option"
                    id={listboxId + '-' + idx}
                    aria-selected={isSelected}
                    disabled={opt.disabled}
                    data-option-index={idx}
                    className={`sselect__option ${isSelected ? 'is-selected' : ''} ${
                      isHighlighted ? 'is-highlighted' : ''
                    }`}
                    onMouseEnter={() => setHighlightIndex(idx)}
                    onMouseDown={(e) => {
                      e.preventDefault();
                      commitOption(opt);
                    }}
                  >
                    <div className="sselect__option-main">
                      <span className="sselect__option-label">
                        {opt.dotColor && <CompanyDot color={opt.dotColor} />}{opt.label}
                      </span>
                      {opt.sublabel && (
                        <span className="sselect__option-sub">{opt.sublabel}</span>
                      )}
                    </div>
                    <div className="sselect__option-right">
                      {opt.badge && (
                        <span
                          className={`sselect__inline-badge sselect__inline-badge--${opt.badgeTone || 'muted'}`}
                        >
                          {opt.badge}
                        </span>
                      )}
                      {isSelected && <Check size={13} className="sselect__check" aria-hidden="true" />}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
