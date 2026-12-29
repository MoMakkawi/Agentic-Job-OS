import { useEffect, useState } from 'react';
import type { ExecutionRecord, ExecutionSourceStatus, ExecutionStep } from '../types/api';

interface PipelineStatusBannerProps {
  execution: ExecutionRecord;
  onStop: () => void;
  onDismiss?: () => void;
  stopping?: boolean;
}

const ACTIVE_STATUSES = new Set(['queued', 'running', 'cancel_requested']);

const FRIENDLY_STEP_LABELS: Record<string, string> = {
  scrape: 'Discover Jobs',
  clean: 'Filter & Clean',
  score: 'Match & Score',
  export: 'Export Excel',
  letter: 'Draft Letter',
  outreach: 'Outreach Swarm',
};

const ACTIVE_STEP_DESCRIPTIONS: Record<string, string> = {
  scrape: 'Scanning job boards & career sites',
  clean: 'Filtering roles against your criteria',
  score: 'Scoring offers against your CV',
  export: 'Building Excel workbook',
  letter: 'Writing motivation letter',
  outreach: 'Running outreach swarm',
};

function formatElapsed(totalSeconds: number): string {
  const sec = Math.max(0, Math.floor(totalSeconds));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function getFriendlyStepLabel(step: ExecutionStep): string {
  return FRIENDLY_STEP_LABELS[step.id] || step.label;
}

function formatStepDetail(step: ExecutionStep): string {
  const raw = (step.detail || '').trim();
  if (!raw) {
    if (step.status === 'running') return 'In progress...';
    if (step.status === 'completed') return 'Done';
    if (step.status === 'pending') return 'Waiting';
    if (step.status === 'cancelled') return 'Stopped';
    if (step.status === 'failed') return 'Failed';
    return step.status;
  }
  const low = raw.toLowerCase();
  if (low === 'pending') return 'Waiting';
  if (low === 'done' || low === 'completed') return 'Done';
  if (low === 'in progress...') return 'In progress...';
  return raw;
}

function getStepProgressPct(step: ExecutionStep, sources: ExecutionSourceStatus[]): number {
  if (step.status === 'completed') return 100;
  if (step.status !== 'running') return 0;

  const raw = (step.detail || '').trim();
  const pctMatch = /(\d+(?:\.\d+)?)\s*%/.exec(raw);
  if (pctMatch) {
    return Math.min(100, Math.max(0, Math.round(Number(pctMatch[1]))));
  }

  const ratioMatch = /(\d+)\s*\/\s*(\d+)/.exec(raw);
  if (ratioMatch) {
    const num = Number(ratioMatch[1]);
    const den = Number(ratioMatch[2]);
    if (den > 0) {
      return Math.min(100, Math.max(0, Math.round((num / den) * 100)));
    }
  }

  if (step.id === 'scrape' && sources.length > 0) {
    let total = 0;
    for (const src of sources) {
      if (src.status === 'done') {
        total += 1;
      } else {
        const srcRatio = /(\d+)\s*\/\s*(\d+)/.exec((src.detail || '').trim());
        if (srcRatio) {
          const num = Number(srcRatio[1]);
          const den = Number(srcRatio[2]);
          if (den > 0) {
            total += Math.min(1, Math.max(0, num / den));
          }
        }
      }
    }
    return Math.min(100, Math.max(0, Math.round((total / sources.length) * 100)));
  }

  return 0;
}

function formatSourceDetail(detail: string, status: ExecutionSourceStatus['status']): string {
  const raw = (detail || '').trim();
  if (!raw) {
    if (status === 'done') return 'Done';
    if (status === 'warning') return 'Needs attention';
    if (status === 'running') return 'Scanning';
    return 'Waiting';
  }
  const low = raw.toLowerCase();
  if (low === 'starting...' || low === 'starting') return 'Starting';
  if (low === 'reading sitemap') return 'Reading sitemap';
  if (low === 'blocked/paused') return 'Paused';
  if (low === 'stopped early') return 'Stopped early';

  const pageMatch = /^p(\d+\/\d+)$/i.exec(raw);
  if (pageMatch) return `Page ${pageMatch[1]}`;

  const sitemapMatch = /^sitemap\s+(\d+\/\d+)$/i.exec(raw);
  if (sitemapMatch) return `Sitemap ${sitemapMatch[1]}`;

  const ratioMatch = /^(\d+\/\d+)$/.exec(raw);
  if (ratioMatch) return `${ratioMatch[1]} offers`;

  const collectedMatch = /^(\d+)\s+collected$/i.exec(raw);
  if (collectedMatch) return `${collectedMatch[1]} found`;

  return raw;
}

function statusBadgeStyle(status: string): { label: string; dot: string; badge: string } {
  switch (status) {
    case 'queued':
      return {
        label: 'Queued',
        dot: 'bg-warning-solid animate-pulse',
        badge: 'border-warning-solid/40 bg-warning-solid/10 text-on-tier-c',
      };
    case 'running':
      return {
        label: 'Running',
        dot: 'bg-warning-solid animate-pulse',
        badge: 'border-warning-solid/40 bg-warning-solid/10 text-on-tier-c',
      };
    case 'cancel_requested':
      return {
        label: 'Stopping',
        dot: 'bg-danger-solid animate-pulse',
        badge: 'border-danger-solid/40 bg-danger-solid/10 text-on-tier-d',
      };
    case 'completed':
      return {
        label: 'Completed',
        dot: 'bg-success-solid',
        badge: 'border-success-solid/40 bg-success-solid/10 text-on-tier-a',
      };
    case 'cancelled':
      return {
        label: 'Cancelled',
        dot: 'bg-warning-solid',
        badge: 'border-warning-solid/40 bg-warning-solid/10 text-on-tier-c',
      };
    case 'failed':
      return {
        label: 'Failed',
        dot: 'bg-danger-solid',
        badge: 'border-danger-solid/40 bg-danger-solid/10 text-on-tier-d',
      };
    default:
      return {
        label: status.charAt(0).toUpperCase() + status.slice(1),
        dot: 'bg-border-strong',
        badge: 'border-border bg-surface-subtle text-on-surface-secondary',
      };
  }
}

function buildSummarySubtitle(
  execution: ExecutionRecord,
  steps: ExecutionStep[],
  sources: ExecutionSourceStatus[],
): string {
  const progress = execution.progress;
  const isActive = ACTIVE_STATUSES.has(execution.status);
  const counters = progress?.counters ?? {};

  if (execution.status === 'queued') {
    return 'Waiting for worker to start';
  }
  if (execution.status === 'cancel_requested') {
    return 'Stopping active tasks and saving progress...';
  }
  if (execution.status === 'failed') {
    return execution.error_message || 'Run encountered an error';
  }
  if (execution.status === 'cancelled') {
    return execution.error_message || 'Stopped by user';
  }
  if (execution.status === 'completed') {
    const parts: string[] = [];
    if (counters.new && counters.new > 0) parts.push(`+${counters.new} new`);
    if (counters.cleaned && counters.cleaned > 0) parts.push(`${counters.cleaned} cleaned`);
    if (counters.shortlisted && counters.shortlisted > 0) {
      parts.push(`${counters.shortlisted} shortlisted`);
    } else if (counters.scored && counters.scored > 0) {
      parts.push(`${counters.scored} scored`);
    }
    return parts.length > 0 ? parts.join(' · ') : 'All steps finished cleanly';
  }

  if (isActive && progress) {
    const runningStep = steps.find((s) => s.status === 'running') ?? steps[Math.max(0, progress.stage_index - 1)];
    const stepDesc =
      (runningStep && ACTIVE_STEP_DESCRIPTIONS[runningStep.id]) ||
      (runningStep ? getFriendlyStepLabel(runningStep) : progress.stage_label);
    if (progress.total_stages > 1 && progress.stage_index > 0) {
      return `Step ${progress.stage_index} of ${progress.total_stages} · ${stepDesc}`;
    }
    if (runningStep?.id === 'scrape' && sources.length > 0) {
      const doneCount = sources.filter((s) => s.status === 'done').length;
      return `${stepDesc} · ${doneCount}/${sources.length} sources done`;
    }
    return stepDesc;
  }

  return '';
}

function renderStepIcon(step: ExecutionStep, index: number) {
  if (step.status === 'completed') {
    return (
      <span className="w-5 h-5 rounded-full bg-success-solid/15 border border-success-solid/50 text-on-tier-a inline-flex items-center justify-center shrink-0">
        <svg className="w-3 h-3" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M2.5 6.2L5 8.7L9.5 3.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </span>
    );
  }
  if (step.status === 'running') {
    return (
      <span className="w-5 h-5 rounded-full bg-warning-solid/15 border border-warning-solid/60 inline-flex items-center justify-center shrink-0">
        <span className="w-2 h-2 rounded-full bg-warning-solid animate-pulse" />
      </span>
    );
  }
  if (step.status === 'failed' || step.status === 'cancelled') {
    return (
      <span className="w-5 h-5 rounded-full bg-danger-solid/15 border border-danger-solid/60 text-on-tier-d font-mono text-[10px] leading-none font-semibold inline-flex items-center justify-center shrink-0">
        !
      </span>
    );
  }
  return (
    <span className="w-5 h-5 rounded-full bg-surface-subtle border border-border text-on-surface-secondary font-mono text-[10px] leading-none inline-flex items-center justify-center shrink-0">
      {index + 1}
    </span>
  );
}

function sourceDotClass(src: ExecutionSourceStatus): string {
  if (src.status === 'done') return 'bg-success-solid';
  if (src.status === 'warning') return 'bg-warning-solid';
  if (src.status === 'running') return 'bg-warning-solid animate-pulse';
  return 'bg-border-strong';
}

export default function PipelineStatusBanner({
  execution,
  onStop,
  onDismiss,
  stopping = false,
}: PipelineStatusBannerProps) {
  const isActive = ACTIVE_STATUSES.has(execution.status);
  const progress = execution.progress;
  const workflowLabel = progress?.workflow_label || execution.target_id;
  const steps: ExecutionStep[] = progress?.steps ?? [];
  const sources: ExecutionSourceStatus[] = progress?.sources ?? [];

  const [tickNow, setTickNow] = useState(() => Date.now());

  useEffect(() => {
    if (!isActive) return;
    const id = window.setInterval(() => setTickNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [isActive]);

  let elapsedSec = progress?.elapsed_sec ?? 0;
  if (isActive && execution.started_at) {
    const startMs = Date.parse(execution.started_at);
    if (!Number.isNaN(startMs)) {
      elapsedSec = Math.max(elapsedSec, (tickNow - startMs) / 1000);
    }
  }

  const badge = statusBadgeStyle(execution.status);
  const subtitle = buildSummarySubtitle(execution, steps, sources);
  const doneSourcesCount = sources.filter((s) => s.status === 'done').length;

  const gridColsClass =
    steps.length >= 3
      ? 'grid-cols-1 sm:grid-cols-3'
      : steps.length === 2
        ? 'grid-cols-1 sm:grid-cols-2'
        : 'grid-cols-1';

  return (
    <section
      id="pipeline-status-banner"
      aria-live="polite"
      className="bg-surface/90 border-b border-border-subtle shrink-0"
    >
      {/* Header Row */}
      <div className="px-md lg:px-lg py-2.5 flex flex-wrap items-center justify-between gap-sm">
        <div className="flex items-center gap-sm flex-wrap min-w-0">
          <span
            className={`px-2 py-0.5 rounded-full border font-label text-[11px] font-medium inline-flex items-center gap-1.5 shrink-0 ${badge.badge}`}
          >
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${badge.dot}`} />
            {badge.label}
          </span>

          <div className="flex items-baseline gap-2 min-w-0 flex-wrap">
            <span className="font-headline text-[13.5px] text-on-canvas truncate">
              {workflowLabel}
            </span>
            {subtitle && (
              <span className="font-body text-[12px] text-on-surface-secondary truncate">
                {subtitle}
              </span>
            )}
          </div>
        </div>

        <div className="flex items-center gap-sm shrink-0">
          <span
            className="font-mono text-mono-xs text-on-surface-secondary tabular-nums px-1.5 py-0.5 rounded-xs bg-canvas border border-border"
            title="Elapsed time"
          >
            {formatElapsed(elapsedSec)}
          </span>

          {isActive ? (
            <button
              type="button"
              disabled={stopping || execution.status === 'cancel_requested'}
              onClick={onStop}
              className="h-7 px-2.5 rounded-xs border border-danger-solid/40 bg-surface-subtle font-label text-[12px] text-on-tier-d hover:bg-surface-hover disabled:opacity-50"
            >
              {execution.status === 'cancel_requested' || stopping ? 'Stopping...' : 'Stop'}
            </button>
          ) : (
            onDismiss && (
              <button
                type="button"
                aria-label="Dismiss status banner"
                onClick={onDismiss}
                className="h-7 w-7 rounded-xs border border-border bg-canvas font-mono text-[12px] text-on-surface-secondary hover:text-on-canvas hover:bg-surface-hover inline-flex items-center justify-center"
              >
                ×
              </button>
            )
          )}
        </div>
      </div>

      {/* Visual Step Rail */}
      {steps.length > 0 && (
        <div className={`px-md lg:px-lg pb-2.5 grid ${gridColsClass} gap-2`}>
          {steps.map((step, idx) => {
            const isStepRunning = step.status === 'running';
            const isStepDone = step.status === 'completed';
            const isStepErr = step.status === 'failed' || step.status === 'cancelled';
            const stepPct = getStepProgressPct(step, sources);
            return (
              <div
                key={step.id}
                className={`relative overflow-hidden px-3 py-2 rounded-md border flex items-center justify-between gap-sm transition-colors duration-150 shadow-card ${
                  isStepRunning
                    ? 'border-warning-solid/50 bg-card'
                    : isStepDone
                      ? 'border-border-subtle bg-card'
                      : isStepErr
                        ? 'border-danger-solid/40 bg-danger-solid/[0.06]'
                        : 'border-border-subtle bg-card/70'
                }`}
              >
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-y-0 left-0 z-0 bg-gradient-to-r from-warning-solid/[0.22] via-warning-solid/[0.14] to-warning-solid/[0.08] transition-[width] duration-500 ease-out"
                  style={{ width: `${stepPct}%` }}
                />
                <div className="relative z-10 flex items-center gap-2.5 min-w-0">
                  {renderStepIcon(step, idx)}
                  <div className="flex flex-col min-w-0">
                    <span
                      className={`font-label text-[12.5px] leading-tight truncate ${
                        isStepRunning || isStepDone ? 'text-on-canvas' : 'text-on-surface-secondary'
                      }`}
                    >
                      {getFriendlyStepLabel(step)}
                    </span>
                    <span
                      className={`font-body text-[11px] leading-tight truncate ${
                        isStepDone
                          ? 'text-on-tier-a'
                          : isStepRunning
                            ? 'text-on-tier-c'
                            : isStepErr
                              ? 'text-on-tier-d'
                              : 'text-on-surface-secondary opacity-70'
                      }`}
                    >
                      {formatStepDetail(step)}
                    </span>
                  </div>
                </div>
                {isStepRunning && (
                  <span className="relative z-10 font-mono text-[11.5px] text-on-tier-c tabular-nums shrink-0">
                    {stepPct}%
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Compact Scannable Source Strip */}
      {sources.length > 0 && (
        <div className="px-md lg:px-lg py-2 border-t border-border-subtle bg-canvas/40 flex items-center gap-2 flex-wrap">
          <span className="font-label text-[11px] uppercase tracking-wider text-on-surface-secondary whitespace-nowrap shrink-0 mr-0.5">
            Sources ({doneSourcesCount}/{sources.length})
          </span>
          {sources.map((src) => (
            <span
              key={src.key}
              className={`h-6 px-2.5 rounded-full border bg-card font-body text-[11.5px] tabular-nums inline-flex items-center gap-1.5 ${
                src.status === 'warning'
                  ? 'border-warning-solid/45 text-on-tier-c'
                  : src.status === 'done'
                    ? 'border-success-solid/30 text-on-canvas'
                    : src.status === 'running'
                      ? 'border-border-strong text-on-canvas'
                      : 'border-border-subtle text-on-surface-secondary'
              }`}
              title={`${src.label}: ${formatSourceDetail(src.detail, src.status)}`}
            >
              <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${sourceDotClass(src)}`} />
              <span className="font-medium">{src.label}</span>
              <span className="text-on-surface-secondary font-mono text-[10.5px]">
                {formatSourceDetail(src.detail, src.status)}
              </span>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}
