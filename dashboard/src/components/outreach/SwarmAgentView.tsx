import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../api/client';
import type {
  LogEntry,
  OutreachTarget,
  SwarmAgentNode,
  SwarmStage,
  SwarmTopology,
} from '../../types/api';

interface SwarmAgentViewProps {
  swarm: SwarmTopology | undefined;
  targets: OutreachTarget[];
  isActive?: boolean;
  stopping?: boolean;
  onStop?: () => void;
  onClose?: () => void;
}

interface EnrichedAgent extends SwarmAgentNode {
  stage: string;
  friendlyRole: string;
  cleanTask: string;
  durationSec: number | null;
  company: string | null;
}

interface EdgePath {
  key: string;
  fromId: string;
  toId: string;
  d: string;
  state: SwarmAgentNode['state'];
}

type StatusFilter = 'ALL' | SwarmAgentNode['state'];

const STATUS_FILTERS: StatusFilter[] = ['ALL', 'RUNNING', 'DONE', 'RETRY', 'QUEUED'];
const ORCHESTRATOR_NODE_ID = '__orchestrator__';
const EMPTY_STAGES: SwarmStage[] = [];

function inferFriendlyRole(agent: SwarmAgentNode): string {
  const role = (agent.role || '').trim();
  if (role && role !== 'Swarm Agent') return role;
  const lowId = (agent.id || '').toLowerCase();
  if (lowId.includes('scout') || lowId.includes('discover')) return 'Discovery Scout';
  if (lowId.includes('research')) return 'Researcher';
  if (lowId.includes('enrich') || lowId.includes('contact') || lowId.includes('mx')) return 'Contact Enricher';
  if (lowId.includes('draft') || lowId.includes('compos')) return 'LLM Composer';
  if (lowId.includes('verif') || lowId.includes('audit') || lowId.includes('guard')) return 'Policy Gate';
  if (lowId.includes('monitor')) return 'Stall Monitor';
  return role || 'Swarm Agent';
}

function cleanTaskSummary(task: string): string {
  let txt = (task || '').trim();
  if (!txt) return 'Awaiting task details';
  txt = txt.replace(/^You are (?:the |this |an? )?/i, '');
  txt = txt.replace(/`[A-Za-z]:\\[^`]*`?/g, '');
  txt = txt.replace(/\b(?:Load|Follow)\s+the\s+\w+\s+skill\b[^.]*\.?/gi, '');
  txt = txt.replace(/\s+/g, ' ').trim();
  txt = txt.replace(/\s+(?:and|or|of|for|to|with|in|the)$/i, '').trim();
  txt = txt.replace(/[,:;—–-]+$/g, '').trim();
  if (!txt) return 'Active swarm worker';
  return txt.charAt(0).toUpperCase() + txt.slice(1);
}

function parseDurationSeconds(duration: string): number | null {
  const raw = (duration || '').trim().toLowerCase();
  if (!raw || raw === 'live' || raw === 'done') return null;
  const minMatch = /(\d+(?:\.\d+)?)\s*m(?:\s*(\d+(?:\.\d+)?)\s*s)?/.exec(raw);
  if (minMatch) {
    return Number(minMatch[1]) * 60 + (minMatch[2] ? Number(minMatch[2]) : 0);
  }
  const secMatch = /(\d+(?:\.\d+)?)\s*s/.exec(raw);
  if (secMatch) {
    return Number(secMatch[1]);
  }
  return null;
}

function matchAssignedCompany(task: string, companyNames: string[]): string | null {
  const lowTask = (task || '').toLowerCase();
  if (!lowTask) return null;
  for (const name of companyNames) {
    const trimmed = name.trim();
    if (trimmed.length >= 2 && lowTask.includes(trimmed.toLowerCase())) {
      return trimmed;
    }
  }
  return null;
}

function getStateVisual(state: SwarmAgentNode['state']) {
  if (state === 'DONE') {
    return {
      border: 'border-success-solid/35',
      bar: 'bg-success-solid',
      badge: 'text-on-tier-a bg-primary/15 border-success-solid/40',
      dot: 'bg-success-solid',
      ring: 'ring-success-solid/40',
    };
  }
  if (state === 'RUNNING') {
    return {
      border: 'border-warning-solid/55',
      bar: 'bg-warning-solid',
      badge: 'text-on-tier-c bg-warning-solid/15 border-warning-solid/45',
      dot: 'bg-warning-solid animate-pulse',
      ring: 'ring-warning-solid/50',
    };
  }
  if (state === 'RETRY') {
    return {
      border: 'border-danger-solid/50',
      bar: 'bg-danger-solid',
      badge: 'text-on-tier-d bg-danger-solid/15 border-danger-solid/45',
      dot: 'bg-danger-solid',
      ring: 'ring-danger-solid/45',
    };
  }
  return {
    border: 'border-border',
    bar: 'bg-border-strong',
    badge: 'text-on-surface-secondary bg-canvas border-border',
    dot: 'bg-border-strong',
    ring: 'ring-border-strong/40',
  };
}

function renderRoleIcon(agent: { id: string; friendlyRole: string }, className = 'w-4 h-4') {
  const key = `${agent.id} ${agent.friendlyRole}`.toLowerCase();
  if (key.includes('scout') || key.includes('discover') || key.includes('research')) {
    return (
      <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <circle cx="7" cy="7" r="4.5" />
        <path d="M10.5 10.5L13.5 13.5" strokeLinecap="round" />
      </svg>
    );
  }
  if (key.includes('draft') || key.includes('compos') || key.includes('writer')) {
    return (
      <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <path d="M11.2 2.8a1.5 1.5 0 012.1 2.1L6 12.2 3 13l.8-3 7.4-7.2z" strokeLinejoin="round" />
      </svg>
    );
  }
  if (key.includes('verif') || key.includes('policy') || key.includes('guard') || key.includes('audit')) {
    return (
      <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <path d="M8 2l5 2v3.8c0 3.2-2.1 5.4-5 6.2-2.9-.8-5-3-5-6.2V4l5-2z" strokeLinejoin="round" />
        <path d="M5.8 8l1.5 1.5L10.4 6.4" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (key.includes('monitor') || key.includes('stall')) {
    return (
      <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <path d="M2 8h2.5l1.6-3.5L9.2 12l1.8-4H14" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  return (
    <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <rect x="3" y="3" width="10" height="10" rx="2" />
      <circle cx="8" cy="8" r="1.5" fill="currentColor" stroke="none" />
    </svg>
  );
}

function getRoleTint(agent: { id: string; friendlyRole: string }): string {
  const key = `${agent.id} ${agent.friendlyRole}`.toLowerCase();
  if (key.includes('scout') || key.includes('discover') || key.includes('research')) {
    return 'bg-sky-500/15 text-sky-400 border-sky-500/30';
  }
  if (key.includes('draft') || key.includes('compos')) {
    return 'bg-violet-500/15 text-violet-400 border-violet-500/30';
  }
  if (key.includes('verif') || key.includes('policy') || key.includes('guard')) {
    return 'bg-primary/15 text-on-tier-a border-success-solid/35';
  }
  if (key.includes('monitor') || key.includes('stall')) {
    return 'bg-warning-solid/15 text-on-tier-c border-warning-solid/35';
  }
  return 'bg-surface-subtle text-on-surface-secondary border-border';
}

function formatLogTs(ts: string): string {
  const parsed = Date.parse(ts);
  if (Number.isNaN(parsed)) return ts || '—';
  return new Date(parsed).toLocaleTimeString([], {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function logLevelClass(level: string): string {
  const upper = (level || '').toUpperCase();
  if (upper === 'ERROR' || upper === 'CRITICAL') return 'text-on-tier-d';
  if (upper === 'WARN' || upper === 'WARNING') return 'text-on-tier-c';
  if (upper === 'SUCCESS') return 'text-on-tier-a';
  return 'text-on-surface-secondary';
}

export default function SwarmAgentView({
  swarm,
  targets,
  isActive = false,
  stopping = false,
  onStop,
  onClose,
}: SwarmAgentViewProps) {
  const [layout, setLayout] = useState<'flow' | 'timeline'>('flow');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('ALL');
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const [hoveredAgentId, setHoveredAgentId] = useState<string | null>(null);
  const [rawLogsOpen, setRawLogsOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<'logs' | 'json'>('logs');

  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [logSourceLabel, setLogSourceLabel] = useState<string>('—');

  const canvasRef = useRef<HTMLDivElement>(null);
  const nodeRefs = useRef<Map<string, HTMLElement>>(new Map());
  const [edges, setEdges] = useState<EdgePath[]>([]);
  const [svgSize, setSvgSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });

  const setNodeRef = useCallback((id: string) => {
    return (el: HTMLElement | null) => {
      if (el) {
        nodeRefs.current.set(id, el);
      } else {
        nodeRefs.current.delete(id);
      }
    };
  }, []);

  const companyNames = useMemo(
    () =>
      Array.from(new Set(targets.map((t) => t.company.trim()).filter(Boolean))).sort(
        (a, b) => b.length - a.length,
      ),
    [targets],
  );

  const rawStages: SwarmStage[] = swarm?.stages ?? EMPTY_STAGES;

  const enrichedStages = useMemo(
    () =>
      rawStages.map((stage) => ({
        title: stage.title,
        agents: stage.agents.map<EnrichedAgent>((agent) => ({
          ...agent,
          stage: stage.title,
          friendlyRole: inferFriendlyRole(agent),
          cleanTask: cleanTaskSummary(agent.task),
          durationSec: parseDurationSeconds(agent.duration),
          company: matchAssignedCompany(agent.task, companyNames),
        })),
      })),
    [rawStages, companyNames],
  );

  const populatedStages = useMemo(
    () => enrichedStages.filter((stage) => stage.agents.length > 0),
    [enrichedStages],
  );

  const emptyStageTitles = useMemo(
    () => enrichedStages.filter((stage) => stage.agents.length === 0).map((stage) => stage.title),
    [enrichedStages],
  );

  const allAgents = useMemo<EnrichedAgent[]>(
    () => populatedStages.flatMap((stage) => stage.agents),
    [populatedStages],
  );

  const totalAgents = allAgents.length;
  const doneAgents = useMemo(() => allAgents.filter((a) => a.state === 'DONE').length, [allAgents]);
  const maxDurationSec = useMemo(() => {
    const values = allAgents.map((a) => a.durationSec ?? 0);
    return Math.max(1, ...values);
  }, [allAgents]);

  const statusCounts = useMemo(() => {
    const counts: Record<StatusFilter, number> = {
      ALL: allAgents.length,
      RUNNING: 0,
      DONE: 0,
      RETRY: 0,
      QUEUED: 0,
    };
    for (const agent of allAgents) {
      counts[agent.state] = (counts[agent.state] ?? 0) + 1;
    }
    return counts;
  }, [allAgents]);

  const filteredAgents = useMemo(
    () => (statusFilter === 'ALL' ? allAgents : allAgents.filter((a) => a.state === statusFilter)),
    [allAgents, statusFilter],
  );

  const selectedAgent = useMemo(
    () => (selectedAgentId ? allAgents.find((a) => a.id === selectedAgentId) ?? null : null),
    [allAgents, selectedAgentId],
  );

  // Measure node positions inside the vertical Flow Graph container and draw Bezier edges.
  const recomputeEdges = useCallback(() => {
    const container = canvasRef.current;
    if (!container || layout !== 'flow' || populatedStages.length === 0) {
      setEdges((prev) => (prev.length === 0 ? prev : []));
      return;
    }
    const baseRect = container.getBoundingClientRect();
    const width = container.scrollWidth;
    const height = container.scrollHeight;
    setSvgSize((prev) => (prev.w === width && prev.h === height ? prev : { w: width, h: height }));

    const nextEdges: EdgePath[] = [];
    const buildCurve = (fromId: string, toId: string, targetState: SwarmAgentNode['state']) => {
      const fromEl = nodeRefs.current.get(fromId);
      const toEl = nodeRefs.current.get(toId);
      if (!fromEl || !toEl) return;
      const fr = fromEl.getBoundingClientRect();
      const tr = toEl.getBoundingClientRect();
      const x1 = fr.left - baseRect.left + container.scrollLeft + fr.width / 2;
      const y1 = fr.bottom - baseRect.top + container.scrollTop;
      const x2 = tr.left - baseRect.left + container.scrollLeft + tr.width / 2;
      const y2 = tr.top - baseRect.top + container.scrollTop;
      const dy = Math.max(18, (y2 - y1) * 0.55);
      const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${x1.toFixed(1)} ${(y1 + dy).toFixed(1)}, ${x2.toFixed(1)} ${(y2 - dy).toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
      nextEdges.push({ key: `${fromId}->${toId}`, fromId, toId, d, state: targetState });
    };

    // Orchestrator -> Stage 1
    for (const agent of populatedStages[0].agents) {
      buildCurve(ORCHESTRATOR_NODE_ID, agent.id, agent.state);
    }
    // Stage i -> Stage i+1
    for (let i = 0; i < populatedStages.length - 1; i++) {
      const leftAgents = populatedStages[i].agents;
      const rightAgents = populatedStages[i + 1].agents;
      for (const la of leftAgents) {
        for (const ra of rightAgents) {
          buildCurve(la.id, ra.id, ra.state);
        }
      }
    }

    setEdges((prev) => {
      if (
        prev.length === nextEdges.length &&
        prev.every(
          (edge, i) =>
            edge.key === nextEdges[i].key &&
            edge.d === nextEdges[i].d &&
            edge.state === nextEdges[i].state,
        )
      ) {
        return prev;
      }
      return nextEdges;
    });
  }, [layout, populatedStages]);

  useLayoutEffect(() => {
    recomputeEdges();
    const raf = window.requestAnimationFrame(recomputeEdges);
    return () => window.cancelAnimationFrame(raf);
  }, [recomputeEdges, selectedAgentId]);

  useEffect(() => {
    if (layout !== 'flow') return;
    const container = canvasRef.current;
    if (!container) return;
    const ro = new ResizeObserver(() => recomputeEdges());
    ro.observe(container);
    window.addEventListener('resize', recomputeEdges);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', recomputeEdges);
    };
  }, [layout, recomputeEdges]);

  const fetchSwarmLogs = useCallback(async () => {
    setLogsLoading(true);
    setLogsError(null);
    try {
      const execList = await api.listExecutions({ limit: 10 });
      const swarmExec = (execList.items ?? []).find(
        (exec) => exec.target_id === 'outreach_swarm' || exec.target_id === 'swarm_outreach',
      );
      if (swarmExec) {
        const execLogs = await api.getExecutionLogs(swarmExec.execution_id, 100);
        if (execLogs.items.length > 0) {
          setLogs(execLogs.items);
          setLogSourceLabel(`exec ${swarmExec.execution_id.slice(0, 8)}`);
          return;
        }
      }
      const fallback = await api.listLogs({ q: 'swarm', limit: 50 });
      setLogs(fallback.items);
      setLogSourceLabel('query "swarm"');
    } catch (err) {
      setLogsError(err instanceof Error ? err.message : 'Failed to load raw swarm logs');
    } finally {
      setLogsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!rawLogsOpen) return;
    fetchSwarmLogs();
  }, [rawLogsOpen, fetchSwarmLogs]);

  useEffect(() => {
    if (!rawLogsOpen || !isActive) return;
    const timer = window.setInterval(fetchSwarmLogs, 4000);
    return () => window.clearInterval(timer);
  }, [rawLogsOpen, isActive, fetchSwarmLogs]);

  const visibleLogs = useMemo(() => {
    if (!selectedAgentId) return logs;
    const needle = selectedAgentId.toLowerCase();
    return logs.filter(
      (entry) =>
        entry.message.toLowerCase().includes(needle) ||
        entry.layer.toLowerCase().includes(needle) ||
        JSON.stringify(entry.data || {}).toLowerCase().includes(needle),
    );
  }, [logs, selectedAgentId]);

  const handleOpenRawLogs = (tab: 'logs' | 'json', agentId?: string) => {
    if (agentId) setSelectedAgentId(agentId);
    setDrawerTab(tab);
    setRawLogsOpen(true);
  };

  const activeFocusId = hoveredAgentId || selectedAgentId;

  const statusPill = isActive
    ? {
        label: 'Live',
        className: 'border-warning-solid/45 bg-warning-solid/15 text-on-tier-c',
        dot: 'bg-warning-solid animate-pulse',
      }
    : totalAgents > 0
      ? {
          label: 'Last Run',
          className: 'border-success-solid/35 bg-primary/15 text-on-tier-a',
          dot: 'bg-success-solid',
        }
      : {
          label: 'Standby',
          className: 'border-border bg-surface text-on-surface-secondary',
          dot: 'bg-border-strong',
        };

  return (
    <aside className="w-full lg:w-[360px] xl:w-[400px] border-t lg:border-t-0 lg:border-l border-border-subtle bg-canvas flex flex-col lg:min-h-0 max-h-[540px] lg:max-h-none shrink-0">
      {/* Compact Sidebar Header */}
      <div className="px-md py-sm bg-surface/60 border-b border-border-subtle flex flex-col gap-xs shrink-0">
        {/* Row 1: Title + Status Pill + Close */}
        <div className="flex items-center justify-between gap-xs">
          <div className="flex items-center gap-xs min-w-0">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase truncate">
              Swarm Topology
            </span>
            <span
              className={`h-5 px-2 rounded-full border font-mono text-[10.5px] inline-flex items-center gap-1.5 shrink-0 ${statusPill.className}`}
            >
              <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${statusPill.dot}`} />
              {statusPill.label}
            </span>
            {swarm?.mode === 'scaled' && (
              <span
                className="h-5 px-1.5 rounded-full border border-border-strong bg-card font-mono text-[10px] text-on-canvas inline-flex items-center shrink-0"
                title="Backend marks mode='scaled' when 6 or more agents are spawned"
              >
                ≥6
              </span>
            )}
          </div>
          {onClose && (
            <button
              type="button"
              aria-label="Hide swarm panel"
              onClick={onClose}
              className="w-6 h-6 rounded-xs text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover inline-flex items-center justify-center text-base leading-none shrink-0 transition-colors"
              title="Hide Swarm panel"
            >
              ×
            </button>
          )}
        </div>

        {/* Row 2: Summary + Run Label + Stop Button when active */}
        <div className="flex items-center justify-between gap-xs">
          <div className="flex flex-col min-w-0">
            <span className="font-mono text-[11.5px] text-on-tier-a tabular-nums truncate">
              {swarm?.summary || '0 active agents · Swarm standby'}
            </span>
            {swarm?.run_label && (
              <span className="font-mono text-[10.5px] text-on-surface-muted tabular-nums truncate">
                {swarm.run_label}
              </span>
            )}
          </div>

          {isActive && onStop && (
            <button
              type="button"
              disabled={stopping}
              onClick={onStop}
              className="ui-btn-danger h-7 px-2.5 text-[11.5px] shrink-0"
            >
              <span className="w-2 h-2 rounded-[2px] bg-danger-solid shrink-0" aria-hidden="true" />
              <span>{stopping ? 'Stopping...' : 'Stop'}</span>
            </button>
          )}
        </div>

        {/* Row 3: Flow / Timeline toggle + Raw Logs */}
        <div className="flex items-center justify-between gap-xs pt-0.5">
          <div className="ui-segment-group" role="group" aria-label="Swarm visualization mode">
            <button
              type="button"
              aria-pressed={layout === 'flow'}
              onClick={() => setLayout('flow')}
              className={`ui-segment-btn ${layout === 'flow' ? 'ui-segment-btn-active' : ''}`}
            >
              Flow
            </button>
            <button
              type="button"
              aria-pressed={layout === 'timeline'}
              onClick={() => setLayout('timeline')}
              className={`ui-segment-btn ${layout === 'timeline' ? 'ui-segment-btn-active' : ''}`}
            >
              Timeline ({totalAgents})
            </button>
          </div>

          <button
            type="button"
            aria-expanded={rawLogsOpen}
            onClick={() => setRawLogsOpen((prev) => !prev)}
            className="h-7 px-2.5 rounded-sm border border-border bg-card text-on-canvas hover:bg-card-hover font-label text-[11.5px] transition-colors"
          >
            {rawLogsOpen ? 'Hide Logs' : 'Raw Logs'}
          </button>
        </div>
      </div>

      {/* Main Scrollable Diagram / Timeline Body */}
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
        {totalAgents === 0 ? (
          <div className="flex-1 swarm-dot-grid p-md flex flex-col items-center justify-center text-center gap-xs">
            <span className="w-9 h-9 rounded-full border border-border bg-card flex items-center justify-center text-on-surface-secondary">
              <svg className="w-4 h-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                <circle cx="8" cy="3.5" r="1.8" />
                <circle cx="3.5" cy="12" r="1.8" />
                <circle cx="12.5" cy="12" r="1.8" />
                <path d="M7.1 5.1L4.4 10.4M8.9 5.1l2.7 5.3M5.3 12h5.4" strokeLinecap="round" />
              </svg>
            </span>
            <p className="font-body text-body-sm text-on-surface-secondary max-w-[240px]">
              Swarm orchestrator is in standby. Click <strong>Run Swarm</strong> to spawn agents.
            </p>
            <span className="font-mono text-[11px] text-on-surface-muted">0 active nodes</span>
          </div>
        ) : layout === 'flow' ? (
          <div className="flex-1 min-h-0 overflow-y-auto swarm-dot-grid bg-surface/60">
            <div ref={canvasRef} className="relative px-sm py-md flex flex-col items-center gap-6">
              {/* Dynamic SVG Vertical Bezier Edges */}
              <svg
                width={svgSize.w}
                height={svgSize.h}
                className="pointer-events-none absolute inset-0 z-0"
                aria-hidden="true"
              >
                {edges.map((edge) => {
                  const isRunning = edge.state === 'RUNNING';
                  const isConnected =
                    !!activeFocusId &&
                    (edge.fromId === activeFocusId || edge.toId === activeFocusId);
                  const dimmed = !!activeFocusId && !isConnected;
                  const stroke = isRunning ? '#D29922' : '#3FB950';
                  const opacity = dimmed ? 0.12 : isRunning || isConnected ? 0.92 : 0.32;
                  return (
                    <path
                      key={edge.key}
                      d={edge.d}
                      fill="none"
                      stroke={stroke}
                      strokeOpacity={opacity}
                      strokeWidth={isConnected || isRunning ? 2 : 1.5}
                      strokeLinecap="round"
                      className={isRunning ? 'swarm-edge-active' : 'transition-opacity duration-150'}
                    />
                  );
                })}
              </svg>

              {/* Top Node: Orchestrator Hub */}
              <div className="relative z-10 flex flex-col items-center gap-1">
                <span className="px-2 py-0.5 rounded-full border border-border bg-card font-mono text-[10px] uppercase tracking-wider text-on-surface-secondary">
                  Orchestrator
                </span>
                <div
                  ref={setNodeRef(ORCHESTRATOR_NODE_ID)}
                  className={`w-[196px] rounded-md border bg-card/95 backdrop-blur-sm shadow-card px-sm py-2 flex items-center gap-2.5 ${
                    isActive ? 'border-warning-solid/50 ring-1 ring-warning-solid/30' : 'border-border-strong'
                  }`}
                >
                  <span
                    className={`w-7 h-7 rounded-full border flex items-center justify-center shrink-0 ${
                      isActive
                        ? 'bg-warning-solid/15 border-warning-solid/45 text-on-tier-c'
                        : 'bg-primary/15 border-success-solid/40 text-on-tier-a'
                    }`}
                  >
                    <svg className="w-3.5 h-3.5" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                      <circle cx="8" cy="3.5" r="1.8" />
                      <circle cx="3.5" cy="12" r="1.8" />
                      <circle cx="12.5" cy="12" r="1.8" />
                      <path d="M7.1 5.1L4.4 10.4M8.9 5.1l2.7 5.3M5.3 12h5.4" strokeLinecap="round" />
                    </svg>
                  </span>
                  <div className="flex flex-col min-w-0">
                    <span className="font-mono text-[11.5px] font-medium text-on-canvas truncate">
                      {swarm?.orchestrator || 'antigravity_ide'}
                    </span>
                    <span className="font-mono text-[10.5px] text-on-surface-secondary tabular-nums">
                      {doneAgents}/{totalAgents} completed
                    </span>
                  </div>
                </div>
              </div>

              {/* Populated Stage Rows */}
              {populatedStages.map((stage) => {
                const isSingle = stage.agents.length === 1;
                return (
                  <div key={stage.title} className="relative z-10 w-full flex flex-col items-center gap-1.5">
                    <span className="px-2 py-0.5 rounded-full border border-border bg-card font-mono text-[10px] uppercase tracking-wider text-on-surface-secondary tabular-nums">
                      {stage.title} · {stage.agents.length}
                    </span>

                    <div
                      className={
                        isSingle
                          ? 'w-full max-w-[240px] grid grid-cols-1 gap-2'
                          : 'w-full grid grid-cols-2 gap-2'
                      }
                    >
                      {stage.agents.map((agent) => {
                        const vis = getStateVisual(agent.state);
                        const isSelected = selectedAgentId === agent.id;
                        const isDimmed =
                          !!activeFocusId && activeFocusId !== agent.id && !isSelected;
                        const barPct =
                          agent.durationSec !== null
                            ? Math.max(8, Math.round((agent.durationSec / maxDurationSec) * 100))
                            : agent.state === 'RUNNING'
                              ? 60
                              : 100;

                        return (
                          <button
                            key={agent.id}
                            ref={setNodeRef(agent.id)}
                            type="button"
                            onClick={() =>
                              setSelectedAgentId((prev) => (prev === agent.id ? null : agent.id))
                            }
                            onMouseEnter={() => setHoveredAgentId(agent.id)}
                            onMouseLeave={() => setHoveredAgentId(null)}
                            aria-pressed={isSelected}
                            className={`text-left rounded-md border bg-card/95 backdrop-blur-sm shadow-card p-2 flex flex-col gap-1.5 transition-all duration-150 focus:outline-none focus:ring-2 focus:ring-primary/40 ${
                              isSelected
                                ? `border-primary ring-1 ${vis.ring} bg-card-hover`
                                : `${vis.border} hover:bg-card-hover hover:border-border-strong`
                            } ${isDimmed ? 'opacity-65' : 'opacity-100'}`}
                          >
                            <div className="flex items-start justify-between gap-1">
                              <div className="flex items-center gap-1.5 min-w-0">
                                <span
                                  className={`w-5 h-5 rounded-full border flex items-center justify-center shrink-0 ${getRoleTint(
                                    agent,
                                  )}`}
                                >
                                  {renderRoleIcon(agent, 'w-3 h-3')}
                                </span>
                                <span className="font-mono text-[11px] font-medium text-on-canvas truncate leading-tight">
                                  {agent.id}
                                </span>
                              </div>
                              <span
                                className={`w-1.5 h-1.5 rounded-full mt-1 shrink-0 ${vis.dot}`}
                                title={agent.state}
                              />
                            </div>

                            <span className="font-body text-[10px] text-on-surface-secondary truncate leading-none">
                              {agent.friendlyRole}
                            </span>

                            <p className="font-body text-[10.5px] leading-snug text-on-surface-secondary line-clamp-2">
                              {agent.cleanTask}
                            </p>

                            {agent.company && (
                              <span className="w-fit px-1 py-0.5 rounded-xs border border-border bg-surface font-mono text-[9.5px] leading-none text-on-canvas truncate max-w-full">
                                {agent.company}
                              </span>
                            )}

                            <div className="flex items-center gap-1.5 pt-0.5">
                              <div className="flex-1 h-1 rounded-full bg-surface-subtle overflow-hidden">
                                <div
                                  className={`h-full rounded-full ${vis.bar} ${
                                    agent.state === 'RUNNING' ? 'animate-pulse' : ''
                                  }`}
                                  style={{ width: `${barPct}%` }}
                                />
                              </div>
                              <span className="font-mono text-[10px] text-on-surface-secondary tabular-nums shrink-0">
                                {agent.duration}
                              </span>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}

              {emptyStageTitles.length > 0 && (
                <p className="relative z-10 font-mono text-[10.5px] text-on-surface-muted text-center px-sm">
                  Skipped empty: {emptyStageTitles.join(', ')}
                </p>
              )}
            </div>
          </div>
        ) : (
          /* Compact Vertical Timeline View */
          <div className="flex-1 min-h-0 overflow-y-auto p-sm flex flex-col gap-xs">
            <div className="flex flex-wrap items-center gap-xs pb-xs">
              {STATUS_FILTERS.map((filterKey) => {
                const count = statusCounts[filterKey];
                if (filterKey !== 'ALL' && count === 0) return null;
                const active = statusFilter === filterKey;
                return (
                  <button
                    key={filterKey}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setStatusFilter(filterKey)}
                    className={`h-6 px-2 rounded-full border font-mono text-[10.5px] tabular-nums transition-colors ${
                      active
                        ? 'border-primary/60 bg-primary/15 text-on-tier-a'
                        : 'border-border-subtle bg-card text-on-surface-secondary hover:text-on-canvas hover:border-border-strong'
                    }`}
                  >
                    {filterKey === 'ALL' ? 'All' : filterKey} ({count})
                  </button>
                );
              })}
            </div>

            <div className="flex flex-col gap-xs">
              {filteredAgents.map((agent) => {
                const vis = getStateVisual(agent.state);
                const barPct =
                  agent.durationSec !== null
                    ? Math.max(6, Math.round((agent.durationSec / maxDurationSec) * 100))
                    : agent.state === 'RUNNING'
                      ? 55
                      : 100;
                return (
                  <div
                    key={agent.id}
                    className="ui-card px-sm py-2 flex flex-col gap-1 hover:bg-card-hover transition-colors"
                  >
                    <div className="flex items-center justify-between gap-xs">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span
                          className={`w-5 h-5 rounded-full border flex items-center justify-center shrink-0 ${getRoleTint(
                            agent,
                          )}`}
                        >
                          {renderRoleIcon(agent, 'w-3 h-3')}
                        </span>
                        <span className="font-mono text-[11.5px] font-medium text-on-canvas truncate">
                          {agent.id}
                        </span>
                      </div>
                      <span
                        className={`px-1.5 py-0.5 rounded-xs border font-mono text-[10px] leading-none shrink-0 ${vis.badge}`}
                      >
                        {agent.state}
                      </span>
                    </div>

                    <div className="flex items-center justify-between gap-xs text-[10.5px] text-on-surface-secondary">
                      <span className="truncate">{agent.stage}</span>
                      <span className="font-mono tabular-nums shrink-0">{agent.duration}</span>
                    </div>

                    <p className="font-body text-[11px] text-on-surface-secondary line-clamp-2">
                      {agent.cleanTask}
                    </p>

                    <div className="flex items-center gap-2 pt-0.5">
                      <div className="flex-1 h-1 rounded-full bg-surface-subtle overflow-hidden">
                        <div
                          className={`h-full rounded-full ${vis.bar} ${
                            agent.state === 'RUNNING' ? 'animate-pulse' : ''
                          }`}
                          style={{ width: `${barPct}%` }}
                        />
                      </div>
                      <button
                        type="button"
                        onClick={() => handleOpenRawLogs('logs', agent.id)}
                        className="font-mono text-[10.5px] text-on-tier-a hover:underline shrink-0"
                      >
                        Logs
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Selected Agent Inspector Strip */}
        {selectedAgent && !rawLogsOpen && (
          <div className="border-t border-border bg-surface px-sm py-xs flex flex-col gap-1 shrink-0">
            <div className="flex items-center justify-between gap-xs">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="font-mono text-[11.5px] font-medium text-on-canvas truncate">
                  {selectedAgent.id}
                </span>
                <span
                  className={`px-1.5 py-0.5 rounded-xs border font-mono text-[10px] leading-none shrink-0 ${
                    getStateVisual(selectedAgent.state).badge
                  }`}
                >
                  {selectedAgent.state}
                </span>
              </div>
              <button
                type="button"
                aria-label="Clear selected agent"
                onClick={() => setSelectedAgentId(null)}
                className="w-5 h-5 rounded-xs text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover inline-flex items-center justify-center text-sm leading-none shrink-0"
              >
                ×
              </button>
            </div>
            <p className="font-body text-[11px] text-on-surface-secondary break-words max-h-20 overflow-y-auto">
              {selectedAgent.task}
            </p>
            <div className="flex items-center gap-xs pt-0.5">
              <button
                type="button"
                onClick={() => handleOpenRawLogs('logs', selectedAgent.id)}
                className="h-6 px-2 rounded-xs border border-border bg-card font-mono text-[10.5px] text-on-tier-a hover:bg-card-hover"
              >
                Logs
              </button>
              <button
                type="button"
                onClick={() => handleOpenRawLogs('json', selectedAgent.id)}
                className="h-6 px-2 rounded-xs border border-border bg-card font-mono text-[10.5px] text-on-canvas hover:bg-card-hover"
              >
                JSON
              </button>
              <span className="ml-auto font-mono text-[10.5px] text-on-surface-muted tabular-nums">
                {selectedAgent.duration}
              </span>
            </div>
          </div>
        )}

        {/* Collapsed-by-default Raw Logs & JSON Drawer */}
        {rawLogsOpen && (
          <div className="border-t border-border bg-surface flex flex-col max-h-64 shrink-0">
            <div className="px-sm py-1.5 border-b border-border-subtle flex items-center justify-between gap-xs">
              <div className="ui-segment-group" role="tablist" aria-label="Raw swarm inspection">
                <button
                  type="button"
                  role="tab"
                  aria-selected={drawerTab === 'logs'}
                  onClick={() => setDrawerTab('logs')}
                  className={`ui-segment-btn ${drawerTab === 'logs' ? 'ui-segment-btn-active' : ''}`}
                >
                  Logs ({visibleLogs.length})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={drawerTab === 'json'}
                  onClick={() => setDrawerTab('json')}
                  className={`ui-segment-btn ${drawerTab === 'json' ? 'ui-segment-btn-active' : ''}`}
                >
                  JSON
                </button>
              </div>
              <div className="flex items-center gap-xs">
                {drawerTab === 'logs' && (
                  <button
                    type="button"
                    disabled={logsLoading}
                    onClick={fetchSwarmLogs}
                    className="h-6 px-2 rounded-xs border border-border bg-card font-mono text-[10.5px] text-on-canvas hover:bg-card-hover disabled:opacity-50"
                  >
                    {logsLoading ? '...' : 'Refresh'}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setRawLogsOpen(false)}
                  className="w-6 h-6 rounded-xs border border-border bg-card font-mono text-[11px] text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover inline-flex items-center justify-center"
                  aria-label="Collapse raw logs"
                >
                  ×
                </button>
              </div>
            </div>

            {selectedAgentId && (
              <div className="px-sm py-1 border-b border-border-subtle flex items-center justify-between gap-xs text-[10.5px] font-mono">
                <span className="text-on-tier-a truncate">filter: {selectedAgentId}</span>
                <button
                  type="button"
                  onClick={() => setSelectedAgentId(null)}
                  className="text-on-surface-secondary hover:text-on-canvas shrink-0"
                >
                  clear
                </button>
              </div>
            )}

            {drawerTab === 'logs' ? (
              <div className="flex-1 min-h-0 overflow-y-auto p-sm font-mono text-[10.5px] leading-relaxed">
                {logsError ? (
                  <p className="text-on-tier-d">{logsError}</p>
                ) : logsLoading && logs.length === 0 ? (
                  <p className="text-on-surface-secondary">Loading swarm logs…</p>
                ) : visibleLogs.length === 0 ? (
                  <div className="flex flex-col gap-1 text-on-surface-secondary">
                    <p>
                      {selectedAgentId
                        ? `No lines matched "${selectedAgentId}". Backend logs lack structured agent_id.`
                        : 'No execution logs found yet.'}
                    </p>
                    {selectedAgentId && logs.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setSelectedAgentId(null)}
                        className="w-fit text-on-tier-a hover:underline"
                      >
                        Show all ({logs.length})
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="divide-y divide-border-subtle/60">
                    {visibleLogs.map((entry) => (
                      <div key={entry.id} className="py-1 flex flex-col gap-0.5">
                        <div className="flex items-center gap-xs text-[10px]">
                          <span className="text-on-surface-muted tabular-nums">
                            {formatLogTs(entry.ts)}
                          </span>
                          <span className={`uppercase ${logLevelClass(entry.level)}`}>
                            {entry.level}
                          </span>
                          <span className="text-on-surface-muted truncate">{logSourceLabel}</span>
                        </div>
                        <span className="text-on-canvas break-words">{entry.message}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <pre className="flex-1 min-h-0 overflow-auto p-sm font-mono text-[10.5px] leading-relaxed text-on-canvas">
                {JSON.stringify(selectedAgent ?? swarm ?? {}, null, 2)}
              </pre>
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
