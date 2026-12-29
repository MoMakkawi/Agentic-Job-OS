import { useEffect } from 'react';
import type { OutreachAttachment } from '../../types/api';

export interface ModalSendError {
  status?: number;
  code?: string;
  message: string;
}

interface SendConfirmModalProps {
  open: boolean;
  fromEmail: string;
  toAddresses: string[];
  subject: string;
  providerLabel: string;
  attachments: OutreachAttachment[];
  bodyPreview: string;
  sending: boolean;
  error: ModalSendError | null;
  onCancel: () => void;
  onConfirm: () => void;
}

export default function SendConfirmModal({
  open,
  fromEmail,
  toAddresses,
  subject,
  providerLabel,
  attachments,
  bodyPreview,
  sending,
  error,
  onCancel,
  onConfirm,
}: SendConfirmModalProps) {
  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !sending) {
        onCancel();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [open, sending, onCancel]);

  if (!open) return null;

  const snippet = bodyPreview.trim().slice(0, 240);
  const isTruncated = bodyPreview.trim().length > 240;

  return (
    <div className="fixed inset-0 z-50 bg-black/65 backdrop-blur-[1px] flex items-center justify-center p-md">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="send-confirm-modal-title"
        className="ui-card shadow-popover w-full max-w-lg flex flex-col overflow-hidden"
      >
        <div className="px-lg py-md bg-surface border-b border-border-subtle flex items-center justify-between gap-sm">
          <div>
            <h2 id="send-confirm-modal-title" className="font-headline text-headline-md text-on-canvas">
              Confirm Email Send
            </h2>
            <p className="font-body text-body-sm text-on-surface-secondary">
              Review recipient details and attachments before sending via {providerLabel || 'configured provider'}.
            </p>
          </div>
          <button
            type="button"
            aria-label="Close modal"
            disabled={sending}
            onClick={onCancel}
            className="w-7 h-7 rounded-xs text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover disabled:opacity-50 inline-flex items-center justify-center text-lg leading-none"
          >
            ×
          </button>
        </div>

        <div className="p-lg flex flex-col gap-md">
          <dl className="grid grid-cols-[88px_1fr] gap-x-sm gap-y-xs text-body-sm">
            <dt className="font-mono text-mono-xs text-on-surface-secondary">From</dt>
            <dd className="font-mono text-mono-xs text-on-canvas break-all">{fromEmail || '—'}</dd>

            <dt className="font-mono text-mono-xs text-on-surface-secondary">To</dt>
            <dd className="font-mono text-mono-xs text-on-canvas break-all">
              {toAddresses.length > 0 ? toAddresses.join(', ') : '—'}
            </dd>

            <dt className="font-mono text-mono-xs text-on-surface-secondary">Subject</dt>
            <dd className="font-body text-body-sm font-medium text-on-canvas break-words">{subject || '—'}</dd>

            <dt className="font-mono text-mono-xs text-on-surface-secondary">Provider</dt>
            <dd className="font-mono text-mono-xs text-on-surface-secondary">{providerLabel || 'Outlook · Graph API'}</dd>

            <dt className="font-mono text-mono-xs text-on-surface-secondary">Attachments</dt>
            <dd className="flex flex-col gap-1">
              <span className="font-mono text-mono-xs text-on-canvas">
                {attachments.length} {attachments.length === 1 ? 'attachment' : 'attachments'}
              </span>
              {attachments.length > 0 && (
                <ul className="flex flex-col gap-1">
                  {attachments.map((att) => (
                    <li
                      key={att.path}
                      className="flex items-center gap-xs font-mono text-[11px] text-on-surface-secondary"
                    >
                      <span
                        className={
                          att.kind === 'PDF'
                            ? 'text-on-tier-d font-medium'
                            : att.kind === 'DOCX'
                              ? 'text-on-tier-a font-medium'
                              : 'text-on-surface-secondary font-medium'
                        }
                      >
                        {att.kind}
                      </span>
                      <span className="truncate text-on-canvas">{att.filename}</span>
                      <span className="tabular-nums shrink-0">({att.size_kb} KB)</span>
                    </li>
                  ))}
                </ul>
              )}
            </dd>
          </dl>

          <div className="rounded-sm border border-border-subtle bg-surface/60 px-sm py-xs">
            <p className="font-label text-[11px] uppercase text-on-surface-secondary mb-1">Body preview</p>
            <p className="font-body text-[12px] text-on-surface-secondary whitespace-pre-line break-words">
              {snippet}
              {isTruncated ? '…' : ''}
            </p>
          </div>

          {error && (
            <div
              role="alert"
              className="px-md py-sm rounded-sm border border-danger-solid/40 bg-danger-solid/10 flex flex-col gap-0.5"
            >
              <span className="font-mono text-[11.5px] font-medium text-on-tier-d">
                HTTP {error.status ?? '?'}
                {error.code ? ` · ${error.code}` : ''}
              </span>
              <span className="font-body text-[12px] text-on-canvas break-words">{error.message}</span>
            </div>
          )}
        </div>

        <div className="px-lg py-sm bg-surface border-t border-border-subtle flex items-center justify-end gap-sm">
          <button type="button" disabled={sending} onClick={onCancel} className="ui-btn-secondary">
            Cancel
          </button>
          <button type="button" disabled={sending} onClick={onConfirm} className="ui-btn-primary">
            {sending ? 'Sending...' : 'Confirm & Send'}
          </button>
        </div>
      </div>
    </div>
  );
}
