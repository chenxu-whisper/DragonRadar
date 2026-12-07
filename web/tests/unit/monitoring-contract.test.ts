import { describe, expect, it, vi } from 'vitest';
import { parseArchive, readMonitoring } from '../../src/features/monitoring/client';
import type { Kind, Query } from '../../src/features/monitoring/types';

const time = '2026-09-10T08:00:00Z';
function fixture(kind: Kind) {
  const query: Query = { kind, source_id: 'test', as_of: time, page: 1, page_size: 50,
    ...(kind === 'flash' ? { publisher: 'cls' } : {}), ...(kind === 'popularity' ? { ranking_id: 'hot' } : {}) };
  const common = { record_id: 'r1', revision: 1, published_at: time, fetched_at: time, first_available_at: time,
    source_version: 'v1', provenance: 'contemporaneous', record_type: kind };
  const row: Record<string, unknown> = kind === 'flash' ? {
    ...common, publisher: 'cls', title: 'Test flash', url: 'https://example.test', content: null, content_license: null,
  } : kind === 'popularity' ? {
    ...common, ranking_id: 'hot', subject_id: 'test-subject', rank: 1, heat: '0E-18', heat_unit: 'score',
  } : {
    ...common, series: 'DJI', local_date: '2026-09-10', timezone: 'America/New_York', currency: 'USD',
    price_basis: 'price_index', market_status: 'open', price: '1E+18', previous_close: null,
    change_ratio: '0.001', open: '1E+18', high: '2E+18', low: '1E+18',
    sparkline: [{ at: time, price: '1E+18' }], unavailable_reason: null,
  };
  const response = { quality_flags: kind === 'popularity' ? ['partial'] : [], data: {
    batch_id: 'a'.repeat(64), source_batch_id: 'original', source_id: 'test', kind,
    cutoff: time, ingested_at: time, complete: kind !== 'popularity', unavailable_reason: kind === 'popularity' ? 'partial' : null,
    page: 1, page_size: 50, total: 1, stats: null, publisher: query.publisher ?? null, ranking_id: query.ranking_id ?? null,
    filters: { scope: null, security_id: null, sector_id: null, direction: null, event_type: null }, items: [row],
  } };
  if (kind === 'overseas') {
    response.data.total = 5;
    response.data.items = ['DJI', 'IXIC', 'SPX', 'N225', 'KOSPI'].map(series => ({ ...row, record_id: series, series,
      timezone: series === 'N225' ? 'Asia/Tokyo' : series === 'KOSPI' ? 'Asia/Seoul' : 'America/New_York',
      currency: series === 'N225' ? 'JPY' : series === 'KOSPI' ? 'KRW' : 'USD' }));
  }
  return { response, query };
}
describe('all monitoring model families', () => {
  it.each(['flash', 'popularity', 'overseas'] as const)('accepts real model shape for %s via reset shared request', async kind => {
    const { response, query } = fixture(kind);
    vi.stubEnv('VITE_RESET_WORKBENCH', '1');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(response)));
    try { expect(await readMonitoring(query)).toEqual(response); }
    finally { vi.unstubAllGlobals(); vi.unstubAllEnvs(); }
  });
  it.each([
    ['flash', { publisher: 'jin10' }],
    ['flash', { content: 'Unlicensed text' }],
    ['flash', { url: 'javascript:alert(1)' }],
    ['flash', { published_at: '2026-09-09T07:59:59Z' }],
    ['overseas', { timezone: 'UTC' }],
    ['overseas', { currency: 'CNY' }],
    ['overseas', { local_date: '2026-09-09' }],
    ['overseas', { price: null }],
    ['overseas', { market_status: 'unavailable' }],
    ['overseas', { price: '3E+18' }],
    ['overseas', { high: null }],
    ['overseas', { sparkline: [{ at: '2026-09-11T00:00:00Z', price: '1' }] }],
    ['overseas', { sparkline: [{ at: time, price: '1' }, { at: time, price: '2' }] }],
    ['popularity', { rank: 51 }],
    ['popularity', { ranking_id: 'other' }],
    ['popularity', { heat: '-1' }],
    ['popularity', { heat: '0.0000000000000000001' }],
    ['popularity', { heat: '123456789012345678901234567890123456789' }],
  ] as const)('rejects malformed %s record %j', (kind, fields) => {
    const { response, query } = fixture(kind);
    Object.assign(response.data.items[0], fields);
    expect(() => parseArchive(response, query)).toThrow();
  });
  it('rejects duplicate ranks and falsely complete partial rankings', () => {
    const { response, query } = fixture('popularity');
    response.data.items.push({ ...response.data.items[0], record_id: 'r2', subject_id: 'other' });
    response.data.total = 2;
    expect(() => parseArchive(response, query)).toThrow();
    response.data.items.pop(); response.data.total = 1; response.data.complete = true;
    response.data.unavailable_reason = null; response.quality_flags = [];
    expect(() => parseArchive(response, query)).toThrow();
  });
  it('rejects a row even one microsecond beyond the archive cutoff', () => {
    const { response, query } = fixture('flash');
    response.data.items[0].first_available_at = '2026-09-10T08:00:00.000001Z';
    expect(() => parseArchive(response, query)).toThrow();
  });
});
