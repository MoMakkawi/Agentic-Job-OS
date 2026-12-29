import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export interface ExcelColumnHeaderProps {
  label: string;
  align?: 'left' | 'right';
  className?: string;
  widthClass?: string;
  sortable?: boolean;
  sortDirection?: 'asc' | 'desc' | null;
  sortPriority?: number | null;
  nextSortPriority?: number;
  onSort?: (dir: 'asc' | 'desc') => void;
  onAddToSort?: (dir: 'asc' | 'desc') => void;
  onMakePrimarySort?: () => void;
  onRemoveSort?: () => void;
  onShiftClickSort?: () => void;
  active?: boolean;
  onClear?: () => void;
  menuWidth?: number;
  children?: React.ReactNode;
}

export function ExcelColumnHeader({
  label,
  align = 'left',
  className = '',
  widthClass = '',
  sortable = false,
  sortDirection = null,
  sortPriority = null,
  nextSortPriority = 2,
  onSort,
  onAddToSort,
  onMakePrimarySort,
  onRemoveSort,
  onShiftClickSort,
  active = false,
  onClear,
  menuWidth = 256,
  children,
}: ExcelColumnHeaderProps) {
  const [open, setOpen] = useState(false);
  const thRef = useRef<HTMLTableCellElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [coords, setCoords] = useState<{ top: number; left: number; maxHeight: number }>({
    top: 0,
    left: 0,
    maxHeight: 420,
  });

  const updatePosition = () => {
    const anchor = thRef.current;
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const safeWidth = Math.min(menuWidth, vw - 16);

    let left = align === 'right' ? rect.right - safeWidth : rect.left;
    left = Math.max(8, Math.min(left, vw - safeWidth - 8));

    const spaceBelow = vh - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    const measuredH = menuRef.current?.offsetHeight ?? 300;

    if (spaceBelow < Math.min(measuredH, 240) && spaceAbove > spaceBelow) {
      const top = Math.max(8, rect.top - Math.min(measuredH, spaceAbove) - 4);
      setCoords({ top, left, maxHeight: Math.max(180, spaceAbove) });
    } else {
      const top = rect.bottom + 4;
      setCoords({ top, left, maxHeight: Math.max(200, Math.min(460, spaceBelow)) });
    }
  };

  useLayoutEffect(() => {
    if (open) {
      updatePosition();
      const raf = window.requestAnimationFrame(updatePosition);
      return () => window.cancelAnimationFrame(raf);
    }
  }, [open, menuWidth, align]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        menuRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const onResize = () => updatePosition();
    const onScroll = (e: Event) => {
      if (menuRef.current && e.target instanceof Node && menuRef.current.contains(e.target)) {
        return;
      }
      updatePosition();
    };

    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const isHighlighted = active || sortDirection !== null || open;

  return (
    <th
      ref={thRef}
      scope="col"
      className={`select-none whitespace-nowrap align-middle ${widthClass} ${className}`}
    >
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={(e) => {
          if (e.shiftKey && sortable && onShiftClickSort) {
            e.preventDefault();
            onShiftClickSort();
            return;
          }
          setOpen((prev) => !prev);
        }}
        className={`group inline-flex items-center gap-1.5 h-7 px-1 -mx-1 rounded-xs transition-colors hover:bg-surface-hover/80 ${
          align === 'right' ? 'ml-auto flex-row-reverse' : ''
        }`}
        title={
          sortable && onShiftClickSort
            ? `Filter or sort by ${label} (Shift+Click to add to sort chain)`
            : `Filter or sort by ${label}`
        }
      >
        <span
          className={`font-label text-label-sm uppercase transition-colors ${
            isHighlighted ? 'text-on-canvas' : 'text-on-surface-secondary group-hover:text-on-canvas'
          }`}
        >
          {label}
        </span>

        {sortDirection && (
          <span
            className="inline-flex items-center gap-0.5 text-[11px] leading-none text-on-tier-a font-mono"
            aria-label={`Sorted ${sortDirection}${sortPriority ? `, priority ${sortPriority}` : ''}`}
          >
            <span>{sortDirection === 'asc' ? '↑' : '↓'}</span>
            {sortPriority !== null && sortPriority > 0 && (
              <span className="inline-flex items-center justify-center min-w-[14px] h-[14px] px-0.5 rounded-full bg-primary/20 border border-success-solid/40 text-[9.5px] leading-none font-semibold tabular-nums">
                {sortPriority}
              </span>
            )}
          </span>
        )}

        <span
          className={`inline-flex items-center justify-center w-4 h-4 rounded-xs transition-colors shrink-0 ${
            active
              ? 'bg-primary/15 border border-success-solid/40 text-on-tier-a'
              : open
                ? 'bg-surface-subtle text-on-canvas border border-border-strong'
                : 'text-on-surface-muted group-hover:text-on-canvas'
          }`}
          aria-hidden="true"
        >
          {active ? (
            <svg className="w-2.5 h-2.5" viewBox="0 0 16 16" fill="currentColor">
              <path d="M1.5 2.5h13L9.5 8.5v4.5l-3 1.5V8.5L1.5 2.5Z" />
            </svg>
          ) : (
            <svg className="w-3 h-3" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75">
              <path d="M4.5 6.5L8 10l3.5-3.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          )}
        </span>
      </button>

      {open &&
        createPortal(
          <div
            ref={menuRef}
            role="dialog"
            aria-label={`${label} filter and sort`}
            style={{
              position: 'fixed',
              top: `${coords.top}px`,
              left: `${coords.left}px`,
              width: `${Math.min(menuWidth, window.innerWidth - 16)}px`,
              maxHeight: `${coords.maxHeight}px`,
            }}
            className="z-50 flex flex-col rounded-md bg-card border border-border-strong shadow-popover text-left font-body text-[13px] text-on-canvas normal-case tracking-normal overflow-hidden"
          >
            {sortable && onSort && (
              <div className="p-1.5 border-b border-border-subtle flex flex-col gap-0.5 shrink-0">
                <button
                  type="button"
                  onClick={() => (sortDirection && onAddToSort ? onAddToSort('asc') : onSort('asc'))}
                  className={`h-8 px-2.5 rounded-xs flex items-center justify-between text-[12.5px] transition-colors ${
                    sortDirection === 'asc'
                      ? 'bg-primary/15 text-on-tier-a font-medium'
                      : 'text-on-canvas hover:bg-canvas'
                  }`}
                >
                  <span className="inline-flex items-center gap-2">
                    <span className="font-mono text-[12px] w-3.5 text-center">↑</span>
                    <span>{sortDirection ? 'Sort Ascending' : 'Sort Ascending (Only)'}</span>
                  </span>
                  {sortDirection === 'asc' && (
                    <span className="text-[11px]">
                      {sortPriority ? `#${sortPriority}` : 'Active'}
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => (sortDirection && onAddToSort ? onAddToSort('desc') : onSort('desc'))}
                  className={`h-8 px-2.5 rounded-xs flex items-center justify-between text-[12.5px] transition-colors ${
                    sortDirection === 'desc'
                      ? 'bg-primary/15 text-on-tier-a font-medium'
                      : 'text-on-canvas hover:bg-canvas'
                  }`}
                >
                  <span className="inline-flex items-center gap-2">
                    <span className="font-mono text-[12px] w-3.5 text-center">↓</span>
                    <span>{sortDirection ? 'Sort Descending' : 'Sort Descending (Only)'}</span>
                  </span>
                  {sortDirection === 'desc' && (
                    <span className="text-[11px]">
                      {sortPriority ? `#${sortPriority}` : 'Active'}
                    </span>
                  )}
                </button>

                {!sortDirection && onAddToSort && (
                  <div className="mt-0.5 pt-1 border-t border-border-subtle/70 flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => onAddToSort('asc')}
                      className="flex-1 h-7 px-2 rounded-xs bg-canvas/70 border border-border-subtle text-[11px] font-label text-on-surface-secondary hover:text-on-canvas hover:border-border-strong transition-colors"
                      title={`Append ascending as sort priority #${nextSortPriority} (Shift+Click header)`}
                    >
                      + Add as #{nextSortPriority} ↑
                    </button>
                    <button
                      type="button"
                      onClick={() => onAddToSort('desc')}
                      className="flex-1 h-7 px-2 rounded-xs bg-canvas/70 border border-border-subtle text-[11px] font-label text-on-surface-secondary hover:text-on-canvas hover:border-border-strong transition-colors"
                      title={`Append descending as sort priority #${nextSortPriority} (Shift+Click header)`}
                    >
                      + Add as #{nextSortPriority} ↓
                    </button>
                  </div>
                )}

                {sortDirection && sortPriority !== null && sortPriority > 1 && onMakePrimarySort && (
                  <button
                    type="button"
                    onClick={onMakePrimarySort}
                    className="h-7 px-2 rounded-xs bg-canvas/70 border border-border-subtle text-[11px] font-label text-on-surface-secondary hover:text-on-canvas hover:border-border-strong text-left transition-colors"
                  >
                    Move to #1 (Primary)
                  </button>
                )}

                {sortDirection && onRemoveSort && (
                  <button
                    type="button"
                    onClick={onRemoveSort}
                    className="h-6 px-2 rounded-xs text-[11px] font-label text-on-surface-muted hover:text-on-tier-d text-left transition-colors"
                  >
                    Remove from sort chain
                  </button>
                )}
              </div>
            )}

            {children && (
              <div className="p-2.5 flex-1 min-h-0 overflow-y-auto flex flex-col gap-2">
                {children}
              </div>
            )}

            <div className="px-2.5 py-2 border-t border-border-subtle bg-surface/60 flex items-center justify-between gap-sm shrink-0">
              <button
                type="button"
                disabled={!active}
                onClick={() => onClear?.()}
                className={`font-label text-[12px] transition-colors ${
                  active
                    ? 'text-on-tier-a hover:underline cursor-pointer'
                    : 'text-on-surface-muted cursor-not-allowed'
                }`}
              >
                Clear filter
              </button>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="h-7 px-3 rounded-sm bg-primary text-on-primary font-label text-[12px] hover:brightness-110 focus:outline-none focus:ring-2 focus:ring-primary/40 transition"
              >
                Done
              </button>
            </div>
          </div>,
          document.body,
        )}
    </th>
  );
}

export interface CheckboxOption {
  value: string;
  label: string;
  count?: number;
}

export function ExcelCheckboxFilter({
  options,
  selected,
  onChange,
  searchable,
  placeholder = 'Search values...',
  extra,
}: {
  options: CheckboxOption[];
  selected: string[];
  onChange: (next: string[]) => void;
  searchable?: boolean;
  placeholder?: string;
  extra?: React.ReactNode;
}) {
  const [query, setQuery] = useState('');
  const showSearch = searchable ?? options.length > 6;

  const filtered = query.trim()
    ? options.filter(
        (opt) =>
          opt.label.toLowerCase().includes(query.trim().toLowerCase()) ||
          opt.value.toLowerCase().includes(query.trim().toLowerCase()),
      )
    : options;

  const toggle = (value: string) => {
    if (selected.includes(value)) {
      onChange(selected.filter((v) => v !== value));
    } else {
      onChange([...selected, value]);
    }
  };

  const selectAllVisible = () => {
    const visibleValues = filtered.map((o) => o.value);
    const merged = Array.from(new Set([...selected, ...visibleValues]));
    onChange(merged);
  };

  const clearVisible = () => {
    if (!query.trim()) {
      onChange([]);
      return;
    }
    const visibleSet = new Set(filtered.map((o) => o.value));
    onChange(selected.filter((v) => !visibleSet.has(v)));
  };

  return (
    <div className="flex flex-col gap-2">
      {showSearch && (
        <div className="relative">
          <svg
            className="w-3.5 h-3.5 text-on-surface-secondary pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            aria-hidden="true"
          >
            <circle cx="7" cy="7" r="4.5" />
            <path d="M10.5 10.5L14 14" strokeLinecap="round" />
          </svg>
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={placeholder}
            className="ui-input w-full pl-8 pr-6"
          />
          {query && (
            <button
              type="button"
              aria-label="Clear search"
              onClick={() => setQuery('')}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-on-surface-secondary hover:text-on-canvas text-sm leading-none"
            >
              ×
            </button>
          )}
        </div>
      )}

      <div className="flex items-center justify-between text-[11px] font-label text-on-surface-secondary px-0.5">
        <button type="button" onClick={selectAllVisible} className="hover:text-on-canvas">
          (Select All)
        </button>
        <button type="button" onClick={clearVisible} className="hover:text-on-canvas">
          Clear
        </button>
      </div>

      <div className="max-h-48 overflow-y-auto flex flex-col gap-0.5 pr-0.5">
        {filtered.map((opt) => {
          const checked = selected.includes(opt.value);
          return (
            <label
              key={opt.value}
              className="h-7 px-1.5 rounded-xs flex items-center justify-between gap-2 cursor-pointer hover:bg-canvas transition-colors"
            >
              <span className="inline-flex items-center gap-2 min-w-0">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => toggle(opt.value)}
                  className="ui-checkbox"
                />
                <span className="text-[12.5px] text-on-canvas truncate">{opt.label}</span>
              </span>
              {opt.count !== undefined && (
                <span className="font-mono text-[11px] text-on-surface-secondary tabular-nums shrink-0">
                  {opt.count}
                </span>
              )}
            </label>
          );
        })}
        {filtered.length === 0 && (
          <div className="px-1.5 py-2 text-[12px] text-on-surface-secondary">
            No matching values
          </div>
        )}
      </div>

      {extra && <div className="pt-2 border-t border-border">{extra}</div>}
    </div>
  );
}

export function ExcelTextFilter({
  value,
  onChange,
  placeholder = 'Contains...',
  label,
}: {
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  label?: string;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <span className="font-label text-[11px] uppercase tracking-wider text-on-surface-secondary">
          {label}
        </span>
      )}
      <div className="relative">
        <input
          type="text"
          autoFocus
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          className="ui-input w-full pr-7"
        />
        {value && (
          <button
            type="button"
            aria-label="Clear value"
            onClick={() => onChange('')}
            className="absolute right-2 top-1/2 -translate-y-1/2 text-on-surface-secondary hover:text-on-canvas text-sm leading-none"
          >
            ×
          </button>
        )}
      </div>
    </div>
  );
}

export interface RangePreset {
  label: string;
  min: string;
  max: string;
}

export function ExcelRangeFilter({
  min,
  max,
  onMinChange,
  onMaxChange,
  presets,
}: {
  min: string;
  max: string;
  onMinChange: (v: string) => void;
  onMaxChange: (v: string) => void;
  presets?: RangePreset[];
}) {
  return (
    <div className="flex flex-col gap-2.5">
      {presets && presets.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {presets.map((p) => {
            const active = min === p.min && max === p.max;
            return (
              <button
                key={p.label}
                type="button"
                onClick={() => {
                  onMinChange(active ? '' : p.min);
                  onMaxChange(active ? '' : p.max);
                }}
                className={`h-6 px-2 rounded-full border font-mono text-[11px] transition-colors ${
                  active
                    ? 'border-success-solid/50 bg-primary/20 text-on-tier-a'
                    : 'border-border-strong bg-canvas text-on-surface-secondary hover:text-on-canvas'
                }`}
              >
                {p.label}
              </button>
            );
          })}
        </div>
      )}

      <div className="grid grid-cols-2 gap-2">
        <label className="flex flex-col gap-1">
          <span className="font-label text-[11px] text-on-surface-secondary">Min</span>
          <input
            type="number"
            value={min}
            onChange={(e) => onMinChange(e.target.value)}
            placeholder="0"
            className="ui-input w-full"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="font-label text-[11px] text-on-surface-secondary">Max</span>
          <input
            type="number"
            value={max}
            onChange={(e) => onMaxChange(e.target.value)}
            placeholder="100"
            className="ui-input w-full"
          />
        </label>
      </div>
    </div>
  );
}

export function ExcelPresetFilter({
  options,
  value,
  onChange,
}: {
  options: Array<{ value: string; label: string }>;
  value: string;
  onChange: (next: string) => void;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      {options.map((opt) => {
        const active = value === opt.value;
        return (
          <button
            key={opt.value || '__all__'}
            type="button"
            onClick={() => onChange(opt.value)}
            className={`h-8 px-2.5 rounded-xs flex items-center justify-between text-[12.5px] transition-colors ${
              active
                ? 'bg-primary/15 text-on-tier-a font-medium'
                : 'text-on-canvas hover:bg-canvas'
            }`}
          >
            <span>{opt.label}</span>
            {active && (
              <svg className="w-3.5 h-3.5 text-on-tier-a shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M3.5 8.5L6.5 11.5L12.5 4.5" />
              </svg>
            )}
          </button>
        );
      })}
    </div>
  );
}
