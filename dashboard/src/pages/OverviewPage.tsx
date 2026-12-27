import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import {
  ExcelCheckboxFilter,
  ExcelColumnHeader,
  ExcelPresetFilter,
  ExcelRangeFilter,
  ExcelTextFilter,
} from '../components/ExcelColumnHeader';
import PipelineStatusBanner from '../components/PipelineStatusBanner';
import { usePolling } from '../hooks/usePolling';
import type { ExecutionRecord, JobSummary, JobSummaryStats } from '../types/api';

const ACTIVE_EXEC_STATUSES = new Set(['queued', 'running', 'cancel_requested']);

const SOURCE_OPTIONS = [
  { value: 'welcometothejungle', label: 'WTTJ' },
  { value: 'ats_boards', label: 'ATS Boards' },
  { value: 'hellowork', label: 'HelloWork' },
  { value: 'glassdoor', label: 'Glassdoor' },
  { value: 'jobteaser', label: 'JobTeaser' },
  { value: 'stationf', label: 'Station F' },
  { value: 'startupmap', label: 'StartupMap' },
  { value: 'companies', label: 'Direct Sites' },
];

const SOURCE_LABELS: Record<string, string> = Object.fromEntries(
  SOURCE_OPTIONS.map((o) => [o.value, o.label]),
);

const TIER_OPTIONS = [
  { value: 'A', label: 'Tier A — Top match' },
  { value: 'B', label: 'Tier B — Strong fit' },
  { value: 'C', label: 'Tier C — Moderate' },
  { value: 'D', label: 'Tier D — Low match' },
];

const EFFORT_OPTIONS = [
  { value: 'easy', label: 'Easy Apply' },
  { value: 'standard', label: 'Standard' },
];

const WORK_MODE_OPTIONS = [
  { value: 'hybrid', label: 'Hybrid' },
  { value: 'onsite', label: 'Onsite' },
  { value: 'remote', label: 'Remote' },
];

const CONTRACT_OPTIONS = [
  { value: 'CDI', label: 'CDI' },
  { value: 'CDD', label: 'CDD' },
  { value: 'Stage', label: 'Stage' },
  { value: 'Alternance', label: 'Alternance' },
  { value: 'Freelance', label: 'Freelance' },
];

const LANG_OPTIONS = [
  { value: 'fr', label: 'French (FR)' },
  { value: 'en', label: 'English (EN)' },
  { value: 'ar', label: 'Arabic (AR)' },
];

const AGE_PRESETS = [
  { value: '', label: 'Any time' },
  { value: '1', label: 'Today (≤ 1d)' },
  { value: '3', label: 'Last 3 days' },
  { value: '7', label: 'Last 7 days' },
  { value: '14', label: 'Last 14 days' },
  { value: '30', label: 'Last 30 days' },
];

const LETTER_OPTIONS = [
  { value: 'yes', label: 'Generated' },
  { value: 'no', label: 'Not generated' },
];

const STATUS_OPTIONS = [
  { value: 'SHORTLISTED', label: 'Shortlisted' },
  { value: 'DRAFTED', label: 'Drafted' },
  { value: 'APPLIED', label: 'Applied' },
  { value: 'SCORED', label: 'Scored' },
  { value: 'CLEANED', label: 'Cleaned' },
  { value: 'NEW', label: 'New' },
  { value: 'FILTERED_OUT', label: 'Filtered Out' },
  { value: 'REJECTED', label: 'Rejected' },
];

const SCORE_PRESETS = [
  { label: '≥65', min: '65', max: '' },
  { label: '≥60', min: '60', max: '' },
  { label: '≥50', min: '50', max: '' },
];

function formatSourceShort(src: string): string {
  const low = (src || '').toLowerCase();
  if (low === 'welcometothejungle') return 'WTTJ';
  if (low === 'hellowork') return 'HelloWork';
  if (low === 'glassdoor') return 'Glassdoor';
  if (low === 'jobteaser') return 'JobTeaser';
  if (low === 'stationf') return 'Station F';
  if (low === 'startupmap') return 'StartupMap';
  if (low.startsWith('ats:')) return 'ATS';
  if (low.startsWith('company:')) return low.slice(8);
  return src || '—';
}

function formatAgeDays(dateStr: string): string {
  if (!dateStr) return '—';
  const dt = new Date(dateStr);
  if (Number.isNaN(dt.getTime())) return '—';
  const diffDays = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 86_400_000));
  return `${diffDays}d`;
}

function formatClock(iso: string | null): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(11, 16) || '—';
  return dt.toTimeString().slice(0, 5);
}

function cleanCity(loc: string): string {
  if (!loc) return 'France';
  return loc.split(',')[0].trim() || loc;
}

function formatWorkMode(wm: string | null): string {
  if (!wm) return '';
  const low = wm.toLowerCase();
  if (low === 'hybrid') return 'Hybrid';
  if (low === 'onsite' || low === 'on_site' || low === 'on-site') return 'Onsite';
  if (low === 'remote') return 'Remote';
  return wm;
}

function isEasyApply(val: string): boolean {
  return ['yes', 'true', '1'].includes((val || '').toLowerCase());
}

function sameStringSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((v) => setB.has(v));
}

function buildPageNumbers(current: number, totalPages: number): Array<number | 'ellipsis-left' | 'ellipsis-right'> {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const items: Array<number | 'ellipsis-left' | 'ellipsis-right'> = [1];
  const start = Math.max(2, current - 1);
  const end = Math.min(totalPages - 1, current + 1);
  if (start > 2) items.push('ellipsis-left');
  for (let p = start; p <= end; p += 1) {
    items.push(p);
  }
  if (end < totalPages - 1) items.push('ellipsis-right');
  items.push(totalPages);
  return items;
}

const PAGE_SIZE_OPTIONS = [25, 50, 100];
const OVERVIEW_HANDOFF_KEY = 'jobos_overview_handoff_v1';

interface OverviewHandoffState {
  ts: number;
  page: number;
  pageSize: number;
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
  sortBy: string;
  sortOrder: 'asc' | 'desc';
  scrollTop: number;
  scrollLeft: number;
  summary: JobSummaryStats | null;
  jobs: JobSummary[];
  total: number;
  activeExecution: ExecutionRecord | null;
  recentExecution: ExecutionRecord | null;
  dismissedExecId: string | null;
}

let cachedHandoff: OverviewHandoffState | null = null;
let handoffConsumed = false;

function readOverviewHandoffOnce(): OverviewHandoffState | null {
  if (handoffConsumed) return cachedHandoff;
  handoffConsumed = true;
  try {
    const raw = window.localStorage.getItem(OVERVIEW_HANDOFF_KEY);
    if (!raw) return null;
    window.localStorage.removeItem(OVERVIEW_HANDOFF_KEY);
    const parsed = JSON.parse(raw) as OverviewHandoffState;
    if (!parsed || typeof parsed.ts !== 'number' || Date.now() - parsed.ts >= 15_000) {
      return null;
    }
    cachedHandoff = parsed;
    return parsed;
  } catch {
    return null;
  }
}

export default function OverviewPage() {
  const navigate = useNavigate();
  const initialHandoff = useRef<OverviewHandoffState | null>(readOverviewHandoffOnce()).current;
  const pendingScrollRef = useRef<{ top: number; left: number } | null>(
    initialHandoff
      ? { top: initialHandoff.scrollTop ?? 0, left: initialHandoff.scrollLeft ?? 0 }
      : null,
  );
  const [summary, setSummary] = useState<JobSummaryStats | null>(initialHandoff?.summary ?? null);
  const [jobs, setJobs] = useState<JobSummary[]>(initialHandoff?.jobs ?? []);
  const [total, setTotal] = useState(initialHandoff?.total ?? 0);
  const [page, setPage] = useState(initialHandoff?.page ?? 1);
  const [pageSize, setPageSize] = useState(initialHandoff?.pageSize ?? 50);
  const [activeExecution, setActiveExecution] = useState<ExecutionRecord | null>(
    initialHandoff?.activeExecution ?? null,
  );
  const [recentExecution, setRecentExecution] = useState<ExecutionRecord | null>(
    initialHandoff?.recentExecution ?? null,
  );
  const [dismissedExecId, setDismissedExecId] = useState<string | null>(
    initialHandoff?.dismissedExecId ?? null,
  );
  const [stopping, setStopping] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [generatingIds, setGeneratingIds] = useState<Record<number, boolean>>({});
  const mountedRef = useRef(true);
  const prevActiveIdRef = useRef<string | null>(
    initialHandoff?.activeExecution?.execution_id ?? null,
  );
  const prevSummarySigRef = useRef<string | null>(
    initialHandoff?.summary
      ? `${initialHandoff.summary.total_active}|${initialHandoff.summary.new_scrape_count}|${initialHandoff.summary.high_match_count}|${initialHandoff.summary.drafted_count}|${initialHandoff.summary.applied_count}`
      : null,
  );
  const fetchSeqRef = useRef(0);
  const tableContainerRef = useRef<HTMLDivElement | null>(null);
  const fetchJobsRef = useRef<() => void>(() => {});

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Global & Excel-style per-column filters
  const [search, setSearch] = useState(initialHandoff?.search ?? '');
  const [idFilter, setIdFilter] = useState(initialHandoff?.idFilter ?? '');
  const [minScore, setMinScore] = useState(initialHandoff?.minScore ?? '');
  const [maxScore, setMaxScore] = useState(initialHandoff?.maxScore ?? '');
  const [tiers, setTiers] = useState<string[]>(initialHandoff?.tiers ?? []);
  const [titleFilter, setTitleFilter] = useState(initialHandoff?.titleFilter ?? '');
  const [companyFilter, setCompanyFilter] = useState(initialHandoff?.companyFilter ?? '');
  const [efforts, setEfforts] = useState<string[]>(initialHandoff?.efforts ?? []);
  const [locationFilter, setLocationFilter] = useState(initialHandoff?.locationFilter ?? '');
  const [workModes, setWorkModes] = useState<string[]>(initialHandoff?.workModes ?? []);
  const [contracts, setContracts] = useState<string[]>(initialHandoff?.contracts ?? []);
  const [languages, setLanguages] = useState<string[]>(initialHandoff?.languages ?? []);
  const [sources, setSources] = useState<string[]>(initialHandoff?.sources ?? []);
  const [newScrapeOnly, setNewScrapeOnly] = useState(initialHandoff?.newScrapeOnly ?? false);
  const [maxAgeDays, setMaxAgeDays] = useState(initialHandoff?.maxAgeDays ?? '');
  const [letterFilters, setLetterFilters] = useState<string[]>(initialHandoff?.letterFilters ?? []);
  const [statuses, setStatuses] = useState<string[]>(initialHandoff?.statuses ?? []);

  const [sortBy, setSortBy] = useState(initialHandoff?.sortBy ?? 'match_score');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>(initialHandoff?.sortOrder ?? 'desc');

  useLayoutEffect(() => {
    if (pendingScrollRef.current && jobs.length > 0 && tableContainerRef.current) {
      const target = pendingScrollRef.current;
      pendingScrollRef.current = null;
      cachedHandoff = null;
      tableContainerRef.current.scrollTop = target.top;
      tableContainerRef.current.scrollLeft = target.left;
    }
  }, [jobs]);

  const fetchSummaryAndRuns = useCallback(async () => {
    try {
      const [s, execs] = await Promise.all([
        api.getJobsSummary(),
        api.listExecutions({ limit: 5 }),
      ]);
      if (!mountedRef.current) return;
      setSummary(s);
      const summarySig = `${s.total_active}|${s.new_scrape_count}|${s.high_match_count}|${s.drafted_count}|${s.applied_count}`;
      const summaryChanged = prevSummarySigRef.current !== null && prevSummarySigRef.current !== summarySig;
      prevSummarySigRef.current = summarySig;

      const items = execs.items || [];
      const active = items.find((e) => ACTIVE_EXEC_STATUSES.has(e.status)) ?? null;
      const prevActiveId = prevActiveIdRef.current;

      if (active) {
        prevActiveIdRef.current = active.execution_id;
        setActiveExecution(active);
        setRecentExecution(null);
        if (summaryChanged) {
          fetchJobsRef.current();
        }
      } else {
        setActiveExecution(null);
        setStopping(false);
        if (prevActiveId) {
          const justFinished = items.find((e) => e.execution_id === prevActiveId) ?? items[0] ?? null;
          prevActiveIdRef.current = null;
          if (justFinished) {
            setRecentExecution(justFinished);
            setDismissedExecId(null);
          }
          fetchJobsRef.current();
        } else if (summaryChanged) {
          fetchJobsRef.current();
        }
      }
    } catch {
      // handled gracefully by shell
    }
  }, []);

  const filterKey = JSON.stringify([
    search,
    idFilter,
    minScore,
    maxScore,
    tiers,
    titleFilter,
    companyFilter,
    efforts,
    locationFilter,
    workModes,
    contracts,
    languages,
    sources,
    newScrapeOnly,
    maxAgeDays,
    letterFilters,
    statuses,
    sortBy,
    sortOrder,
    pageSize,
  ]);
  const prevFilterKeyRef = useRef(filterKey);
  const filtersChangedThisRender = prevFilterKeyRef.current !== filterKey;
  const effectivePage = filtersChangedThisRender ? 1 : page;

  useEffect(() => {
    if (prevFilterKeyRef.current !== filterKey) {
      prevFilterKeyRef.current = filterKey;
      if (page !== 1) {
        setPage(1);
      }
    }
  }, [filterKey, page]);

  const fetchJobs = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    try {
      const params: Record<string, string | number | boolean | undefined> = {
        sort_by: sortBy,
        sort_order: sortOrder,
        limit: pageSize,
        offset: (effectivePage - 1) * pageSize,
      };
      if (search.trim()) params.q = search.trim();
      if (idFilter.trim()) params.id_filter = idFilter.trim();
      if (minScore.trim() !== '' && !Number.isNaN(Number(minScore))) {
        params.min_score = Math.max(0, Math.min(100, Math.round(Number(minScore))));
      }
      if (maxScore.trim() !== '' && !Number.isNaN(Number(maxScore))) {
        params.max_score = Math.max(0, Math.min(100, Math.round(Number(maxScore))));
      }
      if (tiers.length > 0) params.tier = tiers.join(',');
      if (titleFilter.trim()) params.title = titleFilter.trim();
      if (companyFilter.trim()) params.company = companyFilter.trim();
      if (efforts.length === 1) {
        params.easy_apply = efforts[0] === 'easy';
      }
      if (locationFilter.trim()) params.location = locationFilter.trim();
      if (workModes.length > 0) params.work_mode = workModes.join(',');
      if (contracts.length > 0) params.contract_type = contracts.join(',');
      if (languages.length > 0) params.language = languages.join(',');
      if (sources.length > 0) params.source = sources.join(',');
      if (newScrapeOnly) params.new_scrape = true;
      if (maxAgeDays.trim() !== '' && !Number.isNaN(Number(maxAgeDays))) {
        params.max_age_days = Math.max(0, Math.round(Number(maxAgeDays)));
      }
      if (letterFilters.length === 1) {
        params.has_letter = letterFilters[0] === 'yes';
      }
      if (statuses.length > 0) params.status = statuses.join(',');

      const res = await api.listJobs(params);
      if (!mountedRef.current || seq !== fetchSeqRef.current) return;
      setJobs(res.items || []);
      setTotal(res.pagination.total);
    } catch {
      // ignore transient errors
    }
  }, [
    search,
    idFilter,
    minScore,
    maxScore,
    tiers,
    titleFilter,
    companyFilter,
    efforts,
    locationFilter,
    workModes,
    contracts,
    languages,
    sources,
    newScrapeOnly,
    maxAgeDays,
    letterFilters,
    statuses,
    sortBy,
    sortOrder,
    pageSize,
    effectivePage,
  ]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  useEffect(() => {
    if (total > 0 && page > totalPages) {
      setPage(totalPages);
    }
  }, [total, page, totalPages]);

  const goToPage = (nextPage: number) => {
    const clamped = Math.max(1, Math.min(totalPages, nextPage));
    if (clamped === page) return;
    setPage(clamped);
    tableContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handlePageSizeChange = (nextSize: number) => {
    setPageSize(nextSize);
    setPage(1);
    tableContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  useEffect(() => {
    fetchJobsRef.current = fetchJobs;
  }, [fetchJobs]);

  useEffect(() => {
    fetchSummaryAndRuns();
  }, [fetchSummaryAndRuns]);

  const hasTypedFilter = Boolean(
    search || idFilter || titleFilter || companyFilter || locationFilter || minScore || maxScore,
  );
  useEffect(() => {
    const id = window.setTimeout(fetchJobs, hasTypedFilter ? 180 : 0);
    return () => window.clearTimeout(id);
  }, [fetchJobs, hasTypedFilter]);

  usePolling(fetchSummaryAndRuns, activeExecution ? 1500 : 5000, true);
  usePolling(fetchJobs, 2500, Boolean(activeExecution));

  const handleSort = (col: string, dir: 'asc' | 'desc') => {
    setSortBy(col);
    setSortOrder(dir);
  };

  const colSortDir = (col: string): 'asc' | 'desc' | null => (sortBy === col ? sortOrder : null);

  const handleRunWorkflow = async (wfId: string, label: string) => {
    if (activeExecution) return;
    try {
      setActionMsg(`Queueing ${label}...`);
      const accepted = await api.runWorkflow(wfId, {});
      setDismissedExecId(null);
      setRecentExecution(null);
      if (accepted.execution_id) {
        prevActiveIdRef.current = accepted.execution_id;
      }
      setActionMsg(null);
      await fetchSummaryAndRuns();
    } catch (err) {
      setActionMsg(err instanceof Error ? err.message : `Failed to run ${label}`);
      window.setTimeout(() => setActionMsg(null), 4000);
    }
  };

  const handleStop = async () => {
    try {
      setStopping(true);
      setActionMsg('Sending stop signal...');
      if (activeExecution) {
        await api.cancelExecution(activeExecution.execution_id);
      } else {
        await api.stopAll();
      }
      await fetchSummaryAndRuns();
      window.setTimeout(() => setActionMsg(null), 2500);
    } catch (err) {
      setStopping(false);
      setActionMsg(err instanceof Error ? err.message : 'Stop failed');
    }
  };

  const handleExport = async () => {
    try {
      setActionMsg('Exporting .xlsx...');
      await api.downloadExcel();
      setActionMsg('Export downloaded');
      window.setTimeout(() => setActionMsg(null), 3000);
    } catch (err) {
      setActionMsg(err instanceof Error ? err.message : 'Export failed');
    }
  };

  const handleGenerateLetter = async (job: JobSummary) => {
    if (generatingIds[job.id]) return;
    setGeneratingIds((prev) => ({ ...prev, [job.id]: true }));
    setActionMsg(`Generating letter for ${job.company}...`);
    try {
      const accepted = await api.runAgent('motivation_letter', {
        job_identifier: job.url || String(job.id),
        force: false,
        update_status: true,
      });
      fetchSummaryAndRuns();
      if (!accepted.execution_id) {
        if (mountedRef.current) {
          setActionMsg(`Letter generation queued for ${job.company}`);
          window.setTimeout(() => {
            if (mountedRef.current) setActionMsg(null);
          }, 3000);
        }
        return;
      }

      const start = Date.now();
      while (mountedRef.current && Date.now() - start < 180_000) {
        await new Promise((r) => setTimeout(r, 2000));
        if (!mountedRef.current) return;
        const st = await api.getExecution(accepted.execution_id);
        if (st.status === 'completed') {
          await Promise.all([fetchJobs(), fetchSummaryAndRuns()]);
          if (!mountedRef.current) return;
          const res = st.result as { generated?: number; errors?: string[] } | null;
          if (Number(res?.generated ?? 0) === 0) {
            const firstErr = Array.isArray(res?.errors) && res.errors.length > 0 ? res.errors[0] : null;
            setActionMsg(firstErr || `No letter generated for ${job.company}`);
          } else {
            setActionMsg(`Letter generated for ${job.company}`);
          }
          window.setTimeout(() => {
            if (mountedRef.current) setActionMsg(null);
          }, 4000);
          return;
        }
        if (st.status === 'failed' || st.status === 'cancelled') {
          if (mountedRef.current) {
            setActionMsg(st.error_message || `Letter generation ${st.status} for ${job.company}`);
            window.setTimeout(() => {
              if (mountedRef.current) setActionMsg(null);
            }, 5000);
          }
          return;
        }
      }
    } catch (err) {
      if (mountedRef.current) {
        setActionMsg(err instanceof Error ? err.message : `Failed to generate letter for ${job.company}`);
        window.setTimeout(() => {
          if (mountedRef.current) setActionMsg(null);
        }, 5000);
      }
    } finally {
      if (mountedRef.current) {
        setGeneratingIds((prev) => {
          const next = { ...prev };
          delete next[job.id];
          return next;
        });
      }
    }
  };

  const resetAllFilters = () => {
    setSearch('');
    setIdFilter('');
    setMinScore('');
    setMaxScore('');
    setTiers([]);
    setTitleFilter('');
    setCompanyFilter('');
    setEfforts([]);
    setLocationFilter('');
    setWorkModes([]);
    setContracts([]);
    setLanguages([]);
    setSources([]);
    setNewScrapeOnly(false);
    setMaxAgeDays('');
    setLetterFilters([]);
    setStatuses([]);
  };

  // Source options enriched with live counts from /jobs/summary
  const sourceCountMap = new Map<string, number>();
  for (const item of summary?.sources ?? []) {
    sourceCountMap.set(item.key.toLowerCase(), item.count);
  }
  const sourceOptionsWithCounts = SOURCE_OPTIONS.map((opt) => ({
    ...opt,
    count: sourceCountMap.get(opt.value) ?? 0,
  }));

  // Active filter pills
  const pills: Array<{ key: string; label: string; onRemove: () => void }> = [];
  if (idFilter.trim()) {
    pills.push({ key: 'id', label: `ID: ${idFilter.trim()}`, onRemove: () => setIdFilter('') });
  }
  if (minScore.trim() || maxScore.trim()) {
    const desc =
      minScore.trim() && maxScore.trim()
        ? `${minScore.trim()}–${maxScore.trim()}`
        : minScore.trim()
          ? `≥${minScore.trim()}`
          : `≤${maxScore.trim()}`;
    pills.push({
      key: 'score',
      label: `Match: ${desc}`,
      onRemove: () => {
        setMinScore('');
        setMaxScore('');
      },
    });
  }
  if (tiers.length > 0) {
    pills.push({ key: 'tier', label: `Tier: ${tiers.join(', ')}`, onRemove: () => setTiers([]) });
  }
  if (titleFilter.trim()) {
    pills.push({
      key: 'title',
      label: `Role: "${titleFilter.trim()}"`,
      onRemove: () => setTitleFilter(''),
    });
  }
  if (companyFilter.trim()) {
    pills.push({
      key: 'company',
      label: `Company: "${companyFilter.trim()}"`,
      onRemove: () => setCompanyFilter(''),
    });
  }
  if (efforts.length > 0) {
    const effLabel = efforts.map((e) => (e === 'easy' ? 'Easy Apply' : 'Standard')).join(', ');
    pills.push({ key: 'effort', label: `Effort: ${effLabel}`, onRemove: () => setEfforts([]) });
  }
  if (locationFilter.trim() || workModes.length > 0) {
    const parts: string[] = [];
    if (locationFilter.trim()) parts.push(locationFilter.trim());
    if (workModes.length > 0) {
      parts.push(workModes.map((m) => formatWorkMode(m)).join('/'));
    }
    pills.push({
      key: 'location',
      label: `Location: ${parts.join(' · ')}`,
      onRemove: () => {
        setLocationFilter('');
        setWorkModes([]);
      },
    });
  }
  if (contracts.length > 0) {
    pills.push({
      key: 'contract',
      label: `Contract: ${contracts.join(', ')}`,
      onRemove: () => setContracts([]),
    });
  }
  if (languages.length > 0) {
    pills.push({
      key: 'lang',
      label: `Lang: ${languages.map((l) => l.toUpperCase()).join(', ')}`,
      onRemove: () => setLanguages([]),
    });
  }
  if (sources.length > 0) {
    pills.push({
      key: 'source',
      label: `Source: ${sources.map((s) => SOURCE_LABELS[s] || s).join(', ')}`,
      onRemove: () => setSources([]),
    });
  }
  if (newScrapeOnly) {
    pills.push({
      key: 'new_scrape',
      label: 'New scrape',
      onRemove: () => setNewScrapeOnly(false),
    });
  }
  if (maxAgeDays.trim()) {
    pills.push({
      key: 'age',
      label: `Age: ≤${maxAgeDays.trim()}d`,
      onRemove: () => setMaxAgeDays(''),
    });
  }
  if (letterFilters.length > 0) {
    const lbl = letterFilters.map((v) => (v === 'yes' ? 'Generated' : 'Not generated')).join(', ');
    pills.push({
      key: 'letter',
      label: `Letter: ${lbl}`,
      onRemove: () => setLetterFilters([]),
    });
  }
  if (statuses.length > 0) {
    pills.push({
      key: 'status',
      label: `Status: ${statuses.join(', ')}`,
      onRemove: () => setStatuses([]),
    });
  }

  const openJobBehindOverview = (jobId: number) => {
    const snapshot: OverviewHandoffState = {
      ts: Date.now(),
      page,
      pageSize,
      search,
      idFilter,
      minScore,
      maxScore,
      tiers,
      titleFilter,
      companyFilter,
      efforts,
      locationFilter,
      workModes,
      contracts,
      languages,
      sources,
      newScrapeOnly,
      maxAgeDays,
      letterFilters,
      statuses,
      sortBy,
      sortOrder,
      scrollTop: tableContainerRef.current?.scrollTop ?? 0,
      scrollLeft: tableContainerRef.current?.scrollLeft ?? 0,
      summary,
      jobs,
      total,
      activeExecution,
      recentExecution,
      dismissedExecId,
    };
    try {
      window.localStorage.setItem(OVERVIEW_HANDOFF_KEY, JSON.stringify(snapshot));
    } catch {
      try {
        window.localStorage.setItem(
          OVERVIEW_HANDOFF_KEY,
          JSON.stringify({ ...snapshot, jobs: [] }),
        );
      } catch {
        // ignore storage errors
      }
    }

    const overviewTab = window.open(window.location.href, '_blank');
    if (overviewTab) {
      overviewTab.opener = null;
      navigate(`/jobs/${jobId}`);
    } else {
      try {
        window.localStorage.removeItem(OVERVIEW_HANDOFF_KEY);
      } catch {
        // ignore storage errors
      }
      window.open(`/jobs/${jobId}`, '_blank', 'noopener,noreferrer');
    }
  };

  const handleJobLinkClick = (e: React.MouseEvent<HTMLAnchorElement>, jobId: number) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) {
      return;
    }
    e.preventDefault();
    openJobBehindOverview(jobId);
  };

  const hasAnyFilter = search.trim() !== '' || pills.length > 0;
  const isHighMatchActive = sameStringSet(tiers, ['A', 'B']);
  const isEasyApplyActive = sameStringSet(efforts, ['easy']);
  const isVelocityActive = sameStringSet(statuses, ['DRAFTED', 'APPLIED']);
  const bannerExecution =
    activeExecution ??
    (recentExecution && recentExecution.execution_id !== dismissedExecId ? recentExecution : null);
  const runningSummaryText = activeExecution?.progress
    ? activeExecution.progress.total_stages > 1 && activeExecution.progress.stage_index > 0
      ? `${activeExecution.progress.workflow_label} · Step ${activeExecution.progress.stage_index}/${activeExecution.progress.total_stages}: ${activeExecution.progress.stage_label}`
      : activeExecution.progress.workflow_label
    : activeExecution
      ? `Running: ${activeExecution.target_id}`
      : null;

  return (
    <>
      {/* Top Action Bar */}
      <header className="min-h-[44px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm lg:gap-md shrink-0">
        <div className="flex items-center gap-sm font-mono text-mono-xs tabular-nums min-w-0">
          <span
            className={`w-1.5 h-1.5 rounded-full shrink-0 ${
              activeExecution ? 'bg-warning-solid animate-pulse' : 'bg-success-solid'
            }`}
          />
          {actionMsg ? (
            <span className="text-on-canvas truncate">{actionMsg}</span>
          ) : runningSummaryText ? (
            <span className="text-on-tier-c truncate">{runningSummaryText}</span>
          ) : (
            <>
              <span className="text-on-canvas">
                Last scrape: {formatClock(summary?.last_scrape_at ?? null)}
              </span>
              <span className="text-on-tier-a hidden sm:inline">
                (+{summary?.last_scrape_new ?? 0} new offers vs prev)
              </span>
            </>
          )}
        </div>

        <div className="flex items-center gap-xs sm:gap-sm flex-wrap">
          <button
            id="run-all-btn"
            type="button"
            disabled={Boolean(activeExecution)}
            onClick={() => handleRunWorkflow('refresh_pipeline', 'Full Refresh Pipeline')}
            className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-xs"
          >
            <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 16 16" fill="currentColor">
              <path d="M4 2.5L13 8L4 13.5V2.5Z" />
            </svg>
            <span>{activeExecution?.target_id === 'refresh_pipeline' ? 'Running...' : 'Run All'}</span>
          </button>
          <button
            type="button"
            disabled={Boolean(activeExecution)}
            onClick={() => handleRunWorkflow('scrape', 'Job Discovery (Scrape)')}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center"
          >
            Scrape
          </button>
          <button
            type="button"
            disabled={Boolean(activeExecution)}
            onClick={() => handleRunWorkflow('clean', 'Cleaning Gate')}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center"
          >
            Clean
          </button>
          <button
            type="button"
            disabled={Boolean(activeExecution)}
            onClick={() => handleRunWorkflow('score', 'CV Scoring')}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center"
          >
            Score
          </button>
          <button
            type="button"
            onClick={handleStop}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-tier-d border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
          >
            Stop
          </button>
          <button
            type="button"
            onClick={handleExport}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
          >
            Export .xlsx
          </button>
        </div>
      </header>

      {/* Live Pipeline Progress Banner */}
      {bannerExecution && (
        <PipelineStatusBanner
          execution={bannerExecution}
          onStop={handleStop}
          stopping={stopping}
          onDismiss={
            !activeExecution
              ? () => setDismissedExecId(bannerExecution.execution_id)
              : undefined
          }
        />
      )}

      {/* Clickable KPI Shortcut Cards */}
      <section className="grid grid-cols-2 lg:grid-cols-4 border-b border-border bg-canvas shrink-0">
        <button
          type="button"
          onClick={resetAllFilters}
          className={`text-left px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs border-r border-b lg:border-b-0 border-border hover:bg-surface-hover transition-colors ${
            !hasAnyFilter ? 'ring-1 ring-inset ring-primary/30' : ''
          }`}
          title="Show all active jobs"
        >
          <div className="flex items-center justify-between gap-xs">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
              Total Active Jobs
            </span>
            <span className="px-xs sm:px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-tier-a tabular-nums whitespace-nowrap">
              +{summary?.new_scrape_count ?? 0} new
            </span>
          </div>
          <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
            {summary?.total_active ?? 0}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setTiers((prev) => (sameStringSet(prev, ['A', 'B']) ? [] : ['A', 'B']))}
          className={`text-left px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs border-b lg:border-b-0 lg:border-r border-border hover:bg-surface-hover transition-colors ${
            isHighMatchActive ? 'bg-primary/[0.06] ring-1 ring-inset ring-success-solid/50' : ''
          }`}
          title="Toggle Tier A & B filter"
        >
          <div className="flex items-center justify-between gap-xs">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
              High-Match Priority
            </span>
            <span className="px-xs sm:px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-tier-a tabular-nums whitespace-nowrap">
              Tier A/B
            </span>
          </div>
          <span className="font-headline text-headline-lg text-on-tier-a tabular-nums">
            {summary?.high_match_count ?? 0}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setEfforts((prev) => (sameStringSet(prev, ['easy']) ? [] : ['easy']))}
          className={`text-left px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs border-r border-border hover:bg-surface-hover transition-colors ${
            isEasyApplyActive ? 'bg-primary/[0.06] ring-1 ring-inset ring-success-solid/50' : ''
          }`}
          title="Toggle Easy Apply filter"
        >
          <div className="flex items-center justify-between gap-xs">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
              Easy-to-Apply
            </span>
            <span className="px-xs sm:px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-canvas tabular-nums whitespace-nowrap">
              1-click / ATS
            </span>
          </div>
          <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
            {summary?.easy_apply_count ?? 0}
          </span>
        </button>

        <button
          type="button"
          onClick={() =>
            setStatuses((prev) =>
              sameStringSet(prev, ['DRAFTED', 'APPLIED']) ? [] : ['DRAFTED', 'APPLIED'],
            )
          }
          className={`text-left px-md lg:px-lg py-sm lg:py-md flex flex-col gap-xs hover:bg-surface-hover transition-colors ${
            isVelocityActive ? 'bg-primary/[0.06] ring-1 ring-inset ring-success-solid/50' : ''
          }`}
          title="Toggle Drafted & Applied filter"
        >
          <div className="flex items-center justify-between gap-xs">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
              Pipeline Velocity
            </span>
            <span className="px-xs sm:px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-tier-c tabular-nums whitespace-nowrap">
              {summary?.drafted_count ?? 0} drafted
            </span>
          </div>
          <span className="font-headline text-headline-lg text-on-canvas tabular-nums">
            {(summary?.drafted_count ?? 0) + (summary?.applied_count ?? 0)}
          </span>
        </button>
      </section>

      {/* Slim Global Search & Active Column Filter Pills */}
      <div className="px-md lg:px-lg py-2 bg-surface border-b border-border flex items-center justify-between gap-sm flex-wrap shrink-0">
        <div className="flex items-center gap-sm flex-wrap min-w-0 flex-1">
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
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search across all columns..."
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
              Click any column header to filter or sort
            </span>
          )}
        </div>

        <div className="flex items-center gap-sm shrink-0">
          {activeExecution && (
            <span
              className="px-2 py-0.5 rounded-full border border-warning-solid/40 bg-warning-solid/10 font-mono text-[10.5px] text-on-tier-c inline-flex items-center gap-1.5 whitespace-nowrap"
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

      {/* Excel-Style Filterable Jobs Table */}
      <div ref={tableContainerRef} className="flex-1 min-h-0 overflow-auto">
        <table className="w-full min-w-[1120px] border-collapse text-left">
          <thead className="sticky top-0 bg-surface border-b border-border z-10">
            <tr className="h-9">
              <ExcelColumnHeader
                label="ID"
                widthClass="w-20"
                className="pl-lg pr-sm"
                sortable
                sortDirection={colSortDir('id')}
                onSort={(dir) => handleSort('id', dir)}
                active={Boolean(idFilter.trim())}
                onClear={() => setIdFilter('')}
                menuWidth={210}
              >
                <ExcelTextFilter
                  value={idFilter}
                  onChange={setIdFilter}
                  label="Contains ID"
                  placeholder="e.g. 1234"
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Match"
                className="px-sm"
                sortable
                sortDirection={colSortDir('match_score')}
                onSort={(dir) => handleSort('match_score', dir)}
                active={Boolean(minScore.trim() || maxScore.trim())}
                onClear={() => {
                  setMinScore('');
                  setMaxScore('');
                }}
                menuWidth={240}
              >
                <ExcelRangeFilter
                  min={minScore}
                  max={maxScore}
                  onMinChange={setMinScore}
                  onMaxChange={setMaxScore}
                  presets={SCORE_PRESETS}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Tier"
                className="px-sm"
                sortable
                sortDirection={colSortDir('tier')}
                onSort={(dir) => handleSort('tier', dir)}
                active={tiers.length > 0}
                onClear={() => setTiers([])}
                menuWidth={230}
              >
                <ExcelCheckboxFilter
                  options={TIER_OPTIONS}
                  selected={tiers}
                  onChange={setTiers}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Role"
                className="px-sm"
                sortable
                sortDirection={colSortDir('title')}
                onSort={(dir) => handleSort('title', dir)}
                active={Boolean(titleFilter.trim())}
                onClear={() => setTitleFilter('')}
                menuWidth={260}
              >
                <ExcelTextFilter
                  value={titleFilter}
                  onChange={setTitleFilter}
                  label="Role contains"
                  placeholder="e.g. Product, Chef de projet..."
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Company"
                className="px-sm"
                sortable
                sortDirection={colSortDir('company')}
                onSort={(dir) => handleSort('company', dir)}
                active={Boolean(companyFilter.trim())}
                onClear={() => setCompanyFilter('')}
                menuWidth={240}
              >
                <ExcelTextFilter
                  value={companyFilter}
                  onChange={setCompanyFilter}
                  label="Company contains"
                  placeholder="e.g. Valeo, Orange..."
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Effort"
                className="px-sm"
                sortable
                sortDirection={colSortDir('easy_apply')}
                onSort={(dir) => handleSort('easy_apply', dir)}
                active={efforts.length > 0}
                onClear={() => setEfforts([])}
                menuWidth={210}
              >
                <ExcelCheckboxFilter
                  options={EFFORT_OPTIONS}
                  selected={efforts}
                  onChange={setEfforts}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Location"
                className="px-sm"
                sortable
                sortDirection={colSortDir('location')}
                onSort={(dir) => handleSort('location', dir)}
                active={Boolean(locationFilter.trim() || workModes.length > 0)}
                onClear={() => {
                  setLocationFilter('');
                  setWorkModes([]);
                }}
                menuWidth={250}
              >
                <ExcelTextFilter
                  value={locationFilter}
                  onChange={setLocationFilter}
                  label="City / Region contains"
                  placeholder="e.g. Paris, Lyon..."
                />
                <div className="pt-2 border-t border-border">
                  <span className="block mb-1 font-label text-[11px] uppercase tracking-wider text-on-surface-secondary">
                    Work Mode
                  </span>
                  <ExcelCheckboxFilter
                    options={WORK_MODE_OPTIONS}
                    selected={workModes}
                    onChange={setWorkModes}
                  />
                </div>
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Contract"
                className="px-sm"
                sortable
                sortDirection={colSortDir('contract_type')}
                onSort={(dir) => handleSort('contract_type', dir)}
                active={contracts.length > 0}
                onClear={() => setContracts([])}
                menuWidth={210}
              >
                <ExcelCheckboxFilter
                  options={CONTRACT_OPTIONS}
                  selected={contracts}
                  onChange={setContracts}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Lang"
                className="px-sm"
                sortable
                sortDirection={colSortDir('language')}
                onSort={(dir) => handleSort('language', dir)}
                active={languages.length > 0}
                onClear={() => setLanguages([])}
                menuWidth={210}
              >
                <ExcelCheckboxFilter
                  options={LANG_OPTIONS}
                  selected={languages}
                  onChange={setLanguages}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Source"
                className="px-sm"
                sortable
                sortDirection={colSortDir('source')}
                onSort={(dir) => handleSort('source', dir)}
                active={sources.length > 0 || newScrapeOnly}
                onClear={() => {
                  setSources([]);
                  setNewScrapeOnly(false);
                }}
                menuWidth={250}
              >
                <ExcelCheckboxFilter
                  options={sourceOptionsWithCounts}
                  selected={sources}
                  onChange={setSources}
                  searchable
                  placeholder="Search sources..."
                  extra={
                    <label className="h-7 px-1.5 rounded-xs flex items-center gap-2 cursor-pointer hover:bg-canvas transition-colors">
                      <input
                        type="checkbox"
                        checked={newScrapeOnly}
                        onChange={(e) => setNewScrapeOnly(e.target.checked)}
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
                sortable
                sortDirection={colSortDir('posted_date')}
                onSort={(dir) => handleSort('posted_date', dir)}
                active={Boolean(maxAgeDays.trim())}
                onClear={() => setMaxAgeDays('')}
                menuWidth={210}
              >
                <ExcelPresetFilter
                  options={AGE_PRESETS}
                  value={maxAgeDays}
                  onChange={setMaxAgeDays}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Letter"
                className="px-sm"
                sortable
                sortDirection={colSortDir('has_letter')}
                onSort={(dir) => handleSort('has_letter', dir)}
                active={letterFilters.length > 0}
                onClear={() => setLetterFilters([])}
                menuWidth={210}
              >
                <ExcelCheckboxFilter
                  options={LETTER_OPTIONS}
                  selected={letterFilters}
                  onChange={setLetterFilters}
                />
              </ExcelColumnHeader>

              <ExcelColumnHeader
                label="Status"
                align="right"
                className="pl-sm pr-lg text-right"
                sortable
                sortDirection={colSortDir('status')}
                onSort={(dir) => handleSort('status', dir)}
                active={statuses.length > 0}
                onClear={() => setStatuses([])}
                menuWidth={240}
              >
                <ExcelCheckboxFilter
                  options={STATUS_OPTIONS}
                  selected={statuses}
                  onChange={setStatuses}
                  searchable
                  placeholder="Search statuses..."
                />
              </ExcelColumnHeader>
            </tr>
          </thead>

          <tbody className="divide-y divide-border">
            {jobs.map((job) => {
              const score = job.match_score ?? 0;
              const t = (job.tier || '').toUpperCase();
              const easy = isEasyApply(job.easy_apply);
              const isNewRow = job.is_new_scrape;
              const wm = formatWorkMode(job.work_mode);
              const locLabel = wm ? `${cleanCity(job.location)} · ${wm}` : cleanCity(job.location);

              let scoreColor = 'text-on-canvas';
              let barColor = 'bg-info-solid';
              if (t === 'A') {
                scoreColor = 'text-on-tier-a';
                barColor = 'bg-success-solid';
              } else if (t === 'D' || job.status === 'FILTERED_OUT') {
                scoreColor = 'text-on-tier-d';
                barColor = 'bg-danger-solid';
              } else if (job.status === 'DRAFTED') {
                scoreColor = 'text-on-tier-c';
                barColor = 'bg-warning-solid';
              }

              let tierBadge = 'border-border bg-surface-subtle text-on-canvas';
              if (t === 'A') tierBadge = 'border-success-solid/40 bg-primary/15 text-on-tier-a';
              else if (t === 'C') tierBadge = 'border-warning-solid/40 bg-surface-subtle text-on-tier-c';
              else if (t === 'D') tierBadge = 'border-danger-solid/40 bg-surface-subtle text-on-tier-d';

              let statusBadge = 'bg-surface text-on-surface-secondary';
              if (job.status === 'SHORTLISTED') statusBadge = 'bg-surface-subtle text-on-tier-a';
              else if (job.status === 'DRAFTED') statusBadge = 'bg-surface-subtle text-on-tier-c';
              else if (job.status === 'APPLIED') statusBadge = 'bg-primary/15 text-on-tier-a';
              else if (job.status === 'FILTERED_OUT' || job.status === 'REJECTED') {
                statusBadge = 'bg-surface-subtle text-on-tier-d';
              }

              return (
                <tr
                  key={job.id}
                  onClick={(e) => {
                    if ((e.target as HTMLElement).closest('a, button')) return;
                    openJobBehindOverview(job.id);
                  }}
                  onAuxClick={(e) => {
                    if (e.button !== 1) return;
                    if ((e.target as HTMLElement).closest('a, button')) return;
                    e.preventDefault();
                    window.open(`/jobs/${job.id}`, '_blank', 'noopener,noreferrer');
                  }}
                  className={`group h-12 cursor-pointer transition-colors ${
                    isNewRow
                      ? 'bg-primary/[0.06] hover:bg-primary/[0.12]'
                      : 'hover:bg-surface-hover'
                  }`}
                >
                  <td className="pl-lg pr-sm font-mono text-mono-xs text-on-surface-secondary tabular-nums">
                    <a
                      href={`/jobs/${job.id}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={(e) => handleJobLinkClick(e, job.id)}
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
                      <div className="w-10 h-1 bg-surface-subtle">
                        <div className={`h-1 ${barColor}`} style={{ width: `${Math.min(100, Math.max(0, score))}%` }} />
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
                      href={`/jobs/${job.id}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={(e) => handleJobLinkClick(e, job.id)}
                      title="Open in new tab"
                      className="inline-flex items-center gap-1.5 min-w-0 max-w-full hover:text-on-tier-a hover:underline"
                    >
                      <span className="truncate">{job.title}</span>
                      <svg
                        className="w-3 h-3 shrink-0 text-on-surface-secondary opacity-70 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.6"
                        aria-hidden="true"
                      >
                        <path d="M6.5 3.5H3.5v9h9V9.5" strokeLinecap="round" strokeLinejoin="round" />
                        <path d="M9.5 3.5h3v3" strokeLinecap="round" strokeLinejoin="round" />
                        <path d="M7.5 8.5L12.5 3.5" strokeLinecap="round" />
                      </svg>
                    </a>
                  </td>
                  <td className="px-sm font-body text-body-sm text-on-surface-secondary max-w-[160px] truncate">
                    <a
                      href={`/jobs/${job.id}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={(e) => handleJobLinkClick(e, job.id)}
                      className="hover:text-on-canvas hover:underline"
                    >
                      {job.company}
                    </a>
                  </td>
                  <td className="px-sm">
                    {easy ? (
                      <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-border bg-surface-subtle font-mono text-mono-xs text-on-tier-a">
                        Easy Apply
                      </span>
                    ) : (
                      <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-border bg-surface font-mono text-mono-xs text-on-surface-secondary">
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
                        <span className="px-1.5 py-0.5 rounded-xs bg-primary/20 border border-success-solid/40 font-mono text-mono-xs text-on-tier-a">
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
                      <span className="whitespace-nowrap px-sm py-0.5 rounded-xs border border-success-solid/40 bg-primary/15 font-mono text-mono-xs text-on-tier-a inline-flex items-center gap-1">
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
                          handleGenerateLetter(job);
                        }}
                        title="Generate motivation letter"
                        className="h-6 px-2 rounded-xs border border-border-strong bg-surface-subtle hover:border-primary hover:bg-primary/15 hover:text-on-tier-a font-label text-[11.5px] text-on-canvas inline-flex items-center gap-1 transition-colors whitespace-nowrap"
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
                    <span className={`whitespace-nowrap px-sm py-0.5 rounded-xs border border-border font-mono text-mono-xs ${statusBadge}`}>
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

      {/* Pinned Clean Pagination Footer */}
      {total > 0 && (
        <div className="px-md lg:px-lg py-2 border-t border-border bg-surface flex flex-wrap items-center justify-between gap-sm shrink-0">
          <div className="flex items-center gap-sm font-mono text-mono-xs text-on-surface-secondary tabular-nums">
            <span>
              Showing {((effectivePage - 1) * pageSize + 1).toLocaleString()}–
              {Math.min(effectivePage * pageSize, total).toLocaleString()} of{' '}
              {total.toLocaleString()}
            </span>
            <label className="inline-flex items-center gap-1.5 text-on-surface-secondary">
              <span className="sr-only">Rows per page</span>
              <select
                value={pageSize}
                onChange={(e) => handlePageSizeChange(Number(e.target.value))}
                className="h-7 px-2 rounded-xs border border-border bg-canvas font-mono text-[11px] text-on-canvas focus:outline-none focus:border-primary"
              >
                {PAGE_SIZE_OPTIONS.map((sz) => (
                  <option key={sz} value={sz}>
                    {sz} / page
                  </option>
                ))}
              </select>
            </label>
          </div>

          <nav aria-label="Offers pagination" className="flex items-center gap-1">
            <button
              type="button"
              disabled={effectivePage <= 1}
              onClick={() => goToPage(effectivePage - 1)}
              className="h-7 px-2.5 rounded-xs border border-border bg-canvas font-label text-[12px] text-on-canvas hover:bg-surface-hover disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Prev
            </button>

            {buildPageNumbers(effectivePage, totalPages).map((item) => {
              if (item === 'ellipsis-left' || item === 'ellipsis-right') {
                return (
                  <span
                    key={item}
                    className="w-7 h-7 inline-flex items-center justify-center font-mono text-[11px] text-on-surface-secondary"
                  >
                    …
                  </span>
                );
              }
              const isCurrent = item === effectivePage;
              return (
                <button
                  key={item}
                  type="button"
                  aria-current={isCurrent ? 'page' : undefined}
                  onClick={() => goToPage(item)}
                  className={`min-w-[28px] h-7 px-1.5 rounded-xs border font-mono text-[11px] tabular-nums transition-colors ${
                    isCurrent
                      ? 'border-primary bg-primary text-on-primary font-medium'
                      : 'border-border bg-canvas text-on-canvas hover:bg-surface-hover'
                  }`}
                >
                  {item}
                </button>
              );
            })}

            <button
              type="button"
              disabled={effectivePage >= totalPages}
              onClick={() => goToPage(effectivePage + 1)}
              className="h-7 px-2.5 rounded-xs border border-border bg-canvas font-label text-[12px] text-on-canvas hover:bg-surface-hover disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Next
            </button>
          </nav>
        </div>
      )}
    </>
  );
}
