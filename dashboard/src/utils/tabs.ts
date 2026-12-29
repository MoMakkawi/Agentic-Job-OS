const OVERVIEW_SCROLL_KEY = 'jobos_overview_scroll_v1';

interface SavedScroll {
  top: number;
  left: number;
  search: string;
  ts: number;
}

export function saveOverviewScroll(top: number, left: number): void {
  const payload: SavedScroll = {
    top,
    left,
    search: window.location.search,
    ts: Date.now(),
  };
  const json = JSON.stringify(payload);
  try {
    window.sessionStorage.setItem(OVERVIEW_SCROLL_KEY, json);
  } catch {
    // ignore storage errors
  }
  try {
    window.localStorage.setItem(OVERVIEW_SCROLL_KEY, json);
  } catch {
    // ignore storage errors
  }
}

export function consumeOverviewScroll(): { top: number; left: number } | null {
  const tryRead = (store: Storage): SavedScroll | null => {
    try {
      const raw = store.getItem(OVERVIEW_SCROLL_KEY);
      if (!raw) return null;
      store.removeItem(OVERVIEW_SCROLL_KEY);
      const parsed = JSON.parse(raw) as SavedScroll;
      if (
        !parsed ||
        typeof parsed.ts !== 'number' ||
        Date.now() - parsed.ts > 15_000 ||
        parsed.search !== window.location.search
      ) {
        return null;
      }
      return parsed;
    } catch {
      return null;
    }
  };

  const found = tryRead(window.sessionStorage) || tryRead(window.localStorage);
  if (!found) return null;
  try {
    window.localStorage.removeItem(OVERVIEW_SCROLL_KEY);
  } catch {
    // ignore
  }
  return {
    top: typeof found.top === 'number' ? found.top : 0,
    left: typeof found.left === 'number' ? found.left : 0,
  };
}

export function openJobTab(jobId: number): boolean {
  const url = `/jobs/${jobId}`;
  // Do NOT pass 'noopener,noreferrer' in the 3rd arg — per HTML spec that forces
  // window.open() to return null even when the tab actually opened.
  const win = window.open(url, '_blank');
  if (!win) {
    return false;
  }
  try {
    win.opener = null;
  } catch {
    // ignore cross-origin restrictions
  }
  return true;
}

export function openJobKeepingOverviewFocus(
  jobId: number,
  navigateToJob: () => void,
  allowTabSwap: boolean,
): boolean {
  if (allowTabSwap) {
    const overviewTab = window.open(window.location.href, '_blank');
    if (overviewTab) {
      try {
        overviewTab.opener = null;
      } catch {
        // ignore cross-origin restrictions
      }
      navigateToJob();
      return true;
    }
  }
  return openJobTab(jobId);
}

export function openJobInBackgroundTab(jobId: number): boolean {
  return openJobTab(jobId);
}

export function openJobsBatch(ids: number[]): { opened: number; blockedIds: number[] } {
  let opened = 0;
  const blockedIds: number[] = [];

  for (const id of ids) {
    const ok = openJobTab(id);
    if (ok) {
      opened += 1;
    } else {
      blockedIds.push(id);
    }
  }

  return { opened, blockedIds };
}

export function openJobsBatchKeepingOverviewFocus(
  ids: number[],
  options: {
    onNavigateLastJob: (jobId: number) => void;
    allowTabSwap: boolean;
  },
): { opened: number; blockedIds: number[]; swapped: boolean } {
  if (ids.length === 0) {
    return { opened: 0, blockedIds: [], swapped: false };
  }

  let opened = 0;
  const blockedIds: number[] = [];

  // Open ids[0 .. N-2] synchronously inside the user gesture handler.
  // Do NOT pass 'noopener,noreferrer' in the 3rd arg of window.open() because per
  // HTML spec that always returns null and breaks pop-up block detection.
  for (let i = 0; i < ids.length - 1; i += 1) {
    if (openJobTab(ids[i])) {
      opened += 1;
    } else {
      blockedIds.push(ids[i]);
    }
  }

  const lastId = ids[ids.length - 1];

  // If any earlier tab was blocked, do NOT swap Overview away — keep user on Overview
  // and preserve all unopened IDs (including lastId) for Retry Blocked.
  if (blockedIds.length > 0) {
    blockedIds.push(lastId);
    return { opened, blockedIds, swapped: false };
  }

  // Final step: open a fresh Overview tab (so browser focuses it with exact searchParams
  // + restored scroll position) and navigate the original tab to lastId.
  if (options.allowTabSwap) {
    const overviewTab = window.open(window.location.href, '_blank');
    if (overviewTab) {
      try {
        overviewTab.opener = null;
      } catch {
        // ignore cross-origin restrictions
      }
      options.onNavigateLastJob(lastId);
      opened += 1;
      return { opened, blockedIds: [], swapped: true };
    }
    blockedIds.push(lastId);
    return { opened, blockedIds, swapped: false };
  }

  if (openJobTab(lastId)) {
    opened += 1;
  } else {
    blockedIds.push(lastId);
  }
  return { opened, blockedIds, swapped: false };
}

export function buildJobAbsoluteUrls(ids: number[]): string[] {
  const origin = window.location.origin;
  return ids.map((id) => `${origin}/jobs/${id}`);
}
