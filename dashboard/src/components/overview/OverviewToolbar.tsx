import { useEffect, useRef, useState } from 'react';
import type { ExecutionRecord, JobSummaryStats, SortSpec } from '../../types/api';
import { formatClock } from '../../utils/formatters';
import SortBuilderPopover from './SortBuilderPopover';

interface OverviewToolbarProps {
  summary: JobSummaryStats | null;
  activeExecution: ExecutionRecord | null;
  actionMsg: string | null;
  runningSummaryText: string | null;
  stopping: boolean;
  filteredCount: number;
  bulkQueueActive: boolean;
  sorts: SortSpec[];
  onChangeSorts: (next: SortSpec[]) => void;
  onResetSorts: () => void;
  onRunWorkflow: (wfId: string, label: string) => void;
  onStop: () => void;
  onExport: () => void;
  onOpenFilteredTabs: () => void;
  onOpenBulkLetters: () => void;
}

const PIPELINE_STEPS = [
  {
    id: 'refresh_pipeline',
    label: 'Run All (Refresh Pipeline)',
    short: 'Run All',
    desc: 'Scrape → Clean → Score sequentially',
  },
  {
    id: 'scrape',
    label: 'Scrape Offers',
    short: 'Scrape',
    desc: 'Layer 1 discovery & deduplication',
  },
  {
    id: 'clean',
    label: 'Clean & Filter',
    short: 'Clean',
    desc: 'Layer 2a geo, contract & experience gate',
  },
  {
    id: 'score',
    label: 'Score vs CV',
    short: 'Score',
    desc: 'Layer 2b local TF-IDF & skills scoring',
  },
];

export default function OverviewToolbar({
  summary,
  activeExecution,
  actionMsg,
  runningSummaryText,
  stopping,
  filteredCount,
  bulkQueueActive,
  sorts,
  onChangeSorts,
  onResetSorts,
  onRunWorkflow,
  onStop,
  onExport,
  onOpenFilteredTabs,
  onOpenBulkLetters,
}: OverviewToolbarProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const isRunning = Boolean(activeExecution);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuOpen]);

  return (
    <header className="min-h-[52px] px-md lg:px-lg py-2 bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm lg:gap-md shrink-0">
      {/* Left: Live Run State & Last Scrape */}
      <div className="flex items-center gap-sm font-mono text-mono-xs tabular-nums min-w-0">
        {isRunning ? (
          <span className="px-2 py-0.5 rounded-full border border-warning-solid/40 bg-warning-solid/10 text-on-tier-c inline-flex items-center gap-1.5 shrink-0 font-label text-[11px] font-medium">
            <span className="w-1.5 h-1.5 rounded-full bg-warning-solid animate-pulse" />
            Running
          </span>
        ) : (
          <span className="px-2 py-0.5 rounded-full border border-border-subtle bg-card text-on-surface-secondary inline-flex items-center gap-1.5 shrink-0 font-label text-[11px]">
            <span className="w-1.5 h-1.5 rounded-full bg-success-solid" />
            Idle
          </span>
        )}

        {actionMsg ? (
          <span className="text-on-canvas truncate">{actionMsg}</span>
        ) : runningSummaryText ? (
          <span className="text-on-tier-c truncate">{runningSummaryText}</span>
        ) : (
          <div className="flex items-center gap-2 min-w-0 truncate">
            <span className="text-on-canvas whitespace-nowrap">
              Last scrape {formatClock(summary?.last_scrape_at ?? null)}
            </span>
            <span className="text-on-tier-a hidden sm:inline whitespace-nowrap">
              +{summary?.last_scrape_new ?? 0} new
            </span>
          </div>
        )}
      </div>

      {/* Right: Structured Control Groups */}
      <div className="flex items-center gap-sm flex-wrap">
        {/* Group 1: Pipeline Actions (Split Button + Dropdown) */}
        <div ref={menuRef} className="relative inline-flex items-center">
          <button
            id="run-all-btn"
            type="button"
            disabled={isRunning}
            onClick={() => onRunWorkflow('refresh_pipeline', 'Full Refresh Pipeline')}
            className="ui-btn-primary rounded-r-none border-r border-black/20 pr-2.5"
          >
            <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
              <path d="M4 2.5L13 8L4 13.5V2.5Z" />
            </svg>
            <span>
              {activeExecution?.target_id === 'refresh_pipeline' ? 'Running...' : 'Run Pipeline'}
            </span>
          </button>
          <button
            type="button"
            disabled={isRunning}
            aria-label="Choose pipeline step"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((prev) => !prev)}
            className="ui-btn-primary rounded-l-none px-1.5"
          >
            <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
              <path d="M4.5 6.5L8 10l3.5-3.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>

          {menuOpen && (
            <div
              role="menu"
              className="absolute right-0 top-[calc(100%+6px)] z-40 w-64 rounded-md bg-card border border-border-strong shadow-popover py-1 overflow-hidden"
            >
              <div className="px-3 py-1.5 border-b border-border-subtle font-label text-[10.5px] uppercase tracking-wider text-on-surface-muted">
                Pipeline Steps
              </div>
              {PIPELINE_STEPS.map((step) => (
                <button
                  key={step.id}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    onRunWorkflow(step.id, step.label);
                  }}
                  className="w-full text-left px-3 py-2 hover:bg-card-hover flex flex-col gap-0.5 transition-colors"
                >
                  <span className="font-label text-[12.5px] text-on-canvas">{step.short}</span>
                  <span className="font-body text-[11px] text-on-surface-secondary">
                    {step.desc}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Group 2: Run Control (Stop prominent only when active) */}
        {isRunning && (
          <button
            type="button"
            disabled={stopping || activeExecution?.status === 'cancel_requested'}
            onClick={onStop}
            className="ui-btn-danger"
          >
            <span className="w-2 h-2 rounded-[2px] bg-danger-solid shrink-0" aria-hidden="true" />
            <span>{stopping || activeExecution?.status === 'cancel_requested' ? 'Stopping...' : 'Stop'}</span>
          </button>
        )}

        <span className="hidden sm:block w-px h-5 bg-border-subtle" aria-hidden="true" />

        {/* Group 3: Data & Bulk Actions */}
        <div className="flex items-center gap-xs flex-wrap">
          <SortBuilderPopover
            sorts={sorts}
            onChangeSorts={onChangeSorts}
            onResetDefault={onResetSorts}
          />

          <button
            type="button"
            disabled={filteredCount === 0 || bulkQueueActive}
            onClick={onOpenBulkLetters}
            title="Generate motivation letters for all offers matching the active filter"
            className="ui-btn-secondary"
          >
            <svg className="w-3.5 h-3.5 text-on-tier-a shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
              <path d="M3 2.5h7l3 3v8H3v-11Z" strokeLinejoin="round" />
              <path d="M5.5 8h5M5.5 10.5h3.5" strokeLinecap="round" />
            </svg>
            <span>Generate Letters</span>
          </button>

          <button
            type="button"
            disabled={filteredCount === 0}
            onClick={onOpenFilteredTabs}
            title="Open filtered offers in new browser tabs or export URLs"
            className="ui-btn-secondary"
          >
            <svg className="w-3.5 h-3.5 text-on-surface-secondary shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M6.5 3.5H3.5v9h9V9.5" strokeLinecap="round" strokeLinejoin="round" />
              <path d="M9.5 3.5h3v3M7.5 8.5L12.5 3.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            <span className="hidden md:inline">Open Filtered</span>
          </button>

          <button
            type="button"
            onClick={onExport}
            className="ui-btn-secondary"
          >
            <svg className="w-3.5 h-3.5 text-on-surface-secondary shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M8 2.5v7.5M5 7.5L8 10.5l3-3" strokeLinecap="round" strokeLinejoin="round" />
              <path d="M3 12.5h10" strokeLinecap="round" />
            </svg>
            <span>Export .xlsx</span>
          </button>
        </div>
      </div>
    </header>
  );
}
