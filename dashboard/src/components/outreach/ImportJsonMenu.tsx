import { useEffect, useRef, useState, type ChangeEvent } from 'react';

interface ImportJsonMenuProps {
  disabled?: boolean;
  onReloadServerJson: () => Promise<void> | void;
  onImportDrafts: (drafts: Record<string, unknown>[], sourceLabel: string) => Promise<void> | void;
  onError: (message: string) => void;
}

export default function ImportJsonMenu({
  disabled = false,
  onReloadServerJson,
  onImportDrafts,
  onError,
}: ImportJsonMenuProps) {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };

    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const handleReload = async () => {
    setOpen(false);
    await onReloadServerJson();
  };

  const handleUploadClick = () => {
    setOpen(false);
    fileInputRef.current?.click();
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    // Reset input so selecting the same file again still triggers onChange.
    event.target.value = '';
    if (!file) return;

    try {
      const text = await file.text();
      const parsed: unknown = JSON.parse(text);
      const rawDrafts = Array.isArray(parsed)
        ? parsed
        : parsed && typeof parsed === 'object' && Array.isArray((parsed as { drafts?: unknown }).drafts)
          ? (parsed as { drafts: unknown[] }).drafts
          : null;

      if (
        !rawDrafts ||
        rawDrafts.length === 0 ||
        !rawDrafts.every((item) => item !== null && typeof item === 'object' && !Array.isArray(item))
      ) {
        onError('Invalid JSON format: expected a non-empty array of drafts or { "drafts": [...] }.');
        return;
      }

      await onImportDrafts(rawDrafts as Record<string, unknown>[], file.name);
    } catch (err) {
      const reason = err instanceof Error ? err.message : 'Unable to parse JSON file';
      onError(`Failed to import ${file.name}: ${reason}`);
    }
  };

  return (
    <div ref={menuRef} className="relative flex items-center gap-xs">
      <button
        type="button"
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        title="Import existing JSON drafts instead of running the swarm"
        className="ui-btn-secondary"
      >
        <svg
          className="w-3.5 h-3.5 text-on-surface-secondary shrink-0"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          aria-hidden="true"
        >
          <path d="M8 2.5v7.5m0 0L5.25 7.25M8 10l2.75-2.75M2.5 11.5v1a1 1 0 001 1h9a1 1 0 001-1v-1" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        <span>Import JSON</span>
        <svg
          className={`w-3 h-3 text-on-surface-secondary transition-transform ${open ? 'rotate-180' : ''}`}
          viewBox="0 0 12 12"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          aria-hidden="true"
        >
          <path d="M3 4.5L6 7.5L9 4.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      <span className="hidden sm:inline font-body text-[11.5px] text-on-surface-secondary whitespace-nowrap">
        Imports saved drafts
      </span>

      <input
        ref={fileInputRef}
        type="file"
        accept=".json,application/json"
        onChange={handleFileChange}
        className="hidden"
        aria-hidden="true"
        tabIndex={-1}
      />

      {open && (
        <div
          role="menu"
          aria-label="Import JSON drafts"
          className="absolute left-0 top-full mt-1.5 z-40 w-72 rounded-md border border-border-strong bg-card shadow-popover p-1.5 flex flex-col gap-1"
        >
          <div className="px-2.5 py-2 border-b border-border-subtle">
            <p className="font-body text-[11.5px] leading-snug text-on-surface-secondary">
              Imports existing JSON drafts into the outreach queue without starting the swarm.
            </p>
          </div>

          <button
            type="button"
            role="menuitem"
            onClick={handleReload}
            className="w-full text-left px-2.5 py-2 rounded-xs hover:bg-card-hover transition-colors flex flex-col gap-0.5 focus:outline-none focus:ring-2 focus:ring-primary/35"
          >
            <span className="font-label text-[12px] text-on-canvas">
              Reload <code className="font-mono text-[11.5px]">swarm_outreach.json</code>
            </span>
            <span className="font-body text-[11px] text-on-surface-secondary">
              Re-reads saved drafts from server runtime storage
            </span>
          </button>

          <button
            type="button"
            role="menuitem"
            onClick={handleUploadClick}
            className="w-full text-left px-2.5 py-2 rounded-xs hover:bg-card-hover transition-colors flex flex-col gap-0.5 focus:outline-none focus:ring-2 focus:ring-primary/35"
          >
            <span className="font-label text-[12px] text-on-canvas">Upload .json file…</span>
            <span className="font-body text-[11px] text-on-surface-secondary">
              Accepts <code className="font-mono text-[11px]">{'{ drafts: [...] }'}</code> or draft array
            </span>
          </button>
        </div>
      )}
    </div>
  );
}
