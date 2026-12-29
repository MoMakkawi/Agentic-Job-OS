import { useEffect, useRef, useState } from 'react';
import { SORT_FIELD_LABELS } from './constants';
import { countActivePreferenceFilters, type SavedPreference } from '../../utils/savedViews';

interface SavedViewsMenuProps {
  views: SavedPreference[];
  activeViewId: string | null;
  onApply: (view: SavedPreference) => void;
  onSaveNew: (name: string) => void;
  onOverwrite: (viewId: string) => void;
  onRename: (viewId: string, name: string) => void;
  onDelete: (viewId: string) => void;
  onToggleDefault: (viewId: string) => void;
}

function summarizePreference(view: SavedPreference): string {
  const filterCount = countActivePreferenceFilters(view);
  const sortLabel = (view.sorts || [])
    .map((s) => `${SORT_FIELD_LABELS[s.field] || s.field} ${s.dir === 'asc' ? '↑' : '↓'}`)
    .join(', ');
  const pageLabel = view.pageSize > 0 ? `${view.pageSize}/pg` : 'current /pg';
  return `${filterCount} filter${filterCount === 1 ? '' : 's'} · ${sortLabel || 'default'} · ${pageLabel}`;
}

export default function SavedViewsMenu({
  views,
  activeViewId,
  onApply,
  onSaveNew,
  onOverwrite,
  onRename,
  onDelete,
  onToggleDefault,
}: SavedViewsMenuProps) {
  const [open, setOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const wrapRef = useRef<HTMLDivElement>(null);

  const activeView = views.find((v) => v.id === activeViewId) || null;

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
        setRenamingId(null);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        setRenamingId(null);
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const handleCreate = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) return;
    onSaveNew(trimmed);
    setNewName('');
  };

  const handleCommitRename = (viewId: string) => {
    const trimmed = renameDraft.trim();
    if (trimmed) {
      onRename(viewId, trimmed);
    }
    setRenamingId(null);
    setRenameDraft('');
  };

  return (
    <div ref={wrapRef} className="relative shrink-0">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="ui-btn-secondary px-2.5 h-8 text-[12px] gap-1.5 whitespace-nowrap"
      >
        <svg className="w-3.5 h-3.5 text-on-surface-secondary shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <path d="M3 2.5h10v11l-5-3-5 3v-11Z" strokeLinejoin="round" />
        </svg>
        <span className="max-w-[150px] truncate">{activeView ? activeView.name : 'Saved Preferences'}</span>
        {views.length > 0 && (
          <span className="px-1.5 py-0 rounded-full bg-surface-subtle border border-border-subtle font-mono text-[10px] text-on-surface-secondary tabular-nums">
            {views.length}
          </span>
        )}
        <svg className="w-3 h-3 text-on-surface-secondary shrink-0" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          <path d="M4.5 6.5L8 10l3.5-3.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          role="menu"
          className="absolute left-0 top-[calc(100%+6px)] z-40 w-[330px] max-w-[calc(100vw-2rem)] rounded-md bg-card border border-border-strong shadow-popover overflow-hidden flex flex-col"
        >
          <div className="px-3 py-2 border-b border-border-subtle bg-surface/60 flex items-center justify-between gap-2">
            <span className="font-label text-[11px] uppercase tracking-wider text-on-surface-secondary">
              Saved Preferences
            </span>
            {activeView && (
              <button
                type="button"
                onClick={() => onOverwrite(activeView.id)}
                className="font-label text-[11px] text-on-tier-a hover:underline whitespace-nowrap"
                title={`Overwrite "${activeView.name}" with current search, filters, sorts & page size`}
              >
                Update active
              </button>
            )}
          </div>

          <div className="max-h-64 overflow-y-auto divide-y divide-border-subtle">
            {views.length === 0 ? (
              <div className="px-3 py-4 text-center font-body text-[12px] text-on-surface-secondary">
                No saved preferences yet. Save your active search, filters, sort chain &amp; page size below.
              </div>
            ) : (
              views.map((view) => {
                const isActive = view.id === activeViewId;
                const isRenaming = renamingId === view.id;

                return (
                  <div
                    key={view.id}
                    className={`px-3 py-2 flex flex-col gap-1 transition-colors ${
                      isActive ? 'bg-primary/[0.08]' : 'hover:bg-card-hover'
                    }`}
                  >
                    {isRenaming ? (
                      <div className="flex items-center gap-1">
                        <input
                          type="text"
                          autoFocus
                          value={renameDraft}
                          onChange={(e) => setRenameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') handleCommitRename(view.id);
                            if (e.key === 'Escape') setRenamingId(null);
                          }}
                          className="ui-input h-7 flex-1 text-[12px]"
                        />
                        <button
                          type="button"
                          onClick={() => handleCommitRename(view.id)}
                          className="h-7 px-2 rounded-xs bg-primary text-on-primary font-label text-[11px]"
                        >
                          Save
                        </button>
                      </div>
                    ) : (
                      <div className="flex items-center justify-between gap-2">
                        <button
                          type="button"
                          onClick={() => {
                            onApply(view);
                            setOpen(false);
                          }}
                          className="flex-1 min-w-0 text-left flex items-center gap-1.5"
                        >
                          <span className="font-label text-[12.5px] text-on-canvas truncate">
                            {view.name}
                          </span>
                          {view.isDefault && (
                            <span className="px-1.5 py-0 rounded-full bg-primary/15 border border-success-solid/35 font-mono text-[9.5px] text-on-tier-a shrink-0">
                              Default
                            </span>
                          )}
                        </button>
                        <div className="flex items-center gap-0.5 shrink-0">
                          {isActive && (
                            <button
                              type="button"
                              onClick={() => onOverwrite(view.id)}
                              title="Overwrite with current filters & sort"
                              className="h-6 px-1.5 rounded-xs text-[10px] font-label text-on-tier-a hover:bg-primary/15 transition-colors"
                            >
                              Update
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => onToggleDefault(view.id)}
                            title={view.isDefault ? 'Unpin default on open' : 'Set as default on open'}
                            className={`w-6 h-6 rounded-xs inline-flex items-center justify-center transition-colors ${
                              view.isDefault
                                ? 'text-on-tier-a bg-primary/15'
                                : 'text-on-surface-muted hover:text-on-canvas hover:bg-surface-subtle'
                            }`}
                          >
                            <svg className="w-3 h-3" viewBox="0 0 16 16" fill={view.isDefault ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.5">
                              <path d="M8 2.2l1.75 3.55 3.92.57-2.84 2.76.67 3.9L8 11.14l-3.5 1.84.67-3.9-2.84-2.76 3.92-.57L8 2.2z" strokeLinejoin="round" />
                            </svg>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setRenamingId(view.id);
                              setRenameDraft(view.name);
                            }}
                            title="Rename preference"
                            className="w-6 h-6 rounded-xs text-on-surface-muted hover:text-on-canvas hover:bg-surface-subtle inline-flex items-center justify-center transition-colors"
                          >
                            <svg className="w-3 h-3" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                              <path d="M11.5 2.5l2 2L5 13H3v-2l8.5-8.5Z" strokeLinejoin="round" />
                            </svg>
                          </button>
                          <button
                            type="button"
                            onClick={() => onDelete(view.id)}
                            title="Delete preference"
                            className="w-6 h-6 rounded-xs text-on-surface-muted hover:text-on-tier-d hover:bg-danger-solid/10 inline-flex items-center justify-center transition-colors"
                          >
                            ×
                          </button>
                        </div>
                      </div>
                    )}
                    <div className="font-mono text-[10.5px] text-on-surface-muted truncate">
                      {summarizePreference(view)}
                    </div>
                  </div>
                );
              })
            )}
          </div>

          <form onSubmit={handleCreate} className="p-2 border-t border-border-subtle bg-surface/60 flex items-center gap-1.5">
            <input
              type="text"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder='Save current preference...'
              className="ui-input h-7 flex-1 text-[12px]"
            />
            <button
              type="submit"
              disabled={!newName.trim()}
              className="h-7 px-2.5 rounded-sm bg-primary text-on-primary font-label text-[11.5px] hover:brightness-110 disabled:opacity-40 disabled:cursor-not-allowed transition shrink-0"
            >
              Save
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
