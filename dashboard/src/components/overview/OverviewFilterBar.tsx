import type { SavedView } from '../../utils/savedViews';
import SavedViewsMenu from './SavedViewsMenu';

export interface FilterPill {
  key: string;
  label: string;
  onRemove: () => void;
}

interface OverviewFilterBarProps {
  search: string;
  onSearchChange: (val: string) => void;
  pills: FilterPill[];
  onResetAll: () => void;
  isLive: boolean;
  total: number;
  savedViews: SavedView[];
  activeViewId: string | null;
  onApplyView: (view: SavedView) => void;
  onSaveNewView: (name: string) => void;
  onOverwriteView: (viewId: string) => void;
  onRenameView: (viewId: string, name: string) => void;
  onDeleteView: (viewId: string) => void;
  onToggleDefaultView: (viewId: string) => void;
}

export default function OverviewFilterBar({
  search,
  onSearchChange,
  pills,
  onResetAll,
  isLive,
  total,
  savedViews,
  activeViewId,
  onApplyView,
  onSaveNewView,
  onOverwriteView,
  onRenameView,
  onDeleteView,
  onToggleDefaultView,
}: OverviewFilterBarProps) {
  return (
    <div className="px-md lg:px-lg py-2 bg-surface/60 border-b border-border-subtle flex items-center justify-between gap-sm flex-wrap shrink-0">
      <div className="flex items-center gap-sm flex-wrap min-w-0 flex-1">
        <SavedViewsMenu
          views={savedViews}
          activeViewId={activeViewId}
          onApply={onApplyView}
          onSaveNew={onSaveNewView}
          onOverwrite={onOverwriteView}
          onRename={onRenameView}
          onDelete={onDeleteView}
          onToggleDefault={onToggleDefaultView}
        />

        <div className="relative w-full sm:w-64 shrink-0">
          <svg
            className="w-4 h-4 text-on-surface-secondary pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2"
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
            id="job-search"
            type="search"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Search across all columns..."
            className="ui-input w-full pl-8 pr-7"
          />
          {search && (
            <button
              type="button"
              aria-label="Clear search"
              onClick={() => onSearchChange('')}
              className="absolute right-2 top-1/2 -translate-y-1/2 w-4 h-4 rounded-full text-on-surface-secondary hover:text-on-canvas inline-flex items-center justify-center text-sm leading-none"
            >
              ×
            </button>
          )}
        </div>

        {pills.length > 0 ? (
          <div className="flex items-center gap-1.5 flex-wrap">
            {pills.map((pill) => (
              <button
                key={pill.key}
                type="button"
                onClick={pill.onRemove}
                className="h-6 px-2.5 rounded-full border border-success-solid/35 bg-primary/10 text-on-canvas font-label text-[11.5px] inline-flex items-center gap-1.5 hover:border-success-solid/70 transition-colors"
              >
                <span>{pill.label}</span>
                <span className="text-on-tier-a leading-none">×</span>
              </button>
            ))}
            <button
              type="button"
              onClick={onResetAll}
              className="h-6 px-2 font-label text-[12px] text-on-surface-secondary hover:text-on-canvas transition-colors"
            >
              Clear all
            </button>
          </div>
        ) : (
          <span className="hidden md:inline font-body text-[12px] text-on-surface-secondary">
            Click column header to filter · Shift+Click to multi-sort
          </span>
        )}
      </div>

      <div className="flex items-center gap-sm shrink-0">
        {isLive && (
          <span
            className="px-2 py-0.5 rounded-full border border-warning-solid/35 bg-warning-solid/10 font-mono text-[10.5px] text-on-tier-c inline-flex items-center gap-1.5 whitespace-nowrap"
            title="Table updates automatically while the pipeline runs"
          >
            <span className="w-1.5 h-1.5 rounded-full bg-warning-solid animate-pulse" />
            Live
          </span>
        )}
        <span className="font-mono text-mono-xs text-on-surface-secondary tabular-nums whitespace-nowrap shrink-0">
          {total.toLocaleString()} offers
        </span>
      </div>
    </div>
  );
}
