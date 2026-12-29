import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useToast } from '../../context/ToastContext';
import type { SecretItem } from '../../types/api';

interface SecretRow extends SecretItem {
  uid: string;
}

function makeUid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `sec-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function withUids(items: SecretItem[]): SecretRow[] {
  return items.map((item) => ({ ...item, uid: makeUid() }));
}

interface SecretsTabProps {
  onDirtyChange: (dirty: boolean) => void;
}

export default function SecretsTab({ onDirtyChange }: SecretsTabProps) {
  const toast = useToast();
  const [secrets, setSecrets] = useState<SecretRow[]>([]);
  const [revealed, setRevealed] = useState<Record<string, boolean>>({});
  const [secretsFeedback, setSecretsFeedback] = useState('');
  const [saving, setSaving] = useState(false);

  const loadSecrets = useCallback(async () => {
    try {
      const res = await api.getSecrets();
      setSecrets(withUids(res.items || []));
      setRevealed({});
      setSecretsFeedback(`${res.count} secrets loaded from .env`);
      onDirtyChange(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to load .env';
      setSecretsFeedback(msg);
      toast.error('Failed to load .env secrets', { detail: msg });
    }
  }, [onDirtyChange, toast]);

  useEffect(() => {
    loadSecrets();
  }, [loadSecrets]);

  const markDirty = () => {
    setSecretsFeedback('Unsaved changes');
    onDirtyChange(true);
  };

  const handleSaveSecrets = async () => {
    try {
      setSaving(true);
      const payload: SecretItem[] = secrets
        .filter((s) => s.key.trim())
        .map(({ key, value }) => ({ key, value }));
      const res = await api.saveSecrets(payload);
      setSecrets(withUids(res.items));
      setRevealed({});
      setSecretsFeedback(`Saved ${res.count} keys to .env · 0 errors`);
      onDirtyChange(false);
      toast.success(`Saved ${res.count} secrets to .env`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to save .env';
      setSecretsFeedback(msg);
      toast.error('Failed to save .env secrets', { detail: msg });
    } finally {
      setSaving(false);
    }
  };

  const handleRemove = (uid: string) => {
    setSecrets((prev) => prev.filter((item) => item.uid !== uid));
    setRevealed((prev) => {
      if (!(uid in prev)) return prev;
      const next = { ...prev };
      delete next[uid];
      return next;
    });
    markDirty();
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <header className="min-h-[48px] px-md lg:px-lg py-xs lg:py-0 bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm shrink-0">
        <div className="flex items-center gap-md">
          <span className="font-mono text-mono-sm text-on-surface">.env</span>
          <span className="px-sm py-0.5 rounded-full border border-border-subtle bg-card font-mono text-[11px] text-on-tier-a">
            Local · gitignored
          </span>
        </div>
        <button
          type="button"
          onClick={() => {
            setSecrets((prev) => [...prev, { uid: makeUid(), key: '', value: '' }]);
            markDirty();
          }}
          className="ui-btn-secondary"
        >
          + Add Secret
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-md lg:p-lg flex flex-col gap-md">
        <div className="ui-card max-w-[880px] overflow-hidden divide-y divide-border-subtle">
          <div className="hidden sm:grid sm:grid-cols-12 px-md py-sm bg-surface/60 gap-md items-center font-label text-label-sm text-on-surface-secondary uppercase">
            <span className="col-span-4">Key</span>
            <span className="col-span-6">Value</span>
            <span className="col-span-2 text-right">Actions</span>
          </div>

          {secrets.map((row) => (
            <div
              key={row.uid}
              className="px-md py-sm grid grid-cols-1 sm:grid-cols-12 gap-sm sm:gap-md items-center"
            >
              <input
                type="text"
                value={row.key}
                placeholder="NEW_ENV_KEY"
                onChange={(e) => {
                  const val = e.target.value;
                  setSecrets((prev) =>
                    prev.map((item) => (item.uid === row.uid ? { ...item, key: val } : item)),
                  );
                  markDirty();
                }}
                className="sm:col-span-4 ui-form-input font-mono text-[12px]"
              />
              <input
                type={revealed[row.uid] ? 'text' : 'password'}
                value={row.value}
                placeholder="secret_value"
                onChange={(e) => {
                  const val = e.target.value;
                  setSecrets((prev) =>
                    prev.map((item) => (item.uid === row.uid ? { ...item, value: val } : item)),
                  );
                  markDirty();
                }}
                className="sm:col-span-6 ui-form-input font-mono text-[12px]"
              />
              <div className="sm:col-span-2 flex items-center justify-end gap-xs">
                <button
                  type="button"
                  onClick={() =>
                    setRevealed((prev) => ({ ...prev, [row.uid]: !prev[row.uid] }))
                  }
                  className="ui-btn-secondary h-9"
                >
                  {revealed[row.uid] ? 'Hide' : 'Show'}
                </button>
                <button
                  type="button"
                  aria-label={`Remove ${row.key || 'secret'}`}
                  onClick={() => handleRemove(row.uid)}
                  className="ui-btn-danger h-9 px-2.5"
                >
                  ×
                </button>
              </div>
            </div>
          ))}

          {secrets.length === 0 && (
            <div className="px-md py-lg text-center font-body text-body-sm text-on-surface-secondary">
              No environment secrets loaded. Click + Add Secret to create one.
            </div>
          )}
        </div>
      </div>

      <footer className="h-[52px] shrink-0 px-lg bg-surface border-t border-border-subtle flex items-center justify-between">
        <span className="font-mono text-mono-xs text-on-surface-secondary">{secretsFeedback}</span>
        <div className="flex items-center gap-sm">
          <button
            type="button"
            disabled={saving}
            onClick={loadSecrets}
            className="ui-btn-secondary"
          >
            Reset
          </button>
          <button
            type="button"
            disabled={saving}
            onClick={handleSaveSecrets}
            className="ui-btn-primary"
          >
            {saving ? 'Saving...' : 'Save .env Secrets'}
          </button>
        </div>
      </footer>
    </div>
  );
}
