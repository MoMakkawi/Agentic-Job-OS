import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import {
  ExcelCheckboxFilter,
  ExcelColumnHeader,
  ExcelPresetFilter,
  ExcelTextFilter,
} from '../components/ExcelColumnHeader';
import { usePolling } from '../hooks/usePolling';
import type { LogEntry, LogStats } from '../types/api';

const SEVERITY_OPTIONS = [
  { value: 'SUCCESS', label: 'Success' },
  { value: 'INFO', label: 'Info' },
  { value: 'WARN', label: 'Warning' },
  { value: 'ERROR', label: 'Error' },
];

const TIME_PRESETS = [
  { value: '', label: 'All time' },
  { value: '1h', label: 'Last 1 hour' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
];

const TIME_LABELS: Record<string, string> = {
  '1h': 'Last 1h',
  '24h': 'Last 24h',
  '7d': 'Last 7d',
};

function computeSinceIso(preset: string): string | undefined {
  const now = Date.now();
  let ms = 0;
  if (preset === '1h') ms = 3_600_000;
  else if (preset === '24h') ms = 86_400_000;
  else if (preset === '7d') ms = 7 * 86_400_000;
  if (!ms) return undefined;
  return new Date(now - ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function formatTs(ts: string): string {
  return (ts || '').replace('T', ' ').replace('Z', '').slice(0, 19);
}

function severityClass(lvl: string): string {
  const up = (lvl || 'INFO').toUpperCase();
  if (up === 'ERROR' || up === 'CRITICAL') return 'bg-surface-subtle text-on-tier-d';
  if (up === 'WARN' || up === 'WARNING') return 'bg-surface-subtle text-on-tier-c';
  if (up === 'SUCCESS') return 'bg-surface-subtle text-on-tier-a';
  return 'bg-surface text-on-surface-secondary';
}

function sameStringSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((v) => setB.has(v));
}

export default function LogsPage() {
  const [stats, setStats] = useState<LogStats | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [timePreset, setTimePreset] = useState('');
  const [severities, setSeverities] = useState<string[]>([]);
  const [layers, setLayers] = useState<string[]>([]);
  const [search, setSearch] = useState('');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');
  const [paused, setPaused] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const fetchLogs = useCallback(async () => {
    try {
      const [s, l] = await Promise.all([
        api.getLogStats(),
        api.listLogs({
          severity: severities.length > 0 ? severities.join(',') : undefined,
          layer: layers.length > 0 ? layers.join(',') : undefined,
          q: search.trim() || undefined,
          since: computeSinceIso(timePreset),
          sort_order: sortOrder,
          limit: 150,
        }),
      ]);
      setStats(s);
      setLogs(l.items || []);
    } catch {
      // ignore transient errors
    }
  }, [severities, layers, search, timePreset, sortOrder]);

  useEffect(() => {
    const id = window.setTimeout(fetchLogs, search ? 180 : 0);
    return () => window.clearTimeout(id);
  }, [fetchLogs, search]);

  usePolling(fetchLogs, 4000, !paused);

  const resetAllFilters = () => {
    setTimePreset('');
    setSeverities([]);
    setLayers([]);
    setSearch('');
  };

  const sourceOptions = (stats?.sources ?? []).map((src) => ({ value: src, label: src }));

  const pills: Array<{ key: string; label: string; onRemove: () => void }> = [];
  if (timePreset) {
    pills.push({
      key: 'time',
      label: `Time: ${TIME_LABELS[timePreset] || timePreset}`,
      onRemove: () => setTimePreset(''),
    });
  }
  if (severities.length > 0) {
    pills.push({
      key: 'severity',
      label: `Severity: ${severities.join(', ')}`,
      onRemove: () => setSeverities([]),
    });
  }
  if (layers.length > 0) {
    pills.push({
      key: 'layer',
      label: `Source: ${layers.join(', ')}`,
      onRemove: () => setLayers([]),
    });
  }

  const isErrWarnActive = sameStringSet(severities, ['WARN', 'ERROR']);

  return (
    <>
      {/* Slim Utility Bar */}
      <header className="min-h-[48px] px-md lg:px-lg py-2 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm shrink-0">
        <div className="flex flex-wrap items-center gap-sm flex-1 min-w-0">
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
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search log message or ID..."
              className="ui-input w-full pl-8 pr-7"
            />
            {search && (
              <button
                type="button"
                aria-label="Clear search"
                onClick={() => setSearch('')}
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
                  className="h-6 px-2.5 rounded-full border border-success-solid/40 bg-primary/15 text-on-canvas font-label text-[11.5px] inline-flex items-center gap-1.5 hover:border-success-solid transition-colors"
                >
                  <span>{pill.label}</span>
                  <span className="text-on-tier-a leading-none">×</span>
                </button>
              ))}
              <button
                type="button"
                onClick={resetAllFilters}
                className="h-6 px-2 font-label text-[12px] text-on-surface-secondary hover:text-on-canvas"
              >
                Clear all
              </button>
            </div>
          ) : (
            <span className="hidden md:inline font-body text-[12px] text-on-surface-secondary">
              Click any column header to filter
            </span>
          )}
        </div>

        <div className="flex items-center gap-sm shrink-0">
          <button
            type="button"
            onClick={() => setPaused((p) => !p)}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center gap-1.5"
          >
            <span
              className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                paused ? 'bg-warning-solid' : 'bg-success-solid'
              }`}
            />
            <span>{paused ? 'Resume' : 'Pause'}</span>
          </button>
          <button
            type="button"
            onClick={() => setLogs([])}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
          >
            Clear
          </button>
        </div>
      </header>

      {/* Logs KPI Cards */}
      <section className="grid grid-cols-2 lg:grid-cols-4 border-b border-border bg-canvas shrink-0">
        <div className="px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs border-r border-b lg:border-b-0 border-border">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase">
            Total Events (24h)
          </span>
          <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
            {(stats?.total_24h ?? 0).toLocaleString()}
          </span>
        </div>

        <button
          type="button"
          onClick={() =>
            setSeverities((cur) => (sameStringSet(cur, ['WARN', 'ERROR']) ? [] : ['WARN', 'ERROR']))
          }
          className={`text-left px-md lg:px-lg py-sm lg:py-md hover:bg-surface-hover flex flex-col gap-xs border-b lg:border-b-0 lg:border-r border-border transition-colors ${
            isErrWarnActive ? 'bg-danger-solid/[0.08] ring-1 ring-inset ring-danger-solid/40' : ''
          }`}
        >
          <div className="flex items-center justify-between gap-xs">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Errors &amp; Warnings
            </span>
            <span className="font-mono text-mono-xs text-on-tier-d hidden sm:inline">
              {isErrWarnActive ? 'Filtered' : 'Click to filter'}
            </span>
          </div>
          <span className="font-headline text-headline-lg text-on-tier-d tabular-nums">
            {stats?.errors_warnings ?? 0}
          </span>
        </button>

        <div className="px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs border-r border-border">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase">
            Active Swarm Runs
          </span>
          <span className="font-headline text-headline-lg text-on-tier-c tabular-nums">
            {stats?.active_swarm_runs ?? 0}
          </span>
        </div>

        <div className="px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs">
          <span className="font-label text-label-sm text-on-surface-secondary uppercase">
            Success Rate
          </span>
          <span className="font-headline text-headline-lg text-on-tier-a tabular-nums">
            {(stats?.success_rate ?? 100).toFixed(1)}%
          </span>
        </div>
      </section>

      {/* Excel-Style Expandable Logs Table */}
      <div className="flex-1 min-h-0 overflow-auto">
        <table className="w-full min-w-[700px] border-collapse text-left">
          <thead className="sticky top-0 bg-surface border-b border-border z-10">
            <tr className="h-9">
              <ExcelColumnHeader
                label="Date & Time"
                widthClass="w-44"
                className="px-lg"
                sortable
                sortDirection={sortOrder}
                onSort={(dir) => setSortOrder(dir)}
                active={Boolean(timePreset)}
                onClear={() => setTimePreset('')}
                menuWidth={210}
              >
                <ExcelPresetFilter
                  options={TIME_PRESETS}
                  value={timePreset}
                  onChange={setTimePreset}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Severity"
                widthClass="w-32"
                className="px-sm"
                active={severities.length > 0}
                onClear={() => setSeverities([])}
                menuWidth={210}
              >
                <ExcelCheckboxFilter
                  options={SEVERITY_OPTIONS}
                  selected={severities}
                  onChange={setSeverities}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Source / Agent"
                widthClass="w-52"
                className="px-sm"
                active={layers.length > 0}
                onClear={() => setLayers([])}
                menuWidth={260}
              >
                <ExcelCheckboxFilter
                  options={sourceOptions}
                  selected={layers}
                  onChange={setLayers}
                  searchable
                  placeholder="Search sources..."
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Message / Summary"
                className="px-lg"
                active={Boolean(search.trim())}
                onClear={() => setSearch('')}
                menuWidth={280}
              >
                <ExcelTextFilter
                  value={search}
                  onChange={setSearch}
                  label="Message or ID contains"
                  placeholder="Filter message text..."
                />
              </ExcelColumnHeader>
            </tr>
          </thead>

          <tbody className="divide-y divide-border">
            {logs.map((row) => {
              const isOpen = expandedId === row.id;
              return (
                <tr
                  key={row.id}
                  onClick={() => setExpandedId(isOpen ? null : row.id)}
                  className="hover:bg-surface-hover cursor-pointer"
                >
                  <td className="px-lg py-2.5 font-mono text-mono-xs text-on-surface-secondary tabular-nums align-top whitespace-nowrap leading-5">
                    {formatTs(row.ts)}
                  </td>
                  <td className="px-sm py-2.5 align-top leading-5">
                    <span
                      className={`px-sm py-0.5 rounded-xs border border-border font-mono text-mono-xs ${severityClass(
                        row.level,
                      )}`}
                    >
                      {(row.level || 'INFO').toUpperCase()}
                    </span>
                  </td>
                  <td className="px-sm py-2.5 font-mono text-mono-xs text-on-canvas align-top leading-5">
                    {row.layer}
                  </td>
                  <td className="px-lg py-2.5 align-top leading-5">
                    <div className="font-body text-body-md text-on-canvas leading-5">{row.message}</div>
                    {isOpen && (
                      <pre className="mt-xs p-sm bg-surface border border-border font-mono text-mono-xs text-on-surface-secondary overflow-x-auto leading-5">
                        {JSON.stringify(row, null, 2)}
                      </pre>
                    )}
                  </td>
                </tr>
              );
            })}
            {logs.length === 0 && (
              <tr>
                <td colSpan={4} className="px-lg py-xl text-center font-body text-body-sm text-on-surface-secondary">
                  No log events match the active column filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
