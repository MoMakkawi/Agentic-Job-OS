import { useCallback, useEffect, useState } from 'react';
import { ApiClientError, api } from '../api/client';
import EmailComposer, { type SendResultBanner } from '../components/outreach/EmailComposer';
import ImportJsonMenu from '../components/outreach/ImportJsonMenu';
import SendConfirmModal, { type ModalSendError } from '../components/outreach/SendConfirmModal';
import SwarmAgentView from '../components/outreach/SwarmAgentView';
import { useToast } from '../context/ToastContext';
import { usePolling } from '../hooks/usePolling';
import type { ExecutionRecord, OutreachOverview, OutreachTarget } from '../types/api';

const ACTIVE_EXEC_STATUSES = new Set(['queued', 'running', 'cancel_requested']);

export default function OutreachPage() {
  const toast = useToast();
  const [data, setData] = useState<OutreachOverview | null>(null);
  const [activeSwarmExec, setActiveSwarmExec] = useState<ExecutionRecord | null>(null);
  const [stopping, setStopping] = useState(false);
  const [swarmPanelOpen, setSwarmPanelOpen] = useState(true);
  const [selectedKey, setSelectedKey] = useState<string>('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [sending, setSending] = useState(false);
  const [confirmSendOpen, setConfirmSendOpen] = useState(false);
  const [modalSendError, setModalSendError] = useState<ModalSendError | null>(null);
  const [lastSendResult, setLastSendResult] = useState<SendResultBanner | null>(null);

  const loadOverview = useCallback(async () => {
    const [outreachRes, execsRes] = await Promise.allSettled([
      api.getOutreach(),
      api.listExecutions({ limit: 10 }),
    ]);

    if (outreachRes.status === 'fulfilled') {
      const ov = outreachRes.value;
      toast.dismiss('outreach-fetch-error');
      setData(ov);
      setSelectedKey((prev) => {
        if (prev && ov.targets.some((t) => t.target_key === prev)) return prev;
        return ov.targets[0]?.target_key || '';
      });
    } else {
      const err = outreachRes.reason;
      toast.error('Failed to load outreach overview', {
        id: 'outreach-fetch-error',
        detail: err instanceof Error ? err.message : undefined,
      });
    }

    if (execsRes.status === 'fulfilled') {
      const runningSwarm =
        (execsRes.value.items ?? []).find(
          (exec) =>
            ACTIVE_EXEC_STATUSES.has(exec.status) &&
            (exec.target_id === 'outreach_swarm' || exec.target_id === 'swarm_outreach'),
        ) ?? null;
      setActiveSwarmExec(runningSwarm);
      if (!runningSwarm) {
        setStopping(false);
      }
    }
  }, [toast]);

  const isSwarmActive = Boolean(activeSwarmExec) || Boolean(data?.swarm.is_live);

  useEffect(() => {
    if (!isSwarmActive) {
      setStopping(false);
    }
  }, [isSwarmActive]);

  useEffect(() => {
    loadOverview();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  usePolling(loadOverview, 4000, isSwarmActive);

  const targets = data?.targets ?? [];
  const selected: OutreachTarget | null =
    targets.find((t) => t.target_key === selectedKey) || targets[0] || null;

  useEffect(() => {
    setSubject(selected?.subject || '');
    setBody(selected?.body || '');
    setLastSendResult(null);
    setModalSendError(null);
  }, [selected?.target_key]); // eslint-disable-line react-hooks/exhaustive-deps

  const isDirty = selected
    ? subject !== (selected.subject || '') || body !== (selected.body || '')
    : false;

  const handleResetDraft = () => {
    if (!selected) return;
    setSubject(selected.subject || '');
    setBody(selected.body || '');
    toast.info('Draft reset to saved version');
  };

  const handleRunSwarm = async () => {
    try {
      await api.runAgent('outreach_swarm', { dry_run: false, limit: 2 });
      setSwarmPanelOpen(true);
      toast.success('Outreach swarm started', { detail: 'Polling live agent status…' });
      loadOverview();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to start swarm';
      toast.error('Failed to start outreach swarm', { detail: msg });
    }
  };

  const handleStopSwarm = async () => {
    try {
      setStopping(true);
      if (activeSwarmExec) {
        await api.cancelExecution(activeSwarmExec.execution_id);
      } else {
        await api.stopAll();
      }
      toast.info('Stop signal sent');
      await loadOverview();
    } catch (err) {
      setStopping(false);
      toast.error('Failed to stop swarm', {
        detail: err instanceof Error ? err.message : undefined,
      });
    }
  };

  const handleReloadServerJson = async () => {
    try {
      const ov = await api.loadOutreachJson();
      setData(ov);
      const first = ov.targets[0];
      setSelectedKey(first?.target_key || '');
      setSubject(first?.subject || '');
      setBody(first?.body || '');
      toast.success(`Imported ${ov.targets.length} draft(s) from swarm_outreach.json`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to load JSON';
      toast.error('Failed to reload JSON drafts', { detail: msg });
    }
  };

  const handleImportDrafts = async (drafts: Record<string, unknown>[], sourceLabel: string) => {
    try {
      const ov = await api.loadOutreachJson(drafts);
      setData(ov);
      const first = ov.targets[0];
      setSelectedKey(first?.target_key || '');
      setSubject(first?.subject || '');
      setBody(first?.body || '');
      toast.success(`Imported ${drafts.length} draft(s) from ${sourceLabel}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to import JSON drafts';
      toast.error('Failed to import JSON drafts', { detail: msg });
    }
  };

  const handleCopy = () => {
    if (!selected) return;
    const text = body.trim();
    if (navigator.clipboard) {
      navigator.clipboard.writeText(text).catch(() => {
        toast.error('Clipboard access denied');
      });
    }
    toast.success('Email body copied to clipboard');
  };

  const handleDiscard = async () => {
    if (!selected) return;
    try {
      await api.discardOutreach(selected.company, selected.recipient_email);
      toast.info(`Discarded draft for ${selected.company}`);
      const ov = await api.getOutreach();
      setData(ov);
      const next = ov.targets[0];
      setSelectedKey(next?.target_key || '');
      setSubject(next?.subject || '');
      setBody(next?.body || '');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Discard failed';
      toast.error('Discard failed', { detail: msg });
    }
  };

  const handleRequestSend = () => {
    if (!selected) return;
    if (!selected.recipient_email?.trim()) {
      toast.warning('Missing recipient email address');
      return;
    }
    if (!subject.trim()) {
      toast.warning('Email subject is empty');
      return;
    }
    if (!body.trim()) {
      toast.warning('Email body is empty');
      return;
    }
    setModalSendError(null);
    setConfirmSendOpen(true);
  };

  const handleConfirmSend = async () => {
    if (!selected) return;
    const trimmedSubject = subject.trim();
    const trimmedBody = body.trim();
    if (!trimmedSubject || !trimmedBody) return;

    try {
      setSending(true);
      setModalSendError(null);
      const res = await api.sendOutreach({
        company: selected.company,
        target_role: selected.target_role,
        recipient_email: selected.recipient_email,
        to_addresses: selected.to_addresses,
        subject: trimmedSubject,
        body: trimmedBody,
        language: selected.language,
        source_url: selected.source_url,
        hook: selected.hook,
        attachment_paths: selected.attachments.map((a) => a.path),
      });

      setConfirmSendOpen(false);
      setLastSendResult({
        ok: true,
        status: 200,
        provider: res.provider,
        messageId: res.message_id,
      });
      toast.success(`Email sent to ${res.company}`, {
        detail: `HTTP 200 · ${res.provider} · ID: ${res.message_id}`,
        durationMs: 6000,
      });
      const ov = await api.getOutreach();
      setData(ov);
    } catch (err) {
      const status = err instanceof ApiClientError ? err.status : undefined;
      const code = err instanceof ApiClientError ? err.code : 'SEND_ERROR';
      const message = err instanceof Error ? err.message : 'Send failed';
      setModalSendError({ status, code, message });
      setLastSendResult({ ok: false, status, code, message });
      toast.error(`Send failed${status ? ` (HTTP ${status})` : ''}`, {
        detail: `${code}: ${message}`,
        durationMs: 8000,
      });
    } finally {
      setSending(false);
    }
  };

  const toAddresses = selected?.to_addresses?.length
    ? selected.to_addresses
    : selected?.recipient_email
      ? [selected.recipient_email]
      : [];

  return (
    <>
      {/* Top Bar: Run Swarm + Stop (when active) + separated Import JSON + Swarm Panel Toggle */}
      <header className="min-h-[48px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm lg:gap-md shrink-0">
        <div className="flex flex-wrap items-center gap-sm">
          <button
            type="button"
            disabled={isSwarmActive || stopping}
            onClick={handleRunSwarm}
            className="ui-btn-primary"
          >
            {isSwarmActive ? 'Running...' : 'Run Swarm'}
          </button>

          {isSwarmActive && (
            <button
              type="button"
              disabled={stopping || activeSwarmExec?.status === 'cancel_requested'}
              onClick={handleStopSwarm}
              className="ui-btn-danger"
            >
              <span className="w-2 h-2 rounded-[2px] bg-danger-solid shrink-0" aria-hidden="true" />
              <span>
                {stopping || activeSwarmExec?.status === 'cancel_requested' ? 'Stopping...' : 'Stop'}
              </span>
            </button>
          )}

          <span className="h-5 w-px bg-border-subtle" aria-hidden="true" />

          <ImportJsonMenu
            onReloadServerJson={handleReloadServerJson}
            onImportDrafts={handleImportDrafts}
            onError={(msg) => toast.error('JSON import error', { detail: msg, durationMs: 6500 })}
          />
        </div>

        <div className="flex items-center gap-sm flex-wrap">
          <span className="font-mono text-mono-xs text-on-surface-secondary tabular-nums">
            {targets.length} {targets.length === 1 ? 'target' : 'targets'} queued ·{' '}
            {data?.cooldown_ledger.length ?? 0} in cooldown
          </span>

          <button
            type="button"
            aria-pressed={swarmPanelOpen}
            onClick={() => setSwarmPanelOpen((prev) => !prev)}
            className="ui-btn-secondary"
          >
            {swarmPanelOpen ? 'Hide Swarm' : 'Show Swarm'}
          </button>
        </div>
      </header>

      {/* 3-Column Layout: Targets (Left) | Email Composer (Center) | Swarm Topology (Right) */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-y-auto lg:overflow-hidden">
        {/* Left Column: Target Companies + Cooldown Ledger */}
        <div className="w-full lg:w-[290px] xl:w-[320px] shrink-0 border-b lg:border-b-0 lg:border-r border-border-subtle flex flex-col lg:min-h-0 max-h-[320px] lg:max-h-none">
          <div className="h-9 px-md bg-surface/60 border-b border-border-subtle flex items-center justify-between shrink-0">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Target Companies
            </span>
            <span className="font-mono text-mono-xs text-on-surface-secondary tabular-nums">
              {targets.length} queued
            </span>
          </div>

          <div className="flex-1 overflow-y-auto divide-y divide-border-subtle">
            {targets.map((t) => {
              const isSelected = selected?.target_key === t.target_key;
              return (
                <button
                  key={t.target_key}
                  type="button"
                  aria-selected={isSelected}
                  onClick={() => setSelectedKey(t.target_key)}
                  className={`w-full text-left px-md py-sm hover:bg-card-hover flex flex-col gap-1 transition-colors ${
                    isSelected ? 'bg-card border-l-2 border-l-primary' : ''
                  }`}
                >
                  <div className="flex items-center justify-between gap-xs">
                    <div className="flex items-center gap-xs min-w-0">
                      <span className="font-body text-body-md text-on-canvas font-medium truncate">
                        {t.company}
                      </span>
                      <span className="font-mono text-[11px] text-on-surface-secondary shrink-0">
                        {t.language}
                      </span>
                    </div>
                    <span
                      className={`px-1.5 py-0.5 rounded-xs border border-border bg-surface font-mono text-[10.5px] shrink-0 ${
                        t.status === 'SENT' ? 'text-on-tier-a' : 'text-on-tier-c'
                      }`}
                    >
                      {t.status}
                    </span>
                  </div>
                  <div
                    className={`font-mono text-[11px] truncate ${
                      t.status === 'SENT' ? 'text-on-surface-secondary' : 'text-on-tier-a'
                    }`}
                  >
                    {t.recipient_email}
                  </div>
                  <div className="font-body text-[11.5px] text-on-surface-secondary truncate">
                    {t.subject}
                  </div>
                </button>
              );
            })}
            {targets.length === 0 && (
              <div className="px-md py-xl text-center font-body text-body-sm text-on-surface-secondary">
                No outreach targets queued. Run Swarm or use Import JSON.
              </div>
            )}
          </div>

          {/* Cooldown Ledger */}
          <div className="border-t border-border bg-surface shrink-0">
            <div className="h-8 px-md border-b border-border flex items-center justify-between">
              <span className="font-label text-[11px] text-on-surface-secondary uppercase">
                Cooldown ({data?.lookback_days ?? 30}d)
              </span>
              <span className="font-mono text-[11px] text-on-surface-secondary tabular-nums">
                {data?.cooldown_ledger.length ?? 0} active
              </span>
            </div>
            <div className="divide-y divide-border font-mono text-[11px] tabular-nums max-h-28 overflow-y-auto">
              {(data?.cooldown_ledger ?? []).map((entry) => (
                <div key={entry.id} className="px-md py-xs flex items-center justify-between gap-xs">
                  <span className="text-on-canvas truncate">
                    {entry.company}
                  </span>
                  <span className="text-on-tier-c shrink-0">{entry.days_left}d left</span>
                </div>
              ))}
              {(data?.cooldown_ledger.length ?? 0) === 0 && (
                <div className="px-md py-xs text-on-surface-secondary">No active cooldowns</div>
              )}
            </div>
          </div>
        </div>

        {/* Center Column: Email Composer */}
        <EmailComposer
          selected={selected}
          fromEmail={data?.from_email || ''}
          providerLabel={data?.provider_label || 'Outlook · Graph API'}
          subject={subject}
          onSubjectChange={setSubject}
          body={body}
          onBodyChange={setBody}
          isDirty={isDirty}
          onResetDraft={handleResetDraft}
          sending={sending}
          lastSendResult={lastSendResult}
          onDismissSendResult={() => setLastSendResult(null)}
          onCopy={handleCopy}
          onDiscard={handleDiscard}
          onRequestSend={handleRequestSend}
        />

        {/* Right Column: Vertical Swarm Topology Diagram */}
        {swarmPanelOpen && (
          <SwarmAgentView
            swarm={data?.swarm}
            targets={targets}
            isActive={isSwarmActive}
            stopping={stopping || activeSwarmExec?.status === 'cancel_requested'}
            onStop={handleStopSwarm}
            onClose={() => setSwarmPanelOpen(false)}
          />
        )}
      </div>

      {/* Confirmation Modal on Send */}
      <SendConfirmModal
        open={confirmSendOpen}
        fromEmail={data?.from_email || ''}
        toAddresses={toAddresses}
        subject={subject.trim()}
        providerLabel={data?.provider_label || 'Outlook · Graph API'}
        attachments={selected?.attachments ?? []}
        bodyPreview={body}
        sending={sending}
        error={modalSendError}
        onCancel={() => {
          if (!sending) setConfirmSendOpen(false);
        }}
        onConfirm={handleConfirmSend}
      />
    </>
  );
}
