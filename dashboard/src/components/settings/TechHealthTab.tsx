import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useToast } from '../../context/ToastContext';
import type { TechHealth } from '../../types/api';
import {
  ExcelCheckboxFilter,
  ExcelColumnHeader,
  ExcelRangeFilter,
  ExcelTextFilter,
} from '../ExcelColumnHeader';

export default function TechHealthTab() {
  const toast = useToast();
  const [health, setHealth] = useState<TechHealth | null>(null);
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [rebuilding, setRebuilding] = useState(false);

  const [srcSortBy, setSrcSortBy] = useState<
    'source' | 'last_run' | 'fetched' | 'http_summary' | 'status'
  >('source');
  const [srcSortOrder, setSrcSortOrder] = useState<'asc' | 'desc'>('asc');
  const [srcNameFilter, setSrcNameFilter] = useState('');
  const [srcLastRunFilter, setSrcLastRunFilter] = useState('');
  const [srcFetchedMin, setSrcFetchedMin] = useState('');
  const [srcFetchedMax, setSrcFetchedMax] = useState('');
  const [srcHttpFilter, setSrcHttpFilter] = useState('');
  const [srcStatuses, setSrcStatuses] = useState<string[]>([]);

  const loadHealth = useCallback(
    async (live = false) => {
      setCheckingHealth(true);
      try {
        const h = await api.getTechHealth(live);
        setHealth(h);
        if (live) {
          toast.success(`Health check complete (${h.ok_count}/${h.total_count} OK)`);
        }
      } catch (err) {
        toast.error('Failed to load Tech Health', {
          id: 'tech-health-error',
          detail: err instanceof Error ? err.message : undefined,
        });
      } finally {
        setCheckingHealth(false);
      }
    },
    [toast],
  );

  useEffect(() => {
    loadHealth(false);
  }, [loadHealth]);

  const handleRebuildCvs = async () => {
    try {
      setRebuilding(true);
      await api.rebuildCvs();
      toast.success('CV PDFs rebuilt successfully');
      await loadHealth(false);
    } catch (err) {
      toast.error('Failed to rebuild CV PDFs', {
        detail: err instanceof Error ? err.message : undefined,
      });
    } finally {
      setRebuilding(false);
    }
  };

  const allSources = health?.sources ?? [];
  const srcStatusOptions = Array.from(new Set(allSources.map((s) => s.status)))
    .filter(Boolean)
    .sort()
    .map((status) => ({ value: status, label: status }));

  const hasSourceFilters = Boolean(
    srcNameFilter.trim() ||
      srcLastRunFilter.trim() ||
      srcFetchedMin.trim() ||
      srcFetchedMax.trim() ||
      srcHttpFilter.trim() ||
      srcStatuses.length > 0,
  );

  const clearSourceFilters = () => {
    setSrcNameFilter('');
    setSrcLastRunFilter('');
    setSrcFetchedMin('');
    setSrcFetchedMax('');
    setSrcHttpFilter('');
    setSrcStatuses([]);
  };

  const filteredSources = allSources
    .filter((src) => {
      if (
        srcNameFilter.trim() &&
        !src.source.toLowerCase().includes(srcNameFilter.trim().toLowerCase())
      ) {
        return false;
      }
      if (
        srcLastRunFilter.trim() &&
        !src.last_run.toLowerCase().includes(srcLastRunFilter.trim().toLowerCase())
      ) {
        return false;
      }
      if (
        srcFetchedMin.trim() !== '' &&
        !Number.isNaN(Number(srcFetchedMin)) &&
        src.fetched < Number(srcFetchedMin)
      ) {
        return false;
      }
      if (
        srcFetchedMax.trim() !== '' &&
        !Number.isNaN(Number(srcFetchedMax)) &&
        src.fetched > Number(srcFetchedMax)
      ) {
        return false;
      }
      if (
        srcHttpFilter.trim() &&
        !src.http_summary.toLowerCase().includes(srcHttpFilter.trim().toLowerCase())
      ) {
        return false;
      }
      if (srcStatuses.length > 0 && !srcStatuses.includes(src.status)) {
        return false;
      }
      return true;
    })
    .sort((a, b) => {
      const mul = srcSortOrder === 'asc' ? 1 : -1;
      if (srcSortBy === 'fetched') {
        return (a.fetched - b.fetched) * mul;
      }
      return a[srcSortBy].localeCompare(b[srcSortBy]) * mul;
    });

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <header className="h-[48px] px-lg bg-surface border-b border-border-subtle flex items-center justify-between shrink-0">
        <span className="font-label text-label-md text-on-surface">Tech Health &amp; Status</span>
        <button
          type="button"
          disabled={checkingHealth}
          onClick={() => loadHealth(true)}
          className="ui-btn-secondary"
        >
          {checkingHealth ? 'Checking...' : 'Run Health Check'}
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-md lg:p-lg flex flex-col gap-lg">
        {/* Scraping Sources Card */}
        <div className="ui-card overflow-hidden flex flex-col">
          <div className="px-lg py-sm bg-surface/60 border-b border-border-subtle flex items-center justify-between gap-sm">
            <div className="flex items-center gap-sm">
              <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                Scraping Sources
              </span>
              {hasSourceFilters && (
                <button
                  type="button"
                  onClick={clearSourceFilters}
                  className="font-label text-[12px] text-on-tier-a hover:underline"
                >
                  Clear table filters
                </button>
              )}
            </div>
            <span className="font-mono text-mono-xs text-on-tier-a tabular-nums">
              {filteredSources.length}/{allSources.length} operational
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[560px] border-collapse text-left">
              <thead className="border-b border-border-subtle bg-surface/30">
                <tr className="h-9">
                  <ExcelColumnHeader
                    label="Source"
                    className="px-lg"
                    sortable
                    sortDirection={srcSortBy === 'source' ? srcSortOrder : null}
                    onSort={(dir) => {
                      setSrcSortBy('source');
                      setSrcSortOrder(dir);
                    }}
                    active={Boolean(srcNameFilter.trim())}
                    onClear={() => setSrcNameFilter('')}
                    menuWidth={220}
                  >
                    <ExcelTextFilter
                      value={srcNameFilter}
                      onChange={setSrcNameFilter}
                      label="Source contains"
                      placeholder="e.g. wttj, ats..."
                    />
                  </ExcelColumnHeader>

                  <ExcelColumnHeader
                    label="Last Run"
                    className="px-sm"
                    sortable
                    sortDirection={srcSortBy === 'last_run' ? srcSortOrder : null}
                    onSort={(dir) => {
                      setSrcSortBy('last_run');
                      setSrcSortOrder(dir);
                    }}
                    active={Boolean(srcLastRunFilter.trim())}
                    onClear={() => setSrcLastRunFilter('')}
                    menuWidth={220}
                  >
                    <ExcelTextFilter
                      value={srcLastRunFilter}
                      onChange={setSrcLastRunFilter}
                      label="Last run contains"
                      placeholder="e.g. 2026-12..."
                    />
                  </ExcelColumnHeader>

                  <ExcelColumnHeader
                    label="Fetched"
                    align="right"
                    className="px-sm text-right"
                    sortable
                    sortDirection={srcSortBy === 'fetched' ? srcSortOrder : null}
                    onSort={(dir) => {
                      setSrcSortBy('fetched');
                      setSrcSortOrder(dir);
                    }}
                    active={Boolean(srcFetchedMin.trim() || srcFetchedMax.trim())}
                    onClear={() => {
                      setSrcFetchedMin('');
                      setSrcFetchedMax('');
                    }}
                    menuWidth={220}
                  >
                    <ExcelRangeFilter
                      min={srcFetchedMin}
                      max={srcFetchedMax}
                      onMinChange={setSrcFetchedMin}
                      onMaxChange={setSrcFetchedMax}
                    />
                  </ExcelColumnHeader>

                  <ExcelColumnHeader
                    label="HTTP"
                    align="right"
                    className="px-sm text-right"
                    sortable
                    sortDirection={srcSortBy === 'http_summary' ? srcSortOrder : null}
                    onSort={(dir) => {
                      setSrcSortBy('http_summary');
                      setSrcSortOrder(dir);
                    }}
                    active={Boolean(srcHttpFilter.trim())}
                    onClear={() => setSrcHttpFilter('')}
                    menuWidth={210}
                  >
                    <ExcelTextFilter
                      value={srcHttpFilter}
                      onChange={setSrcHttpFilter}
                      label="HTTP summary contains"
                      placeholder="e.g. 200, 429..."
                    />
                  </ExcelColumnHeader>

                  <ExcelColumnHeader
                    label="Status"
                    align="right"
                    className="px-lg text-right"
                    sortable
                    sortDirection={srcSortBy === 'status' ? srcSortOrder : null}
                    onSort={(dir) => {
                      setSrcSortBy('status');
                      setSrcSortOrder(dir);
                    }}
                    active={srcStatuses.length > 0}
                    onClear={() => setSrcStatuses([])}
                    menuWidth={210}
                  >
                    <ExcelCheckboxFilter
                      options={srcStatusOptions}
                      selected={srcStatuses}
                      onChange={setSrcStatuses}
                    />
                  </ExcelColumnHeader>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle font-mono text-mono-xs tabular-nums">
                {filteredSources.map((src) => (
                  <tr key={src.source} className="h-10 hover:bg-card-hover transition-colors">
                    <td className="px-lg text-on-canvas">{src.source}</td>
                    <td className="px-sm text-on-surface-secondary">{src.last_run}</td>
                    <td className="px-sm text-on-canvas text-right">{src.fetched}</td>
                    <td className="px-sm text-on-surface-secondary text-right">
                      {src.http_summary}
                    </td>
                    <td className="px-lg text-on-tier-a text-right">{src.status}</td>
                  </tr>
                ))}
                {filteredSources.length === 0 && (
                  <tr>
                    <td
                      colSpan={5}
                      className="px-lg py-md text-center font-body text-body-sm text-on-surface-secondary"
                    >
                      No sources match the active column filters.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Storage & Providers Cards */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-md">
          <div className="ui-card p-lg flex flex-col gap-sm font-mono text-mono-xs tabular-nums">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              SQLite Storage
            </span>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">database</span>
              <span className="text-on-canvas text-right">
                {health?.database.path || 'data/jobs.db'} ({health?.database.size_mb ?? 0} MB)
              </span>
            </div>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">journal_mode</span>
              <span className="text-on-tier-a text-right">
                {health?.database.journal_mode || 'WAL'} ({health?.database.page_count ?? 0} pages)
              </span>
            </div>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">pipeline.lock</span>
              <span
                className={
                  health?.database.lock_status === 'LOCKED' ? 'text-on-tier-c' : 'text-on-tier-a'
                }
              >
                {health?.database.lock_status || 'UNLOCKED'}
              </span>
            </div>
          </div>

          <div className="ui-card p-lg flex flex-col gap-sm font-mono text-mono-xs tabular-nums">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              LLM &amp; Graph Providers
            </span>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">RAGaRenn</span>
              <span
                className={`text-right ${
                  health?.checks.ragarenn ? 'text-on-tier-a' : 'text-on-tier-c'
                }`}
              >
                {health?.providers.ragarenn.detail || '—'}
              </span>
            </div>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">
                Ollama ({health?.providers.ollama.model || 'local'})
              </span>
              <span className="text-on-surface-secondary text-right">
                {health?.providers.ollama.status || 'Standby'}
              </span>
            </div>
            <div className="flex justify-between gap-sm">
              <span className="text-on-surface-secondary">Microsoft Graph</span>
              <span className="text-on-tier-a text-right">
                {health?.providers.graph.status || '—'}
              </span>
            </div>
          </div>
        </div>

        {/* LaTeX CV Builds Card */}
        <div className="ui-card overflow-hidden flex flex-col">
          <div className="px-lg py-sm bg-surface/60 border-b border-border-subtle flex items-center justify-between">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              LaTeX CV Builds
            </span>
            <button
              type="button"
              disabled={rebuilding}
              onClick={handleRebuildCvs}
              className="ui-btn-secondary"
            >
              {rebuilding ? 'Rebuilding...' : 'Rebuild PDFs'}
            </button>
          </div>
          <div className="divide-y divide-border-subtle font-mono text-mono-xs tabular-nums">
            {(health?.cv_builds ?? []).map((cv) => (
              <div key={cv.lang} className="px-lg py-sm flex flex-wrap items-center justify-between gap-sm">
                <span className="text-on-canvas">
                  {cv.lang} {cv.tex_path} -&gt; {cv.pdf_name}
                </span>
                <span className={cv.status === 'OK' ? 'text-on-tier-a' : 'text-on-tier-d'}>
                  {cv.status} · sha1: {cv.sha1}
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
