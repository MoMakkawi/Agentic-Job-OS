import React from 'react';
import type { JobSummary } from '../../types/api';
import { getScoreColors, getStatusBadgeClass, getTierBadgeClass } from '../../utils/badges';
import {
  cleanCity,
  formatAgeDays,
  formatSourceShort,
  formatWorkMode,
  isEasyApply,
} from '../../utils/formatters';
import {
  ExcelCheckboxFilter,
  ExcelColumnHeader,
  ExcelPresetFilter,
  ExcelRangeFilter,
  ExcelTextFilter,
} from '../ExcelColumnHeader';
import {
  AGE_PRESETS,
  CONTRACT_OPTIONS,
  EFFORT_OPTIONS,
  LANG_OPTIONS,
  LETTER_OPTIONS,
  type OverviewFilterState,
  SCORE_PRESETS,
  STATUS_OPTIONS,
  TIER_OPTIONS,
  WORK_MODE_OPTIONS,
} from './constants';

interface JobsTableProps {
  jobs: JobSummary[];
  filters: OverviewFilterState;
  sourceOptionsWithCounts: Array<{ value: string; label: string; count: number }>;
  generatingIds: Record<number, boolean>;
  containerRef: React.RefObject<HTMLDivElement>;
  onUpdateFilters: (patch: Partial<OverviewFilterState>) => void;
  onReplaceSort: (col: string, dir: 'asc' | 'desc') => void;
  onAddToSort: (col: string, dir: 'asc' | 'desc') => void;
  onMakePrimarySort: (col: string) => void;
  onRemoveSort: (col: string) => void;
  onShiftClickSort: (col: string) => void;
  onOpenJobBackground: (jobId: number) => void;
  onGenerateLetter: (job: JobSummary) => void;
}

export default function JobsTable({
  jobs,
  filters,
  sourceOptionsWithCounts,
  generatingIds,
  containerRef,
  onUpdateFilters,
  onReplaceSort,
  onAddToSort,
  onMakePrimarySort,
  onRemoveSort,
  onShiftClickSort,
  onOpenJobBackground,
  onGenerateLetter,
}: JobsTableProps) {
  const sortMeta = (col: string): { dir: 'asc' | 'desc' | null; priority: number | null } => {
    const idx = filters.sorts.findIndex((s) => s.field === col);
    if (idx < 0) return { dir: null, priority: null };
    return {
      dir: filters.sorts[idx].dir,
      priority: idx + 1,
    };
  };

  const sortProps = (col: string) => {
    const meta = sortMeta(col);
    return {
      sortable: true as const,
      sortDirection: meta.dir,
      sortPriority: meta.priority,
      nextSortPriority: filters.sorts.length + 1,
      onSort: (dir: 'asc' | 'desc') => onReplaceSort(col, dir),
      onAddToSort: (dir: 'asc' | 'desc') => onAddToSort(col, dir),
      onMakePrimarySort: () => onMakePrimarySort(col),
      onRemoveSort: () => onRemoveSort(col),
      onShiftClickSort: () => onShiftClickSort(col),
    };
  };

  const handleLinkClick = (e: React.MouseEvent<HTMLAnchorElement>, jobId: number) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) {
      return;
    }
    e.preventDefault();
    onOpenJobBackground(jobId);
  };

  return (
    <div ref={containerRef} className="flex-1 min-h-0 overflow-auto">
      <table className="w-full min-w-[1120px] border-collapse text-left">
        <thead className="sticky top-0 bg-surface/95 backdrop-blur-sm border-b border-border z-10">
          <tr className="h-9">
            <ExcelColumnHeader
              label="ID"
              widthClass="w-20"
              className="pl-lg pr-sm"
              {...sortProps('id')}
              active={Boolean(filters.idFilter.trim())}
              onClear={() => onUpdateFilters({ idFilter: '' })}
              menuWidth={210}
            >
              <ExcelTextFilter
                value={filters.idFilter}
                onChange={(v) => onUpdateFilters({ idFilter: v })}
                label="Contains ID"
                placeholder="e.g. 1234"
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Match"
              className="px-sm"
              {...sortProps('match_score')}
              active={Boolean(filters.minScore.trim() || filters.maxScore.trim())}
              onClear={() => onUpdateFilters({ minScore: '', maxScore: '' })}
              menuWidth={240}
            >
              <ExcelRangeFilter
                min={filters.minScore}
                max={filters.maxScore}
                onMinChange={(v) => onUpdateFilters({ minScore: v })}
                onMaxChange={(v) => onUpdateFilters({ maxScore: v })}
                presets={SCORE_PRESETS}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Tier"
              className="px-sm"
              {...sortProps('tier')}
              active={filters.tiers.length > 0}
              onClear={() => onUpdateFilters({ tiers: [] })}
              menuWidth={230}
            >
              <ExcelCheckboxFilter
                options={TIER_OPTIONS}
                selected={filters.tiers}
                onChange={(v) => onUpdateFilters({ tiers: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Role"
              className="px-sm"
              {...sortProps('title')}
              active={Boolean(filters.titleFilter.trim())}
              onClear={() => onUpdateFilters({ titleFilter: '' })}
              menuWidth={260}
            >
              <ExcelTextFilter
                value={filters.titleFilter}
                onChange={(v) => onUpdateFilters({ titleFilter: v })}
                label="Role contains"
                placeholder="e.g. Product, Chef de projet..."
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Company"
              className="px-sm"
              {...sortProps('company')}
              active={Boolean(filters.companyFilter.trim())}
              onClear={() => onUpdateFilters({ companyFilter: '' })}
              menuWidth={240}
            >
              <ExcelTextFilter
                value={filters.companyFilter}
                onChange={(v) => onUpdateFilters({ companyFilter: v })}
                label="Company contains"
                placeholder="e.g. Valeo, Orange..."
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Effort"
              className="px-sm"
              {...sortProps('easy_apply')}
              active={filters.efforts.length > 0}
              onClear={() => onUpdateFilters({ efforts: [] })}
              menuWidth={210}
            >
              <ExcelCheckboxFilter
                options={EFFORT_OPTIONS}
                selected={filters.efforts}
                onChange={(v) => onUpdateFilters({ efforts: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Location"
              className="px-sm"
              {...sortProps('location')}
              active={Boolean(filters.locationFilter.trim() || filters.workModes.length > 0)}
              onClear={() => onUpdateFilters({ locationFilter: '', workModes: [] })}
              menuWidth={250}
            >
              <ExcelTextFilter
                value={filters.locationFilter}
                onChange={(v) => onUpdateFilters({ locationFilter: v })}
                label="City / Region contains"
                placeholder="e.g. Paris, Lyon..."
              />
              <div className="pt-2 border-t border-border-subtle">
                <span className="block mb-1 font-label text-[11px] uppercase tracking-wider text-on-surface-secondary">
                  Work Mode
                </span>
                <ExcelCheckboxFilter
                  options={WORK_MODE_OPTIONS}
                  selected={filters.workModes}
                  onChange={(v) => onUpdateFilters({ workModes: v })}
                />
              </div>
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Contract"
              className="px-sm"
              {...sortProps('contract_type')}
              active={filters.contracts.length > 0}
              onClear={() => onUpdateFilters({ contracts: [] })}
              menuWidth={210}
            >
              <ExcelCheckboxFilter
                options={CONTRACT_OPTIONS}
                selected={filters.contracts}
                onChange={(v) => onUpdateFilters({ contracts: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Lang"
              className="px-sm"
              {...sortProps('language')}
              active={filters.languages.length > 0}
              onClear={() => onUpdateFilters({ languages: [] })}
              menuWidth={210}
            >
              <ExcelCheckboxFilter
                options={LANG_OPTIONS}
                selected={filters.languages}
                onChange={(v) => onUpdateFilters({ languages: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Source"
              className="px-sm"
              {...sortProps('source')}
              active={filters.sources.length > 0 || filters.newScrapeOnly}
              onClear={() => onUpdateFilters({ sources: [], newScrapeOnly: false })}
              menuWidth={250}
            >
              <ExcelCheckboxFilter
                options={sourceOptionsWithCounts}
                selected={filters.sources}
                onChange={(v) => onUpdateFilters({ sources: v })}
                searchable
                placeholder="Search sources..."
                extra={
                  <label className="h-7 px-1.5 rounded-xs flex items-center gap-2 cursor-pointer hover:bg-canvas transition-colors">
                    <input
                      type="checkbox"
                      checked={filters.newScrapeOnly}
                      onChange={(e) => onUpdateFilters({ newScrapeOnly: e.target.checked })}
                      className="ui-checkbox"
                    />
                    <span className="text-[12.5px] text-on-tier-a font-medium">
                      New scrape only
                    </span>
                  </label>
                }
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Age"
              className="px-sm"
              {...sortProps('posted_date')}
              active={Boolean(filters.maxAgeDays.trim())}
              onClear={() => onUpdateFilters({ maxAgeDays: '' })}
              menuWidth={210}
            >
              <ExcelPresetFilter
                options={AGE_PRESETS}
                value={filters.maxAgeDays}
                onChange={(v) => onUpdateFilters({ maxAgeDays: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Letter"
              className="px-sm"
              {...sortProps('has_letter')}
              active={filters.letterFilters.length > 0}
              onClear={() => onUpdateFilters({ letterFilters: [] })}
              menuWidth={210}
            >
              <ExcelCheckboxFilter
                options={LETTER_OPTIONS}
                selected={filters.letterFilters}
                onChange={(v) => onUpdateFilters({ letterFilters: v })}
              />
            </ExcelColumnHeader>

            <ExcelColumnHeader
              label="Status"
              align="right"
              className="pl-sm pr-lg text-right"
              {...sortProps('status')}
              active={filters.statuses.length > 0}
              onClear={() => onUpdateFilters({ statuses: [] })}
              menuWidth={240}
            >
              <ExcelCheckboxFilter
                options={STATUS_OPTIONS}
                selected={filters.statuses}
                onChange={(v) => onUpdateFilters({ statuses: v })}
                searchable
                placeholder="Search statuses..."
              />
            </ExcelColumnHeader>
          </tr>
        </thead>

        <tbody className="divide-y divide-border-subtle">
          {jobs.map((job) => {
            const score = job.match_score ?? 0;
            const t = (job.tier || '').toUpperCase();
            const easy = isEasyApply(job.easy_apply);
            const isNewRow = job.is_new_scrape;
            const wm = formatWorkMode(job.work_mode);
            const locLabel = wm ? `${cleanCity(job.location)} · ${wm}` : cleanCity(job.location);
            const { scoreColor, barColor } = getScoreColors(t, job.status);
            const tierBadge = getTierBadgeClass(t);
            const statusBadge = getStatusBadgeClass(job.status);
            const jobUrl = `/jobs/${job.id}`;

            return (
              <tr
                key={job.id}
                onClick={(e) => {
                  if ((e.target as HTMLElement).closest('a, button')) return;
                  onOpenJobBackground(job.id);
                }}
                className={`group h-12 cursor-pointer transition-colors duration-100 ${
                  isNewRow
                    ? 'bg-primary/[0.06] hover:bg-primary/[0.12]'
                    : 'hover:bg-card-hover'
                }`}
              >
                <td className="pl-lg pr-sm font-mono text-mono-xs text-on-surface-secondary tabular-nums">
                  <a
                    href={jobUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => handleLinkClick(e, job.id)}
                    className="hover:text-on-canvas hover:underline"
                  >
                    #{job.id}
                  </a>
                </td>
                <td className="px-sm">
                  <div className="flex items-center gap-sm">
                    <span className={`font-mono text-mono-sm tabular-nums ${scoreColor}`}>
                      {job.match_score !== null ? job.match_score.toFixed(1) : '—'}
                    </span>
                    <div className="w-10 h-1 rounded-full bg-surface-subtle overflow-hidden">
                      <div
                        className={`h-1 rounded-full ${barColor}`}
                        style={{ width: `${Math.min(100, Math.max(0, score))}%` }}
                      />
                    </div>
                  </div>
                </td>
                <td className="px-sm">
                  <span className={`whitespace-nowrap px-sm py-0.5 rounded-xs border font-mono text-mono-xs ${tierBadge}`}>
                    {t ? `Tier ${t}` : '—'}
                  </span>
                </td>
                <td className="px-sm font-body text-body-md text-on-canvas font-medium max-w-[280px]">
                  <a
                    href={jobUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => handleLinkClick(e, job.id)}
                    title="Open in new tab (stays on Overview)"
                    className="inline-flex items-center gap-1.5 min-w-0 max-w-full hover:text-on-tier-a hover:underline"
                  >
                    <span className="truncate">{job.title}</span>
                    <svg
                      className="w-3 h-3 shrink-0 text-on-surface-muted opacity-0 group-hover:opacity-100 transition-opacity"
                      viewBox="0 0 16 16"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.5"
                      aria-hidden="true"
                    >
                      <path d="M6.5 3.5H3.5v9h9V9.5" strokeLinecap="round" strokeLinejoin="round" />
                      <path d="M9.5 3.5h3v3M7.5 8.5L12.5 3.5" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </a>
                </td>
                <td className="px-sm font-body text-body-sm text-on-surface-secondary max-w-[160px] truncate">
                  <a
                    href={jobUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => handleLinkClick(e, job.id)}
                    className="hover:text-on-canvas hover:underline"
                  >
                    {job.company}
                  </a>
                </td>
                <td className="px-sm">
                  {easy ? (
                    <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-border-subtle bg-card font-mono text-mono-xs text-on-tier-a">
                      Easy Apply
                    </span>
                  ) : (
                    <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-border-subtle bg-surface font-mono text-mono-xs text-on-surface-secondary">
                      Standard
                    </span>
                  )}
                </td>
                <td className="px-sm font-body text-body-sm text-on-canvas max-w-[160px] truncate">
                  {locLabel}
                </td>
                <td className="px-sm font-mono text-mono-xs text-on-surface-secondary whitespace-nowrap">
                  {job.contract_type || '—'}
                </td>
                <td className="px-sm font-mono text-mono-xs text-on-surface-secondary uppercase">
                  {(job.language || '—').slice(0, 2)}
                </td>
                <td className="px-sm">
                  <div className="inline-flex items-center gap-xs">
                    <span className="font-mono text-mono-xs text-on-canvas">
                      {formatSourceShort(job.source)}
                    </span>
                    {isNewRow && (
                      <span className="px-1.5 py-0.5 rounded-xs bg-primary/20 border border-success-solid/35 font-mono text-mono-xs text-on-tier-a">
                        NEW
                      </span>
                    )}
                  </div>
                </td>
                <td className="px-sm font-mono text-mono-xs text-on-surface-secondary tabular-nums">
                  {formatAgeDays(job.posted_date || job.fetched_at)}
                </td>
                <td className="px-sm">
                  {job.has_letter ? (
                    <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-success-solid/35 bg-primary/15 font-mono text-mono-xs text-on-tier-a inline-flex items-center gap-1">
                      <svg
                        className="w-3 h-3 shrink-0"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2"
                        aria-hidden="true"
                      >
                        <path d="M3.5 8.5L6.5 11.5L12.5 4.5" />
                      </svg>
                      <span>Generated</span>
                    </span>
                  ) : generatingIds[job.id] ? (
                    <button
                      type="button"
                      disabled
                      onClick={(e) => e.stopPropagation()}
                      className="h-6 px-2 rounded-xs border border-warning-solid/40 bg-warning-solid/15 text-on-tier-c font-mono text-[11px] inline-flex items-center gap-1.5 whitespace-nowrap cursor-wait"
                    >
                      <span className="w-1.5 h-1.5 rounded-full bg-warning-solid animate-ping shrink-0" />
                      <span>Generating...</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onGenerateLetter(job);
                      }}
                      title="Generate motivation letter"
                      className="h-6 px-2 rounded-xs border border-border bg-card hover:border-primary/60 hover:bg-primary/15 hover:text-on-tier-a font-label text-[11.5px] text-on-canvas inline-flex items-center gap-1 transition-colors whitespace-nowrap focus:outline-none focus:ring-2 focus:ring-primary/35"
                    >
                      <svg
                        className="w-3 h-3 shrink-0"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.6"
                        aria-hidden="true"
                      >
                        <path d="M8 3.25v9.5M3.25 8h9.5" strokeLinecap="round" />
                      </svg>
                      <span>Generate</span>
                    </button>
                  )}
                </td>
                <td className="pl-sm pr-lg text-right">
                  <span className={`whitespace-nowrap px-sm py-0.5 rounded-xs border border-border-subtle font-mono text-mono-xs ${statusBadge}`}>
                    {job.status}
                  </span>
                </td>
              </tr>
            );
          })}
          {jobs.length === 0 && (
            <tr>
              <td colSpan={13} className="px-lg py-xl text-center font-body text-body-sm text-on-surface-secondary">
                No jobs match the active column filters.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
