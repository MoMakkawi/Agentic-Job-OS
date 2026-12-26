import React, { useCallback, useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { api, ApiClientError, getStoredToken, setStoredToken } from '../api/client';
import { usePolling } from '../hooks/usePolling';
import type { LogEntry, TechHealth } from '../types/api';

function parseLogEntry(entry: LogEntry): {
  ts: string;
  level: string;
  levelColor: string;
  msgColor: string;
  layer: string;
  message: string;
} {
  const ts = (entry.ts || '').replace('T', ' ').replace('Z', '').slice(0, 19);
  const rawLvl = (entry.level || 'INFO').toUpperCase();
  const level = rawLvl === 'WARNING' ? 'WARN' : rawLvl;
  const msg = entry.message || '';

  let levelColor = 'text-on-surface-secondary';
  let msgColor = 'text-on-canvas';
  if (rawLvl === 'ERROR' || rawLvl === 'CRITICAL') {
    levelColor = 'text-on-tier-d';
    msgColor = 'text-on-tier-d';
  } else if (rawLvl === 'WARN' || rawLvl === 'WARNING') {
    levelColor = 'text-on-tier-c';
    msgColor = 'text-on-tier-c';
  } else if (rawLvl === 'SUCCESS' || /shortlist|completed|rendered|verified|\bok\b/i.test(msg)) {
    levelColor = 'text-on-tier-a';
    msgColor = 'text-on-tier-a';
  }
  return { ts, level, levelColor, msgColor, layer: entry.layer || 'pipeline', message: msg };
}

export default function AppShell({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const isLogsPage = location.pathname === '/logs';
  const isOverviewActive = location.pathname === '/' || location.pathname.startsWith('/jobs/');

  const [health, setHealth] = useState<TechHealth | null>(null);
  const [drawerLogs, setDrawerLogs] = useState<LogEntry[]>([]);
  const [authNeeded, setAuthNeeded] = useState(false);
  const [tokenInput, setTokenInput] = useState(getStoredToken());
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  // Drawer resize / collapse state (collapsed by default on /logs and mobile phones)
  const shouldStartCollapsed = isLogsPage || (typeof window !== 'undefined' && window.innerWidth < 768);
  const [isCollapsed, setIsCollapsed] = useState(shouldStartCollapsed);
  const [drawerHeight, setDrawerHeight] = useState(shouldStartCollapsed ? 34 : 136);
  const [savedHeight, setSavedHeight] = useState(136);

  useEffect(() => {
    setMobileMenuOpen(false);
    if (isLogsPage) {
      setIsCollapsed(true);
      setDrawerHeight(34);
    } else if (window.innerWidth >= 768) {
      setIsCollapsed(false);
      setDrawerHeight((prev) => (prev <= 40 ? savedHeight || 136 : prev));
    }
  }, [location.pathname, isLogsPage]); // eslint-disable-line react-hooks/exhaustive-deps

  const fetchShellData = useCallback(async () => {
    try {
      const [h, l] = await Promise.all([
        api.getTechHealth(false),
        api.listLogs({ limit: 30 }),
      ]);
      setHealth(h);
      setDrawerLogs(l.items || []);
      setAuthNeeded(false);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 401) {
        setAuthNeeded(true);
      }
    }
  }, []);

  useEffect(() => {
    fetchShellData();
  }, [fetchShellData]);

  usePolling(fetchShellData, 5000, !authNeeded);

  const handleToggleDrawer = () => {
    if (isCollapsed) {
      const restore = savedHeight > 40 ? savedHeight : 136;
      setDrawerHeight(restore);
      setIsCollapsed(false);
    } else {
      setSavedHeight(drawerHeight > 40 ? drawerHeight : 136);
      setDrawerHeight(34);
      setIsCollapsed(true);
    }
  };

  const applyResizeHeight = (clientY: number) => {
    const next = Math.min(360, Math.max(34, window.innerHeight - clientY));
    setDrawerHeight(next);
    setIsCollapsed(next <= 40);
    if (next > 40) setSavedHeight(next);
  };

  const handleStartResizeMouse = (e: React.MouseEvent) => {
    e.preventDefault();
    const onMove = (mv: MouseEvent) => applyResizeHeight(mv.clientY);
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const handleStartResizeTouch = () => {
    const onMove = (tv: TouchEvent) => {
      if (tv.touches.length > 0) applyResizeHeight(tv.touches[0].clientY);
    };
    const onEnd = () => {
      window.removeEventListener('touchmove', onMove);
      window.removeEventListener('touchend', onEnd);
    };
    window.addEventListener('touchmove', onMove, { passive: true });
    window.addEventListener('touchend', onEnd);
  };

  const handleSaveToken = (e: React.FormEvent) => {
    e.preventDefault();
    setStoredToken(tokenInput);
    fetchShellData();
  };

  const checks = health?.checks;
  const okCount = health?.ok_count ?? 4;
  const totalCount = health?.total_count ?? 4;

  const navClass = (active: boolean) =>
    active
      ? 'h-8 px-sm rounded-xs bg-surface-subtle text-on-surface flex items-center gap-sm relative'
      : 'h-8 px-sm rounded-xs text-on-surface-secondary hover:bg-surface-hover hover:text-on-surface flex items-center gap-sm';

  const renderSidebarContent = (onClose?: () => void) => (
    <>
      <div className="flex flex-col">
        <div className="h-12 px-md border-b border-border flex items-center justify-between">
          <div className="flex items-center gap-sm min-w-0">
            <img
              src="/logo.jpg"
              alt="Agentic Job OS logo"
              className="w-5 h-5 rounded-xs object-cover shrink-0"
            />
            <span className="font-headline text-headline-sm text-on-surface truncate">
              Agentic Job OS
            </span>
          </div>
          {onClose ? (
            <button
              type="button"
              onClick={onClose}
              aria-label="Close navigation"
              className="px-xs py-0.5 font-mono text-mono-xs text-on-surface-secondary hover:text-on-surface"
            >
              x
            </button>
          ) : (
            <span className="font-mono text-mono-xs text-on-surface-secondary">v2</span>
          )}
        </div>

        <div className="px-md pt-md pb-xs">
          <span className="font-mono text-mono-xs text-on-surface-secondary uppercase tracking-wider">
            Workspace
          </span>
        </div>

        <nav aria-label="Primary navigation" className="px-xs flex flex-col gap-0.5">
          <Link
            to="/"
            onClick={onClose}
            aria-current={isOverviewActive ? 'page' : undefined}
            className={navClass(isOverviewActive)}
          >
            <span
              className={`w-1 h-4 rounded-full shrink-0 ${
                isOverviewActive ? 'bg-primary' : 'bg-transparent'
              }`}
            />
            <svg
              className={`w-4 h-4 shrink-0 ${isOverviewActive ? 'text-on-tier-a' : ''}`}
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <rect x="2" y="2" width="5" height="5" rx="1" />
              <rect x="9" y="2" width="5" height="5" rx="1" />
              <rect x="2" y="9" width="5" height="5" rx="1" />
              <rect x="9" y="9" width="5" height="5" rx="1" />
            </svg>
            <span className="font-label text-label-md">Overview</span>
          </Link>

          <Link
            to="/outreach"
            onClick={onClose}
            aria-current={location.pathname === '/outreach' ? 'page' : undefined}
            className={navClass(location.pathname === '/outreach')}
          >
            <span
              className={`w-1 h-4 rounded-full shrink-0 ${
                location.pathname === '/outreach' ? 'bg-primary' : 'bg-transparent'
              }`}
            />
            <svg
              className={`w-4 h-4 shrink-0 ${
                location.pathname === '/outreach' ? 'text-on-tier-a' : ''
              }`}
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M14 2L7 9" />
              <path d="M14 2L9.5 14L7 9L2 6.5L14 2Z" />
            </svg>
            <span className="font-label text-label-md">Outreach</span>
          </Link>

          <Link
            to="/logs"
            onClick={onClose}
            aria-current={location.pathname === '/logs' ? 'page' : undefined}
            className={navClass(location.pathname === '/logs')}
          >
            <span
              className={`w-1 h-4 rounded-full shrink-0 ${
                location.pathname === '/logs' ? 'bg-primary' : 'bg-transparent'
              }`}
            />
            <svg
              className={`w-4 h-4 shrink-0 ${
                location.pathname === '/logs' ? 'text-on-tier-a' : ''
              }`}
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M3 4.5L6 7.5L3 10.5" />
              <path d="M8 11.5H13" />
            </svg>
            <span className="font-label text-label-md">Logs</span>
          </Link>

          <Link
            to="/settings"
            onClick={onClose}
            aria-current={location.pathname === '/settings' ? 'page' : undefined}
            className={navClass(location.pathname === '/settings')}
          >
            <span
              className={`w-1 h-4 rounded-full shrink-0 ${
                location.pathname === '/settings' ? 'bg-primary' : 'bg-transparent'
              }`}
            />
            <svg
              className={`w-4 h-4 shrink-0 ${
                location.pathname === '/settings' ? 'text-on-tier-a' : ''
              }`}
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M2.5 4.5H13.5M2.5 8H13.5M2.5 11.5H13.5" />
              <circle cx="5.5" cy="4.5" r="1.25" fill="#010409" />
              <circle cx="10.5" cy="8" r="1.25" fill="#010409" />
              <circle cx="6.5" cy="11.5" r="1.25" fill="#010409" />
            </svg>
            <span className="font-label text-label-md">Settings</span>
          </Link>
        </nav>
      </div>

      {/* Clean Tech Health KPI Block */}
      <div className="border-t border-border">
        <Link
          to="/settings"
          onClick={onClose}
          className="px-md py-sm hover:bg-surface-hover flex flex-col gap-xs"
          title="View full Tech Health in Settings"
        >
          <div className="flex items-center justify-between">
            <span className="font-label text-label-sm text-on-surface-secondary uppercase">
              Tech Health
            </span>
            <span
              className={`font-mono text-mono-xs ${
                okCount === totalCount ? 'text-on-tier-a' : 'text-on-tier-c'
              }`}
            >
              {okCount}/{totalCount} OK
            </span>
          </div>
          <div className="grid grid-cols-2 gap-x-sm gap-y-xs font-mono text-mono-xs tabular-nums">
            <span className="inline-flex items-center gap-xs text-on-canvas">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  checks?.sources !== false ? 'bg-success-solid' : 'bg-danger-solid'
                }`}
              />
              <span>Sources</span>
            </span>
            <span className="inline-flex items-center gap-xs text-on-canvas">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  checks?.db_wal !== false ? 'bg-success-solid' : 'bg-danger-solid'
                }`}
              />
              <span>DB WAL</span>
            </span>
            <span className="inline-flex items-center gap-xs text-on-canvas">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  checks?.ragarenn !== false ? 'bg-success-solid' : 'bg-warning-solid'
                }`}
              />
              <span>RAGaRenn</span>
            </span>
            <span className="inline-flex items-center gap-xs text-on-canvas">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  checks?.cv_pdf !== false ? 'bg-success-solid' : 'bg-danger-solid'
                }`}
              />
              <span>CV PDF</span>
            </span>
          </div>
        </Link>
      </div>
    </>
  );

  return (
    <div className="h-screen w-full flex flex-col overflow-hidden bg-canvas text-on-canvas font-body antialiased">
      {authNeeded && (
        <div className="fixed inset-0 z-50 bg-surface/95 flex items-center justify-center p-lg">
          <form
            onSubmit={handleSaveToken}
            className="w-full max-w-md bg-canvas border border-border p-xl flex flex-col gap-md"
          >
            <div className="flex items-center gap-sm">
              <img src="/logo.jpg" alt="Agentic Job OS logo" className="w-5 h-5 rounded-xs object-cover" />
              <span className="font-headline text-headline-md text-on-canvas">API Token Required</span>
            </div>
            <p className="font-body text-body-sm text-on-surface-secondary">
              This server is running in production mode. Enter your <code>JOBOS_API_TOKEN</code> to connect.
            </p>
            <input
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="Paste JOBOS_API_TOKEN..."
              className="ui-form-input font-mono text-[12px]"
            />
            <button
              type="submit"
              className="h-8 px-md rounded-xs bg-primary text-on-primary font-label text-label-md hover:opacity-90"
            >
              Connect
            </button>
          </form>
        </div>
      )}

      {/* Mobile Top Bar (< lg) */}
      <div className="lg:hidden h-11 px-md bg-surface border-b border-border flex items-center justify-between shrink-0">
        <div className="flex items-center gap-sm min-w-0">
          <button
            type="button"
            aria-label="Open menu"
            onClick={() => setMobileMenuOpen(true)}
            className="w-8 h-8 -ml-1 rounded-xs flex items-center justify-center text-on-canvas hover:bg-surface-hover"
          >
            <svg className="w-4 h-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
              <path d="M2.5 4h11M2.5 8h11M2.5 12h11" />
            </svg>
          </button>
          <img src="/logo.jpg" alt="Agentic Job OS logo" className="w-5 h-5 rounded-xs object-cover shrink-0" />
          <span className="font-headline text-headline-sm text-on-surface truncate">Agentic Job OS</span>
        </div>
        <Link
          to="/settings"
          className={`inline-flex items-center gap-xs font-mono text-mono-xs shrink-0 ${
            okCount === totalCount ? 'text-on-tier-a' : 'text-on-tier-c'
          }`}
        >
          <span
            className={`w-1.5 h-1.5 rounded-full ${
              okCount === totalCount ? 'bg-success-solid' : 'bg-warning-solid'
            }`}
          />
          <span>
            {okCount}/{totalCount} OK
          </span>
        </Link>
      </div>

      {/* Mobile Slide-Over Drawer (< lg) */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-40 lg:hidden flex">
          <div
            className="fixed inset-0 bg-black/60"
            onClick={() => setMobileMenuOpen(false)}
            aria-hidden="true"
          />
          <aside className="relative z-50 w-[220px] max-w-[80vw] h-full bg-surface border-r border-border flex flex-col justify-between select-none">
            {renderSidebarContent(() => setMobileMenuOpen(false))}
          </aside>
        </div>
      )}

      <div className="flex-1 flex min-h-0">
        {/* Desktop Left Sidebar Navigation Rail (196px) */}
        <aside className="hidden lg:flex w-[196px] shrink-0 bg-surface border-r border-border flex-col justify-between select-none">
          {renderSidebarContent()}
        </aside>

        {/* Active Screen */}
        <main className="flex-1 min-w-0 flex flex-col bg-canvas">{children}</main>
      </div>

      {/* Persistent Resizable Bottom Logs Drawer */}
      <footer
        id="logs-drawer"
        className="shrink-0 bg-surface border-t border-border flex flex-col"
        style={{ height: `${drawerHeight}px` }}
      >
        <div
          onMouseDown={handleStartResizeMouse}
          onTouchStart={handleStartResizeTouch}
          className="h-2 cursor-ns-resize flex items-center justify-center hover:bg-surface-hover touch-none shrink-0"
          title="Drag to resize logs drawer"
        >
          <span className="w-8 h-0.5 rounded-full bg-border-strong" />
        </div>
        <div className="h-7 px-md lg:px-lg border-b border-border flex items-center justify-between shrink-0">
          <div className="flex items-center gap-sm min-w-0">
            <span className="w-1.5 h-1.5 rounded-full bg-success-solid shrink-0" />
            <span className="font-label text-label-sm text-on-surface uppercase tracking-wider">
              Logs
            </span>
            {!isLogsPage && (
              <Link
                to="/logs"
                className="ml-sm font-mono text-mono-xs text-on-surface-secondary hover:text-on-canvas whitespace-nowrap"
              >
                Open full view -&gt;
              </Link>
            )}
          </div>
          <button
            type="button"
            onClick={handleToggleDrawer}
            className="px-sm py-0.5 rounded-xs border border-border bg-canvas font-mono text-mono-xs text-on-surface-secondary hover:text-on-canvas shrink-0"
          >
            {isCollapsed ? 'Expand' : 'Collapse'}
          </button>
        </div>
        {!isCollapsed && (
          <div
            id="logs-drawer-body"
            className="flex-1 min-h-0 overflow-y-auto overflow-x-auto px-md lg:px-lg py-sm font-mono text-mono-xs tabular-nums space-y-1"
          >
            {drawerLogs.length === 0 ? (
              <div className="text-on-surface-secondary leading-5">Waiting for log events...</div>
            ) : (
              drawerLogs.map((entry) => {
                const parsed = parseLogEntry(entry);
                return (
                  <div
                    key={entry.id}
                    className="flex items-baseline gap-sm whitespace-nowrap leading-5"
                  >
                    <span className="text-on-surface-secondary opacity-80 shrink-0">{parsed.ts}</span>
                    <span className={`w-[54px] shrink-0 font-medium ${parsed.levelColor}`}>
                      {parsed.level}
                    </span>
                    <span className="text-on-surface-secondary shrink-0">{parsed.layer}</span>
                    <span className={parsed.msgColor}>{parsed.message}</span>
                  </div>
                );
              })
            )}
          </div>
        )}
      </footer>
    </div>
  );
}
