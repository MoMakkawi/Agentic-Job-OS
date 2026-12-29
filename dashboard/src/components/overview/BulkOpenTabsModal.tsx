import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useToast } from '../../context/ToastContext';
import {
  buildJobAbsoluteUrls,
  openJobsBatchKeepingOverviewFocus,
  saveOverviewScroll,
} from '../../utils/tabs';
import { buildJobQueryParams, type OverviewFilterState } from './constants';

interface BulkOpenTabsModalProps {
  open: boolean;
  filters: OverviewFilterState;
  getScrollPosition: () => { top: number; left: number };
  onNavigateToJob: (jobId: number) => void;
  allowTabSwap: boolean;
  onClose: () => void;
}

const BATCH_PRESETS = [5, 10, 15, 25];

export default function BulkOpenTabsModal({
  open,
  filters,
  getScrollPosition,
  onNavigateToJob,
  allowTabSwap,
  onClose,
}: BulkOpenTabsModalProps) {
  const toast = useToast();
  const [ids, setIds] = useState<number[]>([]);
  const [loading, setLoading] = useState(false);
  const [batchSize, setBatchSize] = useState(10);
  const [blockedIds, setBlockedIds] = useState<number[]>([]);
  const [lastOpenedCount, setLastOpenedCount] = useState<number | null>(null);
  const [lastAttemptTotal, setLastAttemptTotal] = useState<number | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setBlockedIds([]);
    setLastOpenedCount(null);
    setLastAttemptTotal(null);
    const params = buildJobQueryParams(filters);

    api
      .listJobIds(params)
      .then((res) => {
        if (!cancelled) {
          const fetchedIds = res.ids || [];
          setIds(fetchedIds);
          if (fetchedIds.length > 0) {
            setBatchSize((prev) => Math.min(prev, fetchedIds.length));
          }
        }
      })
      .catch((err) => {
        if (!cancelled) {
          toast.error('Failed to fetch filtered job URLs', {
            detail: err instanceof Error ? err.message : undefined,
          });
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, filters, toast]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const targetIds = ids.slice(0, Math.max(1, batchSize));
  const origin = window.location.origin;

  const runOpen = (list: number[]) => {
    // Save exact scroll position synchronously right before opening tabs / swapping
    const pos = getScrollPosition();
    saveOverviewScroll(pos.top, pos.left);

    const res = openJobsBatchKeepingOverviewFocus(list, {
      onNavigateLastJob: onNavigateToJob,
      allowTabSwap,
    });

    setLastOpenedCount(res.opened);
    setLastAttemptTotal(list.length);
    setBlockedIds(res.blockedIds);

    if (res.blockedIds.length > 0) {
      toast.warning(
        `Opened ${res.opened} of ${list.length} tabs (${res.blockedIds.length} blocked — allow pop-ups for ${origin} and click Retry Blocked)`,
      );
    } else {
      toast.success(`Opened ${res.opened} tab(s) — staying on Overview`);
      onClose();
    }
  };

  const handleCopyUrls = async () => {
    const urls = buildJobAbsoluteUrls(ids);
    try {
      await navigator.clipboard.writeText(urls.join('\n'));
      toast.success(`Copied ${urls.length.toLocaleString()} URL(s) to clipboard`);
    } catch {
      toast.error('Clipboard access denied');
    }
  };

  const handleExportTxt = () => {
    const urls = buildJobAbsoluteUrls(ids);
    const blob = new Blob([urls.join('\n')], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'filtered_job_urls.txt';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast.success(`Exported ${urls.length.toLocaleString()} URL(s)`);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 backdrop-blur-[1px] flex items-center justify-center p-md">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="bulk-open-modal-title"
        className="ui-card shadow-popover w-full max-w-md flex flex-col overflow-hidden"
      >
        <div className="px-lg py-md bg-surface border-b border-border-subtle flex items-center justify-between">
          <div>
            <h2 id="bulk-open-modal-title" className="font-headline text-headline-md text-on-canvas">
              Open Filtered Jobs in Tabs
            </h2>
            <p className="font-body text-body-sm text-on-surface-secondary">
              {loading
                ? 'Counting matching offers...'
                : `${ids.length.toLocaleString()} offers match your active filters.`}
            </p>
          </div>
          <button
            type="button"
            aria-label="Close modal"
            onClick={onClose}
            className="w-7 h-7 rounded-xs text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover inline-flex items-center justify-center text-lg leading-none"
          >
            ×
          </button>
        </div>

        <div className="p-lg flex flex-col gap-md">
          {ids.length > 10 && (
            <div className="px-md py-sm rounded-sm border border-warning-solid/35 bg-warning-solid/10 font-body text-[12px] text-on-tier-c">
              Browsers typically throttle or block bursts above 10–15 tabs. Open a safe batch below, or copy/export all URLs.
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <span className="font-label text-[12px] text-on-surface-secondary">Open First N</span>
            <div className="flex items-center gap-xs flex-wrap">
              {BATCH_PRESETS.map((n) => (
                <button
                  key={n}
                  type="button"
                  onClick={() => setBatchSize(n)}
                  className={`h-8 px-3 rounded-sm border font-mono text-[12px] transition-colors ${
                    batchSize === n
                      ? 'border-success-solid/45 bg-primary/15 text-on-tier-a'
                      : 'border-border bg-canvas text-on-surface-secondary hover:text-on-canvas'
                  }`}
                >
                  {n}
                </button>
              ))}
              <input
                type="number"
                min={1}
                max={Math.max(1, ids.length)}
                value={batchSize}
                onChange={(e) => setBatchSize(Math.max(1, Math.min(50, Number(e.target.value) || 1)))}
                className="ui-input w-20 font-mono text-[12px]"
              />
            </div>
          </div>

          {blockedIds.length > 0 && (
            <div className="px-md py-sm rounded-sm border border-danger-solid/35 bg-danger-solid/10 flex flex-col gap-xs">
              <div className="flex items-center justify-between gap-sm">
                <span className="font-body text-[12px] text-on-tier-d">
                  Opened {lastOpenedCount ?? 0} of {lastAttemptTotal ?? blockedIds.length} tabs ({blockedIds.length} blocked).
                </span>
                <button
                  type="button"
                  onClick={() => runOpen(blockedIds)}
                  className="ui-btn-danger h-7 px-2.5 text-[11.5px] shrink-0"
                >
                  Retry Blocked ({blockedIds.length})
                </button>
              </div>
              <span className="font-body text-[11.5px] text-on-surface-secondary">
                Allow pop-ups for <code className="font-mono text-on-canvas">{origin}</code> and click Retry Blocked.
              </span>
            </div>
          )}

          {ids.length > 1 && blockedIds.length === 0 && (
            <p className="font-body text-[11.5px] text-on-surface-muted">
              Tip: if your browser blocks multiple tabs, allow pop-ups on{' '}
              <code className="font-mono text-on-surface-secondary">{origin}</code> in the address bar.
            </p>
          )}

          <div className="flex items-center gap-sm pt-xs">
            <button
              type="button"
              disabled={loading || ids.length === 0}
              onClick={handleCopyUrls}
              className="ui-btn-secondary flex-1"
            >
              Copy All URLs
            </button>
            <button
              type="button"
              disabled={loading || ids.length === 0}
              onClick={handleExportTxt}
              className="ui-btn-secondary flex-1"
            >
              Export .txt
            </button>
          </div>
        </div>

        <div className="px-lg py-sm bg-surface border-t border-border-subtle flex items-center justify-end gap-sm">
          <button type="button" onClick={onClose} className="ui-btn-secondary">
            Cancel
          </button>
          <button
            type="button"
            disabled={loading || targetIds.length === 0}
            onClick={() => runOpen(targetIds)}
            className="ui-btn-primary"
          >
            Open First {targetIds.length}
          </button>
        </div>
      </div>
    </div>
  );
}
