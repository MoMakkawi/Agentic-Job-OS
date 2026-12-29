import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import BulkLetterModal from '../components/overview/BulkLetterModal';
import BulkLetterProgressBanner from '../components/overview/BulkLetterProgressBanner';
import BulkOpenTabsModal from '../components/overview/BulkOpenTabsModal';
import {
  ACTIVE_EXEC_STATUSES,
  buildJobQueryParams,
  DEFAULT_SORTS,
  isDefaultSorts,
  MAX_SORT_COLUMNS,
  type OverviewFilterState,
  PAGE_SIZE_OPTIONS,
  parseSortsParam,
  serializeSorts,
  SOURCE_LABELS,
  SOURCE_OPTIONS,
} from '../components/overview/constants';
import JobsTable from '../components/overview/JobsTable';
import OverviewFilterBar, { type FilterPill } from '../components/overview/OverviewFilterBar';
import OverviewKpiCards from '../components/overview/OverviewKpiCards';
import OverviewToolbar from '../components/overview/OverviewToolbar';
import PaginationBar from '../components/overview/PaginationBar';
import SortChainBar from '../components/overview/SortChainBar';
import PipelineStatusBanner from '../components/PipelineStatusBanner';
import { useToast } from '../context/ToastContext';
import { useBulkLetterQueue } from '../hooks/useBulkLetterQueue';
import { usePolling } from '../hooks/usePolling';
import type { ExecutionRecord, JobSummary, JobSummaryStats, SortSpec } from '../types/api';
import { formatWorkMode, sameStringSet } from '../utils/formatters';
import {
  createSavedView,
  loadSavedViewsLocal,
  overwriteSavedView,
  persistSavedViewsLocal,
  pushSavedViewsToServer,
  type SavedView,
  savedViewToState,
  syncSavedViewsFromServer,
} from '../utils/savedViews';
import {
  consumeOverviewScroll,
  openJobKeepingOverviewFocus,
  saveOverviewScroll,
} from '../utils/tabs';

function parseList(raw: string | null): string[] {
  if (!raw) return [];
  return raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

function parsePositiveInt(raw: string | null, fallback: number): number {
  if (!raw) return fallback;
  const n = Number(raw);
  if (!Number.isFinite(n) || n < 1) return fallback;
  return Math.floor(n);
}

function readFiltersFromParams(sp: URLSearchParams): OverviewFilterState {
  const rawPageSize = parsePositiveInt(sp.get('page_size'), 50);
  const pageSize = PAGE_SIZE_OPTIONS.includes(rawPageSize) ? rawPageSize : 50;
  const sorts = parseSortsParam(sp.get('sort'), sp.get('sort_by'), sp.get('sort_order'));

  return {
    search: sp.get('q') ?? '',
    idFilter: sp.get('id') ?? '',
    minScore: sp.get('min_score') ?? '',
    maxScore: sp.get('max_score') ?? '',
    tiers: parseList(sp.get('tier')),
    titleFilter: sp.get('title') ?? '',
    companyFilter: sp.get('company') ?? '',
    efforts: parseList(sp.get('effort')),
    locationFilter: sp.get('location') ?? '',
    workModes: parseList(sp.get('work_mode')),
    contracts: parseList(sp.get('contract')),
    languages: parseList(sp.get('lang')),
    sources: parseList(sp.get('source')),
    newScrapeOnly: sp.get('new_scrape') === '1' || sp.get('new_scrape') === 'true',
    maxAgeDays: sp.get('max_age_days') ?? '',
    letterFilters: parseList(sp.get('letter')),
    statuses: parseList(sp.get('status')),
    sorts,
    page: parsePositiveInt(sp.get('page'), 1),
    pageSize,
  };
}

function stateToSearchParams(state: OverviewFilterState): URLSearchParams {
  const next = new URLSearchParams();
  const setStr = (k: string, v: string) => {
    if (v.trim()) next.set(k, v.trim());
  };
  const setArr = (k: string, v: string[]) => {
    if (v.length > 0) next.set(k, v.join(','));
  };
  setStr('q', state.search);
  setStr('id', state.idFilter);
  setStr('min_score', state.minScore);
  setStr('max_score', state.maxScore);
  setArr('tier', state.tiers);
  setStr('title', state.titleFilter);
  setStr('company', state.companyFilter);
  setArr('effort', state.efforts);
  setStr('location', state.locationFilter);
  setArr('work_mode', state.workModes);
  setArr('contract', state.contracts);
  setArr('lang', state.languages);
  setArr('source', state.sources);
  if (state.newScrapeOnly) next.set('new_scrape', '1');
  setStr('max_age_days', state.maxAgeDays);
  setArr('letter', state.letterFilters);
  setArr('status', state.statuses);

  if (!isDefaultSorts(state.sorts) && state.sorts.length > 0) {
    next.set('sort', serializeSorts(state.sorts));
  }
  if (state.page > 1) next.set('page', String(state.page));
  if (state.pageSize !== 50) next.set('page_size', String(state.pageSize));
  return next;
}

export default function OverviewPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();

  const filters = useMemo(() => readFiltersFromParams(searchParams), [searchParams]);

  const [summary, setSummary] = useState<JobSummaryStats | null>(null);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [activeExecution, setActiveExecution] = useState<ExecutionRecord | null>(null);
  const [recentExecution, setRecentExecution] = useState<ExecutionRecord | null>(null);
  const [dismissedExecId, setDismissedExecId] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [generatingIds, setGeneratingIds] = useState<Record<number, boolean>>({});

  // Modals
  const [bulkLettersModalOpen, setBulkLettersModalOpen] = useState(false);
  const [bulkOpenTabsModalOpen, setBulkOpenTabsModalOpen] = useState(false);

  // Saved Views
  const [savedViews, setSavedViews] = useState<SavedView[]>(() => loadSavedViewsLocal());
  const [activeViewId, setActiveViewId] = useState<string | null>(null);
  const defaultAppliedRef = useRef(false);

  const mountedRef = useRef(true);
  const prevActiveIdRef = useRef<string | null>(null);
  const prevSummarySigRef = useRef<string | null>(null);
  const fetchSeqRef = useRef(0);
  const tableContainerRef = useRef<HTMLDivElement | null>(null);
  const pendingScrollRef = useRef<{ top: number; left: number } | null>(consumeOverviewScroll());
  const fetchJobsRef = useRef<() => void>(() => {});
  const fetchSummaryRef = useRef<() => void>(() => {});

  useLayoutEffect(() => {
    if (pendingScrollRef.current && jobs.length > 0 && tableContainerRef.current) {
      const target = pendingScrollRef.current;
      pendingScrollRef.current = null;
      tableContainerRef.current.scrollTop = target.top;
      tableContainerRef.current.scrollLeft = target.left;
    }
  }, [jobs]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Optional sync with /api/v1/views (gracefully falls back to localStorage on 404)
  useEffect(() => {
    syncSavedViewsFromServer().then((remote) => {
      if (mountedRef.current && remote) {
        setSavedViews(remote);
      }
    });
  }, []);

  // Apply default pinned Saved Preference on open ONLY if URL has no explicit query params
  useEffect(() => {
    if (defaultAppliedRef.current) return;
    defaultAppliedRef.current = true;
    if ([...searchParams.keys()].length > 0) return;
    const def = savedViews.find((v) => v.isDefault);
    if (def) {
      setActiveViewId(def.id);
      setSearchParams(stateToSearchParams(savedViewToState(def, filters.pageSize)), {
        replace: true,
      });
    }
  }, [searchParams, savedViews, filters.pageSize, setSearchParams]);

  const commitViews = useCallback((next: SavedView[]) => {
    setSavedViews(next);
    persistSavedViewsLocal(next);
    pushSavedViewsToServer(next);
  }, []);

  const updateParams = useCallback(
    (
      patch: Partial<OverviewFilterState>,
      options: { resetPage?: boolean; replace?: boolean } = {},
    ) => {
      const { resetPage = true, replace = true } = options;
      const next = new URLSearchParams(searchParams);

      const setStr = (key: string, val: string, defaultVal = '') => {
        if (!val || val === defaultVal) next.delete(key);
        else next.set(key, val);
      };
      const setArr = (key: string, val: string[]) => {
        if (val.length === 0) next.delete(key);
        else next.set(key, val.join(','));
      };

      if (patch.search !== undefined) setStr('q', patch.search);
      if (patch.idFilter !== undefined) setStr('id', patch.idFilter);
      if (patch.minScore !== undefined) setStr('min_score', patch.minScore);
      if (patch.maxScore !== undefined) setStr('max_score', patch.maxScore);
      if (patch.tiers !== undefined) setArr('tier', patch.tiers);
      if (patch.titleFilter !== undefined) setStr('title', patch.titleFilter);
      if (patch.companyFilter !== undefined) setStr('company', patch.companyFilter);
      if (patch.efforts !== undefined) setArr('effort', patch.efforts);
      if (patch.locationFilter !== undefined) setStr('location', patch.locationFilter);
      if (patch.workModes !== undefined) setArr('work_mode', patch.workModes);
      if (patch.contracts !== undefined) setArr('contract', patch.contracts);
      if (patch.languages !== undefined) setArr('lang', patch.languages);
      if (patch.sources !== undefined) setArr('source', patch.sources);
      if (patch.newScrapeOnly !== undefined) {
        if (patch.newScrapeOnly) next.set('new_scrape', '1');
        else next.delete('new_scrape');
      }
      if (patch.maxAgeDays !== undefined) setStr('max_age_days', patch.maxAgeDays);
      if (patch.letterFilters !== undefined) setArr('letter', patch.letterFilters);
      if (patch.statuses !== undefined) setArr('status', patch.statuses);
      if (patch.sorts !== undefined) {
        next.delete('sort_by');
        next.delete('sort_order');
        if (patch.sorts.length === 0 || isDefaultSorts(patch.sorts)) {
          next.delete('sort');
        } else {
          next.set('sort', serializeSorts(patch.sorts));
        }
      }
      if (patch.pageSize !== undefined) {
        if (patch.pageSize === 50) next.delete('page_size');
        else next.set('page_size', String(patch.pageSize));
      }

      if (patch.page !== undefined) {
        if (patch.page <= 1) next.delete('page');
        else next.set('page', String(patch.page));
      } else if (resetPage) {
        next.delete('page');
      }

      setSearchParams(next, { replace });
    },
    [searchParams, setSearchParams],
  );

  // Saved Preferences handlers
  const handleApplyView = (view: SavedView) => {
    setActiveViewId(view.id);
    setSearchParams(stateToSearchParams(savedViewToState(view, filters.pageSize)), {
      replace: false,
    });
    toast.info(`Applied preference "${view.name}"`);
  };

  const handleSaveNewView = (name: string) => {
    const view = createSavedView(name, filters);
    commitViews([view, ...savedViews]);
    setActiveViewId(view.id);
    toast.success(`Saved preference "${view.name}"`);
  };

  const handleOverwriteView = (viewId: string) => {
    const target = savedViews.find((v) => v.id === viewId);
    if (!target) return;
    const updated = overwriteSavedView(target, filters);
    commitViews(savedViews.map((v) => (v.id === viewId ? updated : v)));
    toast.success(`Updated preference "${updated.name}"`);
  };

  const handleRenameView = (viewId: string, name: string) => {
    commitViews(
      savedViews.map((v) =>
        v.id === viewId ? { ...v, name, updatedAt: new Date().toISOString() } : v,
      ),
    );
    toast.success(`Renamed preference to "${name}"`);
  };

  const handleDeleteView = (viewId: string) => {
    const target = savedViews.find((v) => v.id === viewId);
    commitViews(savedViews.filter((v) => v.id !== viewId));
    if (activeViewId === viewId) setActiveViewId(null);
    if (target) toast.info(`Deleted preference "${target.name}"`);
  };

  const handleToggleDefaultView = (viewId: string) => {
    const target = savedViews.find((v) => v.id === viewId);
    if (!target) return;
    const nextDefault = !target.isDefault;
    commitViews(
      savedViews.map((v) => ({
        ...v,
        isDefault: v.id === viewId ? nextDefault : false,
      })),
    );
    toast.info(
      nextDefault ? `"${target.name}" set as default on open` : 'Removed default preference pin',
    );
  };

  // Multi-column sort handlers
  const handleReplaceSort = (col: string, dir: 'asc' | 'desc') => {
    updateParams({ sorts: [{ field: col, dir }] });
  };

  const handleAddToSort = (col: string, dir: 'asc' | 'desc') => {
    const existingIdx = filters.sorts.findIndex((s) => s.field === col);
    let next: SortSpec[];
    if (existingIdx >= 0) {
      next = filters.sorts.map((s) => (s.field === col ? { ...s, dir } : s));
    } else if (filters.sorts.length >= MAX_SORT_COLUMNS) {
      toast.warning(`Max ${MAX_SORT_COLUMNS} sort columns allowed`);
      return;
    } else {
      next = [...filters.sorts, { field: col, dir }];
    }
    updateParams({ sorts: next });
  };

  const handleShiftClickSort = (col: string) => {
    const existingIdx = filters.sorts.findIndex((s) => s.field === col);
    if (existingIdx >= 0) {
      const next = filters.sorts.map((s) =>
        s.field === col ? { ...s, dir: (s.dir === 'asc' ? 'desc' : 'asc') as 'asc' | 'desc' } : s,
      );
      updateParams({ sorts: next });
    } else {
      handleAddToSort(col, 'desc');
    }
  };

  const handleMakePrimarySort = (col: string) => {
    const idx = filters.sorts.findIndex((s) => s.field === col);
    if (idx <= 0) return;
    const next = [...filters.sorts];
    const [item] = next.splice(idx, 1);
    next.unshift(item);
    updateParams({ sorts: next });
  };

  const handleRemoveSort = (col: string) => {
    const next = filters.sorts.filter((s) => s.field !== col);
    updateParams({ sorts: next.length > 0 ? next : DEFAULT_SORTS.map((s) => ({ ...s })) });
  };

  const handleToggleSortDir = (col: string) => {
    const next = filters.sorts.map((s) =>
      s.field === col ? { ...s, dir: (s.dir === 'asc' ? 'desc' : 'asc') as 'asc' | 'desc' } : s,
    );
    updateParams({ sorts: next });
  };

  const handleMoveSort = (index: number, delta: -1 | 1) => {
    const targetIdx = index + delta;
    if (targetIdx < 0 || targetIdx >= filters.sorts.length) return;
    const next = [...filters.sorts];
    const [item] = next.splice(index, 1);
    next.splice(targetIdx, 0, item);
    updateParams({ sorts: next });
  };

  const resetAllFilters = useCallback(() => {
    setActiveViewId(null);
    const next = new URLSearchParams();
    if (!isDefaultSorts(filters.sorts) && filters.sorts.length > 0) {
      next.set('sort', serializeSorts(filters.sorts));
    }
    if (filters.pageSize !== 50) next.set('page_size', String(filters.pageSize));
    setSearchParams(next, { replace: true });
  }, [filters.sorts, filters.pageSize, setSearchParams]);

  const fetchSummaryAndRuns = useCallback(async () => {
    try {
      const [s, execs] = await Promise.all([
        api.getJobsSummary(),
        api.listExecutions({ limit: 5 }),
      ]);
      if (!mountedRef.current) return;
      toast.dismiss('overview-fetch-error');
      setSummary(s);
      const summarySig = `${s.total_active}|${s.new_scrape_count}|${s.high_match_count}|${s.drafted_count}|${s.applied_count}`;
      const summaryChanged =
        prevSummarySigRef.current !== null && prevSummarySigRef.current !== summarySig;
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
          const justFinished =
            items.find((e) => e.execution_id === prevActiveId) ?? items[0] ?? null;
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
    } catch (err) {
      if (!mountedRef.current) return;
      toast.error('Failed to load pipeline status', {
        id: 'overview-fetch-error',
        detail: err instanceof Error ? err.message : undefined,
      });
    }
  }, [toast]);

  const fetchJobs = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    try {
      const params = buildJobQueryParams(filters, {
        limit: filters.pageSize,
        offset: (filters.page - 1) * filters.pageSize,
      });
      const res = await api.listJobs(params);
      if (!mountedRef.current || seq !== fetchSeqRef.current) return;
      toast.dismiss('overview-jobs-error');
      setJobs(res.items || []);
      setTotal(res.pagination.total);
    } catch (err) {
      if (!mountedRef.current || seq !== fetchSeqRef.current) return;
      toast.error('Failed to load jobs list', {
        id: 'overview-jobs-error',
        detail: err instanceof Error ? err.message : undefined,
      });
    }
  }, [filters, toast]);

  useEffect(() => {
    fetchJobsRef.current = fetchJobs;
  }, [fetchJobs]);

  useEffect(() => {
    fetchSummaryRef.current = fetchSummaryAndRuns;
  }, [fetchSummaryAndRuns]);

  const bulkQueue = useBulkLetterQueue(() => {
    fetchJobsRef.current();
    fetchSummaryRef.current();
  });

  const totalPages = Math.max(1, Math.ceil(total / filters.pageSize));
  useEffect(() => {
    if (total > 0 && filters.page > totalPages) {
      updateParams({ page: totalPages }, { resetPage: false, replace: true });
    }
  }, [total, filters.page, totalPages, updateParams]);

  const goToPage = (nextPage: number) => {
    const clamped = Math.max(1, Math.min(totalPages, nextPage));
    if (clamped === filters.page) return;
    updateParams({ page: clamped }, { resetPage: false, replace: false });
    tableContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handlePageSizeChange = (nextSize: number) => {
    updateParams({ pageSize: nextSize, page: 1 }, { resetPage: false, replace: true });
    tableContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  useEffect(() => {
    fetchSummaryAndRuns();
  }, [fetchSummaryAndRuns]);

  const hasTypedFilter = Boolean(
    filters.search ||
      filters.idFilter ||
      filters.titleFilter ||
      filters.companyFilter ||
      filters.locationFilter ||
      filters.minScore ||
      filters.maxScore,
  );
  useEffect(() => {
    const id = window.setTimeout(fetchJobs, hasTypedFilter ? 180 : 0);
    return () => window.clearTimeout(id);
  }, [fetchJobs, hasTypedFilter]);

  usePolling(fetchSummaryAndRuns, activeExecution ? 1500 : 5000, true);
  usePolling(fetchJobs, 2500, Boolean(activeExecution));

  const handleOpenJobBackground = (jobId: number) => {
    saveOverviewScroll(
      tableContainerRef.current?.scrollTop ?? 0,
      tableContainerRef.current?.scrollLeft ?? 0,
    );
    const ok = openJobKeepingOverviewFocus(
      jobId,
      () => navigate(`/jobs/${jobId}`),
      !bulkQueueActive,
    );
    if (!ok) {
      toast.warning(`Browser blocked opening job #${jobId}`, {
        detail: `Allow pop-ups for ${window.location.origin}, or Ctrl/Cmd+Click the link.`,
      });
    }
  };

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
      toast.success(`Started ${label}`);
      await fetchSummaryAndRuns();
    } catch (err) {
      const msg = err instanceof Error ? err.message : `Failed to run ${label}`;
      setActionMsg(null);
      toast.error(msg);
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
      toast.info('Stop signal sent');
      await fetchSummaryAndRuns();
      window.setTimeout(() => {
        if (mountedRef.current) setActionMsg(null);
      }, 2000);
    } catch (err) {
      setStopping(false);
      setActionMsg(null);
      toast.error(err instanceof Error ? err.message : 'Stop failed');
    }
  };

  const handleExport = async () => {
    try {
      setActionMsg('Exporting .xlsx...');
      await api.downloadExcel();
      setActionMsg(null);
      toast.success('Excel export downloaded');
    } catch (err) {
      setActionMsg(null);
      toast.error(err instanceof Error ? err.message : 'Export failed');
    }
  };

  const handleGenerateLetter = async (job: JobSummary) => {
    if (generatingIds[job.id]) return;
    setGeneratingIds((prev) => ({ ...prev, [job.id]: true }));
    toast.info(`Generating letter for ${job.company}...`, { id: `letter-${job.id}` });
    try {
      const accepted = await api.runAgent('motivation_letter', {
        job_identifier: job.url || String(job.id),
        force: false,
        update_status: true,
      });
      fetchSummaryAndRuns();
      if (!accepted.execution_id) {
        if (mountedRef.current) {
          toast.success(`Letter generation queued for ${job.company}`, { id: `letter-${job.id}` });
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
            const firstErr =
              Array.isArray(res?.errors) && res.errors.length > 0 ? res.errors[0] : null;
            toast.warning(firstErr || `No letter generated for ${job.company}`, {
              id: `letter-${job.id}`,
            });
          } else {
            toast.success(`Letter generated for ${job.company}`, { id: `letter-${job.id}` });
          }
          return;
        }
        if (st.status === 'failed' || st.status === 'cancelled') {
          if (mountedRef.current) {
            toast.error(st.error_message || `Letter generation ${st.status} for ${job.company}`, {
              id: `letter-${job.id}`,
            });
          }
          return;
        }
      }
    } catch (err) {
      if (mountedRef.current) {
        toast.error(
          err instanceof Error ? err.message : `Failed to generate letter for ${job.company}`,
          { id: `letter-${job.id}` },
        );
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

  const sourceCountMap = new Map<string, number>();
  for (const item of summary?.sources ?? []) {
    sourceCountMap.set(item.key.toLowerCase(), item.count);
  }
  const sourceOptionsWithCounts = SOURCE_OPTIONS.map((opt) => ({
    ...opt,
    count: sourceCountMap.get(opt.value) ?? 0,
  }));

  const pills: FilterPill[] = [];
  if (filters.idFilter.trim()) {
    pills.push({
      key: 'id',
      label: `ID: ${filters.idFilter.trim()}`,
      onRemove: () => updateParams({ idFilter: '' }),
    });
  }
  if (filters.minScore.trim() || filters.maxScore.trim()) {
    const desc =
      filters.minScore.trim() && filters.maxScore.trim()
        ? `${filters.minScore.trim()}–${filters.maxScore.trim()}`
        : filters.minScore.trim()
          ? `≥${filters.minScore.trim()}`
          : `≤${filters.maxScore.trim()}`;
    pills.push({
      key: 'score',
      label: `Match: ${desc}`,
      onRemove: () => updateParams({ minScore: '', maxScore: '' }),
    });
  }
  if (filters.tiers.length > 0) {
    pills.push({
      key: 'tier',
      label: `Tier: ${filters.tiers.join(', ')}`,
      onRemove: () => updateParams({ tiers: [] }),
    });
  }
  if (filters.titleFilter.trim()) {
    pills.push({
      key: 'title',
      label: `Role: "${filters.titleFilter.trim()}"`,
      onRemove: () => updateParams({ titleFilter: '' }),
    });
  }
  if (filters.companyFilter.trim()) {
    pills.push({
      key: 'company',
      label: `Company: "${filters.companyFilter.trim()}"`,
      onRemove: () => updateParams({ companyFilter: '' }),
    });
  }
  if (filters.efforts.length > 0) {
    const effLabel = filters.efforts.map((e) => (e === 'easy' ? 'Easy Apply' : 'Standard')).join(', ');
    pills.push({
      key: 'effort',
      label: `Effort: ${effLabel}`,
      onRemove: () => updateParams({ efforts: [] }),
    });
  }
  if (filters.locationFilter.trim() || filters.workModes.length > 0) {
    const parts: string[] = [];
    if (filters.locationFilter.trim()) parts.push(filters.locationFilter.trim());
    if (filters.workModes.length > 0) {
      parts.push(filters.workModes.map((m) => formatWorkMode(m)).join('/'));
    }
    pills.push({
      key: 'location',
      label: `Location: ${parts.join(' · ')}`,
      onRemove: () => updateParams({ locationFilter: '', workModes: [] }),
    });
  }
  if (filters.contracts.length > 0) {
    pills.push({
      key: 'contract',
      label: `Contract: ${filters.contracts.join(', ')}`,
      onRemove: () => updateParams({ contracts: [] }),
    });
  }
  if (filters.languages.length > 0) {
    pills.push({
      key: 'lang',
      label: `Lang: ${filters.languages.map((l) => l.toUpperCase()).join(', ')}`,
      onRemove: () => updateParams({ languages: [] }),
    });
  }
  if (filters.sources.length > 0) {
    pills.push({
      key: 'source',
      label: `Source: ${filters.sources.map((s) => SOURCE_LABELS[s] || s).join(', ')}`,
      onRemove: () => updateParams({ sources: [] }),
    });
  }
  if (filters.newScrapeOnly) {
    pills.push({
      key: 'new_scrape',
      label: 'New scrape',
      onRemove: () => updateParams({ newScrapeOnly: false }),
    });
  }
  if (filters.maxAgeDays.trim()) {
    pills.push({
      key: 'age',
      label: `Age: ≤${filters.maxAgeDays.trim()}d`,
      onRemove: () => updateParams({ maxAgeDays: '' }),
    });
  }
  if (filters.letterFilters.length > 0) {
    const lbl = filters.letterFilters
      .map((v) => (v === 'yes' ? 'Generated' : 'Not generated'))
      .join(', ');
    pills.push({
      key: 'letter',
      label: `Letter: ${lbl}`,
      onRemove: () => updateParams({ letterFilters: [] }),
    });
  }
  if (filters.statuses.length > 0) {
    pills.push({
      key: 'status',
      label: `Status: ${filters.statuses.join(', ')}`,
      onRemove: () => updateParams({ statuses: [] }),
    });
  }

  const hasAnyFilter = filters.search.trim() !== '' || pills.length > 0;
  const isHighMatchActive = sameStringSet(filters.tiers, ['A', 'B']);
  const isEasyApplyActive = sameStringSet(filters.efforts, ['easy']);
  const isVelocityActive = sameStringSet(filters.statuses, ['DRAFTED', 'APPLIED']);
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

  const bulkQueueActive =
    bulkQueue.queue !== null &&
    (bulkQueue.queue.status === 'running' || bulkQueue.queue.status === 'paused_offline');

  return (
    <>
      <OverviewToolbar
        summary={summary}
        activeExecution={activeExecution}
        actionMsg={actionMsg}
        runningSummaryText={runningSummaryText}
        stopping={stopping}
        filteredCount={total}
        bulkQueueActive={bulkQueueActive}
        sorts={filters.sorts}
        onChangeSorts={(next) => updateParams({ sorts: next })}
        onResetSorts={() => updateParams({ sorts: DEFAULT_SORTS.map((s) => ({ ...s })) })}
        onRunWorkflow={handleRunWorkflow}
        onStop={handleStop}
        onExport={handleExport}
        onOpenFilteredTabs={() => setBulkOpenTabsModalOpen(true)}
        onOpenBulkLetters={() => setBulkLettersModalOpen(true)}
      />

      {bannerExecution && (
        <PipelineStatusBanner
          execution={bannerExecution}
          onStop={handleStop}
          stopping={stopping}
          onDismiss={
            !activeExecution ? () => setDismissedExecId(bannerExecution.execution_id) : undefined
          }
        />
      )}

      {bulkQueue.queue && (
        <BulkLetterProgressBanner
          queue={bulkQueue.queue}
          onPause={bulkQueue.pause}
          onResume={bulkQueue.resume}
          onRetryFailed={bulkQueue.retryFailed}
          onCancel={bulkQueue.cancel}
          onDismiss={bulkQueue.dismiss}
        />
      )}

      <OverviewKpiCards
        summary={summary}
        hasAnyFilter={hasAnyFilter}
        isHighMatchActive={isHighMatchActive}
        isEasyApplyActive={isEasyApplyActive}
        isVelocityActive={isVelocityActive}
        onResetAll={resetAllFilters}
        onToggleHighMatch={() =>
          updateParams({ tiers: isHighMatchActive ? [] : ['A', 'B'] })
        }
        onToggleEasyApply={() =>
          updateParams({ efforts: isEasyApplyActive ? [] : ['easy'] })
        }
        onToggleVelocity={() =>
          updateParams({ statuses: isVelocityActive ? [] : ['DRAFTED', 'APPLIED'] })
        }
      />

      <OverviewFilterBar
        search={filters.search}
        onSearchChange={(val) => updateParams({ search: val })}
        pills={pills}
        onResetAll={resetAllFilters}
        isLive={Boolean(activeExecution)}
        total={total}
        savedViews={savedViews}
        activeViewId={activeViewId}
        onApplyView={handleApplyView}
        onSaveNewView={handleSaveNewView}
        onOverwriteView={handleOverwriteView}
        onRenameView={handleRenameView}
        onDeleteView={handleDeleteView}
        onToggleDefaultView={handleToggleDefaultView}
      />

      <SortChainBar
        sorts={filters.sorts}
        onToggleDir={handleToggleSortDir}
        onMove={handleMoveSort}
        onRemove={handleRemoveSort}
        onResetDefault={() => updateParams({ sorts: DEFAULT_SORTS.map((s) => ({ ...s })) })}
      />

      <JobsTable
        jobs={jobs}
        filters={filters}
        sourceOptionsWithCounts={sourceOptionsWithCounts}
        generatingIds={generatingIds}
        containerRef={tableContainerRef}
        onUpdateFilters={(patch) => updateParams(patch)}
        onReplaceSort={handleReplaceSort}
        onAddToSort={handleAddToSort}
        onMakePrimarySort={handleMakePrimarySort}
        onRemoveSort={handleRemoveSort}
        onShiftClickSort={handleShiftClickSort}
        onOpenJobBackground={handleOpenJobBackground}
        onGenerateLetter={handleGenerateLetter}
      />

      <PaginationBar
        total={total}
        page={filters.page}
        pageSize={filters.pageSize}
        onGoToPage={goToPage}
        onPageSizeChange={handlePageSizeChange}
      />

      <BulkLetterModal
        open={bulkLettersModalOpen}
        filters={filters}
        onClose={() => setBulkLettersModalOpen(false)}
        onConfirm={(opts) => bulkQueue.start(opts)}
      />

      <BulkOpenTabsModal
        open={bulkOpenTabsModalOpen}
        filters={filters}
        getScrollPosition={() => ({
          top: tableContainerRef.current?.scrollTop ?? 0,
          left: tableContainerRef.current?.scrollLeft ?? 0,
        })}
        onNavigateToJob={(jobId) => navigate(`/jobs/${jobId}`)}
        allowTabSwap={!bulkQueueActive}
        onClose={() => setBulkOpenTabsModalOpen(false)}
      />
    </>
  );
}
