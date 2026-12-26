import { useEffect, useRef } from 'react';

export function usePolling(callback: () => void, intervalMs: number, enabled = true): void {
  const savedCb = useRef(callback);
  savedCb.current = callback;

  useEffect(() => {
    if (!enabled || intervalMs <= 0) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        savedCb.current();
      }
    }, intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs, enabled]);
}
