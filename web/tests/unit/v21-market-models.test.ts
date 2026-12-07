import { describe, expect, it } from 'vitest';
import {
  candidateSlots, ladderSummaryPath, publicationLink, validateLadderSummary,
  validateLeaderDisplay, validateSectorColumns,
} from '../../src/features/market/model';
import { flowChartGroups, publicationRealtimeSelection, flowReadSelection } from '../../src/features/market/flow';

const selection = { date: '2026-11-24', snapshot: 'frozen-publication', sector: 'topic-a' };
const coverage = { expected: 2, valid: 2, excluded: 0, missing: 0 };
const envelope = (data: unknown) => ({ snapshot_id: selection.snapshot, trade_date: selection.date, data });
const sector = (id: string, value: number | null) => ({ sector_id: id, name: id, change_ratio: value });
const candidate = (id: string, rank = 1) => ({
  security_id: id, name: id, sector_id: 'topic-a', rank, boards: 2, evidence_status: 'candidate' as const,
});
const component = (weight: string) => ({ raw: '9007199254740993.1234', percentile: '0.5', weight, contribution: weight === '0.40' ? '20' : '15' });
const member = (id: string) => ({ security_id: id, score: '50.0000000000000000000001', reason: null,
  components: { change_ratio: component('0.40'), turnover: component('0.30'), amount: component('0.30') } });
function display() {
  return { rule_version: 'leader-display-v1', topics: [{ sector_id: 'topic-a',
    rule_version: 'leader-display-v1', coverage, reason: null, members: [member('a'), member('b')] }] };
}
function summary(denominator: number | null = 2) {
  return { rule_version: 'ladder-summary-v1', sector_id: 'topic-a', trade_date: selection.date,
    denominator, observed_limit_up_count: 2,
    reason: denominator === null ? 'incomplete_limit_event_coverage' : null,
    coverage: denominator === null ? { ...coverage, expected: 3, missing: 1 } : coverage,
    buckets: [5, 4, 3, 2, 1].map(boards => ({ boards, at_least: boards === 5,
      count: boards === 5 ? 2 : 0, security_ids: boards === 5 ? ['a', 'b'] : [],
      ratio: denominator === null ? null : boards === 5 ? 1 : 0 })) };
}

describe('archived market columns', () => {
  it('uses the separately archived sides, never splits the legacy top set', () => {
    const result = validateSectorColumns(envelope({ sectors: [sector('irrelevant', 0.9)],
      gainers: [sector('a', 0.2), sector('b', 0.2)], losers: [sector('z', -0.8)] }), selection);
    expect(result?.gainers.map(item => item.sector_id)).toEqual(['a', 'b']);
    expect(result?.losers.map(item => item.sector_id)).toEqual(['z']);
  });
  it('distinguishes old unavailable blocks from a genuine empty result', () => {
    expect(validateSectorColumns(envelope({ sectors: [] }), selection)).toBeNull();
    expect(validateSectorColumns(envelope({ gainers: null, losers: null }), selection)).toBeNull();
    expect(validateSectorColumns(envelope({ gainers: [], losers: [] }), selection)).toEqual({ gainers: [], losers: [] });
  });
  it.each([0, null, -1])('rejects nonpositive or unknown gainers (%s)', value => {
    expect(() => validateSectorColumns(envelope({ gainers: [sector('a', value)], losers: [] }), selection)).toThrow();
  });
  it('rejects identity mismatches instead of presenting a newer publication', () => {
    expect(() => validateSectorColumns({ ...envelope(null), snapshot_id: 'newer' }, selection)).toThrow();
  });
});

describe('ladder summary and drilldown', () => {
  it('binds date, publication and topic in both API and member links', () => {
    const path = new URL(ladderSummaryPath(selection), 'http://local');
    expect(path.pathname).toBe('/api/limit-up/ladder-summary');
    expect(Object.fromEntries(path.searchParams)).toEqual({ date: selection.date, snapshot_id: selection.snapshot, sector: selection.sector });
    const link = new URL(publicationLink(selection, { security: 'a' }), 'http://local');
    expect(link.searchParams.get('snapshot')).toBe(selection.snapshot);
    expect(link.searchParams.get('date')).toBe(selection.date);
    expect(link.searchParams.get('sector')).toBe(selection.sector);
    expect(link.searchParams.get('security')).toBe('a');
  });
  it('retains observed members but never turns an unknown pool into a denominator', () => {
    const result = validateLadderSummary(envelope(summary(null)), selection);
    expect(result?.denominator).toBeNull();
    expect(result?.buckets.map(bucket => bucket.boards)).toEqual([5, 4, 3, 2, 1]);
    expect(result?.buckets.every(bucket => bucket.ratio === null)).toBe(true);
  });
  it('rejects duplicate members and a different topic', () => {
    const duplicate = summary();
    duplicate.buckets[0].security_ids = ['a', 'a'];
    expect(() => validateLadderSummary(envelope(duplicate), selection)).toThrow();
    expect(() => validateLadderSummary(envelope({ ...summary(), sector_id: 'other' }), selection)).toThrow();
  });
  it('accepts legacy null but rejects a fabricated unknown-pool ratio', () => {
    expect(validateLadderSummary(envelope(null), selection)).toBeNull();
    const invalid = summary(null);
    invalid.buckets[0].ratio = 1;
    expect(() => validateLadderSummary(envelope(invalid), selection)).toThrow();
  });
});

describe('candidate display is not ranking', () => {
  it('keeps exact decimals and original order despite score pool order', () => {
    const block = validateLeaderDisplay(display());
    const slots = candidateSlots([candidate('b'), candidate('a')], block);
    expect(slots.map(slot => slot.candidate?.security_id ?? null)).toEqual(['b', 'a', null]);
    expect(slots[0].display?.score).toBe('50.0000000000000000000001');
    expect(slots[0].display?.components.amount.raw).toBe('9007199254740993.1234');
    expect(slots[0].tied).toBe(true);
  });
  it('never fills missing candidates from the scoring pool or reranks ties at the cutoff', () => {
    expect(candidateSlots([], validateLeaderDisplay(display())).every(slot => slot.candidate === null)).toBe(true);
    const slots = candidateSlots(['a', 'b', 'c', 'd'].map(id => candidate(id)), null);
    expect(slots.map(slot => slot.candidate?.security_id)).toEqual(['a', 'b', 'c']);
    expect(slots.every(slot => slot.tied)).toBe(true);
  });
  it('does not score incomplete membership or a singleton pool', () => {
    for (const pool of [{ expected: 3, valid: 2, excluded: 0, missing: 1 }, { expected: 1, valid: 1, excluded: 0, missing: 0 }]) {
      const block = display(); block.topics[0].coverage = pool;
      expect(() => validateLeaderDisplay(block)).toThrow();
    }
    expect(candidateSlots([candidate('outside')], validateLeaderDisplay(display()))[0].display).toBeNull();
  });
});

describe('flow graph semantics', () => {
  it('allows only explicit current Beijing day live flow without reusing historical batch or PIT', () => {
    const now = new Date('2026-11-24T16:01:00Z');
    const publication = { snapshot: 'archive', asOf: '2026-11-25T07:00:00Z' };
    const pins = { sourceId: 'licensed', flowBatchId: 'old', asOf: '2026-11-24T07:00:00Z' };
    expect(flowReadSelection('2026-11-25', 'topic-a', publication, pins, true, now))
      .toEqual({ sectorId: 'topic-a', date: '2026-11-25', sourceId: 'licensed' });
    expect(flowReadSelection('2026-11-25', 'topic-a', publication, {}, true, now)).toBeNull();
    expect(flowReadSelection('2026-11-24', 'topic-a', publication, pins, true, now)).toBeNull();
  });
  it('keeps post-close flow fixed to source, batch and publication cutoff', () => {
    const publication = { snapshot: 'archive', asOf: '2026-11-24T07:00:00Z' };
    expect(flowReadSelection(selection.date, 'topic-a', publication, { sourceId: 'feed', flowBatchId: 'batch' }, false))
      .toEqual({ sectorId: 'topic-a', date: selection.date, sourceId: 'feed', batchId: 'batch', asOf: publication.asOf });
    expect(flowReadSelection(selection.date, 'topic-a', publication, { sourceId: 'feed' }, false)).toBeNull();
    expect(flowReadSelection(selection.date, 'topic-a', publication,
      { sourceId: 'feed', flowBatchId: 'batch', asOf: '2026-11-25T07:00:00Z' }, false)).toBeNull();
  });
  const point = (value: string | null, time: string, extra = {}) => ({
    batch_id: 'batch-1', source_id: 'feed', source_version: 'v1', sector: 'topic-a',
    event_at: `2026-11-24T01:${time}:00Z`, available_at: `2026-11-24T01:${time}:01Z`,
    net_inflow: value, unit: 'yuan', currency: 'CNY', basis: 'cumulative' as const,
    unavailable_reason: value === null ? 'stream_gap' : null,
    interval_net_inflow: value, interval_unavailable_reason: value === null ? 'stream_gap' : null,
    session_id: 'am', counter_id: 'counter', ...extra,
  });
  it('shows signed interval amounts on a zero-inclusive axis without connecting gaps', () => {
    const groups = flowChartGroups([point('10', '30'), point(null, '31'), point('-4', '32')], 'interval');
    expect(groups).toHaveLength(1);
    expect(groups[0].values).toEqual([10, null, -4]);
    expect(groups[0].min).toBe(-4);
    expect(groups[0].max).toBe(10);
    expect(flowChartGroups([point('10', '30')], 'interval')[0].min).toBe(0);
  });
  it('does not subtract counters or infer legacy basis/currency', () => {
    const groups = flowChartGroups([point('100', '30', { interval_net_inflow: null }), point('120', '31', { interval_net_inflow: null })], 'interval');
    expect(groups[0].values).toEqual([null, null]);
    expect(flowChartGroups([point('100', '30', { basis: undefined, currency: undefined })], 'raw')).toEqual([]);
  });
  it('separates batches, versions, currency, units and counter identities', () => {
    const points = [point('1', '30'), point('2', '31', { batch_id: 'batch-2' }),
      point('3', '32', { currency: 'USD' }), point('4', '33', { source_version: 'v2' }),
      point('5', '34', { unit: 'wan' }), point('6', '35', { counter_id: 'reset-counter' })];
    expect(flowChartGroups(points, 'raw')).toHaveLength(6);
  });
  it('does not use latest flow for a historical publication or permit a later PIT', () => {
    const publication = { snapshot: 'archive', asOf: '2026-11-24T07:00:00Z' };
    expect(publicationRealtimeSelection(publication, {}).flowEnabled).toBe(false);
    expect(publicationRealtimeSelection(publication, { sourceId: 'feed', flowBatchId: 'batch' }))
      .toEqual({ valid: true, asOf: publication.asOf, flowEnabled: true });
    expect(publicationRealtimeSelection(publication, { sourceId: 'feed', flowBatchId: 'batch', asOf: '2026-11-25T07:00:00Z' }).valid).toBe(false);
    expect(publicationRealtimeSelection({ snapshot: 'archive' }, {}).valid).toBe(false);
    expect(publicationRealtimeSelection({}, {}).flowEnabled).toBe(true);
  });
});
