import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api/client';
import type { JobDetail, JobLetter } from '../types/api';

function formatAgeDays(dateStr: string): string {
  if (!dateStr) return '—';
  const dt = new Date(dateStr);
  if (Number.isNaN(dt.getTime())) return '—';
  const diffDays = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 86_400_000));
  return `${diffDays}d ago`;
}

export default function JobDetailPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const [job, setJob] = useState<JobDetail | null>(null);
  const [letter, setLetter] = useState<JobLetter | null>(null);
  const [statusMsg, setStatusMsg] = useState('');
  const [statusIsError, setStatusIsError] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);

  const bodyEditorRef = useRef<HTMLDivElement>(null);
  const [subjectText, setSubjectText] = useState('');

  const loadData = useCallback(async (): Promise<JobLetter | null> => {
    if (!jobId) return null;
    const [j, l] = await Promise.all([api.getJob(jobId), api.getJobLetter(jobId)]);
    setJob(j);
    setLetter(l);
    setSubjectText(l.subject || '');
    setStatusIsError(false);
    setStatusMsg(l.filename || 'Unsaved draft');
    return l;
  }, [jobId]);

  useEffect(() => {
    loadData().catch(() => {
      setStatusIsError(true);
      setStatusMsg('Failed to load job details');
    });
  }, [loadData]);

  useEffect(() => {
    if (job?.title) {
      document.title = job.company ? `${job.title} · ${job.company}` : job.title;
    }
    return () => {
      document.title = 'Agentic Job OS';
    };
  }, [job?.title, job?.company]);

  const handleStateChange = async (newStatus: string) => {
    if (!job) return;
    try {
      const updated = await api.updateJobStatus(job.id, newStatus);
      setJob(updated);
    } catch (err) {
      setStatusIsError(true);
      setStatusMsg(err instanceof Error ? err.message : 'Status update failed');
    }
  };

  const getParagraphsFromEditor = (): string[] => {
    if (!bodyEditorRef.current) return letter?.paragraphs ?? [];
    const paras = Array.from(bodyEditorRef.current.querySelectorAll('p'))
      .map((p) => (p.innerText || '').trim())
      .filter(Boolean);
    if (paras.length > 0) return paras;
    return (bodyEditorRef.current.innerText || '')
      .split(/\n{2,}/)
      .map((s) => s.trim())
      .filter(Boolean);
  };

  const handleCopy = () => {
    const text = bodyEditorRef.current?.innerText || '';
    if (navigator.clipboard) navigator.clipboard.writeText(text);
    setStatusIsError(false);
    setStatusMsg('Copied to clipboard · just now');
  };

  const handleSaveDocx = async () => {
    if (!job || !letter) return;
    try {
      setStatusIsError(false);
      setStatusMsg('Saving .docx...');
      const paragraphs = getParagraphsFromEditor();
      const saved = await api.saveJobLetter(job.id, {
        recipient_company: letter.recipient.company || job.company,
        recipient_team: letter.recipient.team || 'Hiring Team',
        recipient_location: letter.recipient.location || job.location,
        date_line: letter.date_line,
        subject: subjectText || letter.subject,
        paragraphs: paragraphs.length > 0 ? paragraphs : [''],
        language: letter.language,
      });
      setLetter(saved);
      setStatusIsError(false);
      setStatusMsg(`Saved ${saved.filename} · just now`);
      const refreshed = await api.getJob(job.id);
      setJob(refreshed);
    } catch (err) {
      setStatusIsError(true);
      setStatusMsg(err instanceof Error ? err.message : 'Failed to save .docx');
    }
  };

  const handleRegenerate = async () => {
    if (!job) return;
    try {
      setIsGenerating(true);
      setStatusIsError(false);
      setStatusMsg('Queueing regeneration...');
      const accepted = await api.runAgent('motivation_letter', {
        job_identifier: job.url || String(job.id),
        force: true,
        update_status: true,
      });
      if (!accepted.execution_id) {
        setStatusIsError(false);
        setStatusMsg('Regeneration queued');
        setIsGenerating(false);
        return;
      }
      setStatusIsError(false);
      setStatusMsg('Generating letter...');
      const start = Date.now();
      while (Date.now() - start < 180_000) {
        await new Promise((r) => setTimeout(r, 1500));
        const st = await api.getExecution(accepted.execution_id);
        if (st.status === 'completed') {
          const res = st.result as { generated?: number; errors?: string[] } | null;
          const refreshedLetter = await loadData();
          if (Number(res?.generated ?? 0) === 0) {
            const firstErr = Array.isArray(res?.errors) && res.errors.length > 0 ? res.errors[0] : null;
            setStatusIsError(true);
            setStatusMsg(firstErr || 'Generation completed with 0 letters saved');
          } else if (!refreshedLetter?.exists || (refreshedLetter.paragraphs?.length ?? 0) === 0) {
            setStatusIsError(true);
            setStatusMsg('Generated file could not be loaded for this job — check logs');
          } else {
            setStatusIsError(false);
            setStatusMsg('Regenerated · just now');
          }
          break;
        }
        if (st.status === 'failed' || st.status === 'cancelled') {
          setStatusIsError(true);
          setStatusMsg(st.error_message || `Generation ${st.status}`);
          break;
        }
      }
    } catch (err) {
      setStatusIsError(true);
      setStatusMsg(err instanceof Error ? err.message : 'Regeneration failed');
    } finally {
      setIsGenerating(false);
    }
  };

  const subscores = job?.evaluation?.subscores || {};
  const breakdownRows: Array<{ label: string; value: string; pct: number }> = [
    {
      label: 'TF-IDF Cosine',
      value: subscores.semantic !== undefined ? (subscores.semantic / 100).toFixed(2) : '—',
      pct: Math.min(100, Math.max(0, subscores.semantic ?? 0)),
    },
    {
      label: 'Must-Have Skills',
      value: subscores.skills !== undefined ? `${Math.round(subscores.skills / 10)}/10` : '—',
      pct: Math.min(100, Math.max(0, subscores.skills ?? 0)),
    },
    {
      label: 'Title Fit',
      value: subscores.title !== undefined ? (subscores.title / 100).toFixed(2) : '—',
      pct: Math.min(100, Math.max(0, subscores.title ?? 0)),
    },
    {
      label: 'Experience Fit',
      value: subscores.experience !== undefined ? (subscores.experience / 100).toFixed(2) : '—',
      pct: Math.min(100, Math.max(0, subscores.experience ?? 0)),
    },
    {
      label: 'Language Fit',
      value: subscores.language !== undefined ? (subscores.language / 100).toFixed(2) : '—',
      pct: Math.min(100, Math.max(0, subscores.language ?? 0)),
    },
  ];

  const strengths = job?.evaluation?.strengths ?? [];
  const missing = job?.evaluation?.missing_keywords ?? [];
  const gatePassed = job?.cleaning ? job.cleaning.decision !== 'FILTERED_OUT' : job?.status !== 'FILTERED_OUT';

  return (
    <>
      {/* Top Breadcrumb & Action Bar (44px on desktop, wraps cleanly on mobile) */}
      <header className="min-h-[44px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm lg:gap-md shrink-0">
        <div className="flex items-center gap-sm lg:gap-md min-w-0">
          <Link to="/" className="font-mono text-mono-xs text-on-surface-secondary hover:text-on-surface shrink-0">
            &lt;- Overview
          </Link>
          <span className="text-border">|</span>
          <span className="font-headline text-headline-md text-on-canvas truncate">
            {job ? `${job.title} · ${job.company}` : 'Loading job...'}
          </span>
          {job && (
            <span className="font-mono text-mono-xs text-on-tier-a shrink-0 tabular-nums hidden sm:inline">
              {job.match_score !== null ? job.match_score.toFixed(1) : '—'}
              {job.tier ? ` · Tier ${job.tier}` : ''}
            </span>
          )}
        </div>

        <div className="flex items-center gap-xs sm:gap-sm flex-wrap shrink-0">
          <a
            href={job?.url || '#'}
            target="_blank"
            rel="noreferrer"
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
          >
            <span>Open Posting</span>
          </a>
          <select
            aria-label="Job State"
            value={job?.status || 'SHORTLISTED'}
            onChange={(e) => handleStateChange(e.target.value)}
            className="ui-select"
          >
            <option value="NEW">New</option>
            <option value="CLEANED">Cleaned</option>
            <option value="SCORED">Scored</option>
            <option value="SHORTLISTED">Shortlisted</option>
            <option value="DRAFTED">Drafted</option>
            <option value="APPLIED">Applied</option>
            <option value="FILTERED_OUT">Filtered Out</option>
            <option value="REJECTED">Rejected</option>
          </select>
          <button
            type="button"
            onClick={() => handleStateChange('APPLIED')}
            className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90 inline-flex items-center"
          >
            <span>Mark Applied</span>
          </button>
        </div>
      </header>

      {/* Split: Stacked on mobile, 42%/58% on desktop */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-y-auto lg:overflow-hidden">
        {/* Left 42%: Job Details & Score Breakdown */}
        <section className="w-full lg:w-[42%] border-b lg:border-b-0 lg:border-r border-border lg:overflow-y-auto divide-y divide-border shrink-0 lg:shrink">
          <div className="px-lg py-md flex flex-col gap-sm">
            <div className="flex flex-wrap items-center gap-xs font-mono text-mono-xs tabular-nums">
              <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-surface-secondary inline-flex items-center gap-xs">
                <span>#{job?.id ?? '—'}</span>
              </span>
              <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-canvas inline-flex items-center gap-xs">
                <svg className="w-3 h-3 text-on-surface-secondary" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <rect x="2" y="4" width="12" height="9" rx="1" />
                  <path d="M5.5 4V2.5h5V4" />
                </svg>
                <span>{job?.contract_type || '—'}</span>
              </span>
              <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-canvas inline-flex items-center gap-xs">
                <svg className="w-3 h-3 text-on-surface-secondary" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <path d="M8 14s4.5-3.6 4.5-7.5a4.5 4.5 0 1 0-9 0C3.5 10.4 8 14 8 14Z" />
                  <circle cx="8" cy="6.5" r="1.25" />
                </svg>
                <span>{job?.location || 'France'}</span>
              </span>
              {job?.work_mode && (
                <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-canvas inline-flex items-center gap-xs">
                  <span>{job.work_mode}</span>
                </span>
              )}
              <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-canvas inline-flex items-center gap-xs uppercase">
                <span>{(job?.language || '—').slice(0, 2)}</span>
              </span>
              <a
                href={job?.url || '#'}
                target="_blank"
                rel="noreferrer"
                className="px-sm py-1 rounded-xs border border-border bg-surface-subtle text-on-canvas hover:border-border-strong inline-flex items-center gap-xs"
              >
                <span>{job?.source || 'source'}</span>
                <svg className="w-3 h-3 text-on-surface-secondary" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <path d="M6 3.5H3.5v9h9V10" />
                  <path d="M9.5 3.5h3v3" />
                  <path d="M7.5 8.5L12.5 3.5" />
                </svg>
              </a>
              <span className="px-sm py-1 rounded-xs border border-border bg-surface text-on-surface-secondary inline-flex items-center gap-xs">
                <span>{formatAgeDays(job?.posted_date || job?.fetched_at || '')}</span>
              </span>
            </div>
            <div className="flex items-center gap-xs font-mono text-mono-xs tabular-nums">
              <span
                className={`px-sm py-1 rounded-xs border ${
                  gatePassed
                    ? 'border-success-solid/40 bg-primary/15 text-on-tier-a'
                    : 'border-danger-solid/40 bg-surface-subtle text-on-tier-d'
                }`}
              >
                gate · {gatePassed ? 'Passed' : 'Filtered'}
              </span>
              <span className="text-on-surface-secondary truncate">
                {job?.cleaning?.reason || job?.years_required || 'No blockers detected'}
              </span>
            </div>
          </div>

          <div className="px-lg py-md flex flex-col gap-sm">
            <div className="flex items-center justify-between">
              <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                Local Score Breakdown
              </span>
              <span className="font-mono text-mono-sm text-on-tier-a tabular-nums">
                {job?.match_score !== null && job?.match_score !== undefined
                  ? `${job.match_score.toFixed(1)} / 100`
                  : '—'}
              </span>
            </div>

            <div className="flex flex-col gap-xs font-mono text-mono-xs tabular-nums">
              {breakdownRows.map((row) => (
                <div key={row.label} className="flex items-center gap-md">
                  <span className="w-32 text-on-surface-secondary">{row.label}</span>
                  <div className="flex-1 h-1 bg-surface-subtle">
                    <div
                      className={`h-1 ${row.pct >= 65 ? 'bg-success-solid' : row.pct >= 45 ? 'bg-warning-solid' : 'bg-info-solid'}`}
                      style={{ width: `${row.pct}%` }}
                    />
                  </div>
                  <span className="w-10 text-right text-on-canvas">{row.value}</span>
                </div>
              ))}
            </div>
          </div>

          <div className="px-lg py-md flex flex-col gap-xs font-mono text-mono-xs">
            <div className="flex gap-sm">
              <span className="text-on-tier-a w-20 shrink-0">Matched:</span>
              <span className="text-on-canvas">
                {strengths.length > 0 ? strengths.map((s) => s.replace(/^Matched skill:\s*/i, '')).join(', ') : '—'}
              </span>
            </div>
            <div className="flex gap-sm">
              <span className="text-on-surface-secondary w-20 shrink-0">Missing:</span>
              <span className="text-on-surface-secondary">
                {missing.length > 0 ? missing.join(', ') : 'None flagged'}
              </span>
            </div>
          </div>

          <div className="px-lg py-md flex flex-col gap-sm">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Job Description &amp; Requirements
            </span>
            <div className="font-body text-[13.5px] text-on-canvas leading-6 whitespace-pre-line">
              {job?.description || 'No description stored for this offer.'}
            </div>
          </div>
        </section>

        {/* Right 58%: Dark-Mode Word Motivation Letter Editor */}
        <section className="w-full lg:w-[58%] flex flex-col min-h-[480px] lg:min-h-0 bg-surface">
          {/* Word-Style Ribbon / Formatting Bar */}
          <div className="px-md lg:px-lg py-xs bg-surface border-b border-border flex flex-wrap items-center justify-between gap-xs sm:gap-sm shrink-0">
            <div className="flex items-center gap-xs min-w-0">
              <button
                type="button"
                onClick={() => document.execCommand('bold')}
                className="w-7 h-7 rounded-xs border border-border bg-canvas text-on-canvas font-mono text-mono-xs hover:bg-surface-hover"
                title="Bold"
              >
                B
              </button>
              <button
                type="button"
                onClick={() => document.execCommand('italic')}
                className="w-7 h-7 rounded-xs border border-border bg-canvas text-on-canvas font-mono text-mono-xs italic hover:bg-surface-hover"
                title="Italic"
              >
                I
              </button>
              <button
                type="button"
                onClick={() => document.execCommand('underline')}
                className="w-7 h-7 rounded-xs border border-border bg-canvas text-on-canvas font-mono text-mono-xs underline hover:bg-surface-hover"
                title="Underline"
              >
                U
              </button>
              <span className="mx-xs text-border">|</span>
              <span className="font-mono text-mono-xs text-on-surface-secondary shrink-0">
                Georgia · 11pt · A4
              </span>
              <span
                className={`ml-sm font-mono text-mono-xs truncate ${
                  statusIsError ? 'text-on-tier-d' : 'text-on-tier-a'
                }`}
              >
                {statusMsg}
              </span>
            </div>

            <div className="flex items-center gap-sm shrink-0">
              <button
                type="button"
                onClick={handleCopy}
                className="h-8 px-sm rounded-xs bg-canvas text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
              >
                <span>Copy</span>
              </button>
              <button
                type="button"
                disabled={isGenerating}
                onClick={handleRegenerate}
                className="h-8 px-sm rounded-xs bg-canvas text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover disabled:opacity-50 inline-flex items-center"
              >
                <span>{isGenerating ? 'Generating...' : 'Regenerate'}</span>
              </button>
              <button
                type="button"
                onClick={handleSaveDocx}
                className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90 inline-flex items-center"
              >
                <span>Save .docx</span>
              </button>
            </div>
          </div>

          {/* Dark-Mode Word Document Sheet */}
          <div className="flex-1 overflow-y-auto p-sm sm:p-lg bg-surface">
            <div className="word-doc max-w-[680px] mx-auto bg-canvas border border-border px-md py-md sm:px-xl sm:py-lg flex flex-col gap-md text-on-canvas">
              {/* Header Block */}
              <div className="pb-sm border-b-2 border-border-strong flex flex-col gap-xs">
                <div className="text-headline-lg font-semibold text-on-canvas">
                  {letter?.header.full_name || 'Candidate'}
                </div>
                <div className="text-body-sm text-on-surface-secondary">
                  {[letter?.header.phone, letter?.header.email, letter?.header.location]
                    .filter(Boolean)
                    .join('  |  ')}
                </div>
                {(letter?.header.linkedin || letter?.header.github) && (
                  <div className="text-body-sm text-on-surface-secondary">
                    {[letter?.header.linkedin, letter?.header.github]
                      .filter(Boolean)
                      .map((link, idx) => (
                        <span key={link}>
                          {idx > 0 ? '  |  ' : ''}
                          <span className="underline">{link}</span>
                        </span>
                      ))}
                  </div>
                )}
              </div>

              {/* Recipient (Left) & Date (Right) */}
              <div className="flex items-start justify-between text-body-sm">
                <div className="flex flex-col">
                  <strong className="text-on-canvas">{letter?.recipient.company || job?.company}</strong>
                  <span className="text-on-surface-secondary">{letter?.recipient.team || 'Hiring Team'}</span>
                  <span className="text-on-surface-secondary">{letter?.recipient.location || job?.location}</span>
                </div>
                <div className="text-on-surface-secondary">{letter?.date_line || ''}</div>
              </div>

              {/* Subject Line + Rule */}
              <div className="pb-xs border-b border-border text-body-md flex items-center gap-xs">
                <strong className="text-on-canvas shrink-0">Subject:</strong>
                <input
                  type="text"
                  value={subjectText}
                  onChange={(e) => setSubjectText(e.target.value)}
                  className="flex-1 bg-transparent border-0 p-0 py-0 text-body-md text-on-canvas focus:ring-0"
                />
              </div>

              {/* Editable Letter Body */}
              <div
                key={`${letter?.filename || 'empty'}-${letter?.updated_at || ''}`}
                ref={bodyEditorRef}
                contentEditable
                suppressContentEditableWarning
                className="flex flex-col gap-sm text-body-md leading-relaxed text-on-canvas focus:outline-none min-h-[260px]"
              >
                {letter?.paragraphs && letter.paragraphs.length > 0 ? (
                  letter.paragraphs.map((p, i) => <p key={`${letter.filename}-${i}`}>{p}</p>)
                ) : (
                  <>
                    <p>{letter?.language === 'fr' ? 'Madame, Monsieur,' : 'Dear Hiring Team,'}</p>
                    <p className="text-on-surface-secondary">
                      No motivation letter generated yet for this offer. Click Regenerate to draft one via your LLM provider, or type directly here and click Save .docx.
                    </p>
                  </>
                )}
              </div>
            </div>
          </div>
        </section>
      </div>
    </>
  );
}
