import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import { usePolling } from '../hooks/usePolling';
import type { OutreachOverview, OutreachTarget, SwarmAgentNode, SwarmStage } from '../types/api';

function getStateVisual(state: SwarmAgentNode['state']) {
  if (state === 'DONE') {
    return {
      border: 'border-l-success-solid',
      badge: 'text-on-tier-a bg-primary/15 border-success-solid/40',
      icon: (
        <svg className="w-3.5 h-3.5 text-on-tier-a shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M3.5 8.5L6.5 11.5L12.5 4.5" />
        </svg>
      ),
    };
  }
  if (state === 'RUNNING') {
    return {
      border: 'border-l-warning-solid',
      badge: 'text-on-tier-c bg-warning-solid/15 border-warning-solid/40',
      icon: (
        <span className="relative flex h-2.5 w-2.5 shrink-0">
          <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-warning-solid opacity-75" />
          <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-warning-solid" />
        </span>
      ),
    };
  }
  if (state === 'RETRY') {
    return {
      border: 'border-l-danger-solid',
      badge: 'text-on-tier-d bg-danger-solid/15 border-danger-solid/40',
      icon: (
        <svg className="w-3.5 h-3.5 text-on-tier-d shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="8" cy="8" r="6" />
          <path d="M8 5v3.5M8 11h.01" />
        </svg>
      ),
    };
  }
  return {
    border: 'border-l-border-strong',
    badge: 'text-on-surface-secondary bg-canvas border-border',
    icon: <span className="w-2 h-2 rounded-full border border-on-surface-secondary shrink-0" />,
  };
}

export default function OutreachPage() {
  const [data, setData] = useState<OutreachOverview | null>(null);
  const [selectedKey, setSelectedKey] = useState<string>('');
  const [swarmTab, setSwarmTab] = useState<'active' | 'scaled' | 'idle'>('active');
  const [subject, setSubject] = useState('');
  const [sendStatus, setSendStatus] = useState('Draft ready');
  const [sending, setSending] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);

  const loadOverview = useCallback(async () => {
    try {
      const ov = await api.getOutreach();
      setData(ov);
      setSwarmTab((prev) => (ov.swarm.is_live ? ov.swarm.mode : prev === 'idle' ? 'idle' : ov.swarm.mode));
      if (!selectedKey && ov.targets.length > 0) {
        const first = ov.targets[0];
        setSelectedKey(first.target_key);
        setSubject(first.subject);
      }
    } catch {
      // ignore transient errors
    }
  }, [selectedKey]);

  useEffect(() => {
    loadOverview();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  usePolling(loadOverview, 4000, !!data?.swarm.is_live);

  const targets = data?.targets ?? [];
  const selected: OutreachTarget | null =
    targets.find((t) => t.target_key === selectedKey) || targets[0] || null;

  useEffect(() => {
    if (selected) {
      setSubject(selected.subject || '');
    }
  }, [selected?.target_key]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleRunSwarm = async () => {
    try {
      setSendStatus('Starting /swarm discovery...');
      await api.runAgent('outreach_swarm', { dry_run: false, limit: 2 });
      setSendStatus('Swarm queued · polling live logs');
      loadOverview();
    } catch (err) {
      setSendStatus(err instanceof Error ? err.message : 'Failed to start swarm');
    }
  };

  const handleLoadJson = async () => {
    try {
      setSendStatus('Reloading swarm_outreach.json...');
      const ov = await api.loadOutreachJson();
      setData(ov);
      if (ov.targets.length > 0) {
        setSelectedKey(ov.targets[0].target_key);
        setSubject(ov.targets[0].subject);
      }
      setSendStatus(`Loaded ${ov.targets.length} targets from JSON`);
    } catch (err) {
      setSendStatus(err instanceof Error ? err.message : 'Failed to load JSON');
    }
  };

  const handleCopy = () => {
    const text = bodyRef.current?.innerText || '';
    if (navigator.clipboard) navigator.clipboard.writeText(text);
    setSendStatus('Copied to clipboard · just now');
  };

  const handleDiscard = async () => {
    if (!selected) return;
    try {
      await api.discardOutreach(selected.company, selected.recipient_email);
      setSendStatus(`Discarded ${selected.company}`);
      const ov = await api.getOutreach();
      setData(ov);
      setSelectedKey(ov.targets[0]?.target_key || '');
    } catch (err) {
      setSendStatus(err instanceof Error ? err.message : 'Discard failed');
    }
  };

  const handleSend = async () => {
    if (!selected) return;
    const bodyText = (bodyRef.current?.innerText || selected.body || '').trim();
    if (!bodyText) {
      setSendStatus('Email body is empty');
      return;
    }
    try {
      setSending(true);
      setSendStatus('Sending email...');
      const res = await api.sendOutreach({
        company: selected.company,
        target_role: selected.target_role,
        recipient_email: selected.recipient_email,
        to_addresses: selected.to_addresses,
        subject: subject || selected.subject,
        body: bodyText,
        language: selected.language,
        source_url: selected.source_url,
        hook: selected.hook,
        attachment_paths: selected.attachments.map((a) => a.path),
      });
      setSendStatus(`Sent via ${res.provider} · logged to Cooldown Ledger`);
      const ov = await api.getOutreach();
      setData(ov);
    } catch (err) {
      setSendStatus(err instanceof Error ? err.message : 'Send failed');
    } finally {
      setSending(false);
    }
  };

  const stages: SwarmStage[] = swarmTab === 'idle' ? [] : data?.swarm.stages ?? [];
  const totalAgents = (data?.swarm.stages ?? []).reduce((sum, s) => sum + s.agents.length, 0);

  return (
    <>
      {/* Top Bar (44px on desktop, wraps cleanly on mobile) */}
      <header className="min-h-[44px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border flex flex-wrap items-center justify-between gap-sm lg:gap-md shrink-0">
        <div className="flex items-center gap-sm">
          <button
            type="button"
            onClick={handleRunSwarm}
            className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90 inline-flex items-center"
          >
            Run Swarm
          </button>
          <button
            type="button"
            onClick={handleLoadJson}
            className="h-8 px-sm rounded-xs bg-surface-subtle text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
          >
            From JSON
          </button>
        </div>

        <div className="flex items-center gap-sm flex-wrap">
          <span className="font-label text-[12px] text-on-surface-secondary">Swarm view</span>
          <div className="ui-segment-group">
            <button
              type="button"
              aria-pressed={swarmTab === 'active'}
              onClick={() => setSwarmTab('active')}
              className={`ui-segment-btn ${swarmTab === 'active' ? 'ui-segment-btn-active' : ''}`}
            >
              Active ({totalAgents})
            </button>
            <button
              type="button"
              aria-pressed={swarmTab === 'scaled'}
              onClick={() => setSwarmTab('scaled')}
              className={`ui-segment-btn ${swarmTab === 'scaled' ? 'ui-segment-btn-active' : ''}`}
            >
              Scaled ({totalAgents})
            </button>
            <button
              type="button"
              aria-pressed={swarmTab === 'idle'}
              onClick={() => setSwarmTab('idle')}
              className={`ui-segment-btn ${swarmTab === 'idle' ? 'ui-segment-btn-active' : ''}`}
            >
              Idle
            </button>
          </div>
        </div>
      </header>

      {/* Dynamic Log-Driven Multi-Agent Swarm Topology */}
      <section className="border-b border-border bg-canvas px-md lg:px-lg py-sm flex flex-col gap-sm shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-xs">
          <div className="flex flex-wrap items-center gap-sm">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Antigravity Swarm Topology
            </span>
            <span className="font-mono text-mono-xs text-on-tier-a tabular-nums">
              {swarmTab === 'idle' ? '0 active agents · Swarm standby' : data?.swarm.summary || 'Swarm standby'}
            </span>
          </div>
          <span className="font-mono text-mono-xs text-on-surface-secondary tabular-nums">
            orchestrator: {data?.swarm.orchestrator || 'antigravity_ide'} · {data?.swarm.run_label || 'standby'}
          </span>
        </div>

        {stages.length === 0 ? (
          <div className="border border-border bg-surface p-md flex flex-wrap items-center justify-between gap-xs">
            <span className="font-body text-body-sm text-on-surface-secondary">
              Swarm orchestrator is in standby. Click <strong>Run Swarm</strong> to spawn agents dynamically from your target list.
            </span>
            <span className="font-mono text-mono-xs text-on-surface-secondary">0 agents running</span>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-md">
            {stages.map((stage, idx) => (
              <div key={stage.title} className="flex flex-col gap-xs">
                <div className="flex items-center gap-xs font-mono text-mono-xs text-on-surface-secondary">
                  <span className="text-on-canvas font-medium">{stage.title}</span>
                  {idx < stages.length - 1 && (
                    <>
                      <span className="flex-1 h-px bg-border" />
                      <span className="text-on-surface-secondary">&gt;</span>
                    </>
                  )}
                </div>
                <div className="flex flex-col gap-xs max-h-28 overflow-y-auto">
                  {stage.agents.map((a) => {
                    const vis = getStateVisual(a.state);
                    return (
                      <div
                        key={a.id}
                        className={`rounded-xs border border-border border-l-2 ${vis.border} bg-surface px-sm py-xs flex flex-col gap-1`}
                      >
                        <div className="flex items-center justify-between gap-xs">
                          <div className="flex items-center gap-xs min-w-0">
                            {vis.icon}
                            <span className="font-mono text-mono-xs text-on-canvas font-medium truncate">
                              {a.id}
                            </span>
                            <span className="font-mono text-mono-xs text-on-surface-secondary truncate">
                              · {a.role}
                            </span>
                          </div>
                          <span className={`px-1.5 py-0.5 rounded-xs border font-mono text-mono-xs shrink-0 ${vis.badge}`}>
                            {a.state}
                          </span>
                        </div>
                        <div className="flex items-center justify-between gap-sm">
                          <span className="font-body text-body-sm text-on-surface-secondary truncate">
                            {a.task}
                          </span>
                          <span className="font-mono text-mono-xs text-on-surface-secondary shrink-0 tabular-nums">
                            {a.duration}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Split: Stacked on mobile, 42%/58% on desktop */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-y-auto lg:overflow-hidden">
        {/* Left 42% */}
        <div className="w-full lg:w-[42%] border-b lg:border-b-0 lg:border-r border-border flex flex-col lg:min-h-0 max-h-[340px] lg:max-h-none shrink-0 lg:shrink">
          <div className="h-9 px-lg bg-surface border-b border-border flex items-center justify-between shrink-0">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Target Companies
            </span>
            <span className="font-mono text-mono-xs text-on-surface-secondary">
              {targets.length} queued
            </span>
          </div>
          <div className="flex-1 overflow-y-auto divide-y divide-border">
            {targets.map((t) => {
              const isSelected = selected?.target_key === t.target_key;
              return (
                <button
                  key={t.target_key}
                  type="button"
                  aria-selected={isSelected}
                  onClick={() => {
                    setSelectedKey(t.target_key);
                    setSendStatus(`Loaded ${t.company}`);
                  }}
                  className={`w-full text-left px-lg py-sm hover:bg-surface-hover flex flex-col gap-1 transition-colors ${
                    isSelected ? 'bg-surface-subtle' : ''
                  }`}
                >
                  <div className="flex items-center justify-between gap-sm">
                    <div className="flex items-center gap-sm min-w-0">
                      <span className="font-body text-body-md text-on-canvas font-medium truncate">
                        {t.company}
                      </span>
                      <span className="font-mono text-mono-xs text-on-surface-secondary">
                        {t.language}
                      </span>
                    </div>
                    <span
                      className={`px-sm py-0.5 rounded-xs border border-border bg-surface font-mono text-mono-xs shrink-0 ${
                        t.status === 'SENT' ? 'text-on-tier-a' : 'text-on-tier-c'
                      }`}
                    >
                      {t.status}
                    </span>
                  </div>
                  <div
                    className={`font-mono text-mono-xs truncate ${
                      t.status === 'SENT' ? 'text-on-surface-secondary' : 'text-on-tier-a'
                    }`}
                  >
                    {t.recipient_email}
                  </div>
                  <div className="font-body text-body-sm text-on-surface-secondary truncate">
                    {t.subject}
                  </div>
                </button>
              );
            })}
            {targets.length === 0 && (
              <div className="px-lg py-xl text-center font-body text-body-sm text-on-surface-secondary">
                No outreach targets queued. Run Swarm or click From JSON.
              </div>
            )}
          </div>

          {/* Cooldown Ledger */}
          <div className="border-t border-border bg-surface shrink-0">
            <div className="h-8 px-lg border-b border-border flex items-center justify-between">
              <span className="font-label text-label-sm text-on-surface-secondary uppercase">
                Cooldown Ledger ({data?.lookback_days ?? 30}d)
              </span>
              <span className="font-mono text-mono-xs text-on-surface-secondary">
                {data?.cooldown_ledger.length ?? 0} active
              </span>
            </div>
            <div className="divide-y divide-border font-mono text-mono-xs tabular-nums max-h-28 overflow-y-auto">
              {(data?.cooldown_ledger ?? []).map((entry) => (
                <div key={entry.id} className="px-lg py-xs flex items-center justify-between">
                  <span className="text-on-canvas truncate">
                    {entry.company} · {entry.recipient_email}
                  </span>
                  <span className="text-on-tier-c shrink-0">{entry.days_left}d left</span>
                </div>
              ))}
              {(data?.cooldown_ledger.length ?? 0) === 0 && (
                <div className="px-lg py-xs text-on-surface-secondary">No active cooldowns</div>
              )}
            </div>
          </div>
        </div>

        {/* Right 58%: Unified Document/Draft Editor */}
        <section className="w-full lg:w-[58%] flex flex-col min-h-[480px] lg:min-h-0 bg-surface">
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
                {data?.provider_label || 'Outlook · Graph API'}
              </span>
              <span className="ml-sm font-mono text-mono-xs text-on-tier-a truncate">{sendStatus}</span>
            </div>

            <div className="flex items-center gap-sm shrink-0">
              <button
                type="button"
                onClick={handleCopy}
                className="h-8 px-sm rounded-xs bg-canvas text-on-canvas border border-border font-label text-label-md hover:bg-surface-hover inline-flex items-center"
              >
                Copy
              </button>
              <button
                type="button"
                onClick={handleDiscard}
                className="h-8 px-sm rounded-xs bg-canvas text-on-surface-secondary border border-border font-label text-label-md hover:text-on-tier-d inline-flex items-center"
              >
                Discard
              </button>
              <button
                type="button"
                disabled={sending || !selected}
                onClick={handleSend}
                className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90 disabled:opacity-50 inline-flex items-center"
              >
                {sending ? 'Sending...' : 'Send'}
              </button>
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-sm sm:p-lg bg-surface">
            <div className="max-w-[680px] mx-auto bg-canvas border border-border px-md py-md sm:px-xl sm:py-lg flex flex-col gap-md text-on-canvas">
              {/* Email Envelope Header */}
              <div className="pb-sm border-b border-border flex flex-col gap-xs">
                <div className="flex items-center justify-between text-body-sm">
                  <span className="text-on-surface-secondary">
                    From: <strong className="text-on-canvas font-normal">{data?.from_email || '—'}</strong>
                  </span>
                  <span className="font-mono text-mono-xs text-on-surface-secondary">Cc &nbsp; Bcc</span>
                </div>
                <div className="flex items-center gap-sm flex-wrap">
                  <span className="font-mono text-mono-xs text-on-surface-secondary w-12 shrink-0">To:</span>
                  {(selected?.to_addresses?.length ? selected.to_addresses : selected ? [selected.recipient_email] : []).map(
                    (addr) => (
                      <span
                        key={addr}
                        className="px-sm py-0.5 rounded-xs bg-surface-subtle border border-border font-mono text-mono-xs text-on-canvas"
                      >
                        {addr}
                      </span>
                    ),
                  )}
                </div>
                <div className="flex items-center gap-sm pt-xs">
                  <span className="font-mono text-mono-xs text-on-surface-secondary w-12 shrink-0">Subject:</span>
                  <input
                    type="text"
                    value={subject}
                    onChange={(e) => setSubject(e.target.value)}
                    className="flex-1 bg-transparent border-0 p-0 py-0 font-body text-body-md font-medium text-on-canvas focus:ring-0"
                  />
                </div>
              </div>

              {/* Attachments Strip */}
              <div className="pb-sm border-b border-border flex items-center gap-md flex-wrap">
                {(selected?.attachments ?? []).map((att) => (
                  <div key={att.path} className="px-md py-xs border border-border bg-surface flex items-center gap-sm">
                    <span
                      className={`font-mono text-mono-xs font-medium ${
                        att.kind === 'PDF' ? 'text-on-tier-d' : 'text-on-tier-a'
                      }`}
                    >
                      {att.kind}
                    </span>
                    <div className="flex flex-col">
                      <span className="font-mono text-mono-xs text-on-canvas max-w-[200px] truncate">
                        {att.filename}
                      </span>
                      <span className="font-mono text-mono-xs text-on-surface-secondary tabular-nums">
                        {att.size_kb} KB
                      </span>
                    </div>
                  </div>
                ))}
                {(selected?.attachments.length ?? 0) === 0 && (
                  <span className="font-mono text-mono-xs text-on-surface-secondary">No attachments found</span>
                )}
              </div>

              {/* Editable Email Body */}
              <div
                key={selected?.target_key || 'empty'}
                ref={bodyRef}
                contentEditable
                suppressContentEditableWarning
                className="flex flex-col gap-sm font-body text-body-md text-on-canvas leading-relaxed focus:outline-none whitespace-pre-line min-h-[240px]"
              >
                {selected?.body || ''}
              </div>
            </div>
          </div>
        </section>
      </div>
    </>
  );
}
