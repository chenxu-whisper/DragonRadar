import Decimal from 'decimal.js';
import { check, object } from './client';
import type { Factor, Selection } from './types';

const Exact = Decimal.clone({ precision: 120 });
type Unavailable = { available: false; reason: string };
export interface RadarAxis { factor: string; unit: string; value: string; min: string; max: string; normalized: number }
export interface TrendPoint { end_at: string; close: string; x: number; y: number }
function number(value: unknown) {
  check(typeof value === 'string' && value.length <= 100 && /^-?\d+(?:\.\d+)?$/.test(value));
  return new Exact(value);
}
function part(display: unknown, name: 'radar' | 'trend') {
  const root = object(display);
  check(root.version === 'strategy-display-v1');
  return object(root[name]);
}
function unavailable(value: Record<string, unknown>): Unavailable | null {
  return value.status !== 'available'
    ? { available: false, reason: typeof value.reason === 'string' ? value.reason : '归档输入不可用' } : null;
}
export function radarModel(display: unknown, factors: Factor[]): Unavailable | { available: true; axes: RadarAxis[] } {
  try {
    const value = part(display, 'radar'), missing = unavailable(value);
    if (missing) return missing;
    check(Array.isArray(value.axes) && value.axes.length >= 3 && value.axes.length <= 12);
    const axes = value.axes.map(raw => {
      const axis = object(raw);
      check(typeof axis.factor === 'string' && typeof axis.unit === 'string');
      const matches = factors.filter(f => f.factor === axis.factor);
      check(matches.length === 1 && matches[0].status === 'available' && matches[0].unit === axis.unit);
      const factor = matches[0], current = number(factor.value), min = number(axis.min), max = number(axis.max);
      check(min.lt(max) && current.gte(min) && current.lte(max));
      return { factor: axis.factor, unit: axis.unit, value: factor.value!, min: axis.min as string, max: axis.max as string,
        normalized: current.minus(min).div(max.minus(min)).toNumber() };
    });
    check(new Set(axes.map(axis => axis.factor)).size === axes.length);
    return { available: true, axes };
  } catch { return { available: false, reason: '缺少合法轴尺度或归档因子；保留原值，不合成分数' }; }
}
function timestamp(value: unknown) {
  check(typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value));
  const time = Date.parse(value); check(Number.isFinite(time)); return time;
}
export function trendModel(display: unknown, selection: Selection, security: string): Unavailable | {
  available: true; points: TrendPoint[]; currency: string; price_basis: string; cutoff: string; min: string; max: string;
} {
  try {
    const value = part(display, 'trend'), missing = unavailable(value);
    if (missing) return missing;
    check(value.run_id === selection.run && value.publication_id === selection.snapshot && value.security_id === security);
    const cutoff = timestamp(value.cutoff);
    check(new Date(cutoff).toISOString().slice(0, 10) <= selection.date);
    check(typeof value.currency === 'string' && /^[A-Z]{3}$/.test(value.currency)
      && typeof value.price_basis === 'string' && value.price_basis.trim().length > 0);
    check(Array.isArray(value.candles) && value.candles.length >= 2 && value.candles.length <= 1000);
    let previous = -Infinity;
    const candles = value.candles.map(raw => {
      const candle = object(raw), time = timestamp(candle.end_at), close = number(candle.close);
      check(time > previous && time <= cutoff && close.gt(0));
      previous = time;
      return { end_at: candle.end_at as string, close: candle.close as string, time, price: close };
    });
    const min = Exact.min(...candles.map(p => p.price)), max = Exact.max(...candles.map(p => p.price));
    const first = candles[0].time, duration = candles[candles.length - 1].time - first, span = max.minus(min);
    return { available: true, currency: value.currency, price_basis: value.price_basis, cutoff: value.cutoff as string,
      min: min.toFixed(), max: max.toFixed(), points: candles.map(p => ({
        end_at: p.end_at, close: p.close, x: (p.time - first) / duration,
        y: span.isZero() ? 0.5 : max.minus(p.price).div(span).toNumber(),
      })) };
  } catch { return { available: false, reason: '缺少同运行完整冻结 candles 或身份/截止时间不匹配；不读取最新行情' }; }
}
