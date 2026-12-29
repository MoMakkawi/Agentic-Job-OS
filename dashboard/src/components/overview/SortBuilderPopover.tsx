import { useEffect, useRef, useState } from 'react';
import type { SortSpec } from '../../types/api';
import { isDefaultSorts, MAX_SORT_COLUMNS, SORT_FIELD_LABELS } from './constants';

interface SortBuilderPopoverProps {
  sorts: SortSpec[];
  onChangeSorts: (next: SortSpec[]) => void;
  onResetDefault: () => void;
}

const PREFERRED_ADD_ORDER = [
  'match_score',
  'posted_date',
  'tier',
  'company',
  'location',
  'easy_apply',
  'contract_type',
  'language',
  'source',
  'has_letter',
  'status',
  'title',
  'id',
];

function formatDirLabel(field: string, dir: 'asc' | 'desc'): string {
  if (field === 'tier') return dir === 'asc' ? '↑ A→D' : '↓ D→A';
  if (field === 'posted_date') return dir === 'desc' ? '↓ Newest' : '↑ Oldest';
  return dir === 'asc' ? '↑ Asc' : '↓ Desc';
}

function defaultDirForField(field: string): 'asc' | 'desc' {
  if (field === 'tier' || field === 'company' || field === 'title' || field === 'location') {
    return 'asc';
  }
  return 'desc';
}

export default function SortBuilderPopover({
  sorts,
  onChangeSorts,
  onResetDefault,
}: SortBuilderPopoverProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const usedFields = new Set(sorts.map((s) => s.field));
  const nextAvailable = PREFERRED_ADD_ORDER.find((f) => !usedFields.has(f));
  const isDefault = isDefaultSorts(sorts);

  const handleFieldChange = (index: number, newField: string) => {
    const next = sorts.map((s, i) =>
      i === index ? { field: newField, dir: defaultDirForField(newField) } : s,
    );
    onChangeSorts(next);
  };

  const handleToggleDir = (index: number) => {
    const next = sorts.map((s, i) =>
      i === index ? { ...s, dir: (s.dir === 'asc' ? 'desc' : 'asc') as 'asc' | 'desc' } : s,
    );
    onChangeSorts(next);
  };

  const handleMove = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= sorts.length) return;
    const next = [...sorts];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    onChangeSorts(next);
  };

  const handleRemove = (index: number) => {
    const next = sorts.filter((_, i) => i !== index);
    if (next.length === 0) {
      onResetDefault();
    } else {
      onChangeSorts(next);
    }
  };

  const handleAdd = () => {
    if (!nextAvailable || sorts.length >= MAX_SORT_COLUMNS) return;
    onChangeSorts([
      ...sorts,
      { field: nextAvailable, dir: defaultDirForField(nextAvailable) },
    ]);
  };

  return (
    <div ref={wrapRef} className="relative inline-flex items-center">
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="ui-btn-secondary"
        title="Configure multi-column sort priorities"
      >
        <svg className="w-3.5 h-3.5 text-on-tier-a shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <path d="M2.5 4h11M2.5 8h7.5M2.5 12h4.5" strokeLinecap="round" />
        </svg>
        <span>Sort ({sorts.length})</span>
        <svg className="w-3 h-3 text-on-surface-secondary shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          <path d="M4.5 6.5L8 10l3.5-3.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Multi-column sort builder"
          className="absolute right-0 top-[calc(100%+6px)] z-40 w-[360px] max-w-[calc(100vw-2rem)] rounded-md bg-card border border-border-strong shadow-popover overflow-hidden flex flex-col"
        >
          <div className="px-3 py-2 border-b border-border-subtle bg-surface/60 flex items-center justify-between gap-sm">
            <div className="flex items-center gap-2">
              <span className="font-label text-[11px] uppercase tracking-wider text-on-surface-secondary">
                Sort Priority
              </span>
              <span className="px-1.5 py-0 rounded-full bg-canvas border border-border-subtle font-mono text-[9.5px] text-on-surface-muted">
                Server-wide
              </span>
            </div>
            {!isDefault && (
              <button
                type="button"
                onClick={onResetDefault}
                className="font-label text-[11px] text-on-tier-a hover:underline"
              >
                Reset
              </button>
            )}
          </div>

          <div className="p-2.5 flex flex-col gap-2">
            {sorts.map((spec, idx) => (
              <div
                key={`${spec.field}-${idx}`}
                className="flex items-center gap-1.5"
              >
                <span className="inline-flex items-center justify-center w-5 h-5 rounded-full bg-primary/20 border border-success-solid/35 font-mono text-[10px] font-semibold text-on-tier-a shrink-0 tabular-nums">
                  {idx + 1}
                </span>

                <select
                  aria-label={`Sort level ${idx + 1} column`}
                  value={spec.field}
                  onChange={(e) => handleFieldChange(idx, e.target.value)}
                  className="ui-select h-7 flex-1 min-w-0 text-[12px] pl-2 pr-7"
                >
                  {Object.entries(SORT_FIELD_LABELS).map(([key, label]) => (
                    <option
                      key={key}
                      value={key}
                      disabled={usedFields.has(key) && key !== spec.field}
                    >
                      {label}
                    </option>
                  ))}
                </select>

                <button
                  type="button"
                  onClick={() => handleToggleDir(idx)}
                  className="h-7 px-2 rounded-xs border border-border bg-canvas font-mono text-[11px] text-on-tier-a hover:border-border-strong transition-colors shrink-0 whitespace-nowrap"
                  title="Toggle sort direction"
                >
                  {formatDirLabel(spec.field, spec.dir)}
                </button>

                <div className="flex items-center shrink-0">
                  <button
                    type="button"
                    disabled={idx === 0}
                    onClick={() => handleMove(idx, -1)}
                    aria-label="Move priority up"
                    className="w-5 h-7 rounded-xs text-[11px] text-on-surface-secondary hover:text-on-canvas disabled:opacity-25 inline-flex items-center justify-center"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    disabled={idx === sorts.length - 1}
                    onClick={() => handleMove(idx, 1)}
                    aria-label="Move priority down"
                    className="w-5 h-7 rounded-xs text-[11px] text-on-surface-secondary hover:text-on-canvas disabled:opacity-25 inline-flex items-center justify-center"
                  >
                    ↓
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => handleRemove(idx)}
                  aria-label={`Remove sort level ${idx + 1}`}
                  className="w-6 h-7 rounded-xs text-on-surface-secondary hover:text-on-tier-d hover:bg-danger-solid/10 inline-flex items-center justify-center text-sm leading-none shrink-0"
                >
                  ×
                </button>
              </div>
            ))}
          </div>

          <div className="px-2.5 py-2 border-t border-border-subtle bg-surface/60 flex items-center justify-between gap-sm">
            <button
              type="button"
              disabled={sorts.length >= MAX_SORT_COLUMNS || !nextAvailable}
              onClick={handleAdd}
              className="h-7 px-2.5 rounded-sm border border-border bg-card font-label text-[11.5px] text-on-canvas hover:bg-card-hover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              + Add sort level
            </button>
            <span className="font-mono text-[10.5px] text-on-surface-muted tabular-nums">
              {sorts.length}/{MAX_SORT_COLUMNS} max
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
