import Decimal from 'decimal.js';
import { ApiError, request } from '../../api';
import type { ArchiveQuality, Asset, FactorDetail, Period, Results, Selection, Strategy, StrategyList } from './types';

export function check(value: unknown): asserts value {
  if (!value) throw new ApiError(502, '策略归档格式或请求身份不匹配，已丢弃响应。');
}
export function object(value: unknown): Record<string, unknown> {
  check(value && typeof value === 'object' && !Array.isArray(value));
  return value as Record<string, unknown>;
}
export const id = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,200}$/.test(value);
const securityId = (value: unknown): value is string => typeof value === 'string' && value.length <= 200
  && /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/.test(value);
export const integer = (v: unknown, min = 0): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min;
export function decimal(v: unknown, optional = false) {
  check(v === null || (optional && v === undefined) ||
    (typeof v === 'string' && v.length <= 100 && /^-?\d+(?:\.\d+)?$/.test(v) && new Decimal(v).isFinite()));
}
const status = (v: unknown) => ['pending', 'running', 'succeeded', 'failed'].includes(String(v));
const strings = (v: unknown) => Array.isArray(v) && v.every(item => typeof item === 'string');
function quality(value: unknown): ArchiveQuality {
  const root = object(value);
  check(root.quality_flags === undefined || strings(root.quality_flags));
  check(root.as_of === undefined || root.as_of === null || (typeof root.as_of === 'string'
    && /T.*(?:Z|[+-]\d{2}:\d{2})$/.test(root.as_of) && Number.isFinite(Date.parse(root.as_of))));
  return { quality_flags: root.quality_flags === undefined ? [] : [...root.quality_flags as string[]],
    as_of: root.as_of as string | null | undefined ?? null };
}
function envelope(value: unknown, selection: Pick<Selection, 'snapshot' | 'date'>): Record<string, unknown> | null {
  const root = object(value);
  check(root.snapshot_id === selection.snapshot && root.trade_date === selection.date);
  const metadata = quality(value);
  return root.data === null ? null : { ...object(root.data), ...metadata };
}
function query(s: Pick<Selection, 'snapshot' | 'date'>) {
  check(id(s.snapshot) && /^\d{4}-\d{2}-\d{2}$/.test(s.date));
  return new URLSearchParams({ date: s.date, snapshot_id: s.snapshot });
}
export function listPath(s: Pick<Selection, 'snapshot' | 'date'>, asset: Asset, period: Period) {
  const p = query(s); p.set('asset_type', asset); p.set('period', period);
  return `/api/strategies?${p}`;
}
export function resultsPath(s: Selection) {
  check(id(s.strategy) && id(s.run) && integer(s.page, 1) && s.page <= 100000);
  check(['hidden', 'compact', 'standard', 'detailed'].includes(s.density) && s.q.length <= 100);
  const p = query(s);
  p.set('run_id', s.run); p.set('page', String(s.page)); p.set('size', '50'); p.set('density', s.density);
  if (s.q) p.set('q', s.q);
  return `/api/strategies/${encodeURIComponent(s.strategy)}/results?${p}`;
}
export function parseList(value: unknown, s: Pick<Selection, 'snapshot' | 'date'>, publicOnly = false): StrategyList {
  const data = envelope(value, s);
  if (!data) return Object.assign([], quality(value));
  check(Array.isArray(data.strategies) && integer(data.total) && data.total === data.strategies.length);
  const rows = data.strategies.map(raw => {
    const row = object(raw);
    check(id(row.strategy_id) && typeof row.name === 'string' && integer(row.revision, 1)
      && typeof row.enabled === 'boolean' && ['stock', 'etf'].includes(String(row.asset_type))
      && ['all', 'day', 'minute'].includes(String(row.period))
      && ['builtin', 'custom', 'ai_generated'].includes(String(row.strategy_type))
      && ['public', 'private'].includes(String(row.visibility)));
    if (row.run !== null) {
      const run = object(row.run);
      check(id(run.run_id) && status(run.status) && (run.hit_count === null || integer(run.hit_count))
        && (run.duration_ms === null || (typeof run.duration_ms === 'number' && Number.isFinite(run.duration_ms) && run.duration_ms >= 0))
        && (run.finished_at === null || (typeof run.finished_at === 'string' && Number.isFinite(Date.parse(run.finished_at)))));
    }
    if (publicOnly) check(row.visibility === 'public' && row.strategy_type === 'builtin' && /^builtin_(0[1-9]|[12]\d|3[01])$/.test(String(row.strategy_id)));
    return row as unknown as Strategy;
  });
  check(new Set(rows.map(row => row.strategy_id)).size === rows.length);
  return Object.assign(rows, quality(value));
}
export function parseResults(value: unknown, s: Selection): Results | null {
  const data = envelope(value, s);
  if (!data) return null;
  const coverage = object(value).coverage;
  if (coverage !== undefined && coverage !== null) {
    const counts = object(coverage);
    check(integer(counts.expected) && integer(counts.valid) && integer(counts.excluded) && integer(counts.missing)
      && counts.expected === counts.valid + counts.excluded + counts.missing);
    data.coverage = counts;
  }
  check(data.strategy_id === s.strategy && data.run_id === s.run && data.publication_id === s.snapshot
    && integer(data.strategy_revision, 1) && status(data.status) && data.page === s.page && data.size === 50);
  if (data.status !== 'succeeded') {
    check(data.results === null && (data.total === null || integer(data.total)));
    return data as unknown as Results;
  }
  check(integer(data.total) && Array.isArray(data.results) && data.results.length <= 50
    && data.results.length === Math.max(0, Math.min(50, data.total - (s.page - 1) * 50)));
  for (const raw of data.results) {
    const row = object(raw);
    check(securityId(row.security_id) && (row.code === null || securityId(row.code)) && (row.name === null || typeof row.name === 'string'));
    for (const key of ['score', 'change_pct', 'amount', 'volume_ratio', 'rsi14', 'momentum_60d']) decimal(row[key]);
    decimal(row.close, true);
    check(row.continuity_boards === null || integer(row.continuity_boards));
    check(strings(row.signal_tags) && strings(row.concept_tags) && (row.industry === null || typeof row.industry === 'string'));
    if (row.factors !== undefined) validateFactors(row.factors);
  }
  check(new Set(data.results.map(row => object(row).security_id)).size === data.results.length);
  return data as unknown as Results;
}
function validateFactors(value: unknown) {
  check(Array.isArray(value));
  for (const raw of value) {
    const factor = object(raw);
    check(typeof factor.factor === 'string' && typeof factor.unit === 'string' && typeof factor.status === 'string');
    decimal(factor.value);
    check(factor.value !== null || factor.status !== 'available');
  }
}
export function parseFactor(value: unknown, s: Selection, security: string): FactorDetail {
  const data = envelope(value, s);
  check(data && data.run_id === s.run && data.strategy_id === s.strategy && data.security_id === security && integer(data.strategy_revision, 1));
  validateFactors(data.factors); decimal(data.score);
  check(data.role_evidence === null || (typeof data.role_evidence === 'object' && !Array.isArray(data.role_evidence)));
  if (data.role_evidence && object(data.role_evidence).snapshot_id !== undefined) check(object(data.role_evidence).snapshot_id === s.snapshot);
  return data as unknown as FactorDetail;
}
export async function readResults(s: Selection, signal: AbortSignal) {
  return parseResults(await request(resultsPath(s), { signal, snapshot: s.snapshot }), s);
}
export function formatValue(value: string | null | undefined, percent = false) {
  if (value === null || value === undefined) return '不可用';
  if (!percent) return value;
  const number = new Decimal(value).mul(100);
  return `${number.gt(0) ? '+' : ''}${number.toFixed(2)}%`;
}
