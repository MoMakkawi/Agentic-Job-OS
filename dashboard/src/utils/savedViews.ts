import { api, ApiClientError } from '../api/client';
import {
  DEFAULT_SORTS,
  type OverviewFilterState,
  PAGE_SIZE_OPTIONS,
  SORT_FIELD_LABELS,
} from '../components/overview/constants';
import type { SortSpec } from '../types/api';

export interface SavedPreference {
  id: string;
  name: string;
  search: string;
  filters: Omit<OverviewFilterState, 'search' | 'sorts' | 'page' | 'pageSize'>;
  sorts: SortSpec[];
  pageSize: number;
  isDefault?: boolean;
  createdAt: string;
  updatedAt: string;
}

export type SavedView = SavedPreference;

const STORAGE_KEY = 'jobos_saved_views_v1';
let remoteSyncAvailable: boolean | null = null;

function makeViewId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `pref-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function toStringArray(raw: unknown): string[] {
  return Array.isArray(raw) ? raw.map((v) => String(v)).filter(Boolean) : [];
}

function normalizeSorts(raw: unknown): SortSpec[] {
  if (!Array.isArray(raw) || raw.length === 0) {
    return DEFAULT_SORTS.map((s) => ({ ...s }));
  }
  const result: SortSpec[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as { field?: unknown; dir?: unknown };
    const field = typeof obj.field === 'string' ? obj.field.trim() : '';
    if (!field || !(field in SORT_FIELD_LABELS) || seen.has(field)) continue;
    seen.add(field);
    result.push({
      field,
      dir: obj.dir === 'asc' ? 'asc' : 'desc',
    });
  }
  return result.length > 0 ? result : DEFAULT_SORTS.map((s) => ({ ...s }));
}

function normalizePageSize(raw: unknown): number {
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (Number.isFinite(n) && n > 0 && PAGE_SIZE_OPTIONS.includes(Math.floor(n))) {
    return Math.floor(n);
  }
  return 0; // sentinel: caller falls back to current pageSize
}

export function normalizeSavedPreference(raw: unknown): SavedPreference | null {
  if (!raw || typeof raw !== 'object') return null;
  const obj = raw as Record<string, unknown>;
  const name = typeof obj.name === 'string' ? obj.name.trim() : '';
  if (!name) return null;

  const rawFilters =
    obj.filters && typeof obj.filters === 'object'
      ? (obj.filters as Record<string, unknown>)
      : {};
  const now = new Date().toISOString();

  return {
    id: typeof obj.id === 'string' && obj.id.trim() ? obj.id : makeViewId(),
    name,
    search: typeof obj.search === 'string' ? obj.search : '',
    filters: {
      idFilter: typeof rawFilters.idFilter === 'string' ? rawFilters.idFilter : '',
      minScore: typeof rawFilters.minScore === 'string' ? rawFilters.minScore : '',
      maxScore: typeof rawFilters.maxScore === 'string' ? rawFilters.maxScore : '',
      tiers: toStringArray(rawFilters.tiers),
      titleFilter: typeof rawFilters.titleFilter === 'string' ? rawFilters.titleFilter : '',
      companyFilter: typeof rawFilters.companyFilter === 'string' ? rawFilters.companyFilter : '',
      efforts: toStringArray(rawFilters.efforts),
      locationFilter: typeof rawFilters.locationFilter === 'string' ? rawFilters.locationFilter : '',
      workModes: toStringArray(rawFilters.workModes),
      contracts: toStringArray(rawFilters.contracts),
      languages: toStringArray(rawFilters.languages),
      sources: toStringArray(rawFilters.sources),
      newScrapeOnly: Boolean(rawFilters.newScrapeOnly),
      maxAgeDays: typeof rawFilters.maxAgeDays === 'string' ? rawFilters.maxAgeDays : '',
      letterFilters: toStringArray(rawFilters.letterFilters),
      statuses: toStringArray(rawFilters.statuses),
    },
    sorts: normalizeSorts(obj.sorts),
    pageSize: normalizePageSize(obj.pageSize),
    isDefault: Boolean(obj.isDefault),
    createdAt: typeof obj.createdAt === 'string' ? obj.createdAt : now,
    updatedAt: typeof obj.updatedAt === 'string' ? obj.updatedAt : now,
  };
}

export function loadSavedViewsLocal(): SavedPreference[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .map((item) => normalizeSavedPreference(item))
      .filter((item): item is SavedPreference => item !== null);
  } catch {
    return [];
  }
}

export function persistSavedViewsLocal(views: SavedPreference[]): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(views));
  } catch {
    // ignore quota errors
  }
}

export async function syncSavedViewsFromServer(): Promise<SavedPreference[] | null> {
  if (remoteSyncAvailable === false) return null;
  try {
    const res = await api.listSavedViews();
    remoteSyncAvailable = true;
    if (Array.isArray(res?.items) && res.items.length > 0) {
      const items = res.items
        .map((item) => normalizeSavedPreference(item))
        .filter((item): item is SavedPreference => item !== null);
      if (items.length > 0) {
        persistSavedViewsLocal(items);
        return items;
      }
    }
    return null;
  } catch (err) {
    if (err instanceof ApiClientError && (err.status === 404 || err.status === 405)) {
      remoteSyncAvailable = false;
    }
    return null;
  }
}

export async function pushSavedViewsToServer(views: SavedPreference[]): Promise<void> {
  if (remoteSyncAvailable !== true) return;
  try {
    await api.saveSavedViews(views);
  } catch (err) {
    if (err instanceof ApiClientError && (err.status === 404 || err.status === 405)) {
      remoteSyncAvailable = false;
    }
  }
}

export function createSavedView(name: string, state: OverviewFilterState): SavedPreference {
  const now = new Date().toISOString();
  return {
    id: makeViewId(),
    name: name.trim(),
    search: state.search,
    filters: {
      idFilter: state.idFilter,
      minScore: state.minScore,
      maxScore: state.maxScore,
      tiers: [...state.tiers],
      titleFilter: state.titleFilter,
      companyFilter: state.companyFilter,
      efforts: [...state.efforts],
      locationFilter: state.locationFilter,
      workModes: [...state.workModes],
      contracts: [...state.contracts],
      languages: [...state.languages],
      sources: [...state.sources],
      newScrapeOnly: state.newScrapeOnly,
      maxAgeDays: state.maxAgeDays,
      letterFilters: [...state.letterFilters],
      statuses: [...state.statuses],
    },
    sorts: state.sorts.map((s) => ({ ...s })),
    pageSize: state.pageSize,
    isDefault: false,
    createdAt: now,
    updatedAt: now,
  };
}

export function overwriteSavedView(view: SavedPreference, state: OverviewFilterState): SavedPreference {
  return {
    ...view,
    search: state.search,
    filters: {
      idFilter: state.idFilter,
      minScore: state.minScore,
      maxScore: state.maxScore,
      tiers: [...state.tiers],
      titleFilter: state.titleFilter,
      companyFilter: state.companyFilter,
      efforts: [...state.efforts],
      locationFilter: state.locationFilter,
      workModes: [...state.workModes],
      contracts: [...state.contracts],
      languages: [...state.languages],
      sources: [...state.sources],
      newScrapeOnly: state.newScrapeOnly,
      maxAgeDays: state.maxAgeDays,
      letterFilters: [...state.letterFilters],
      statuses: [...state.statuses],
    },
    sorts: state.sorts.map((s) => ({ ...s })),
    pageSize: state.pageSize,
    updatedAt: new Date().toISOString(),
  };
}

export function savedViewToState(
  view: SavedPreference,
  fallbackPageSize = 50,
): OverviewFilterState {
  const safePageSize =
    typeof view.pageSize === 'number' && view.pageSize > 0 ? view.pageSize : fallbackPageSize;
  return {
    search: view.search || '',
    idFilter: view.filters?.idFilter || '',
    minScore: view.filters?.minScore || '',
    maxScore: view.filters?.maxScore || '',
    tiers: toStringArray(view.filters?.tiers),
    titleFilter: view.filters?.titleFilter || '',
    companyFilter: view.filters?.companyFilter || '',
    efforts: toStringArray(view.filters?.efforts),
    locationFilter: view.filters?.locationFilter || '',
    workModes: toStringArray(view.filters?.workModes),
    contracts: toStringArray(view.filters?.contracts),
    languages: toStringArray(view.filters?.languages),
    sources: toStringArray(view.filters?.sources),
    newScrapeOnly: Boolean(view.filters?.newScrapeOnly),
    maxAgeDays: view.filters?.maxAgeDays || '',
    letterFilters: toStringArray(view.filters?.letterFilters),
    statuses: toStringArray(view.filters?.statuses),
    sorts: normalizeSorts(view.sorts),
    page: 1,
    pageSize: safePageSize,
  };
}

export function countActivePreferenceFilters(view: SavedPreference): number {
  let count = view.search?.trim() ? 1 : 0;
  const f = view.filters;
  if (!f) return count;
  if (f.idFilter?.trim()) count += 1;
  if (f.minScore?.trim() || f.maxScore?.trim()) count += 1;
  if (f.tiers?.length) count += 1;
  if (f.titleFilter?.trim()) count += 1;
  if (f.companyFilter?.trim()) count += 1;
  if (f.efforts?.length) count += 1;
  if (f.locationFilter?.trim()) count += 1;
  if (f.workModes?.length) count += 1;
  if (f.contracts?.length) count += 1;
  if (f.languages?.length) count += 1;
  if (f.sources?.length) count += 1;
  if (f.newScrapeOnly) count += 1;
  if (f.maxAgeDays?.trim()) count += 1;
  if (f.letterFilters?.length) count += 1;
  if (f.statuses?.length) count += 1;
  return count;
}
