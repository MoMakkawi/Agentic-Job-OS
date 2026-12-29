import { useEffect, useState } from 'react';
import { api } from '../api/client';
import SecretsTab from '../components/settings/SecretsTab';
import TechHealthTab from '../components/settings/TechHealthTab';
import YamlConfigTab, { type YamlConfigName } from '../components/settings/YamlConfigTab';
import { useToast } from '../context/ToastContext';
import type { TechHealth } from '../types/api';

type SettingsTab = 'tech-health' | YamlConfigName | 'secrets';

export default function SettingsPage() {
  const toast = useToast();
  const [tab, setTab] = useState<SettingsTab>('tech-health');
  const [isDirty, setIsDirty] = useState(false);
  const [healthSummary, setHealthSummary] = useState<TechHealth | null>(null);

  useEffect(() => {
    api
      .getTechHealth(false)
      .then((h) => setHealthSummary(h))
      .catch((err) => {
        toast.error('Failed to check system health status', {
          id: 'settings-health-summary-error',
          detail: err instanceof Error ? err.message : undefined,
        });
      });
  }, [toast, tab]);

  const handleSelectTab = (nextTab: SettingsTab) => {
    if (nextTab === tab) return;
    if (isDirty) {
      const confirmed = window.confirm('You have unsaved changes. Discard them and switch tabs?');
      if (!confirmed) return;
    }
    setIsDirty(false);
    setTab(nextTab);
  };

  const navBtnClass = (active: boolean) =>
    active
      ? 'h-9 px-md lg:px-md mx-0 lg:mx-2 rounded-none lg:rounded-sm border-b-2 lg:border-b-0 border-primary bg-card text-on-canvas shadow-card font-label text-label-md text-left flex items-center justify-between gap-sm whitespace-nowrap shrink-0 transition-colors'
      : 'h-9 px-md lg:px-md mx-0 lg:mx-2 rounded-none lg:rounded-sm border-b-2 lg:border-b-0 border-transparent text-on-surface-secondary hover:bg-card/60 hover:text-on-canvas font-label text-label-md text-left flex items-center justify-between gap-sm whitespace-nowrap shrink-0 transition-colors';

  const isHealthy =
    healthSummary !== null && healthSummary.ok_count === healthSummary.total_count;

  return (
    <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
      {/* Left Sub-Navigation */}
      <div className="w-full lg:w-[236px] shrink-0 border-b lg:border-b-0 lg:border-r border-border-subtle bg-surface/50 flex flex-col">
        <div className="h-[48px] px-md lg:px-lg bg-surface border-b border-border-subtle flex items-center justify-between">
          <span className="font-label text-label-md text-on-surface">Settings &amp; Configs</span>
          {isDirty && (
            <span className="w-2 h-2 rounded-full bg-warning-solid" title="Unsaved changes" />
          )}
        </div>
        <div className="py-0 lg:py-sm flex flex-row lg:flex-col gap-0 lg:gap-0.5 overflow-x-auto">
          <button
            type="button"
            onClick={() => handleSelectTab('tech-health')}
            className={navBtnClass(tab === 'tech-health')}
          >
            <span>Tech Health &amp; Status</span>
            <span
              className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                isHealthy ? 'bg-success-solid' : 'bg-warning-solid'
              }`}
            />
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab('filters')}
            className={navBtnClass(tab === 'filters')}
          >
            <span>Filters</span>
            <span className="font-mono text-mono-xs text-on-surface-muted">filters.yaml</span>
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab('scoring')}
            className={navBtnClass(tab === 'scoring')}
          >
            <span>Scoring</span>
            <span className="font-mono text-mono-xs text-on-surface-muted">scoring.yaml</span>
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab('agentic')}
            className={navBtnClass(tab === 'agentic')}
          >
            <span>Agentic</span>
            <span className="font-mono text-mono-xs text-on-surface-muted">agentic.yaml</span>
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab('cv_profile')}
            className={navBtnClass(tab === 'cv_profile')}
          >
            <span>CV Profile</span>
            <span className="font-mono text-mono-xs text-on-surface-muted">cv_profile.yaml</span>
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab('secrets')}
            className={navBtnClass(tab === 'secrets')}
          >
            <span>Environment Secrets</span>
            <span className="font-mono text-mono-xs text-on-surface-muted">.env</span>
          </button>
        </div>
      </div>

      {/* Right Content Area */}
      <section className="flex-1 min-w-0 flex flex-col bg-canvas">
        {tab === 'tech-health' && <TechHealthTab />}
        {tab !== 'tech-health' && tab !== 'secrets' && (
          <YamlConfigTab key={tab} name={tab} onDirtyChange={setIsDirty} />
        )}
        {tab === 'secrets' && <SecretsTab onDirtyChange={setIsDirty} />}
      </section>
    </div>
  );
}
