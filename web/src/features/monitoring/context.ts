import { instant } from './client';

export function beijingDate(now: Date): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
}
export function monitoringContext(date: string, publicationAsOf: string | undefined, latest: boolean, now = new Date()) {
  if (!publicationAsOf) return null;
  try { instant(publicationAsOf); } catch { return null; }
  const live = latest && date === beijingDate(now);
  return { as_of: live ? now.toISOString() : publicationAsOf, live };
}
export function regulationLink(context: { snapshot: string; date: string }, security: string) {
  return `/?${new URLSearchParams({ view: 'regulation', snapshot: context.snapshot, date: context.date, security })}#monitoring-regulation-context`;
}
