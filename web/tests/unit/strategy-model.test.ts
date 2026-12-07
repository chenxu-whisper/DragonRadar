import { describe, expect, it } from 'vitest';
import { parseState, stateSearch } from '../../src/state';
import { CATALOG, columnsFor, supports } from '../../src/features/strategies/catalog';
import { parseResults, resultsPath, formatValue, parseList, parseFactor } from '../../src/features/strategies/client';
import { validateConditions } from '../../src/features/strategies/conditions';

const selection = { snapshot: '11111111-1111-4111-8111-111111111111', date: '2026-09-18',
  strategy: 'builtin_01', run: 'run_01', page: 1, density: 'standard' as const, q: '' };
const result = () => ({ snapshot_id: selection.snapshot, trade_date: selection.date,
  data: { strategy_id: selection.strategy, strategy_revision: 1, run_id: selection.run,
    publication_id: selection.snapshot, status: 'succeeded', page: 1, size: 50, total: 1,
    results: [{ security_id: 'S1', code: '000001', name: '合成股份', score: null,
      change_pct: '0.100000000000000001', amount: '9007199254740993.12', volume_ratio: null,
      rsi14: null, momentum_60d: null, continuity_boards: 2, signal_tags: [], concept_tags: [], industry: null }] } });
describe('strategy contract', () => {
  it('accepts directory-issued dotted security identities without relaxing command identities', () => {
    for (const security_id of ['SZSE.300502', 'SSE.605488', 'S1']) {
      const value = result(); value.data.results[0].security_id = security_id;
      expect(parseResults(value, selection)?.results?.[0].security_id).toBe(security_id);
    }
    for (const security_id of ['../stock', 'SSE..605488', 'SSE/605488', 'SSE.605488?x=1']) {
      const value = result(); value.data.results[0].security_id = security_id;
      expect(() => parseResults(value, selection)).toThrow();
    }
    expect(() => resultsPath({ ...selection, strategy: '../builtin_01' })).toThrow();
  });
  it('retains envelope quality and archive time on result, factor and list without mutating wire data', () => {
    const quality = { quality_flags: ['stale', 'partial_coverage'], as_of: '2026-09-18T07:00:00Z' };
    const value = { ...result(), ...quality };
    const before = structuredClone(value);
    expect(parseResults(value, selection)).toMatchObject(quality);
    expect(value).toEqual(before);
    expect(parseFactor({ ...value, data: { run_id: selection.run, strategy_id: selection.strategy,
      strategy_revision: 1, security_id: 'SZSE.300502', code: '300502', score: null,
      factors: [], role_evidence: null } }, selection, 'SZSE.300502')).toMatchObject(quality);
    const list = parseList({ ...value, data: { total: 0, strategies: [] } }, selection);
    expect(list).toMatchObject(quality);
    expect(() => parseResults({ ...value, quality_flags: 'stale' }, selection)).toThrow();
    expect(() => parseResults({ ...value, as_of: 'yesterday' }, selection)).toThrow();
  });
  it('keeps the entire fixed catalog and scopes', () => {
    expect(CATALOG).toHaveLength(31);
    expect(CATALOG.map(row => row.ruleId)).toEqual(Array.from({ length: 31 }, (_, i) => `ST${String(i + 1).padStart(2, '0')}`));
    expect(CATALOG[16].name).toBe('L1-L2 量价共振');
    expect(CATALOG[30].name).toBe('双低选股');
    expect(supports(CATALOG[0], 'etf', 'day')).toBe(false);
    expect(supports(CATALOG[4], 'etf', 'minute')).toBe(true);
  });
  it('retains identity, score and change in hidden density', () => {
    expect(columnsFor('hidden')).toEqual(['identity', 'score', 'change_pct']);
    expect(columnsFor('compact')).toHaveLength(8);
    expect(columnsFor('standard')).toHaveLength(12);
    expect(columnsFor('detailed').length).toBeGreaterThan(12);
  });
  it('round trips an exact run in reset URLs without exposing it in default URLs', () => {
    const { state } = parseState(`?view=strategies&snapshot=${selection.snapshot}&date=${selection.date}&strategy=builtin_01&run=run_01&density=hidden&asset_type=etf&period=minute`, false, true);
    expect(state.view).toBe('strategies');
    expect(state.strategy_run).toBe('run_01');
    expect(stateSearch(state, false, true)).toContain('run=run_01');
    expect(stateSearch(state)).not.toContain('run=');
    expect(parseState('', false, true, '/strategies').state.view).toBe('strategies');
  });
  it('binds every result read to all identities and a fixed 50 row page', () => {
    expect(resultsPath(selection)).toContain('run_id=run_01&page=1&size=50&density=standard');
    expect(parseResults(result(), selection)?.results?.[0].amount).toBe('9007199254740993.12');
    for (const patch of [{ run_id: 'other' }, { strategy_id: 'builtin_02' }, { publication_id: 'other' }, { page: 2 }, { size: 20 }]) {
      const value = result(); Object.assign(value.data, patch);
      expect(() => parseResults(value, selection)).toThrow();
    }
  });
  it('rejects numeric corruption and duplicate rows, distinguishes pending from zero hits', () => {
    const value = result();
    Object.assign(value.data.results[0], { score: 0.1 });
    expect(() => parseResults(value, selection)).toThrow();
    const duplicate = result(); duplicate.data.results.push(duplicate.data.results[0]);
    expect(() => parseResults(duplicate, selection)).toThrow();
    const pending = { ...result(), data: { ...result().data, status: 'running', results: null, total: null } };
    expect(parseResults(pending, selection)?.results).toBeNull();
    expect(() => parseResults({ ...pending, data: { ...pending.data, results: [] } }, selection)).toThrow();
    expect(formatValue(null)).toBe('不可用');
    expect(formatValue('9007199254740993.12')).toBe('9007199254740993.12');
    expect(formatValue('0.100000000000000001', true)).toBe('+10.00%');
  });
  it('accepts only typed finite AND whitelist conditions', () => {
    expect(validateConditions([{ factor: 'volume_ratio', operator: 'ge', value: '1.5', unit: 'ratio' }])).toHaveLength(1);
    for (const patch of [{ factor: 'eval' }, { value: 'NaN' }, { unit: 'currency' }, { operator: 'OR' }, { value: '-1' }]) {
      expect(() => validateConditions([{ factor: 'volume_ratio', operator: 'ge', value: '1.5', unit: 'ratio', ...patch }])).toThrow();
    }
    expect(() => validateConditions(Array.from({ length: 17 }, () => ({ factor: 'close', operator: 'gt', value: '1', unit: 'currency' })))).toThrow();
    expect(() => validateConditions([{ factor: 'rsi14', operator: 'gt', value: '101', unit: 'points' }])).toThrow();
  });
  it('accepts all-period list entries but rejects owner definitions on public reads', () => {
    const value = { snapshot_id: selection.snapshot, trade_date: selection.date, data: { total: 1, strategies: [{
      strategy_id: 'builtin_01', name: '情绪龙头', strategy_type: 'builtin', revision: 1, visibility: 'public',
      enabled: true, asset_type: 'stock', period: 'all', run: null,
    }] } };
    expect(parseList(value, selection, true)).toHaveLength(1);
    value.data.strategies[0].visibility = 'private';
    expect(() => parseList(value, selection, true)).toThrow();
  });
  it('preserves unavailable catalog metadata and disclosed coverage instead of rejecting or zero-filling it', () => {
    const value = result();
    Object.assign(value.data.results[0], { code: null, name: null });
    const parsed = parseResults({ ...value, coverage: { expected: 5, valid: 1, excluded: 1, missing: 3 } }, selection);
    expect(parsed?.results?.[0].name).toBeNull();
    expect(parsed?.coverage?.missing).toBe(3);
  });
});
