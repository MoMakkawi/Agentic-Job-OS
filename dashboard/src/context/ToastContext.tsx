import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';

export type ToastVariant = 'success' | 'error' | 'warning' | 'info';

export interface ToastOptions {
  id?: string;
  detail?: string;
  durationMs?: number;
}

interface ToastItem {
  id: string;
  variant: ToastVariant;
  message: string;
  detail?: string;
  durationMs: number;
}

interface ToastContextValue {
  notify: (variant: ToastVariant, message: string, options?: ToastOptions) => string;
  success: (message: string, options?: ToastOptions) => string;
  error: (message: string, options?: ToastOptions) => string;
  warning: (message: string, options?: ToastOptions) => string;
  info: (message: string, options?: ToastOptions) => string;
  dismiss: (id: string) => void;
}

const MAX_TOASTS = 4;

const DEFAULT_DURATION: Record<ToastVariant, number> = {
  success: 3500,
  info: 3500,
  warning: 5000,
  error: 6500,
};

const VARIANT_DOT: Record<ToastVariant, string> = {
  success: 'bg-success-solid',
  error: 'bg-danger-solid',
  warning: 'bg-warning-solid',
  info: 'bg-info-solid',
};

const VARIANT_BORDER: Record<ToastVariant, string> = {
  success: 'border-success-solid/35',
  error: 'border-danger-solid/40',
  warning: 'border-warning-solid/40',
  info: 'border-border-strong',
};

const ToastContext = createContext<ToastContextValue | null>(null);

function makeToastId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `toast-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const timersRef = useRef<Map<string, number>>(new Map());

  const clearTimer = useCallback((id: string) => {
    const existing = timersRef.current.get(id);
    if (existing !== undefined) {
      window.clearTimeout(existing);
      timersRef.current.delete(id);
    }
  }, []);

  const dismiss = useCallback(
    (id: string) => {
      clearTimer(id);
      setToasts((prev) => prev.filter((t) => t.id !== id));
    },
    [clearTimer],
  );

  const scheduleDismiss = useCallback(
    (id: string, durationMs: number) => {
      clearTimer(id);
      if (durationMs <= 0) return;
      const timer = window.setTimeout(() => {
        timersRef.current.delete(id);
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, durationMs);
      timersRef.current.set(id, timer);
    },
    [clearTimer],
  );

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      timers.clear();
    };
  }, []);

  const notify = useCallback(
    (variant: ToastVariant, message: string, options: ToastOptions = {}): string => {
      const id = options.id || makeToastId();
      const durationMs = options.durationMs ?? DEFAULT_DURATION[variant];
      const next: ToastItem = {
        id,
        variant,
        message,
        detail: options.detail,
        durationMs,
      };

      setToasts((prev) => {
        const idx = prev.findIndex((t) => t.id === id);
        if (idx >= 0) {
          const updated = [...prev];
          updated[idx] = next;
          return updated;
        }
        const trimmed = prev.length >= MAX_TOASTS ? prev.slice(prev.length - (MAX_TOASTS - 1)) : prev;
        return [...trimmed, next];
      });

      scheduleDismiss(id, durationMs);
      return id;
    },
    [scheduleDismiss],
  );

  const success = useCallback((message: string, options?: ToastOptions) => notify('success', message, options), [notify]);
  const error = useCallback((message: string, options?: ToastOptions) => notify('error', message, options), [notify]);
  const warning = useCallback((message: string, options?: ToastOptions) => notify('warning', message, options), [notify]);
  const info = useCallback((message: string, options?: ToastOptions) => notify('info', message, options), [notify]);

  const value = useMemo<ToastContextValue>(
    () => ({ notify, success, error, warning, info, dismiss }),
    [notify, success, error, warning, info, dismiss],
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        aria-label="Notifications"
        className="fixed bottom-12 right-4 z-[60] flex flex-col gap-2 w-[min(360px,calc(100vw-2rem))] pointer-events-none"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.variant === 'error' ? 'alert' : 'status'}
            className={`pointer-events-auto bg-card border ${VARIANT_BORDER[toast.variant]} rounded-md shadow-popover px-3.5 py-2.5 flex items-start gap-2.5 transition-all duration-150`}
          >
            <span className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${VARIANT_DOT[toast.variant]}`} aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="font-body text-[13px] leading-snug text-on-canvas break-words">{toast.message}</p>
              {toast.detail && (
                <p className="mt-0.5 font-mono text-[11px] leading-snug text-on-surface-secondary break-words">
                  {toast.detail}
                </p>
              )}
            </div>
            <button
              type="button"
              aria-label="Dismiss notification"
              onClick={() => dismiss(toast.id)}
              className="w-5 h-5 -mr-1 -mt-0.5 rounded-xs text-on-surface-secondary hover:text-on-canvas hover:bg-card-hover inline-flex items-center justify-center text-sm leading-none shrink-0 transition-colors"
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error('useToast must be used within a ToastProvider');
  }
  return ctx;
}
