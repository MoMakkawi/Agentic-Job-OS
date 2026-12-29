import { buildPageNumbers } from '../../utils/formatters';
import { PAGE_SIZE_OPTIONS } from './constants';

interface PaginationBarProps {
  total: number;
  page: number;
  pageSize: number;
  onGoToPage: (page: number) => void;
  onPageSizeChange: (size: number) => void;
}

export default function PaginationBar({
  total,
  page,
  pageSize,
  onGoToPage,
  onPageSizeChange,
}: PaginationBarProps) {
  if (total <= 0) return null;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.max(1, Math.min(totalPages, page));

  return (
    <div className="px-md lg:px-lg py-2 border-t border-border-subtle bg-surface flex flex-wrap items-center justify-between gap-sm shrink-0">
      <div className="flex items-center gap-sm font-mono text-mono-xs text-on-surface-secondary tabular-nums">
        <span>
          Showing {((safePage - 1) * pageSize + 1).toLocaleString()}–
          {Math.min(safePage * pageSize, total).toLocaleString()} of {total.toLocaleString()}
        </span>
        <label className="inline-flex items-center gap-1.5 text-on-surface-secondary">
          <span className="sr-only">Rows per page</span>
          <select
            value={pageSize}
            onChange={(e) => onPageSizeChange(Number(e.target.value))}
            className="h-7 px-2 rounded-xs border border-border bg-card font-mono text-[11px] text-on-canvas focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/30 transition-colors"
          >
            {PAGE_SIZE_OPTIONS.map((sz) => (
              <option key={sz} value={sz}>
                {sz} / page
              </option>
            ))}
          </select>
        </label>
      </div>

      <nav aria-label="Offers pagination" className="flex items-center gap-1">
        <button
          type="button"
          disabled={safePage <= 1}
          onClick={() => onGoToPage(safePage - 1)}
          className="h-7 px-2.5 rounded-xs border border-border bg-card font-label text-[12px] text-on-canvas hover:bg-card-hover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          Prev
        </button>

        {buildPageNumbers(safePage, totalPages).map((item) => {
          if (item === 'ellipsis-left' || item === 'ellipsis-right') {
            return (
              <span
                key={item}
                className="w-7 h-7 inline-flex items-center justify-center font-mono text-[11px] text-on-surface-secondary"
              >
                …
              </span>
            );
          }
          const isCurrent = item === safePage;
          return (
            <button
              key={item}
              type="button"
              aria-current={isCurrent ? 'page' : undefined}
              onClick={() => onGoToPage(item)}
              className={`min-w-[28px] h-7 px-1.5 rounded-xs border font-mono text-[11px] tabular-nums transition-colors ${
                isCurrent
                  ? 'border-primary bg-primary text-on-primary font-medium'
                  : 'border-border-subtle bg-card text-on-canvas hover:bg-card-hover hover:border-border-strong'
              }`}
            >
              {item}
            </button>
          );
        })}

        <button
          type="button"
          disabled={safePage >= totalPages}
          onClick={() => onGoToPage(safePage + 1)}
          className="h-7 px-2.5 rounded-xs border border-border bg-card font-label text-[12px] text-on-canvas hover:bg-card-hover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          Next
        </button>
      </nav>
    </div>
  );
}
