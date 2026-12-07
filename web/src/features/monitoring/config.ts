import type { Kind, Publisher } from './types';

export interface Source { source_id: string; label: string; ranking_id?: string; publisher?: Publisher }
export type Sources = Record<Kind, Source[]>;
export function parseSources(raw: string | undefined): Sources {
  const result: Sources = { overseas: [], popularity: [], flash: [], events: [] };
  if (raw === undefined || raw === '') return result;
  const fail = () => { throw new Error('监测来源配置无效，请检查 VITE_MONITORING_SOURCES。'); };
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return fail(); }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return fail();
  for (const [kind, entries] of Object.entries(value)) {
    if (!Object.hasOwn(result, kind) || !Array.isArray(entries) || entries.length > 20) return fail();
    const seen = new Set<string>();
    for (const entry of entries) {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return fail();
      const fields = ['source_id', 'label', ...(kind === 'popularity' ? ['ranking_id'] : []), ...(kind === 'flash' ? ['publisher'] : [])];
      if (Object.keys(entry).length !== fields.length || !fields.every(field => typeof entry[field] === 'string' && entry[field].trim() && entry[field].length <= 200)) return fail();
      if (kind === 'flash' && !['cls', 'jin10'].includes(entry.publisher)) return fail();
      const key = JSON.stringify([entry.source_id, entry.ranking_id, entry.publisher]);
      if (seen.has(key)) return fail();
      seen.add(key); result[kind as Kind].push(entry as Source);
    }
  }
  return result;
}
export function configuredSources(): { sources: Sources; error?: string } {
  try { return { sources: parseSources(import.meta.env.VITE_MONITORING_SOURCES) }; }
  catch { return { sources: parseSources(undefined), error: '监测来源配置无效，请检查 VITE_MONITORING_SOURCES。' }; }
}
