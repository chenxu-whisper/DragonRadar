import { expect, it } from 'vitest';
import { radarModel, trendModel } from '../../src/features/strategies/display';
import type { Factor, Selection } from '../../src/features/strategies/types';

const selection: Selection = { snapshot: 'snap', date: '2026-11-25', run: 'run', strategy: 'builtin_01', page: 1, density: 'standard', q: '' };
const factors: Factor[] = [
  { factor: 'rsi14', unit: 'points', value: '25', status: 'available' },
  { factor: 'position', unit: 'fraction', value: '0.5', status: 'available' },
  { factor: 'breadth', unit: 'fraction', value: '0.75', status: 'available' },
];
const display = () => ({
  version: 'strategy-display-v1',
  radar: { status: 'available', axes: factors.map(f => ({ factor: f.factor, unit: f.unit, min: '0', max: f.factor === 'rsi14' ? '100' : '1' })) },
  trend: { status: 'available', run_id: 'run', publication_id: 'snap', security_id: 'SZSE.300502',
    cutoff: '2026-11-25T07:00:00Z', currency: 'CNY', price_basis: 'forward_adjusted',
    candles: [{ end_at: '2026-11-24T07:00:00Z', close: '9007199254740993.12' },
      { end_at: '2026-11-25T07:00:00Z', close: '9007199254740993.13' }] },
});
it('normalizes only declared axis domains, preserves exact source factors and never computes a score', () => {
  const before = structuredClone(factors);
  const model = radarModel(display(), factors);
  expect(model.available).toBe(true);
  if (!model.available) throw new Error(model.reason);
  expect(model.axes.map(axis => axis.normalized)).toEqual([0.25, 0.5, 0.75]);
  expect(factors).toEqual(before);
  expect(model).not.toHaveProperty('score');
});
it('fails closed for absent, unknown, incomplete, duplicate, mismatched and out-of-domain radar axes', () => {
  for (const value of [undefined, { ...display(), version: 'v-next' },
    { ...display(), radar: { status: 'input_unavailable', reason: 'scale_missing' } }]) {
    expect(radarModel(value, factors).available).toBe(false);
  }
  for (const patch of [{ max: '0' }, { min: 'NaN' }, { max: '0.1' }, { unit: 'currency' }, { factor: 'unknown' }]) {
    const d = display(); Object.assign(d.radar.axes[0], patch);
    expect(radarModel(d, factors).available).toBe(false);
  }
  const duplicate = display(); duplicate.radar.axes[1] = duplicate.radar.axes[0];
  expect(radarModel(duplicate, factors).available).toBe(false);
  expect(radarModel(display(), factors.slice(1)).available).toBe(false);
  expect(radarModel(display(), [factors[0], ...factors]).available).toBe(false);
  expect(radarModel(display(), factors.map(f => ({ ...f, status: 'input_unavailable' }))).available).toBe(false);
});
it('projects frozen candles with decimal differences intact, time spacing and flat-series support', () => {
  const d = display();
  const model = trendModel(d, selection, 'SZSE.300502');
  expect(model.available).toBe(true);
  if (!model.available) throw new Error(model.reason);
  expect(model.points.map(p => p.y)).toEqual([1, 0]);
  expect(model.points.map(p => p.x)).toEqual([0, 1]);
  expect(model.points[0].close).toBe('9007199254740993.12');
  d.trend.candles[1].close = d.trend.candles[0].close;
  const flat = trendModel(d, selection, 'SZSE.300502');
  expect(flat.available && flat.points.map(p => p.y)).toEqual([0.5, 0.5]);
});
it('rejects cross-run/latest/future, unordered, missing and ambiguous candle inputs', () => {
  for (const patch of [{ run_id: 'latest' }, { publication_id: 'other' }, { security_id: 'other' },
    { cutoff: '2026-11-26T07:00:00Z' }, { cutoff: '2026-11-25T07:00:00' }, { price_basis: '' }, { currency: '' }]) {
    const d = display(); Object.assign(d.trend, patch);
    expect(trendModel(d, selection, 'SZSE.300502').available).toBe(false);
  }
  for (const patch of [{ end_at: '2026-11-25T08:00:00Z' }, { end_at: '2026-11-24T07:00:00Z' },
    { close: '0' }, { close: 'NaN' }, { close: null }]) {
    const d = display(); Object.assign(d.trend.candles[1], patch);
    expect(trendModel(d, selection, 'SZSE.300502').available).toBe(false);
  }
  const d = display(); d.trend.candles.pop();
  expect(trendModel(d, selection, 'SZSE.300502').available).toBe(false);
});
