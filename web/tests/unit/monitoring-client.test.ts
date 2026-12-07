import { describe, expect, it, vi } from 'vitest';
import { monitoringPath, parseArchive, readMonitoring } from '../../src/features/monitoring/client';
import { parseSources } from '../../src/features/monitoring/config';
import { monitoringContext, regulationLink } from '../../src/features/monitoring/context';

const asOf = '2026-09-10T10:00:00Z';
const query = { kind: 'events' as const, source_id: 'test-source', as_of: asOf, page: 1, page_size: 50 };
const base = {
  record_id: 'record', revision: 1, published_at: '2026-09-10T08:00:00Z',
  fetched_at: '2026-09-10T08:01:00Z', first_available_at: '2026-09-10T08:02:00Z',
  source_version: 'v1', provenance: 'contemporaneous',
};
function archive() {
  return {
    quality_flags: [],
    data: {
      batch_id: 'a'.repeat(64), source_batch_id: 'original', source_id: 'test-source', kind: 'events',
      cutoff: asOf, ingested_at: asOf, complete: true, unavailable_reason: null,
      page: 1, page_size: 50, total: 1, stats: { total: 1, buy: 1, sell: 0, seal_break: 0 },
      publisher: null, ranking_id: null,
      filters: { scope: null, security_id: null, sector_id: null, event_type: null, direction: null },
      items: [{ ...base, record_type: 'events', scope: 'stock', security_id: 'TEST001', sector_id: null,
        event_type: 'rapid_rise', direction: 'buy', rule_version: 'v1',
        value: '9007199254740993.123456789012345678', threshold: '0.03', unit: 'fraction',
        evidence_kind: 'calculated_observation' }],
    },
  };
}

describe('monitoring trust boundary', () => {
  it('keeps financial values byte-exact and full filtered statistics', () => {
    const response = archive();
    response.data.total = 80;
    response.data.stats = { total: 80, buy: 60, sell: 20, seal_break: 10 };
    response.data.items = Array.from({ length: 50 }, (_, index) => ({
      ...response.data.items[0], record_id: `r${index}`,
    }));
    const parsed = parseArchive(response, query);
    expect(parsed.data?.items[0]).toHaveProperty('value', '9007199254740993.123456789012345678');
    expect(parsed.data?.stats?.total).toBe(80);
  });
  it.each([
    ['numeric financial input', (r: ReturnType<typeof archive>) => { Object.assign(r.data.items[0], { value: 1.2 }); }],
    ['nonfinite', (r: ReturnType<typeof archive>) => { r.data.items[0].value = 'NaN'; }],
    ['extra root field', (r: ReturnType<typeof archive>) => { Object.assign(r, { secret: true }); }],
    ['wrong source', (r: ReturnType<typeof archive>) => { r.data.source_id = 'other'; }],
    ['future ingestion', (r: ReturnType<typeof archive>) => { r.data.ingested_at = '2026-09-11T00:00:00Z'; }],
    ['invalid calendar date', (r: ReturnType<typeof archive>) => { r.data.cutoff = '2026-02-30T00:00:00Z'; }],
    ['wrong filter', (r: ReturnType<typeof archive>) => { Object.assign(r.data.filters, { direction: 'sell' }); }],
    ['official fact claim', (r: ReturnType<typeof archive>) => { r.data.items[0].evidence_kind = 'official'; }],
    ['missing full denominator', (r: ReturnType<typeof archive>) => { r.data.stats.total = 5; }],
    ['late row', (r: ReturnType<typeof archive>) => { r.data.items[0].first_available_at = '2026-09-11T00:00:00Z'; }],
    ['duplicate identity', (r: ReturnType<typeof archive>) => { r.data.items.push(r.data.items[0]); r.data.total = 2; r.data.stats.total = 2; }],
  ])('rejects %s', (_, mutate) => {
    const response = archive(); mutate(response);
    expect(() => parseArchive(response, query)).toThrow();
  });
  it('validates absent archive explicitly instead of rendering zero', () => {
    expect(parseArchive({ data: null, quality_flags: ['input_unavailable'] }, query).data).toBeNull();
    expect(() => parseArchive({ data: null, quality_flags: [] }, query)).toThrow();
  });
  it('rejects a different pinned batch and builds encoded selectors', () => {
    expect(() => parseArchive(archive(), { ...query, batch_id: 'b'.repeat(64) })).toThrow();
    const path = monitoringPath({ ...query, security_id: 'A&B', batch_id: 'a'.repeat(64) });
    expect(new URL(path, 'http://local').searchParams.get('security_id')).toBe('A&B');
    expect(path).not.toContain('snapshot_id');
  });
  it('uses the real shared transport and strict parser', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(archive()))));
    try {
      expect((await readMonitoring(query)).data?.source_id).toBe('test-source');
    } finally { vi.unstubAllGlobals(); }
  });
});

describe('explicit configuration and publication context', () => {
  it('defaults to no providers and rejects malformed configuration', () => {
    expect(parseSources(undefined)).toEqual({ overseas: [], popularity: [], flash: [], events: [] });
    expect(() => parseSources('{"flash":[{"source_id":"x","label":"X"}]}')).toThrow();
    expect(() => parseSources('{"unknown":[]}')).toThrow();
  });
  it('keeps provider rankings separate', () => {
    const configured = parseSources(JSON.stringify({ popularity: [
      { source_id: 'a', ranking_id: 'hot', label: 'A' },
      { source_id: 'b', ranking_id: 'hot', label: 'B' },
    ] }));
    expect(configured.popularity.map(item => item.source_id)).toEqual(['a', 'b']);
  });
  it('never substitutes now for a missing or historical publication cutoff', () => {
    const now = new Date('2026-11-25T05:00:00Z');
    expect(monitoringContext('2026-09-10', asOf, true, now)).toEqual({ as_of: asOf, live: false });
    expect(monitoringContext('2026-09-10', undefined, true, now)).toBeNull();
    expect(monitoringContext('2026-11-25', asOf, true, now)?.live).toBe(true);
  });
  it('preserves the publication in observation-to-regulator deep links', () => {
    const url = new URL(regulationLink({ snapshot: 'snap', date: '2026-09-10' }, 'A&B'), 'http://local');
    expect(url.searchParams.get('snapshot')).toBe('snap');
    expect(url.searchParams.get('security')).toBe('A&B');
    expect(url.searchParams.get('view')).toBe('regulation');
  });
});
