import type { JobSummaryStats } from '../../types/api';

interface OverviewKpiCardsProps {
  summary: JobSummaryStats | null;
  hasAnyFilter: boolean;
  isHighMatchActive: boolean;
  isEasyApplyActive: boolean;
  isVelocityActive: boolean;
  onResetAll: () => void;
  onToggleHighMatch: () => void;
  onToggleEasyApply: () => void;
  onToggleVelocity: () => void;
}

export default function OverviewKpiCards({
  summary,
  hasAnyFilter,
  isHighMatchActive,
  isEasyApplyActive,
  isVelocityActive,
  onResetAll,
  onToggleHighMatch,
  onToggleEasyApply,
  onToggleVelocity,
}: OverviewKpiCardsProps) {
  const baseCard =
    'ui-card text-left px-md lg:px-lg py-sm lg:py-md flex flex-col gap-1.5 hover:bg-card-hover hover:border-border-strong focus:outline-none focus:ring-2 focus:ring-primary/35 transition-colors duration-150';

  return (
    <section className="px-md lg:px-lg py-sm lg:py-md grid grid-cols-2 lg:grid-cols-4 gap-sm bg-canvas border-b border-border-subtle shrink-0">
      <button
        type="button"
        onClick={onResetAll}
        className={`${baseCard} ${
          !hasAnyFilter ? 'border-primary/40 ring-1 ring-inset ring-primary/25' : ''
        }`}
        title="Show all active jobs"
      >
        <div className="flex items-center justify-between gap-xs">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
            Total Active Jobs
          </span>
          <span className="px-xs sm:px-sm py-0.5 rounded-full bg-primary/10 border border-success-solid/25 font-mono text-[11px] text-on-tier-a tabular-nums whitespace-nowrap">
            +{summary?.new_scrape_count ?? 0} new
          </span>
        </div>
        <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
          {summary?.total_active ?? 0}
        </span>
      </button>

      <button
        type="button"
        onClick={onToggleHighMatch}
        className={`${baseCard} ${
          isHighMatchActive ? 'bg-primary/[0.08] border-success-solid/45 ring-1 ring-inset ring-success-solid/35' : ''
        }`}
        title="Toggle Tier A & B filter"
      >
        <div className="flex items-center justify-between gap-xs">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
            High-Match Priority
          </span>
          <span className="px-xs sm:px-sm py-0.5 rounded-full bg-surface-subtle border border-border-subtle font-mono text-[11px] text-on-tier-a tabular-nums whitespace-nowrap">
            Tier A/B
          </span>
        </div>
        <span className="font-headline text-headline-lg text-on-tier-a tabular-nums">
          {summary?.high_match_count ?? 0}
        </span>
      </button>

      <button
        type="button"
        onClick={onToggleEasyApply}
        className={`${baseCard} ${
          isEasyApplyActive ? 'bg-primary/[0.08] border-success-solid/45 ring-1 ring-inset ring-success-solid/35' : ''
        }`}
        title="Toggle Easy Apply filter"
      >
        <div className="flex items-center justify-between gap-xs">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
            Easy-to-Apply
          </span>
          <span className="px-xs sm:px-sm py-0.5 rounded-full bg-surface-subtle border border-border-subtle font-mono text-[11px] text-on-canvas tabular-nums whitespace-nowrap">
            1-click / ATS
          </span>
        </div>
        <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
          {summary?.easy_apply_count ?? 0}
        </span>
      </button>

      <button
        type="button"
        onClick={onToggleVelocity}
        className={`${baseCard} ${
          isVelocityActive ? 'bg-primary/[0.08] border-success-solid/45 ring-1 ring-inset ring-success-solid/35' : ''
        }`}
        title="Toggle Drafted & Applied filter"
      >
        <div className="flex items-center justify-between gap-xs">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
            Pipeline Velocity
          </span>
          <span className="px-xs sm:px-sm py-0.5 rounded-full bg-warning-solid/10 border border-warning-solid/25 font-mono text-[11px] text-on-tier-c tabular-nums whitespace-nowrap">
            {summary?.drafted_count ?? 0} drafted
          </span>
        </div>
        <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
          {(summary?.drafted_count ?? 0) + (summary?.applied_count ?? 0)}
        </span>
      </button>
    </section>
  );
}
