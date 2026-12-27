import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import {
  ExcelCheckboxFilter,
  ExcelColumnHeader,
  ExcelRangeFilter,
  ExcelTextFilter,
} from '../components/ExcelColumnHeader';
import type { ConfigDocument, SecretItem, TechHealth } from '../types/api';

type SettingsTab = 'tech-health' | 'filters' | 'scoring' | 'agentic' | 'cv_profile' | 'secrets';
type FilterListTab = 'keywords' | 'exclude_title_terms' | 'exclude_description_terms';

interface FieldSpec {
  label: string;
  keyLabel: string;
  path: string[];
  type?: 'csv' | 'text' | 'number';
  placeholder?: string;
}

const STRUCTURED_FIELDS: Record<Exclude<SettingsTab, 'tech-health' | 'secrets'>, FieldSpec[]> = {
  filters: [
    { label: 'Allowed Contracts', keyLabel: 'contract_types', path: ['contract_types'], type: 'csv', placeholder: 'CDI, CDD' },
    { label: 'Target Locations', keyLabel: 'locations', path: ['locations'], type: 'csv', placeholder: 'France, Paris, Lyon' },
    { label: 'Max Experience (Years)', keyLabel: 'max_years_required', path: ['max_years_required'], type: 'number' },
    { label: 'Accepted Languages', keyLabel: 'languages_accepted', path: ['languages_accepted'], type: 'csv', placeholder: 'en, fr, ar' },
    { label: 'Max Offer Age (Days)', keyLabel: 'max_age_days', path: ['max_age_days'], type: 'number', placeholder: 'Leave empty for no limit' },
  ],
  scoring: [
    { label: 'Shortlist Min Score', keyLabel: 'scoring.shortlist_min_score', path: ['scoring', 'shortlist_min_score'], type: 'number' },
    { label: 'Semantic Weight', keyLabel: 'scoring.weights.semantic', path: ['scoring', 'weights', 'semantic'], type: 'number' },
    { label: 'Skills Weight', keyLabel: 'scoring.weights.skills', path: ['scoring', 'weights', 'skills'], type: 'number' },
    { label: 'Title Weight', keyLabel: 'scoring.weights.title', path: ['scoring', 'weights', 'title'], type: 'number' },
    { label: 'Experience Weight', keyLabel: 'scoring.weights.experience', path: ['scoring', 'weights', 'experience'], type: 'number' },
    { label: 'Language Weight', keyLabel: 'scoring.weights.language', path: ['scoring', 'weights', 'language'], type: 'number' },
  ],
  agentic: [
    { label: 'Primary Provider', keyLabel: 'llm.provider', path: ['llm', 'provider'], type: 'text' },
    { label: 'Fallback Provider', keyLabel: 'llm.fallback_provider', path: ['llm', 'fallback_provider'], type: 'text' },
    { label: 'Fallback Mode', keyLabel: 'llm.fallback_mode', path: ['llm', 'fallback_mode'], type: 'text' },
    { label: 'Max Workers', keyLabel: 'motivation_letter.max_workers', path: ['motivation_letter', 'max_workers'], type: 'number' },
    { label: 'Weekly Outreach Limit', keyLabel: 'outreach.weekly_limit', path: ['outreach', 'weekly_limit'], type: 'number' },
    { label: 'Outreach Limit Window (days)', keyLabel: 'outreach.limit_window_days', path: ['outreach', 'limit_window_days'], type: 'number' },
    { label: 'Temperature', keyLabel: 'llm.temperature', path: ['llm', 'temperature'], type: 'number' },
  ],
  cv_profile: [
    { label: 'Candidate Name', keyLabel: 'name', path: ['name'], type: 'text' },
    { label: 'Headline', keyLabel: 'headline', path: ['headline'], type: 'text' },
    { label: 'Total Years Experience', keyLabel: 'total_years_experience', path: ['total_years_experience'], type: 'number' },
    { label: 'Accepted Work Modes', keyLabel: 'work_modes_accepted', path: ['work_modes_accepted'], type: 'csv' },
    { label: 'Preferred Industries', keyLabel: 'preferred_industries', path: ['preferred_industries'], type: 'csv' },
  ],
};

function getNested(obj: Record<string, unknown>, path: string[]): unknown {
  let cur: unknown = obj;
  for (const key of path) {
    if (!cur || typeof cur !== 'object') return undefined;
    cur = (cur as Record<string, unknown>)[key];
  }
  return cur;
}

function setNested(obj: Record<string, unknown>, path: string[], value: unknown): Record<string, unknown> {
  const clone = structuredClone(obj);
  let cur: Record<string, unknown> = clone;
  for (let i = 0; i < path.length - 1; i++) {
    const key = path[i];
    if (!cur[key] || typeof cur[key] !== 'object') cur[key] = {};
    cur = cur[key] as Record<string, unknown>;
  }
  cur[path[path.length - 1]] = value;
  return clone;
}

function formatFieldVal(val: unknown): string {
  if (Array.isArray(val)) return val.join(', ');
  if (val === undefined || val === null) return '';
  return String(val);
}

export default function SettingsPage() {
  const [tab, setTab] = useState<SettingsTab>('tech-health');

  // Tech Health
  const [health, setHealth] = useState<TechHealth | null>(null);
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [srcSortBy, setSrcSortBy] = useState<'source' | 'last_run' | 'fetched' | 'http_summary' | 'status'>('source');
  const [srcSortOrder, setSrcSortOrder] = useState<'asc' | 'desc'>('asc');
  const [srcNameFilter, setSrcNameFilter] = useState('');
  const [srcLastRunFilter, setSrcLastRunFilter] = useState('');
  const [srcFetchedMin, setSrcFetchedMin] = useState('');
  const [srcFetchedMax, setSrcFetchedMax] = useState('');
  const [srcHttpFilter, setSrcHttpFilter] = useState('');
  const [srcStatuses, setSrcStatuses] = useState<string[]>([]);

  // YAML configs
  const [doc, setDoc] = useState<ConfigDocument | null>(null);
  const [parsedDraft, setParsedDraft] = useState<Record<string, unknown>>({});
  const [rawYaml, setRawYaml] = useState('');
  const [viewMode, setViewMode] = useState<'form' | 'raw'>('form');
  const [filterListTab, setFilterListTab] = useState<FilterListTab>('keywords');
  const [kwSearch, setKwSearch] = useState('');
  const [newTerm, setNewTerm] = useState('');
  const [saveFeedback, setSaveFeedback] = useState('All changes synced');

  // Secrets
  const [secrets, setSecrets] = useState<SecretItem[]>([]);
  const [revealed, setRevealed] = useState<Record<number, boolean>>({});
  const [secretsFeedback, setSecretsFeedback] = useState('');

  const loadHealth = useCallback(async (live = false) => {
    setCheckingHealth(true);
    try {
      const h = await api.getTechHealth(live);
      setHealth(h);
    } finally {
      setCheckingHealth(false);
    }
  }, []);

  const loadYaml = useCallback(async (name: string) => {
    try {
      const d = await api.getConfig(name);
      setDoc(d);
      setParsedDraft(d.parsed || {});
      setRawYaml(d.raw_yaml || '');
      setSaveFeedback('All changes synced');
    } catch (err) {
      setSaveFeedback(err instanceof Error ? err.message : 'Failed to load config');
    }
  }, []);

  const loadSecrets = useCallback(async () => {
    try {
      const res = await api.getSecrets();
      setSecrets(res.items || []);
      setSecretsFeedback(`${res.count} secrets loaded from .env`);
    } catch (err) {
      setSecretsFeedback(err instanceof Error ? err.message : 'Failed to load .env');
    }
  }, []);

  useEffect(() => {
    if (tab === 'tech-health') loadHealth(false);
    else if (tab === 'secrets') loadSecrets();
    else loadYaml(tab);
  }, [tab, loadHealth, loadSecrets, loadYaml]);

  const handleRebuildCvs = async () => {
    try {
      await api.rebuildCvs();
      await loadHealth(false);
    } catch {
      // handled visually
    }
  };

  const handleSaveYaml = async () => {
    if (!doc) return;
    try {
      const updated =
        viewMode === 'raw'
          ? await api.saveConfig(doc.name, { raw_yaml: rawYaml })
          : await api.saveConfig(doc.name, { parsed: parsedDraft });
      setDoc(updated);
      setParsedDraft(updated.parsed || {});
      setRawYaml(updated.raw_yaml || '');
      setSaveFeedback('Saved to disk · 0 errors');
    } catch (err) {
      setSaveFeedback(err instanceof Error ? err.message : 'Save failed');
    }
  };

  const handleSaveSecrets = async () => {
    try {
      const res = await api.saveSecrets(secrets.filter((s) => s.key.trim()));
      setSecrets(res.items);
      setSecretsFeedback(`Saved ${res.count} keys to .env · 0 errors`);
    } catch (err) {
      setSecretsFeedback(err instanceof Error ? err.message : 'Failed to save .env');
    }
  };

  const navBtnClass = (active: boolean) =>
    active
      ? 'h-9 px-md lg:px-lg border-b-2 lg:border-b-0 lg:border-l-2 border-primary bg-surface-subtle text-on-canvas font-label text-label-md text-left flex items-center justify-between gap-sm whitespace-nowrap shrink-0'
      : 'h-9 px-md lg:px-lg border-b-2 lg:border-b-0 lg:border-l-2 border-transparent text-on-surface-secondary hover:bg-surface-hover hover:text-on-canvas font-label text-label-md text-left flex items-center justify-between gap-sm whitespace-nowrap shrink-0';

  const getTermList = (key: string): string[] => {
    const raw = getNested(parsedDraft, [key]);
    return Array.isArray(raw) ? raw.map(String) : [];
  };

  const targetKeywords = getTermList('keywords');
  const excludeTitleKey =
    getNested(parsedDraft, ['exclude_title_terms']) !== undefined
      ? 'exclude_title_terms'
      : getNested(parsedDraft, ['exclude_keywords']) !== undefined
        ? 'exclude_keywords'
        : 'exclude_title_terms';
  const excludedTitleTerms = getTermList(excludeTitleKey);
  const excludedDescTerms = getTermList('exclude_description_terms');

  const activeListKey =
    filterListTab === 'keywords'
      ? 'keywords'
      : filterListTab === 'exclude_title_terms'
        ? excludeTitleKey
        : 'exclude_description_terms';
  const activeTerms =
    filterListTab === 'keywords'
      ? targetKeywords
      : filterListTab === 'exclude_title_terms'
        ? excludedTitleTerms
        : excludedDescTerms;
  const filteredTerms = activeTerms.filter((k) =>
    !kwSearch.trim() ? true : k.toLowerCase().includes(kwSearch.trim().toLowerCase()),
  );

  const handleAddTerm = () => {
    const trimmed = newTerm.trim();
    if (!trimmed) return;
    if (activeTerms.some((t) => t.toLowerCase() === trimmed.toLowerCase())) {
      setNewTerm('');
      return;
    }
    setParsedDraft((prev) => setNested(prev, [activeListKey], [...activeTerms, trimmed]));
    setNewTerm('');
    setSaveFeedback('Unsaved changes');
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
      if (srcNameFilter.trim() && !src.source.toLowerCase().includes(srcNameFilter.trim().toLowerCase())) {
        return false;
      }
      if (
        srcLastRunFilter.trim() &&
        !src.last_run.toLowerCase().includes(srcLastRunFilter.trim().toLowerCase())
      ) {
        return false;
      }
      if (srcFetchedMin.trim() !== '' && !Number.isNaN(Number(srcFetchedMin)) && src.fetched < Number(srcFetchedMin)) {
        return false;
      }
      if (srcFetchedMax.trim() !== '' && !Number.isNaN(Number(srcFetchedMax)) && src.fetched > Number(srcFetchedMax)) {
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
    <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
      {/* Unified Equal-Weight Left Sub-Navigation (horizontal scroll on mobile) */}
      <div className="w-full lg:w-[230px] shrink-0 border-b lg:border-b-0 lg:border-r border-border bg-canvas flex flex-col">
        <div className="h-[44px] px-md lg:px-lg bg-surface border-b border-border flex items-center">
          <span className="font-label text-label-md text-on-surface">Settings &amp; Configs</span>
        </div>
        <div className="py-0 lg:py-xs flex flex-row lg:flex-col overflow-x-auto">
          <button type="button" onClick={() => setTab('tech-health')} className={navBtnClass(tab === 'tech-health')}>
            <span>Tech Health &amp; Status</span>
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                health && health.ok_count === health.total_count ? 'bg-success-solid' : 'bg-warning-solid'
              }`}
            />
          </button>
          <button type="button" onClick={() => setTab('filters')} className={navBtnClass(tab === 'filters')}>
            <span>Filters</span>
            <span className="font-mono text-mono-xs">filters.yaml</span>
          </button>
          <button type="button" onClick={() => setTab('scoring')} className={navBtnClass(tab === 'scoring')}>
            <span>Scoring</span>
            <span className="font-mono text-mono-xs">scoring.yaml</span>
          </button>
          <button type="button" onClick={() => setTab('agentic')} className={navBtnClass(tab === 'agentic')}>
            <span>Agentic</span>
            <span className="font-mono text-mono-xs">agentic.yaml</span>
          </button>
          <button type="button" onClick={() => setTab('cv_profile')} className={navBtnClass(tab === 'cv_profile')}>
            <span>CV Profile</span>
            <span className="font-mono text-mono-xs">cv_profile.yaml</span>
          </button>
          <button type="button" onClick={() => setTab('secrets')} className={navBtnClass(tab === 'secrets')}>
            <span>Environment Secrets</span>
            <span className="font-mono text-mono-xs">.env</span>
          </button>
        </div>
      </div>

      {/* Right Content Area */}
      <section className="flex-1 min-w-0 flex flex-col bg-canvas">
        {/* Tech Health & Status Tab */}
        {tab === 'tech-health' && (
          <div className="flex-1 min-h-0 flex flex-col">
            <header className="h-[44px] px-lg bg-surface border-b border-border flex items-center justify-between shrink-0">
              <span className="font-label text-label-md text-on-surface">Tech Health &amp; Status</span>
              <button
                type="button"
                disabled={checkingHealth}
                onClick={() => loadHealth(true)}
                className="px-sm py-xs rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover disabled:opacity-50"
              >
                {checkingHealth ? 'Checking...' : 'Run Health Check'}
              </button>
            </header>

            <div className="flex-1 overflow-y-auto divide-y divide-border">
              <div className="flex flex-col">
                <div className="px-lg py-sm bg-surface border-b border-border flex items-center justify-between gap-sm">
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
                    <thead className="border-b border-border">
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
                    <tbody className="divide-y divide-border font-mono text-mono-xs tabular-nums">
                      {filteredSources.map((src) => (
                        <tr key={src.source} className="h-10">
                          <td className="px-lg text-on-canvas">{src.source}</td>
                          <td className="px-sm text-on-surface-secondary">{src.last_run}</td>
                          <td className="px-sm text-on-canvas text-right">{src.fetched}</td>
                          <td className="px-sm text-on-surface-secondary text-right">{src.http_summary}</td>
                          <td className="px-lg text-on-tier-a text-right">{src.status}</td>
                        </tr>
                      ))}
                      {filteredSources.length === 0 && (
                        <tr>
                          <td colSpan={5} className="px-lg py-md text-center font-body text-body-sm text-on-surface-secondary">
                            No sources match the active column filters.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-2 divide-y lg:divide-y-0 lg:divide-x divide-border">
                <div className="p-lg flex flex-col gap-sm font-mono text-mono-xs tabular-nums">
                  <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                    SQLite Storage
                  </span>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">database</span>
                    <span className="text-on-canvas">
                      {health?.database.path || 'data/jobs.db'} ({health?.database.size_mb ?? 0} MB)
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">journal_mode</span>
                    <span className="text-on-tier-a">
                      {health?.database.journal_mode || 'WAL'} ({health?.database.page_count ?? 0} pages)
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">pipeline.lock</span>
                    <span className={health?.database.lock_status === 'LOCKED' ? 'text-on-tier-c' : 'text-on-tier-a'}>
                      {health?.database.lock_status || 'UNLOCKED'}
                    </span>
                  </div>
                </div>
                <div className="p-lg flex flex-col gap-sm font-mono text-mono-xs tabular-nums">
                  <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                    LLM &amp; Graph Providers
                  </span>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">RAGaRenn</span>
                    <span className={health?.checks.ragarenn ? 'text-on-tier-a' : 'text-on-tier-c'}>
                      {health?.providers.ragarenn.detail || '—'}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">
                      Ollama ({health?.providers.ollama.model || 'local'})
                    </span>
                    <span className="text-on-surface-secondary">
                      {health?.providers.ollama.status || 'Standby'}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-on-surface-secondary">Microsoft Graph</span>
                    <span className="text-on-tier-a">
                      {health?.providers.graph.status || '—'}
                    </span>
                  </div>
                </div>
              </div>

              <div className="p-lg flex flex-col gap-sm">
                <div className="flex items-center justify-between">
                  <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                    LaTeX CV Builds
                  </span>
                  <button
                    type="button"
                    onClick={handleRebuildCvs}
                    className="px-sm py-xs rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover"
                  >
                    Rebuild PDFs
                  </button>
                </div>
                <div className="border border-border divide-y divide-border font-mono text-mono-xs tabular-nums">
                  {(health?.cv_builds ?? []).map((cv) => (
                    <div key={cv.lang} className="px-md py-sm flex items-center justify-between">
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
        )}

        {/* Cohesive YAML Config Editor Tab */}
        {tab !== 'tech-health' && tab !== 'secrets' && (
          <div className="flex-1 min-h-0 flex flex-col">
            <header className="min-h-[44px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm shrink-0">
              <div className="flex items-center gap-md">
                <span className="font-mono text-mono-sm text-on-surface">
                  {doc?.path || `config/${tab}.yaml`}
                </span>
                <span
                  className={`px-sm py-0.5 rounded-xs border border-border bg-canvas font-mono text-mono-xs ${
                    doc?.valid !== false ? 'text-on-tier-a' : 'text-on-tier-d'
                  }`}
                >
                  {doc?.status_label || 'YAML valid'}
                </span>
              </div>
              <div className="ui-segment-group">
                <button
                  type="button"
                  aria-pressed={viewMode === 'form'}
                  onClick={() => setViewMode('form')}
                  className={`ui-segment-btn ${viewMode === 'form' ? 'ui-segment-btn-active' : ''}`}
                >
                  Structured Form
                </button>
                <button
                  type="button"
                  aria-pressed={viewMode === 'raw'}
                  onClick={() => setViewMode('raw')}
                  className={`ui-segment-btn ${viewMode === 'raw' ? 'ui-segment-btn-active' : ''}`}
                >
                  Raw YAML
                </button>
              </div>
            </header>

            {viewMode === 'form' ? (
              <div className="flex-1 overflow-y-auto p-md lg:p-lg flex flex-col gap-lg">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-x-xl gap-y-md max-w-[860px]">
                  {(STRUCTURED_FIELDS[tab] || []).map((field) => {
                    const curVal = getNested(parsedDraft, field.path);
                    return (
                      <div key={field.keyLabel} className="flex flex-col gap-1.5">
                        <div className="flex items-baseline justify-between gap-sm">
                          <label className="font-label text-[13px] text-on-canvas">
                            {field.label}
                          </label>
                          <span className="font-mono text-[11px] text-on-surface-secondary truncate">
                            {field.keyLabel}
                          </span>
                        </div>
                        <input
                          type="text"
                          value={formatFieldVal(curVal)}
                          placeholder={field.placeholder}
                          onChange={(e) => {
                            const txt = e.target.value;
                            let nextVal: unknown = txt;
                            if (field.type === 'csv') {
                              nextVal = txt
                                .split(',')
                                .map((s) => s.trim())
                                .filter(Boolean);
                            } else if (field.type === 'number') {
                              if (txt.trim() === '') {
                                nextVal = null;
                              } else {
                                const n = Number(txt);
                                nextVal = Number.isNaN(n) ? txt : n;
                              }
                            }
                            setParsedDraft((prev) => setNested(prev, field.path, nextVal));
                            setSaveFeedback('Unsaved changes');
                          }}
                          className="ui-form-input"
                        />
                      </div>
                    );
                  })}
                </div>

                {tab === 'filters' && (
                  <div className="pt-md border-t border-border flex flex-col gap-md max-w-[860px]">
                    <div className="flex flex-wrap items-center justify-between gap-sm">
                      <div className="flex flex-col gap-0.5">
                        <span className="font-headline text-headline-sm text-on-canvas">
                          Keyword &amp; Exclusion Lists
                        </span>
                        <span className="font-mono text-[11px] text-on-surface-secondary">
                          {activeListKey}
                        </span>
                      </div>

                      <div className="ui-segment-group overflow-x-auto max-w-full">
                        <button
                          type="button"
                          aria-pressed={filterListTab === 'keywords'}
                          onClick={() => setFilterListTab('keywords')}
                          className={`ui-segment-btn ${
                            filterListTab === 'keywords' ? 'ui-segment-btn-active' : ''
                          }`}
                        >
                          Target Keywords ({targetKeywords.length})
                        </button>
                        <button
                          type="button"
                          aria-pressed={filterListTab === 'exclude_title_terms'}
                          onClick={() => setFilterListTab('exclude_title_terms')}
                          className={`ui-segment-btn ${
                            filterListTab === 'exclude_title_terms' ? 'ui-segment-btn-active' : ''
                          }`}
                        >
                          Excluded Titles ({excludedTitleTerms.length})
                        </button>
                        <button
                          type="button"
                          aria-pressed={filterListTab === 'exclude_description_terms'}
                          onClick={() => setFilterListTab('exclude_description_terms')}
                          className={`ui-segment-btn ${
                            filterListTab === 'exclude_description_terms'
                              ? 'ui-segment-btn-active'
                              : ''
                          }`}
                        >
                          Excluded Descriptions ({excludedDescTerms.length})
                        </button>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-sm">
                      <div className="relative flex-1 min-w-[200px]">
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
                          value={kwSearch}
                          onChange={(e) => setKwSearch(e.target.value)}
                          placeholder={`Filter ${activeTerms.length} terms...`}
                          className="ui-input w-full pl-8 pr-7"
                        />
                        {kwSearch && (
                          <button
                            type="button"
                            aria-label="Clear term filter"
                            onClick={() => setKwSearch('')}
                            className="absolute right-2 top-1/2 -translate-y-1/2 w-4 h-4 rounded-full text-on-surface-secondary hover:text-on-canvas inline-flex items-center justify-center text-sm leading-none"
                          >
                            ×
                          </button>
                        )}
                      </div>

                      <div className="flex items-center gap-xs w-full sm:w-auto">
                        <input
                          type="text"
                          value={newTerm}
                          onChange={(e) => setNewTerm(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              handleAddTerm();
                            }
                          }}
                          placeholder="Add new term..."
                          className="ui-input flex-1 sm:w-52 bg-surface"
                        />
                        <button
                          type="button"
                          onClick={handleAddTerm}
                          className="h-8 px-sm rounded-sm bg-surface-subtle text-on-canvas border border-border font-label text-[12px] hover:bg-surface-hover whitespace-nowrap"
                        >
                          + Add term
                        </button>
                      </div>
                    </div>

                    <div className="max-h-64 overflow-y-auto p-sm rounded-sm bg-surface border border-border flex flex-wrap gap-1.5 content-start">
                      {filteredTerms.length > 0 ? (
                        filteredTerms.map((term) => (
                          <span
                            key={term}
                            className="h-7 px-2.5 rounded-full bg-canvas border border-border-strong font-body text-[12px] text-on-canvas inline-flex items-center gap-1.5"
                          >
                            <span>{term}</span>
                            <button
                              type="button"
                              aria-label={`Remove ${term}`}
                              onClick={() => {
                                const next = activeTerms.filter((item) => item !== term);
                                setParsedDraft((prev) => setNested(prev, [activeListKey], next));
                                setSaveFeedback('Unsaved changes');
                              }}
                              className="text-on-surface-secondary hover:text-on-tier-d leading-none"
                            >
                              ×
                            </button>
                          </span>
                        ))
                      ) : (
                        <span className="p-xs font-body text-body-sm text-on-surface-secondary">
                          {kwSearch.trim()
                            ? 'No terms match your filter.'
                            : 'No terms configured in this list yet.'}
                        </span>
                      )}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="flex-1 overflow-y-auto p-lg">
                <textarea
                  rows={22}
                  value={rawYaml}
                  onChange={(e) => {
                    setRawYaml(e.target.value);
                    setSaveFeedback('Unsaved changes');
                  }}
                  className="w-full p-md rounded-xs bg-surface border border-border font-mono text-mono-xs text-on-canvas focus:border-primary focus:ring-0"
                />
              </div>
            )}

            <footer className="h-[48px] shrink-0 px-lg bg-surface border-t border-border flex items-center justify-between">
              <span className="font-mono text-mono-xs text-on-surface-secondary">{saveFeedback}</span>
              <div className="flex items-center gap-sm">
                <button
                  type="button"
                  onClick={() => doc && loadYaml(doc.name)}
                  className="px-sm py-xs rounded-xs bg-canvas text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover"
                >
                  Reset
                </button>
                <button
                  type="button"
                  onClick={handleSaveYaml}
                  className="px-md py-xs rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90"
                >
                  Save Changes
                </button>
              </div>
            </footer>
          </div>
        )}

        {/* Environment Secrets (.env) Tab */}
        {tab === 'secrets' && (
          <div className="flex-1 min-h-0 flex flex-col">
            <header className="min-h-[44px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm shrink-0">
              <div className="flex items-center gap-md">
                <span className="font-mono text-mono-sm text-on-surface">.env</span>
                <span className="px-sm py-0.5 rounded-xs border border-border bg-canvas font-mono text-mono-xs text-on-tier-a">
                  Local · gitignored
                </span>
              </div>
              <button
                type="button"
                onClick={() => setSecrets((prev) => [...prev, { key: '', value: '' }])}
                className="px-sm py-xs rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover"
              >
                + Add Secret
              </button>
            </header>

            <div className="flex-1 overflow-y-auto p-lg flex flex-col gap-md">
              <div className="max-w-[860px] border border-border divide-y divide-border">
                <div className="hidden sm:grid sm:grid-cols-12 px-md py-sm bg-surface gap-md items-center font-label text-label-sm text-on-surface-secondary uppercase">
                  <span className="col-span-4">Key</span>
                  <span className="col-span-6">Value</span>
                  <span className="col-span-2 text-right">Actions</span>
                </div>

                {secrets.map((row, idx) => (
                  <div key={idx} className="px-md py-sm grid grid-cols-1 sm:grid-cols-12 gap-sm sm:gap-md items-center">
                    <input
                      type="text"
                      value={row.key}
                      placeholder="NEW_ENV_KEY"
                      onChange={(e) => {
                        const val = e.target.value;
                        setSecrets((prev) =>
                          prev.map((item, i) => (i === idx ? { ...item, key: val } : item)),
                        );
                        setSecretsFeedback('Unsaved changes');
                      }}
                      className="sm:col-span-4 ui-form-input font-mono text-[12px]"
                    />
                    <input
                      type={revealed[idx] ? 'text' : 'password'}
                      value={row.value}
                      placeholder="secret_value"
                      onChange={(e) => {
                        const val = e.target.value;
                        setSecrets((prev) =>
                          prev.map((item, i) => (i === idx ? { ...item, value: val } : item)),
                        );
                        setSecretsFeedback('Unsaved changes');
                      }}
                      className="sm:col-span-6 ui-form-input font-mono text-[12px]"
                    />
                    <div className="sm:col-span-2 flex items-center justify-end gap-xs">
                      <button
                        type="button"
                        onClick={() =>
                          setRevealed((prev) => ({ ...prev, [idx]: !prev[idx] }))
                        }
                        className="h-9 px-sm rounded-sm border border-border bg-canvas font-label text-[12px] text-on-surface-secondary hover:text-on-canvas hover:border-border-strong inline-flex items-center"
                      >
                        {revealed[idx] ? 'Hide' : 'Show'}
                      </button>
                      <button
                        type="button"
                        aria-label={`Remove ${row.key || 'secret'}`}
                        onClick={() => {
                          setSecrets((prev) => prev.filter((_, i) => i !== idx));
                          setSecretsFeedback('Unsaved changes');
                        }}
                        className="h-9 px-sm rounded-sm border border-border bg-canvas font-label text-[14px] text-on-surface-secondary hover:text-on-tier-d hover:border-border-strong inline-flex items-center"
                      >
                        ×
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <footer className="h-[48px] shrink-0 px-lg bg-surface border-t border-border flex items-center justify-between">
              <span className="font-mono text-mono-xs text-on-surface-secondary">{secretsFeedback}</span>
              <div className="flex items-center gap-sm">
                <button
                  type="button"
                  onClick={loadSecrets}
                  className="px-sm py-xs rounded-xs bg-canvas text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover"
                >
                  Reset
                </button>
                <button
                  type="button"
                  onClick={handleSaveSecrets}
                  className="px-md py-xs rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90"
                >
                  Save .env Secrets
                </button>
              </div>
            </footer>
          </div>
        )}
      </section>
    </div>
  );
}
