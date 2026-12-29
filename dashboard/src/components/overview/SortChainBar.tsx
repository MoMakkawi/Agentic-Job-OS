import type { SortSpec } from '../../types/api';
import { isDefaultSorts, SORT_FIELD_LABELS } from './constants';

interface SortChainBarProps {
  sorts: SortSpec[];
  onToggleDir: (field: string) => void;
  onMove: (index: number, delta: -1 | 1) => void;
  onRemove: (field: string) => void;
  onResetDefault: () => void;
}

export default function SortChainBar({
  sorts,
  onToggleDir,
  onMove,
  onRemove,
  onResetDefault,
}: SortChainBarProps) {
  if (sorts.length === 0) return null;

  const isDefault = isDefaultSorts(sorts);

  return (
    <div className="px-md lg:px-lg py-1.5 bg-canvas/80 border-b border-border-subtle flex items-center justify-between gap-sm flex-wrap shrink-0">
      <div className="flex items-center gap-1.5 flex-wrap min-w-0">
        <span className="font-label text-[11px] uppercase tracking-wider text-on-surface-secondary mr-0.5">
          Sort
        </span>
        {sorts.map((spec, idx) => (
          <div
            key={spec.field}
            className="h-6 pl-1.5 pr-1 rounded-full bg-card border border-border-strong inline-flex items-center gap-1 text-[11.5px] font-label text-on-canvas"
          >
            <span className="inline-flex items-center justify-center min-w-[16px] h-[16px] rounded-full bg-primary/20 text-on-tier-a font-mono text-[10px] font-semibold tabular-nums">
              {idx + 1}
            </span>
            <span>{SORT_FIELD_LABELS[spec.field] || spec.field}</span>
            <button
              type="button"
              onClick={() => onToggleDir(spec.field)}
              title={`Toggle sort direction (${spec.dir === 'asc' ? 'ascending' : 'descending'})`}
              className="w-4 h-4 rounded-xs font-mono text-[11px] text-on-tier-a hover:bg-card-hover inline-flex items-center justify-center"
            >
              {spec.dir === 'asc' ? '↑' : '↓'}
            </button>
            {sorts.length > 1 && (
              <>
                <button
                  type="button"
                  disabled={idx === 0}
                  onClick={() => onMove(idx, -1)}
                  title="Move earlier in sort priority"
                  className="w-4 h-4 rounded-xs text-[10px] text-on-surface-secondary hover:text-on-canvas disabled:opacity-30 inline-flex items-center justify-center"
                >
                  ←
                </button>
                <button
                  type="button"
                  disabled={idx === sorts.length - 1}
                  onClick={() => onMove(idx, 1)}
                  title="Move later in sort priority"
                  className="w-4 h-4 rounded-xs text-[10px] text-on-surface-secondary hover:text-on-canvas disabled:opacity-30 inline-flex items-center justify-center"
                >
                  →
                </button>
              </>
            )}
            <button
              type="button"
              aria-label={`Remove ${SORT_FIELD_LABELS[spec.field] || spec.field} from sort`}
              onClick={() => onRemove(spec.field)}
              className="w-4 h-4 rounded-full text-on-surface-secondary hover:text-on-tier-d inline-flex items-center justify-center leading-none"
            >
              ×
            </button>
          </div>
        ))}
        {!isDefault && (
          <button
            type="button"
            onClick={onResetDefault}
            className="h-6 px-2 font-label text-[11.5px] text-on-surface-secondary hover:text-on-canvas transition-colors"
          >
            Reset sort
          </button>
        )}
      </div>

      <span
        className="px-2 py-0.5 rounded-full bg-card border border-border-subtle font-mono text-[10.5px] text-on-surface-secondary whitespace-nowrap"
        title="Sorting is applied in SQL across all matching records before pagination"
      >
        {sorts.length === 1
          ? 'Shift+Click headers or use "+ Add as #2" to multi-sort · Server-wide'
          : `Server-wide · ${sorts.length} cols`}
      </span>
    </div>
  );
}
