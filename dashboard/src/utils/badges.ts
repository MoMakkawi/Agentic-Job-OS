export function getScoreColors(tier: string, status: string): { scoreColor: string; barColor: string } {
  const t = (tier || '').toUpperCase();
  if (t === 'A') {
    return { scoreColor: 'text-on-tier-a', barColor: 'bg-success-solid' };
  }
  if (t === 'D' || status === 'FILTERED_OUT') {
    return { scoreColor: 'text-on-tier-d', barColor: 'bg-danger-solid' };
  }
  if (status === 'DRAFTED') {
    return { scoreColor: 'text-on-tier-c', barColor: 'bg-warning-solid' };
  }
  return { scoreColor: 'text-on-canvas', barColor: 'bg-info-solid' };
}

export function getTierBadgeClass(tier: string): string {
  const t = (tier || '').toUpperCase();
  if (t === 'A') return 'border-success-solid/35 bg-primary/15 text-on-tier-a';
  if (t === 'C') return 'border-warning-solid/35 bg-warning-solid/10 text-on-tier-c';
  if (t === 'D') return 'border-danger-solid/35 bg-danger-solid/10 text-on-tier-d';
  return 'border-border-subtle bg-surface-subtle text-on-canvas';
}

export function getStatusBadgeClass(status: string): string {
  if (status === 'SHORTLISTED') return 'bg-surface-subtle text-on-tier-a';
  if (status === 'DRAFTED') return 'bg-warning-solid/10 text-on-tier-c';
  if (status === 'APPLIED') return 'bg-primary/15 text-on-tier-a';
  if (status === 'FILTERED_OUT' || status === 'REJECTED') return 'bg-danger-solid/10 text-on-tier-d';
  return 'bg-surface text-on-surface-secondary';
}

export function getSeverityBadgeClass(level: string): string {
  const up = (level || 'INFO').toUpperCase();
  if (up === 'ERROR' || up === 'CRITICAL') return 'bg-danger-solid/10 text-on-tier-d border-danger-solid/25';
  if (up === 'WARN' || up === 'WARNING') return 'bg-warning-solid/10 text-on-tier-c border-warning-solid/25';
  if (up === 'SUCCESS') return 'bg-primary/15 text-on-tier-a border-success-solid/25';
  return 'bg-surface text-on-surface-secondary border-border-subtle';
}
