import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useToast } from '../../context/ToastContext';
import type { JobFilterIdsResponse } from '../../types/api';
import { buildJobQueryParams, type OverviewFilterState } from './constants';

interface BulkLetterModalProps {
  open: boolean;
  filters: OverviewFilterState;
  onClose: () => void;
  onConfirm: (opts: {
    jobIds: number[];
    filterLabel: string;
    force: boolean;
    provider: string;
  }) => void;
}

const TIER_CAP_OPTIONS = [
  { value: '', label: 'Keep current filter' },
  { value: 'A', label: 'Tier A only' },
  { value: 'A,B', label: 'Tier A & B' },
  { value: 'A,B,C', label: 'Tier A, B & C' },
];

const LIMIT_PRESETS = ['10', '25', '50', '100', '500'];

export default function BulkLetterModal({
  open,
  filters,
  onClose,
  onConfirm,
}: BulkLetterModalProps) {
  const toast = useToast();
  const [skipExisting, setSkipExisting] = useState(true);
  const [tierCap, setTierCap] = useState('');
  const [limitInput, setLimitInput] = useState('');
  const [provider, setProvider] = useState('');
  const [preview, setPreview] = useState<JobFilterIdsResponse | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    const parsedLimit = limitInput.trim() ? Math.max(1, Math.floor(Number(limitInput))) : undefined;
    const params = buildJobQueryParams(filters, {
      tier: tierCap || undefined,
      skip_existing_letter: skipExisting,
      limit: Number.isFinite(parsedLimit) ? parsedLimit : undefined,
    });

    api
      .listJobIds(params)
      .then((res) => {
        if (!cancelled) setPreview(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setPreview(null);
          toast.error('Failed to preview filtered jobs', {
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
  }, [open, filters, skipExisting, tierCap, limitInput, toast]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const targetCount = preview?.ids.length ?? 0;
  const estBatches = targetCount > 0 ? Math.ceil(targetCount / 15) : 0;

  const handleStart = () => {
    if (!preview || preview.ids.length === 0) return;
    const parts = [`${preview.ids.length.toLocaleString()} filtered offers`];
    if (tierCap) parts.push(`Tier ${tierCap}`);
    if (skipExisting) parts.push('skip existing');
    onConfirm({
      jobIds: preview.ids,
      filterLabel: parts.join(' · '),
      force: !skipExisting,
      provider,
    });
    onClose();
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 backdrop-blur-[1px] flex items-center justify-center p-md">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="bulk-letter-modal-title"
        className="ui-card shadow-popover w-full max-w-lg flex flex-col overflow-hidden"
      >
        <div className="px-lg py-md bg-surface border-b border-border-subtle flex items-center justify-between">
          <div>
            <h2 id="bulk-letter-modal-title" className="font-headline text-headline-md text-on-canvas">
              Generate Letters (Filtered Set)
            </h2>
            <p className="font-body text-body-sm text-on-surface-secondary">
              Resumable queue across all offers matching your active filters (not just this page).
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
          {/* Live Match Breakdown */}
          <div className="grid grid-cols-3 gap-sm">
            <div className="p-sm rounded-md bg-canvas border border-border-subtle flex flex-col gap-0.5">
              <span className="font-label text-[10.5px] uppercase text-on-surface-secondary">Matched</span>
              <span className="font-mono text-[17px] font-semibold text-on-canvas tabular-nums">
                {loading ? '…' : (preview?.total ?? 0).toLocaleString()}
              </span>
            </div>
            <div className="p-sm rounded-md bg-canvas border border-border-subtle flex flex-col gap-0.5">
              <span className="font-label text-[10.5px] uppercase text-on-surface-secondary">Already Drafted</span>
              <span className="font-mono text-[17px] font-semibold text-on-tier-c tabular-nums">
                {loading ? '…' : (preview?.with_letter_count ?? 0).toLocaleString()}
              </span>
            </div>
            <div className="p-sm rounded-md bg-primary/10 border border-success-solid/30 flex flex-col gap-0.5">
              <span className="font-label text-[10.5px] uppercase text-on-tier-a">Will Generate</span>
              <span className="font-mono text-[17px] font-semibold text-on-tier-a tabular-nums">
                {loading ? '…' : targetCount.toLocaleString()}
              </span>
            </div>
          </div>

          {targetCount > 100 && (
            <div className="px-md py-sm rounded-sm border border-warning-solid/35 bg-warning-solid/10 font-body text-[12px] text-on-tier-c">
              Large batch ({targetCount.toLocaleString()} offers ≈ {estBatches} paced rounds). Progress is checkpointed to <code>localStorage</code> and pauses automatically with exponential backoff if offline.
            </div>
          )}

          {/* Options */}
          <label className="flex items-start gap-sm cursor-pointer">
            <input
              type="checkbox"
              checked={skipExisting}
              onChange={(e) => setSkipExisting(e.target.checked)}
              className="ui-checkbox mt-0.5"
            />
            <span className="flex flex-col">
              <span className="font-label text-[13px] text-on-canvas">Skip already-drafted offers</span>
              <span className="font-body text-[12px] text-on-surface-secondary">
                Uncheck to regenerate existing motivation letters (<code>force: true</code>).
              </span>
            </span>
          </label>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-md">
            <label className="flex flex-col gap-1">
              <span className="font-label text-[12px] text-on-surface-secondary">Tier Cap</span>
              <select
                value={tierCap}
                onChange={(e) => setTierCap(e.target.value)}
                className="ui-select h-9"
              >
                {TIER_CAP_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-[12px] text-on-surface-secondary">LLM Provider</span>
              <select
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
                className="ui-select h-9"
              >
                <option value="">Default (configured failover)</option>
                <option value="ragarenn">RAGaRenn</option>
                <option value="ollama">Ollama (local)</option>
              </select>
            </label>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between">
              <span className="font-label text-[12px] text-on-surface-secondary">Limit (optional)</span>
              <div className="flex items-center gap-1">
                {LIMIT_PRESETS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    onClick={() => setLimitInput(limitInput === p ? '' : p)}
                    className={`h-5 px-1.5 rounded-full border font-mono text-[10px] transition-colors ${
                      limitInput === p
                        ? 'border-success-solid/45 bg-primary/15 text-on-tier-a'
                        : 'border-border-subtle bg-canvas text-on-surface-secondary hover:text-on-canvas'
                    }`}
                  >
                    {p}
                  </button>
                ))}
              </div>
            </div>
            <input
              type="number"
              min={1}
              max={20000}
              value={limitInput}
              onChange={(e) => setLimitInput(e.target.value)}
              placeholder="Leave empty for all matched offers"
              className="ui-form-input"
            />
          </div>

          <p className="font-mono text-[11px] text-on-surface-muted">
            Pacing: 1 job/request (~18/min, respects API rate limits) · Failover handled automatically by backend config.
          </p>
        </div>

        <div className="px-lg py-sm bg-surface border-t border-border-subtle flex items-center justify-end gap-sm">
          <button type="button" onClick={onClose} className="ui-btn-secondary">
            Cancel
          </button>
          <button
            type="button"
            disabled={loading || targetCount === 0}
            onClick={handleStart}
            className="ui-btn-primary"
          >
            Start Queue ({targetCount.toLocaleString()})
          </button>
        </div>
      </div>
    </div>
  );
}
