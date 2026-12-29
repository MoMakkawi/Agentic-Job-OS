export function formatAgeDays(dateStr: string, suffix = ''): string {
  if (!dateStr) return '—';
  const dt = new Date(dateStr);
  if (Number.isNaN(dt.getTime())) return '—';
  const diffDays = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 86_400_000));
  return `${diffDays}d${suffix}`;
}

export function formatClock(iso: string | null): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(11, 16) || '—';
  return dt.toTimeString().slice(0, 5);
}

export function formatTs(ts: string): string {
  return (ts || '').replace('T', ' ').replace('Z', '').slice(0, 19);
}

export function cleanCity(loc: string): string {
  if (!loc) return 'France';
  return loc.split(',')[0].trim() || loc;
}

export function formatWorkMode(wm: string | null): string {
  if (!wm) return '';
  const low = wm.toLowerCase();
  if (low === 'hybrid') return 'Hybrid';
  if (low === 'onsite' || low === 'on_site' || low === 'on-site') return 'Onsite';
  if (low === 'remote') return 'Remote';
  return wm;
}

export function formatSourceShort(src: string): string {
  const low = (src || '').toLowerCase();
  if (low === 'welcometothejungle') return 'WTTJ';
  if (low === 'hellowork') return 'HelloWork';
  if (low === 'glassdoor') return 'Glassdoor';
  if (low === 'jobteaser') return 'JobTeaser';
  if (low === 'stationf') return 'Station F';
  if (low === 'startupmap') return 'StartupMap';
  if (low.startsWith('ats:')) return 'ATS';
  if (low.startsWith('company:')) return low.slice(8);
  return src || '—';
}

export function isEasyApply(val: string): boolean {
  return ['yes', 'true', '1'].includes((val || '').toLowerCase());
}

export function sameStringSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((v) => setB.has(v));
}

export function buildPageNumbers(
  current: number,
  totalPages: number,
): Array<number | 'ellipsis-left' | 'ellipsis-right'> {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const items: Array<number | 'ellipsis-left' | 'ellipsis-right'> = [1];
  const start = Math.max(2, current - 1);
  const end = Math.min(totalPages - 1, current + 1);
  if (start > 2) items.push('ellipsis-left');
  for (let p = start; p <= end; p += 1) {
    items.push(p);
  }
  if (end < totalPages - 1) items.push('ellipsis-right');
  items.push(totalPages);
  return items;
}
