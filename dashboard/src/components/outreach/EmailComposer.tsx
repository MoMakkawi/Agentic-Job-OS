import { Fragment, useState, type ReactNode } from 'react';
import type { OutreachAttachment, OutreachTarget } from '../../types/api';

export interface SendResultBanner {
  ok: boolean;
  status?: number;
  code?: string;
  provider?: string;
  messageId?: string;
  message?: string;
}

interface EmailComposerProps {
  selected: OutreachTarget | null;
  fromEmail: string;
  providerLabel: string;
  subject: string;
  onSubjectChange: (value: string) => void;
  body: string;
  onBodyChange: (value: string) => void;
  isDirty: boolean;
  onResetDraft: () => void;
  sending: boolean;
  lastSendResult: SendResultBanner | null;
  onDismissSendResult: () => void;
  onCopy: () => void;
  onDiscard: () => void;
  onRequestSend: () => void;
}

const TOKEN_RE = /(https?:\/\/[^\s<>()]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})/g;

function renderTokenizedLine(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  TOKEN_RE.lastIndex = 0;

  let match: RegExpExecArray | null;
  while ((match = TOKEN_RE.exec(line)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith('http://') || token.startsWith('https://')) {
      nodes.push(
        <a
          key={`${keyPrefix}-${match.index}`}
          href={token}
          target="_blank"
          rel="noopener noreferrer"
          className="text-on-tier-a underline hover:brightness-110 break-all"
        >
          {token}
        </a>,
      );
    } else {
      nodes.push(
        <a
          key={`${keyPrefix}-${match.index}`}
          href={`mailto:${token}`}
          className="text-on-tier-a underline hover:brightness-110 break-all"
        >
          {token}
        </a>,
      );
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < line.length) {
    nodes.push(line.slice(lastIndex));
  }
  return nodes;
}

function FormattedEmailBody({ text }: { text: string }) {
  const normalized = text.replace(/\r\n/g, '\n').trim();
  if (!normalized) {
    return (
      <p className="font-body text-body-md text-on-surface-secondary italic">
        Email body is empty. Switch to Edit to compose a message.
      </p>
    );
  }

  const paragraphs = normalized.split(/\n{2,}/);
  return (
    <div className="space-y-3 font-body text-body-md text-on-canvas leading-relaxed">
      {paragraphs.map((paragraph, pIdx) => {
        const lines = paragraph.split('\n');
        return (
          <p key={`p-${pIdx}`} className="break-words">
            {lines.map((line, lIdx) => (
              <Fragment key={`p-${pIdx}-l-${lIdx}`}>
                {lIdx > 0 && <br />}
                {renderTokenizedLine(line, `p-${pIdx}-l-${lIdx}`)}
              </Fragment>
            ))}
          </p>
        );
      })}
    </div>
  );
}

function attachmentKindClass(kind: OutreachAttachment['kind']): string {
  if (kind === 'PDF') {
    return 'text-on-tier-d bg-danger-solid/10 border-danger-solid/30';
  }
  if (kind === 'DOCX') {
    return 'text-on-tier-a bg-primary/15 border-success-solid/35';
  }
  return 'text-on-surface-secondary bg-surface border-border';
}

function countWords(text: string): number {
  const trimmed = text.trim();
  return trimmed ? trimmed.split(/\s+/).length : 0;
}

export default function EmailComposer({
  selected,
  fromEmail,
  providerLabel,
  subject,
  onSubjectChange,
  body,
  onBodyChange,
  isDirty,
  onResetDraft,
  sending,
  lastSendResult,
  onDismissSendResult,
  onCopy,
  onDiscard,
  onRequestSend,
}: EmailComposerProps) {
  const [mode, setMode] = useState<'edit' | 'preview'>('edit');

  const wordCount = countWords(body);
  const attachments = selected?.attachments ?? [];
  const toAddresses = selected?.to_addresses?.length
    ? selected.to_addresses
    : selected?.recipient_email
      ? [selected.recipient_email]
      : [];

  return (
    <section className="w-full lg:flex-1 lg:min-w-0 flex flex-col min-h-[480px] lg:min-h-0 bg-surface/60">
      {/* Composer Toolbar */}
      <div className="px-md lg:px-lg py-xs bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-xs sm:gap-sm shrink-0">
        <div className="flex flex-wrap items-center gap-sm min-w-0">
          <div className="ui-segment-group" role="group" aria-label="Composer mode">
            <button
              type="button"
              aria-pressed={mode === 'edit'}
              onClick={() => setMode('edit')}
              className={`ui-segment-btn ${mode === 'edit' ? 'ui-segment-btn-active' : ''}`}
            >
              Edit
            </button>
            <button
              type="button"
              aria-pressed={mode === 'preview'}
              onClick={() => setMode('preview')}
              className={`ui-segment-btn ${mode === 'preview' ? 'ui-segment-btn-active' : ''}`}
            >
              Preview
            </button>
          </div>

          <span className="font-mono text-mono-xs text-on-surface-secondary shrink-0">
            {providerLabel || 'Outlook · Graph API'}
          </span>

          <span className="font-mono text-mono-xs text-on-surface-muted tabular-nums shrink-0">
            {wordCount} {wordCount === 1 ? 'word' : 'words'}
          </span>

          {isDirty && (
            <button
              type="button"
              onClick={onResetDraft}
              className="font-mono text-[11.5px] text-on-tier-c hover:underline focus:outline-none shrink-0"
            >
              Reset
            </button>
          )}
        </div>

        <div className="flex items-center gap-sm shrink-0">
          <button type="button" onClick={onCopy} disabled={!selected} className="ui-btn-secondary">
            Copy
          </button>
          <button type="button" onClick={onDiscard} disabled={!selected || sending} className="ui-btn-danger">
            Discard
          </button>
          <button
            type="button"
            disabled={sending || !selected}
            onClick={onRequestSend}
            className="ui-btn-primary"
          >
            {sending ? 'Sending...' : 'Send'}
          </button>
        </div>
      </div>

      {/* Inline Send Verification Banner */}
      {lastSendResult && (
        <div
          role={lastSendResult.ok ? 'status' : 'alert'}
          className={`px-md lg:px-lg py-xs border-b flex items-center justify-between gap-sm shrink-0 ${
            lastSendResult.ok
              ? 'bg-primary/10 border-success-solid/35 text-on-tier-a'
              : 'bg-danger-solid/10 border-danger-solid/35 text-on-tier-d'
          }`}
        >
          <span className="font-mono text-[11.5px] break-words">
            {lastSendResult.ok
              ? `HTTP ${lastSendResult.status ?? 200} · Sent via ${lastSendResult.provider || 'provider'} · Message ID: ${lastSendResult.messageId || '—'}`
              : `HTTP ${lastSendResult.status ?? '?'}${lastSendResult.code ? ` (${lastSendResult.code})` : ''}: ${lastSendResult.message || 'Send failed'}`}
          </span>
          <button
            type="button"
            aria-label="Dismiss send status"
            onClick={onDismissSendResult}
            className="w-6 h-6 rounded-xs hover:bg-card-hover inline-flex items-center justify-center text-sm leading-none shrink-0"
          >
            ×
          </button>
        </div>
      )}

      {/* Email Envelope + Attachments + Body */}
      <div className="flex-1 overflow-y-auto p-sm sm:p-lg bg-surface/40">
        {!selected ? (
          <div className="max-w-[680px] mx-auto bg-card border border-border-subtle rounded-md px-xl py-2xl text-center font-body text-body-sm text-on-surface-secondary">
            Select a target company on the left to review and edit its outreach email.
          </div>
        ) : (
          <div className="max-w-[680px] mx-auto bg-card border border-border-subtle rounded-md shadow-popover px-md py-md sm:px-xl sm:py-lg flex flex-col gap-md text-on-canvas">
            {/* Envelope Header */}
            <div className="pb-sm border-b border-border flex flex-col gap-xs">
              <div className="flex flex-wrap items-center justify-between gap-xs text-body-sm">
                <span className="text-on-surface-secondary">
                  From: <strong className="text-on-canvas font-normal">{fromEmail || '—'}</strong>
                </span>
                <div className="flex items-center gap-xs flex-wrap">
                  {selected.language && (
                    <span className="px-1.5 py-0.5 rounded-xs border border-border bg-surface font-mono text-[10.5px] uppercase text-on-surface-secondary">
                      {selected.language}
                    </span>
                  )}
                  <span
                    className={`px-1.5 py-0.5 rounded-xs border border-border bg-surface font-mono text-[10.5px] ${
                      selected.status === 'SENT' ? 'text-on-tier-a' : 'text-on-tier-c'
                    }`}
                  >
                    {selected.status}
                  </span>
                </div>
              </div>

              <div className="flex items-center gap-sm flex-wrap">
                <span className="font-mono text-mono-xs text-on-surface-secondary w-14 shrink-0">To:</span>
                {toAddresses.length > 0 ? (
                  toAddresses.map((addr) => (
                    <span
                      key={addr}
                      className="px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-canvas"
                    >
                      {addr}
                    </span>
                  ))
                ) : (
                  <span className="font-mono text-mono-xs text-on-tier-d">No recipient email</span>
                )}
              </div>

              <div className="flex items-baseline gap-sm pt-xs">
                <span className="font-mono text-mono-xs text-on-surface-secondary w-14 shrink-0">Subject:</span>
                {mode === 'preview' ? (
                  <h2 className="flex-1 font-body text-[14px] font-semibold text-on-canvas break-words">
                    {subject || '(No subject)'}
                  </h2>
                ) : (
                  <input
                    type="text"
                    value={subject}
                    onChange={(e) => onSubjectChange(e.target.value)}
                    placeholder="Email subject line"
                    className="flex-1 bg-transparent border-0 p-0 py-0 font-body text-body-md font-medium text-on-canvas placeholder:text-on-surface-muted focus:ring-0"
                  />
                )}
              </div>

              {(selected.target_role || selected.source_url) && (
                <div className="flex flex-wrap items-center gap-sm pt-xs text-[11.5px] text-on-surface-secondary">
                  {selected.target_role && (
                    <span className="font-body">
                      Role: <span className="text-on-canvas">{selected.target_role}</span>
                    </span>
                  )}
                  {selected.source_url && (
                    <a
                      href={selected.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="font-mono text-[11px] text-on-tier-a hover:underline truncate max-w-[360px]"
                    >
                      Source ↗
                    </a>
                  )}
                </div>
              )}
            </div>

            {/* Attachments Strip */}
            <div className="pb-sm border-b border-border flex flex-col gap-xs">
              <span className="font-label text-[11px] uppercase text-on-surface-secondary">
                Attachments ({attachments.length})
              </span>
              {attachments.length > 0 ? (
                <div className="flex items-center gap-sm flex-wrap">
                  {attachments.map((att) => (
                    <div
                      key={att.path}
                      title={att.path}
                      className="px-sm py-xs rounded-sm border border-border bg-surface flex items-center gap-sm max-w-full"
                    >
                      <span
                        className={`px-1.5 py-0.5 rounded-xs border font-mono text-[10.5px] font-medium shrink-0 ${attachmentKindClass(
                          att.kind,
                        )}`}
                      >
                        {att.kind}
                      </span>
                      <div className="flex flex-col min-w-0">
                        <span className="font-mono text-mono-xs text-on-canvas max-w-[220px] truncate">
                          {att.filename}
                        </span>
                        <span className="font-mono text-[11px] text-on-surface-secondary tabular-nums">
                          {att.size_kb} KB
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <span className="font-mono text-mono-xs text-on-surface-secondary">
                  No attachments found
                </span>
              )}
            </div>

            {/* Email Body (Edit vs Preview) */}
            {mode === 'preview' ? (
              <div className="min-h-[280px] py-xs">
                <FormattedEmailBody text={body} />
              </div>
            ) : (
              <textarea
                value={body}
                onChange={(e) => onBodyChange(e.target.value)}
                aria-label="Email body"
                placeholder="Write your outreach email..."
                className="min-h-[280px] w-full resize-y bg-transparent border-0 p-0 font-body text-body-md text-on-canvas leading-relaxed placeholder:text-on-surface-muted focus:ring-0 focus:outline-none"
              />
            )}
          </div>
        )}
      </div>
    </section>
  );
}
