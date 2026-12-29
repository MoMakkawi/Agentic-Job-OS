import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiClientError } from '../api/client';
import { useToast } from '../context/ToastContext';

export type BulkQueueStatus =
  | 'idle'
  | 'running'
  | 'paused_offline'
  | 'paused_user'
  | 'completed'
  | 'cancelled';

export interface BulkQueueFailure {
  id: number;
  error: string;
}

export interface BulkLetterQueueState {
  id: string;
  status: BulkQueueStatus;
  filterLabel: string;
  force: boolean;
  provider: string;
  jobIds: number[];
  completedIds: number[];
  skippedIds: number[];
  failed: BulkQueueFailure[];
  cursor: number;
  activeJobId: number | null;
  activeExecutionId: string | null;
  retryAttempt: number;
  nextRetryAt: number | null;
  lastError: string | null;
  startedAt: string;
  updatedAt: string;
}

const STORAGE_KEY = 'jobos_bulk_letter_queue_v1';
const MIN_SUBMIT_INTERVAL_MS = 3200; // stays comfortably under 20 req/min sensitive rate limit
const POLL_INTERVAL_MS = 2000;
const BASE_BACKOFF_MS = 2500;
const MAX_BACKOFF_MS = 60_000;

function makeQueueId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `bulk-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function isTransientNetworkError(err: unknown): boolean {
  if (typeof navigator !== 'undefined' && !navigator.onLine) return true;
  if (err instanceof ApiClientError) {
    return err.status === 0 || err.status === 408 || err.status === 429 || err.status >= 500;
  }
  if (err instanceof TypeError) return true;
  if (err instanceof Error) {
    const msg = err.message.toLowerCase();
    return (
      msg.includes('failed to fetch') ||
      msg.includes('network') ||
      msg.includes('internet_disconnected') ||
      msg.includes('timeout') ||
      msg.includes('aborted')
    );
  }
  return false;
}

function computeBackoffMs(attempt: number, retryAfterSec?: number | null): number {
  if (retryAfterSec && retryAfterSec > 0) {
    return Math.min(MAX_BACKOFF_MS, retryAfterSec * 1000 + Math.floor(Math.random() * 600));
  }
  const exp = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * Math.pow(2, Math.min(attempt, 5)));
  const jitter = Math.floor(Math.random() * 1200);
  return Math.min(MAX_BACKOFF_MS, exp + jitter);
}

function readCheckpoint(): BulkLetterQueueState | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as BulkLetterQueueState;
    if (!parsed || !Array.isArray(parsed.jobIds)) return null;
    // Restore active runs as paused_user so reload never silently resumes unexpected LLM spend
    if (parsed.status === 'running' || parsed.status === 'paused_offline') {
      return {
        ...parsed,
        status: 'paused_user',
        nextRetryAt: null,
        lastError: 'Restored after page reload — click Resume to continue.',
      };
    }
    return parsed;
  } catch {
    return null;
  }
}

function writeCheckpoint(state: BulkLetterQueueState | null): void {
  try {
    if (!state) {
      window.localStorage.removeItem(STORAGE_KEY);
    } else {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    }
  } catch {
    // ignore storage errors
  }
}

export function useBulkLetterQueue(onJobCompleted: () => void) {
  const toast = useToast();
  const [queue, setQueue] = useState<BulkLetterQueueState | null>(() => readCheckpoint());
  const queueRef = useRef<BulkLetterQueueState | null>(queue);
  const timerRef = useRef<number | null>(null);
  const lastSubmitAtRef = useRef<number>(0);
  const runTokenRef = useRef(0);
  const onJobCompletedRef = useRef(onJobCompleted);

  useEffect(() => {
    onJobCompletedRef.current = onJobCompleted;
  }, [onJobCompleted]);

  const commit = useCallback((next: BulkLetterQueueState | null) => {
    queueRef.current = next;
    setQueue(next);
    writeCheckpoint(next);
  }, []);

  const clearScheduledTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const scheduleTick = useCallback(
    (delayMs: number, tickFn: (token: number) => void) => {
      clearScheduledTimer();
      const token = runTokenRef.current;
      timerRef.current = window.setTimeout(() => {
        timerRef.current = null;
        if (runTokenRef.current === token) {
          tickFn(token);
        }
      }, delayMs);
    },
    [clearScheduledTimer],
  );

  const tickRef = useRef<(token: number) => void>(() => {});

  const handleTransientFailure = useCallback(
    (cur: BulkLetterQueueState, err: unknown) => {
      const attempt = cur.retryAttempt + 1;
      const retryAfter = err instanceof ApiClientError ? err.retryAfterSec : null;
      const delayMs = computeBackoffMs(attempt - 1, retryAfter);
      const isOffline = typeof navigator !== 'undefined' && !navigator.onLine;
      const reason = isOffline
        ? 'Network disconnected'
        : err instanceof ApiClientError && err.status === 429
          ? `Rate limited (HTTP 429)`
          : err instanceof Error
            ? err.message
            : 'Transient network/server error';

      const paused: BulkLetterQueueState = {
        ...cur,
        status: 'paused_offline',
        retryAttempt: attempt,
        nextRetryAt: Date.now() + delayMs,
        lastError: reason,
        updatedAt: new Date().toISOString(),
      };
      commit(paused);
      toast.warning(`Bulk letter queue paused: ${reason}`, {
        id: 'bulk-queue-offline',
        detail: `Retrying automatically in ${Math.max(1, Math.ceil(delayMs / 1000))}s`,
      });
      scheduleTick(delayMs, (t) => tickRef.current(t));
    },
    [commit, scheduleTick, toast],
  );

  const tick = useCallback(
    async (token: number) => {
      if (runTokenRef.current !== token) return;
      const cur = queueRef.current;
      if (!cur) return;
      if (cur.status !== 'running' && cur.status !== 'paused_offline') return;

      // If browser explicitly reports offline, stay paused with backoff
      if (typeof navigator !== 'undefined' && !navigator.onLine) {
        handleTransientFailure(cur, new TypeError('ERR_INTERNET_DISCONNECTED'));
        return;
      }

      // Transition back to running if backoff timer elapsed
      let state = cur;
      if (state.status === 'paused_offline') {
        state = {
          ...state,
          status: 'running',
          nextRetryAt: null,
          updatedAt: new Date().toISOString(),
        };
        commit(state);
        toast.dismiss('bulk-queue-offline');
      }

      // 1) Poll active execution if one is already running
      if (state.activeExecutionId && state.activeJobId !== null) {
        try {
          const exec = await api.getExecution(state.activeExecutionId);
          if (runTokenRef.current !== token) return;

          if (exec.status === 'completed') {
            const res = exec.result as { generated?: number; errors?: string[] } | null;
            const generatedCount = Number(res?.generated ?? 0);
            const firstErr =
              Array.isArray(res?.errors) && res.errors.length > 0 ? String(res.errors[0]) : null;
            const jobId = state.activeJobId;

            const nextCompleted =
              generatedCount > 0 && !state.completedIds.includes(jobId)
                ? [...state.completedIds, jobId]
                : state.completedIds;
            const nextSkipped =
              generatedCount === 0 && !firstErr && !state.skippedIds.includes(jobId)
                ? [...state.skippedIds, jobId]
                : state.skippedIds;
            const nextFailed =
              generatedCount === 0 && firstErr
                ? [...state.failed.filter((f) => f.id !== jobId), { id: jobId, error: firstErr }]
                : state.failed.filter((f) => f.id !== jobId);

            const nextState: BulkLetterQueueState = {
              ...state,
              completedIds: nextCompleted,
              skippedIds: nextSkipped,
              failed: nextFailed,
              cursor: state.cursor + 1,
              activeJobId: null,
              activeExecutionId: null,
              retryAttempt: 0,
              nextRetryAt: null,
              lastError: null,
              updatedAt: new Date().toISOString(),
            };
            commit(nextState);
            onJobCompletedRef.current();
            scheduleTick(250, (t) => tickRef.current(t));
            return;
          }

          if (exec.status === 'failed' || exec.status === 'cancelled') {
            const jobId = state.activeJobId;
            if (exec.status === 'cancelled') {
              commit({
                ...state,
                status: 'cancelled',
                activeJobId: null,
                activeExecutionId: null,
                nextRetryAt: null,
                lastError: exec.error_message || 'Cancelled',
                updatedAt: new Date().toISOString(),
              });
              toast.info('Bulk letter generation cancelled');
              return;
            }
            const errMsg = exec.error_message || `Execution ${exec.status}`;
            commit({
              ...state,
              failed: [...state.failed.filter((f) => f.id !== jobId), { id: jobId, error: errMsg }],
              cursor: state.cursor + 1,
              activeJobId: null,
              activeExecutionId: null,
              retryAttempt: 0,
              nextRetryAt: null,
              lastError: errMsg,
              updatedAt: new Date().toISOString(),
            });
            scheduleTick(300, (t) => tickRef.current(t));
            return;
          }

          // Still queued / running — poll again calmly
          scheduleTick(POLL_INTERVAL_MS, (t) => tickRef.current(t));
          return;
        } catch (err) {
          if (runTokenRef.current !== token) return;
          if (isTransientNetworkError(err)) {
            handleTransientFailure(state, err);
            return;
          }
          const jobId = state.activeJobId;
          const msg = err instanceof Error ? err.message : 'Execution check failed';
          commit({
            ...state,
            failed: [...state.failed.filter((f) => f.id !== jobId), { id: jobId, error: msg }],
            cursor: state.cursor + 1,
            activeJobId: null,
            activeExecutionId: null,
            retryAttempt: 0,
            lastError: msg,
            updatedAt: new Date().toISOString(),
          });
          scheduleTick(400, (t) => tickRef.current(t));
          return;
        }
      }

      // 2) Check if queue finished
      if (state.cursor >= state.jobIds.length) {
        commit({
          ...state,
          status: 'completed',
          activeJobId: null,
          activeExecutionId: null,
          nextRetryAt: null,
          updatedAt: new Date().toISOString(),
        });
        toast.success(
          `Bulk letters finished: ${state.completedIds.length} generated, ${state.skippedIds.length} skipped, ${state.failed.length} failed`,
        );
        return;
      }

      // 3) Respect pacing to avoid hitting sensitive rate limit
      const elapsedSinceSubmit = Date.now() - lastSubmitAtRef.current;
      if (elapsedSinceSubmit < MIN_SUBMIT_INTERVAL_MS) {
        scheduleTick(MIN_SUBMIT_INTERVAL_MS - elapsedSinceSubmit, (t) => tickRef.current(t));
        return;
      }

      // 4) Submit next job in queue
      const nextJobId = state.jobIds[state.cursor];
      if (state.completedIds.includes(nextJobId)) {
        commit({ ...state, cursor: state.cursor + 1, updatedAt: new Date().toISOString() });
        scheduleTick(50, (t) => tickRef.current(t));
        return;
      }

      try {
        lastSubmitAtRef.current = Date.now();
        const params: Record<string, unknown> = {
          job_identifier: String(nextJobId),
          force: state.force,
          update_status: true,
        };
        if (state.provider) {
          params.provider = state.provider;
        }
        const accepted = await api.runAgent('motivation_letter', params);
        if (runTokenRef.current !== token) return;

        if (!accepted.execution_id) {
          commit({
            ...state,
            skippedIds: state.skippedIds.includes(nextJobId)
              ? state.skippedIds
              : [...state.skippedIds, nextJobId],
            cursor: state.cursor + 1,
            retryAttempt: 0,
            updatedAt: new Date().toISOString(),
          });
          scheduleTick(500, (t) => tickRef.current(t));
          return;
        }

        commit({
          ...state,
          activeJobId: nextJobId,
          activeExecutionId: accepted.execution_id,
          retryAttempt: 0,
          nextRetryAt: null,
          lastError: null,
          updatedAt: new Date().toISOString(),
        });
        scheduleTick(POLL_INTERVAL_MS, (t) => tickRef.current(t));
      } catch (err) {
        if (runTokenRef.current !== token) return;
        if (isTransientNetworkError(err)) {
          handleTransientFailure(state, err);
          return;
        }
        const msg = err instanceof Error ? err.message : 'Failed to queue job';
        commit({
          ...state,
          failed: [...state.failed.filter((f) => f.id !== nextJobId), { id: nextJobId, error: msg }],
          cursor: state.cursor + 1,
          activeJobId: null,
          activeExecutionId: null,
          lastError: msg,
          updatedAt: new Date().toISOString(),
        });
        scheduleTick(500, (t) => tickRef.current(t));
      }
    },
    [commit, handleTransientFailure, scheduleTick, toast],
  );

  useEffect(() => {
    tickRef.current = tick;
  }, [tick]);

  // Listen to browser online/offline events for instant pause & auto-resume
  useEffect(() => {
    const handleOffline = () => {
      const cur = queueRef.current;
      if (cur && cur.status === 'running') {
        handleTransientFailure(cur, new TypeError('ERR_INTERNET_DISCONNECTED'));
      }
    };
    const handleOnline = () => {
      const cur = queueRef.current;
      if (cur && cur.status === 'paused_offline') {
        toast.info('Connection restored — resuming bulk letter queue', {
          id: 'bulk-queue-offline',
        });
        scheduleTick(400, (t) => tickRef.current(t));
      }
    };
    window.addEventListener('offline', handleOffline);
    window.addEventListener('online', handleOnline);
    return () => {
      window.removeEventListener('offline', handleOffline);
      window.removeEventListener('online', handleOnline);
    };
  }, [handleTransientFailure, scheduleTick, toast]);

  useEffect(() => {
    return () => {
      runTokenRef.current += 1;
      clearScheduledTimer();
    };
  }, [clearScheduledTimer]);

  const start = useCallback(
    (opts: {
      jobIds: number[];
      filterLabel: string;
      force: boolean;
      provider: string;
      skippedExistingCount?: number;
    }) => {
      if (opts.jobIds.length === 0) {
        toast.warning('No matching jobs to generate letters for');
        return;
      }
      runTokenRef.current += 1;
      clearScheduledTimer();
      const now = new Date().toISOString();
      const next: BulkLetterQueueState = {
        id: makeQueueId(),
        status: 'running',
        filterLabel: opts.filterLabel,
        force: opts.force,
        provider: opts.provider,
        jobIds: opts.jobIds,
        completedIds: [],
        skippedIds: [],
        failed: [],
        cursor: 0,
        activeJobId: null,
        activeExecutionId: null,
        retryAttempt: 0,
        nextRetryAt: null,
        lastError: null,
        startedAt: now,
        updatedAt: now,
      };
      commit(next);
      toast.info(`Bulk letter queue started for ${opts.jobIds.length.toLocaleString()} offers`);
      scheduleTick(100, (t) => tickRef.current(t));
    },
    [clearScheduledTimer, commit, scheduleTick, toast],
  );

  const pause = useCallback(() => {
    const cur = queueRef.current;
    if (!cur || (cur.status !== 'running' && cur.status !== 'paused_offline')) return;
    runTokenRef.current += 1;
    clearScheduledTimer();
    toast.dismiss('bulk-queue-offline');
    commit({
      ...cur,
      status: 'paused_user',
      nextRetryAt: null,
      updatedAt: new Date().toISOString(),
    });
    toast.info('Bulk letter queue paused');
  }, [clearScheduledTimer, commit, toast]);

  const resume = useCallback(() => {
    const cur = queueRef.current;
    if (!cur || (cur.status !== 'paused_user' && cur.status !== 'paused_offline')) return;
    runTokenRef.current += 1;
    clearScheduledTimer();
    toast.dismiss('bulk-queue-offline');
    commit({
      ...cur,
      status: 'running',
      retryAttempt: 0,
      nextRetryAt: null,
      lastError: null,
      updatedAt: new Date().toISOString(),
    });
    scheduleTick(100, (t) => tickRef.current(t));
  }, [clearScheduledTimer, commit, scheduleTick, toast]);

  const retryFailed = useCallback(() => {
    const cur = queueRef.current;
    if (!cur || cur.failed.length === 0) return;
    const failedIds = cur.failed.map((f) => f.id);
    runTokenRef.current += 1;
    clearScheduledTimer();
    commit({
      ...cur,
      status: 'running',
      jobIds: failedIds,
      completedIds: [],
      skippedIds: [],
      failed: [],
      cursor: 0,
      activeJobId: null,
      activeExecutionId: null,
      retryAttempt: 0,
      nextRetryAt: null,
      lastError: null,
      filterLabel: `Retry failed (${failedIds.length})`,
      updatedAt: new Date().toISOString(),
    });
    toast.info(`Retrying ${failedIds.length} failed job(s)`);
    scheduleTick(100, (t) => tickRef.current(t));
  }, [clearScheduledTimer, commit, scheduleTick, toast]);

  const cancel = useCallback(async () => {
    const cur = queueRef.current;
    if (!cur) return;
    runTokenRef.current += 1;
    clearScheduledTimer();
    toast.dismiss('bulk-queue-offline');
    const execId = cur.activeExecutionId;
    commit({
      ...cur,
      status: 'cancelled',
      activeExecutionId: null,
      activeJobId: null,
      nextRetryAt: null,
      updatedAt: new Date().toISOString(),
    });
    if (execId) {
      try {
        await api.cancelExecution(execId);
      } catch (err) {
        toast.warning('Could not reach server to stop active letter execution', {
          detail: err instanceof Error ? err.message : undefined,
        });
      }
    }
    toast.info('Bulk letter queue cancelled');
  }, [clearScheduledTimer, commit, toast]);

  const dismiss = useCallback(() => {
    runTokenRef.current += 1;
    clearScheduledTimer();
    toast.dismiss('bulk-queue-offline');
    commit(null);
  }, [clearScheduledTimer, commit, toast]);

  return {
    queue,
    start,
    pause,
    resume,
    retryFailed,
    cancel,
    dismiss,
  };
}
