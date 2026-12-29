import { useEffect, useState } from 'react';
import type { BulkLetterQueueState } from '../../hooks/useBulkLetterQueue';

interface BulkLetterProgressBannerProps {
  queue: BulkLetterQueueState;
  onPause: () => void;
  onResume: () => void;
  onRetryFailed: () => void;
  onCancel: () => void;
  onDismiss: () => void;
}

export default function BulkLetterProgressBanner({
  queue,
  onPause,
  onResume,
  onRetryFailed,
  onCancel,
  onDismiss,
}: BulkLetterProgressBannerProps) {
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (queue.status !== 'paused_offline' || !queue.nextRetryAt) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [queue.status, queue.nextRetryAt]);

  const total = queue.jobIds.length;
  const processed = Math.min(total, queue.cursor);
  const pct = total > 0 ? Math.round((processed / total) * 100) : 0;
  const retryCountdown =
    queue.status === 'paused_offline' && queue.nextRetryAt
      ? Math.max(0, Math.ceil((queue.nextRetryAt - nowMs) / 1000))
      : 0;

  let badgeText = 'Running';
  let badgeClass = 'border-warning-solid/40 bg-warning-solid/10 text-on-tier-c';
  let dotClass = 'bg-warning-solid animate-pulse';

  if (queue.status === 'paused_offline') {
    badgeText = `Paused (Offline — Retrying in ${retryCountdown}s)`;
    badgeClass = 'border-danger-solid/40 bg-danger-solid/10 text-on-tier-d';
    dotClass = 'bg-danger-solid animate-pulse';
  } else if (queue.status === 'paused_user') {
    badgeText = 'Paused';
    badgeClass = 'border-border-strong bg-surface-subtle text-on-canvas';
    dotClass = 'bg-info-solid';
  } else if (queue.status === 'completed') {
    badgeText = 'Completed';
    badgeClass = 'border-success-solid/40 bg-primary/15 text-on-tier-a';
    dotClass = 'bg-success-solid';
  } else if (queue.status === 'cancelled') {
    badgeText = 'Cancelled';
    badgeClass = 'border-warning-solid/40 bg-warning-solid/10 text-on-tier-c';
    dotClass = 'bg-warning-solid';
  }

  const isFinished = queue.status === 'completed' || queue.status === 'cancelled';

  return (
    <section
      aria-live="polite"
      className="px-md lg:px-lg py-2.5 bg-card border-b border-border-subtle flex flex-col gap-2 shrink-0"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <div className="flex flex-wrap items-center gap-sm min-w-0">
          <span
            className={`px-2 py-0.5 rounded-full border font-label text-[11px] font-medium inline-flex items-center gap-1.5 shrink-0 ${badgeClass}`}
          >
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotClass}`} />
            {badgeText}
          </span>
          <span className="font-headline text-[13px] text-on-canvas truncate">
            Bulk Letters · {queue.filterLabel}
          </span>
          <span className="font-mono text-[11.5px] text-on-surface-secondary tabular-nums">
            {processed}/{total} ({pct}%)
            {queue.activeJobId ? ` · Job #${queue.activeJobId}` : ''}
          </span>
        </div>

        <div className="flex items-center gap-xs flex-wrap shrink-0">
          <span className="font-mono text-[11px] text-on-tier-a tabular-nums">
            {queue.completedIds.length} ok
          </span>
          {queue.skippedIds.length > 0 && (
            <span className="font-mono text-[11px] text-on-surface-secondary tabular-nums">
              · {queue.skippedIds.length} skip
            </span>
          )}
          {queue.failed.length > 0 && (
            <span className="font-mono text-[11px] text-on-tier-d tabular-nums">
              · {queue.failed.length} fail
            </span>
          )}

          {queue.status === 'running' && (
            <button type="button" onClick={onPause} className="ui-btn-secondary h-7 px-2.5 text-[11.5px]">
              Pause
            </button>
          )}
          {(queue.status === 'paused_user' || queue.status === 'paused_offline') && (
            <button type="button" onClick={onResume} className="ui-btn-primary h-7 px-2.5 text-[11.5px]">
              Resume
            </button>
          )}
          {queue.failed.length > 0 && (isFinished || queue.status === 'paused_user') && (
            <button type="button" onClick={onRetryFailed} className="ui-btn-secondary h-7 px-2.5 text-[11.5px]">
              Retry Failed ({queue.failed.length})
            </button>
          )}
          {!isFinished && (
            <button type="button" onClick={onCancel} className="ui-btn-danger h-7 px-2.5 text-[11.5px]">
              Cancel
            </button>
          )}
          {isFinished && (
            <button
              type="button"
              aria-label="Dismiss bulk queue banner"
              onClick={onDismiss}
              className="w-7 h-7 rounded-xs border border-border-subtle bg-canvas text-on-surface-secondary hover:text-on-canvas inline-flex items-center justify-center text-sm"
            >
              ×
            </button>
          )}
        </div>
      </div>

      {/* Progress Bar */}
      <div className="h-1.5 rounded-full bg-surface-subtle overflow-hidden">
        <div
          className={`h-1.5 rounded-full transition-[width] duration-300 ${
            queue.status === 'paused_offline'
              ? 'bg-danger-solid'
              : queue.status === 'completed'
                ? 'bg-success-solid'
                : 'bg-warning-solid'
          }`}
          style={{ width: `${pct}%` }}
        />
      </div>

      {queue.lastError && queue.status !== 'completed' && (
        <div className="font-mono text-[11px] text-on-tier-d truncate">
          {queue.lastError}
        </div>
      )}
    </section>
  );
}
