export const ACTIVE_EXEC_STATUSES = new Set(['queued', 'running', 'cancel_requested']);

export const SOURCE_OPTIONS = [
  { value: 'welcometothejungle', label: 'WTTJ' },
  { value: 'ats_boards', label: 'ATS Boards' },
  { value: 'hellowork', label: 'HelloWork' },
  { value: 'glassdoor', label: 'Glassdoor' },
  { value: 'jobteaser', label: 'JobTeaser' },
  { value: 'stationf', label: 'Station F' },
  { value: 'startupmap', label: 'StartupMap' },
  { value: 'companies', label: 'Direct Sites' },
];

export const SOURCE_LABELS: Record<string, string> = Object.fromEntries(
  SOURCE_OPTIONS.map((o) => [o.value, o.label]),
);

export const TIER_OPTIONS = [
  { value: 'A', label: 'Tier A — Top match' },
  { value: 'B', label: 'Tier B — Strong fit' },
  { value: 'C', label: 'Tier C — Moderate' },
  { value: 'D', label: 'Tier D — Low match' },
];

export const EFFORT_OPTIONS = [
  { value: 'easy', label: 'Easy Apply' },
  { value: 'standard', label: 'Standard' },
];

export const WORK_MODE_OPTIONS = [
  { value: 'hybrid', label: 'Hybrid' },
  { value: 'onsite', label: 'Onsite' },
  { value: 'remote', label: 'Remote' },
];

export const CONTRACT_OPTIONS = [
  { value: 'CDI', label: 'CDI' },
  { value: 'CDD', label: 'CDD' },
  { value: 'Stage', label: 'Stage' },
  { value: 'Alternance', label: 'Alternance' },
  { value: 'Freelance', label: 'Freelance' },
];

export const LANG_OPTIONS = [
  { value: 'fr', label: 'French (FR)' },
  { value: 'en', label: 'English (EN)' },
  { value: 'ar', label: 'Arabic (AR)' },
];

export const AGE_PRESETS = [
  { value: '', label: 'Any time' },
  { value: '1', label: 'Today (≤ 1d)' },
  { value: '3', label: 'Last 3 days' },
  { value: '7', label: 'Last 7 days' },
  { value: '14', label: 'Last 14 days' },
  { value: '30', label: 'Last 30 days' },
];

export const LETTER_OPTIONS = [
  { value: 'yes', label: 'Generated' },
  { value: 'no', label: 'Not generated' },
];

export const STATUS_OPTIONS = [
  { value: 'SHORTLISTED', label: 'Shortlisted' },
  { value: 'DRAFTED', label: 'Drafted' },
  { value: 'APPLIED', label: 'Applied' },
  { value: 'SCORED', label: 'Scored' },
  { value: 'CLEANED', label: 'Cleaned' },
  { value: 'NEW', label: 'New' },
  { value: 'FILTERED_OUT', label: 'Filtered Out' },
  { value: 'REJECTED', label: 'Rejected' },
];

export const SCORE_PRESETS = [
  { label: '≥65', min: '65', max: '' },
  { label: '≥60', min: '60', max: '' },
  { label: '≥50', min: '50', max: '' },
];

export const PAGE_SIZE_OPTIONS = [25, 50, 100];

import type { SortSpec } from '../../types/api';

export const MAX_SORT_COLUMNS = 5;

export const DEFAULT_SORTS: SortSpec[] = [
  { field: 'tier', dir: 'asc' },
  { field: 'posted_date', dir: 'desc' },
];

export function isDefaultSorts(sorts: SortSpec[]): boolean {
  if (sorts.length !== DEFAULT_SORTS.length) return false;
  return DEFAULT_SORTS.every(
    (def, idx) => sorts[idx]?.field === def.field && sorts[idx]?.dir === def.dir,
  );
}

export const SORT_FIELD_LABELS: Record<string, string> = {
  id: 'ID',
  match_score: 'Match',
  tier: 'Tier',
  title: 'Role',
  company: 'Company',
  easy_apply: 'Effort',
  location: 'Location',
  contract_type: 'Contract',
  language: 'Lang',
  source: 'Source',
  posted_date: 'Age',
  has_letter: 'Letter',
  status: 'Status',
};

export interface OverviewFilterState {
  search: string;
  idFilter: string;
  minScore: string;
  maxScore: string;
  tiers: string[];
  titleFilter: string;
  companyFilter: string;
  efforts: string[];
  locationFilter: string;
  workModes: string[];
  contracts: string[];
  languages: string[];
  sources: string[];
  newScrapeOnly: boolean;
  maxAgeDays: string;
  letterFilters: string[];
  statuses: string[];
  sorts: SortSpec[];
  page: number;
  pageSize: number;
}

export function serializeSorts(sorts: SortSpec[]): string {
  return sorts.map((s) => `${s.field}:${s.dir}`).join(',');
}

export function parseSortsParam(
  sortParam: string | null,
  legacySortBy?: string | null,
  legacySortOrder?: string | null,
): SortSpec[] {
  const result: SortSpec[] = [];
  const seen = new Set<string>();
  const aliases: Record<string, string> = {
    score: 'match_score',
    match: 'match_score',
    contract: 'contract_type',
    lang: 'language',
    effort: 'easy_apply',
    letter: 'has_letter',
    age: 'posted_date',
  };

  if (sortParam && sortParam.trim()) {
    for (const token of sortParam.split(',')) {
      const clean = token.trim();
      if (!clean) continue;
      const [rawField, rawDir] = clean.includes(':') ? clean.split(':', 2) : [clean, 'desc'];
      const fieldKey = aliases[rawField.trim().toLowerCase()] || rawField.trim().toLowerCase();
      if (!(fieldKey in SORT_FIELD_LABELS) || seen.has(fieldKey)) continue;
      seen.add(fieldKey);
      result.push({
        field: fieldKey,
        dir: rawDir?.trim().toLowerCase() === 'asc' ? 'asc' : 'desc',
      });
      if (result.length >= MAX_SORT_COLUMNS) break;
    }
  }

  if (result.length === 0) {
    if (legacySortBy && legacySortBy.trim()) {
      const rawField = legacySortBy.trim().toLowerCase();
      const field = aliases[rawField] || (rawField in SORT_FIELD_LABELS ? rawField : 'tier');
      const dir: 'asc' | 'desc' = legacySortOrder?.trim().toLowerCase() === 'asc' ? 'asc' : 'desc';
      return [{ field, dir }];
    }
    return DEFAULT_SORTS.map((s) => ({ ...s }));
  }

  return result;
}

export function buildJobQueryParams(
  filters: OverviewFilterState,
  overrides: { tier?: string; limit?: number; offset?: number; skip_existing_letter?: boolean } = {},
): Record<string, string | number | boolean | undefined> {
  const params: Record<string, string | number | boolean | undefined> = {};
  const sortStr = serializeSorts(filters.sorts);
  if (sortStr) params.sort = sortStr;
  if (filters.sorts[0]) {
    params.sort_by = filters.sorts[0].field;
    params.sort_order = filters.sorts[0].dir;
  }

  if (filters.search.trim()) params.q = filters.search.trim();
  if (filters.idFilter.trim()) params.id_filter = filters.idFilter.trim();
  if (filters.minScore.trim() !== '' && !Number.isNaN(Number(filters.minScore))) {
    params.min_score = Math.max(0, Math.min(100, Math.round(Number(filters.minScore))));
  }
  if (filters.maxScore.trim() !== '' && !Number.isNaN(Number(filters.maxScore))) {
    params.max_score = Math.max(0, Math.min(100, Math.round(Number(filters.maxScore))));
  }

  if (overrides.tier !== undefined) {
    if (overrides.tier) params.tier = overrides.tier;
  } else if (filters.tiers.length > 0) {
    params.tier = filters.tiers.join(',');
  }

  if (filters.titleFilter.trim()) params.title = filters.titleFilter.trim();
  if (filters.companyFilter.trim()) params.company = filters.companyFilter.trim();
  if (filters.efforts.length === 1) {
    params.easy_apply = filters.efforts[0] === 'easy';
  }
  if (filters.locationFilter.trim()) params.location = filters.locationFilter.trim();
  if (filters.workModes.length > 0) params.work_mode = filters.workModes.join(',');
  if (filters.contracts.length > 0) params.contract_type = filters.contracts.join(',');
  if (filters.languages.length > 0) params.language = filters.languages.join(',');
  if (filters.sources.length > 0) params.source = filters.sources.join(',');
  if (filters.newScrapeOnly) params.new_scrape = true;
  if (filters.maxAgeDays.trim() !== '' && !Number.isNaN(Number(filters.maxAgeDays))) {
    params.max_age_days = Math.max(0, Math.round(Number(filters.maxAgeDays)));
  }
  if (filters.letterFilters.length === 1) {
    params.has_letter = filters.letterFilters[0] === 'yes';
  }
  if (filters.statuses.length > 0) params.status = filters.statuses.join(',');
  if (overrides.skip_existing_letter !== undefined) {
    params.skip_existing_letter = overrides.skip_existing_letter;
  }
  if (overrides.limit !== undefined) params.limit = overrides.limit;
  if (overrides.offset !== undefined) params.offset = overrides.offset;

  return params;
}
