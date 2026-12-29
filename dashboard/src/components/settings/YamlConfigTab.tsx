import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useToast } from '../../context/ToastContext';
import type { ConfigDocument } from '../../types/api';

export type YamlConfigName = 'filters' | 'scoring' | 'agentic' | 'cv_profile';
type FilterListTab = 'keywords' | 'exclude_title_terms' | 'exclude_description_terms';

interface FieldSpec {
  label: string;
  keyLabel: string;
  path: string[];
  type?: 'csv' | 'text' | 'number';
  placeholder?: string;
}

const STRUCTURED_FIELDS: Record<YamlConfigName, FieldSpec[]> = {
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

function setNested(
  obj: Record<string, unknown>,
  path: string[],
  value: unknown,
): Record<string, unknown> {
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

interface YamlConfigTabProps {
  name: YamlConfigName;
  onDirtyChange: (dirty: boolean) => void;
}

export default function YamlConfigTab({ name, onDirtyChange }: YamlConfigTabProps) {
  const toast = useToast();
  const [doc, setDoc] = useState<ConfigDocument | null>(null);
  const [parsedDraft, setParsedDraft] = useState<Record<string, unknown>>({});
  const [rawYaml, setRawYaml] = useState('');
  const [viewMode, setViewMode] = useState<'form' | 'raw'>('form');
  const [filterListTab, setFilterListTab] = useState<FilterListTab>('keywords');
  const [kwSearch, setKwSearch] = useState('');
  const [newTerm, setNewTerm] = useState('');
  const [saveFeedback, setSaveFeedback] = useState('All changes synced');
  const [saving, setSaving] = useState(false);

  const loadYaml = useCallback(async () => {
    try {
      const d = await api.getConfig(name);
      setDoc(d);
      setParsedDraft(d.parsed || {});
      setRawYaml(d.raw_yaml || '');
      setSaveFeedback('All changes synced');
      onDirtyChange(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to load config';
      setSaveFeedback(msg);
      toast.error(`Failed to load ${name}.yaml`, { detail: msg });
    }
  }, [name, onDirtyChange, toast]);

  useEffect(() => {
    loadYaml();
  }, [loadYaml]);

  const markDirty = () => {
    setSaveFeedback('Unsaved changes');
    onDirtyChange(true);
  };

  const handleSaveYaml = async () => {
    if (!doc) return;
    try {
      setSaving(true);
      const updated =
        viewMode === 'raw'
          ? await api.saveConfig(doc.name, { raw_yaml: rawYaml })
          : await api.saveConfig(doc.name, { parsed: parsedDraft });
      setDoc(updated);
      setParsedDraft(updated.parsed || {});
      setRawYaml(updated.raw_yaml || '');
      setSaveFeedback('Saved to disk · 0 errors');
      onDirtyChange(false);
      toast.success(`Saved ${doc.name}.yaml`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Save failed';
      setSaveFeedback(msg);
      toast.error(`Failed to save ${doc.name}.yaml`, { detail: msg });
    } finally {
      setSaving(false);
    }
  };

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
    markDirty();
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <header className="min-h-[48px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm shrink-0">
        <div className="flex items-center gap-md">
          <span className="font-mono text-mono-sm text-on-surface">
            {doc?.path || `config/${name}.yaml`}
          </span>
          <span
            className={`px-sm py-0.5 rounded-full border border-border-subtle bg-card font-mono text-[11px] ${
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
          <div className="ui-card p-lg max-w-[880px] grid grid-cols-1 md:grid-cols-2 gap-x-xl gap-y-md">
            {(STRUCTURED_FIELDS[name] || []).map((field) => {
              const curVal = getNested(parsedDraft, field.path);
              return (
                <div key={field.keyLabel} className="flex flex-col gap-1.5">
                  <div className="flex items-baseline justify-between gap-sm">
                    <label className="font-label text-[13px] text-on-canvas">{field.label}</label>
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
                      markDirty();
                    }}
                    className="ui-form-input"
                  />
                </div>
              );
            })}
          </div>

          {name === 'filters' && (
            <div className="ui-card p-lg max-w-[880px] flex flex-col gap-md">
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
                      filterListTab === 'exclude_description_terms' ? 'ui-segment-btn-active' : ''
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
                    className="ui-input flex-1 sm:w-52"
                  />
                  <button type="button" onClick={handleAddTerm} className="ui-btn-secondary whitespace-nowrap">
                    + Add term
                  </button>
                </div>
              </div>

              <div className="max-h-64 overflow-y-auto p-sm rounded-sm bg-canvas border border-border-subtle flex flex-wrap gap-1.5 content-start">
                {filteredTerms.length > 0 ? (
                  filteredTerms.map((term) => (
                    <span
                      key={term}
                      className="h-7 px-2.5 rounded-full bg-card border border-border font-body text-[12px] text-on-canvas inline-flex items-center gap-1.5"
                    >
                      <span>{term}</span>
                      <button
                        type="button"
                        aria-label={`Remove ${term}`}
                        onClick={() => {
                          const next = activeTerms.filter((item) => item !== term);
                          setParsedDraft((prev) => setNested(prev, [activeListKey], next));
                          markDirty();
                        }}
                        className="text-on-surface-secondary hover:text-on-tier-d leading-none transition-colors"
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
              markDirty();
            }}
            className="w-full p-md rounded-md bg-card border border-border-subtle font-mono text-mono-xs text-on-canvas focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/35 transition-colors"
          />
        </div>
      )}

      <footer className="h-[52px] shrink-0 px-lg bg-surface border-t border-border-subtle flex items-center justify-between">
        <span className="font-mono text-mono-xs text-on-surface-secondary">{saveFeedback}</span>
        <div className="flex items-center gap-sm">
          <button
            type="button"
            disabled={saving}
            onClick={() => loadYaml()}
            className="ui-btn-secondary"
          >
            Reset
          </button>
          <button
            type="button"
            disabled={saving || !doc}
            onClick={handleSaveYaml}
            className="ui-btn-primary"
          >
            {saving ? 'Saving...' : 'Save Changes'}
          </button>
        </div>
      </footer>
    </div>
  );
}
