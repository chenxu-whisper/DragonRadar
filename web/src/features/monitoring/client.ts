import Decimal from 'decimal.js';
import { ApiError, request } from '../../api';
import { SERIES, type ArchiveResponse, type Item, type Query } from './types';

const paths = {
  overseas: '/api/market/overseas-index', popularity: '/api/news/popularity',
  flash: '/api/news/flash', events: '/api/market/unusual-events',
};
export const filterKeys = ['security_id', 'sector_id', 'scope', 'event_type', 'direction'] as const;
export const scopes = ['stock', 'sector', 'market'] as const;
export const eventTypes = ['rapid_rise', 'rapid_fall', 'volume', 'seal', 'break', 'large_order'] as const;
export const directions = ['buy', 'sell', 'neutral'] as const;
const failure = () => new ApiError(502, '监测归档格式或请求身份不匹配，已丢弃响应。', 'malformed_monitoring');
function check(value: unknown): asserts value { if (!value) throw failure(); }
function object(value: unknown): Record<string, unknown> {
  check(value !== null && typeof value === 'object' && !Array.isArray(value));
  return value as Record<string, unknown>;
}
function keys(value: Record<string, unknown>, expected: readonly string[]) {
  check(Object.keys(value).length === expected.length && expected.every(key => Object.hasOwn(value, key)));
}
function text(value: unknown): value is string { return typeof value === 'string' && value.trim().length > 0; }
function nullableText(value: unknown) { return value === null || text(value); }
function integer(value: unknown, minimum = 0, maximum = 10000): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum && value <= maximum;
}
function oneOf<T extends string>(value: unknown, options: readonly T[]): value is T {
  return typeof value === 'string' && options.includes(value as T);
}
export function instant(value: unknown): number {
  check(typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value));
  const parsed = Date.parse(value);
  check(Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 19) === value.slice(0, 19));
  return parsed;
}
function microseconds(value: unknown): bigint {
  instant(value);
  const text = value as string;
  const fraction = text.match(/\.(\d+)/)?.[1] ?? '';
  return BigInt(Date.parse(`${text.slice(0, 19)}Z`)) * 1000n + BigInt(fraction.padEnd(6, '0'));
}
function financial(value: unknown, minimum?: 'positive' | 'nonnegative', nullable = false) {
  if (value === null && nullable) return;
  check(typeof value === 'string' && /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value));
  const [mantissa, exponent = '0'] = value.toLowerCase().split('e');
  const digits = mantissa.replace(/[-.]/g, '').replace(/^0+/, '') || '0';
  const scale = Number(exponent) - (mantissa.split('.')[1]?.length ?? 0);
  check(digits.length <= 38 && Math.abs(scale) <= 18);
  const decimal = new Decimal(value);
  check(decimal.isFinite());
  if (minimum === 'positive') check(decimal.gt(0));
  if (minimum === 'nonnegative') check(decimal.gte(0));
}
const commonKeys = ['record_type', 'record_id', 'revision', 'published_at', 'fetched_at', 'first_available_at', 'source_version', 'provenance'];
const itemKeys = {
  overseas: ['series', 'local_date', 'timezone', 'currency', 'price_basis', 'market_status', 'price', 'previous_close', 'change_ratio', 'open', 'high', 'low', 'sparkline', 'unavailable_reason'],
  popularity: ['ranking_id', 'subject_id', 'rank', 'heat', 'heat_unit'],
  flash: ['publisher', 'title', 'url', 'content', 'content_license'],
  events: ['scope', 'security_id', 'sector_id', 'event_type', 'direction', 'rule_version', 'value', 'threshold', 'unit', 'evidence_kind'],
};
const markets = {
  DJI: ['America/New_York', 'USD'], IXIC: ['America/New_York', 'USD'], SPX: ['America/New_York', 'USD'],
  N225: ['Asia/Tokyo', 'JPY'], KOSPI: ['Asia/Seoul', 'KRW'],
};
function parseItem(value: unknown, query: Query, cutoff: bigint): Item {
  const row = object(value);
  keys(row, [...commonKeys, ...itemKeys[query.kind]]);
  check(row.record_type === query.kind && text(row.record_id) && integer(row.revision, 1, Number.MAX_SAFE_INTEGER));
  check(text(row.source_version) && oneOf(row.provenance, ['contemporaneous', 'retrospective']));
  const published = microseconds(row.published_at), fetched = microseconds(row.fetched_at), available = microseconds(row.first_available_at);
  check(published <= fetched && fetched <= available && available <= cutoff);
  if (query.kind === 'overseas') {
    check(oneOf(row.series, SERIES));
    const [zone, currency] = markets[row.series];
    check(row.timezone === zone && row.currency === currency);
    const date = new Intl.DateTimeFormat('en-CA', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(instant(row.published_at));
    check(row.local_date === date);
    check(oneOf(row.price_basis, ['price_index', 'total_return_index']));
    check(oneOf(row.market_status, ['open', 'closed', 'holiday', 'halted', 'unavailable']));
    check(nullableText(row.unavailable_reason));
    if (row.price === null || row.market_status === 'unavailable') check(text(row.unavailable_reason));
    for (const key of ['price', 'previous_close', 'open', 'high', 'low']) financial(row[key], 'positive', true);
    financial(row.change_ratio, undefined, true);
    check((row.high === null) === (row.low === null));
    if (row.high !== null) {
      const high = new Decimal(row.high as string), low = new Decimal(row.low as string);
      check(low.lte(high));
      for (const key of ['price', 'open']) if (row[key] !== null) check(new Decimal(row[key] as string).gte(low) && new Decimal(row[key] as string).lte(high));
    }
    check(Array.isArray(row.sparkline) && row.sparkline.length <= 500);
    let previous: bigint | undefined;
    for (const raw of row.sparkline) {
      const point = object(raw); keys(point, ['at', 'price']);
      const at = microseconds(point.at); check((previous === undefined || at > previous) && at <= published); previous = at;
      financial(point.price, 'positive');
    }
  } else if (query.kind === 'popularity') {
    check(row.ranking_id === query.ranking_id && text(row.subject_id) && integer(row.rank, 1, 50) && text(row.heat_unit));
    financial(row.heat, 'nonnegative', true);
  } else if (query.kind === 'flash') {
    check(row.publisher === query.publisher && text(row.title) && row.title.length <= 2000);
    check(typeof row.url === 'string' && row.url.length <= 4000);
    let url: URL;
    try { url = new URL(row.url); } catch { throw failure(); }
    check(url.protocol === 'https:' && !url.username && !url.password);
    check(nullableText(row.content_license));
    check(row.content === null || (typeof row.content === 'string' && row.content.length <= 100000 && text(row.content_license)));
    check(published >= cutoff - 86400000000n);
  } else {
    check(oneOf(row.scope, scopes) && oneOf(row.event_type, eventTypes) && oneOf(row.direction, directions));
    check(nullableText(row.security_id) && nullableText(row.sector_id));
    check(row.scope === 'stock' ? text(row.security_id) : row.security_id === null);
    if (row.scope === 'sector') check(text(row.sector_id));
    check(text(row.rule_version) && text(row.unit) && row.evidence_kind === 'calculated_observation');
    financial(row.value); financial(row.threshold, 'nonnegative');
    for (const key of filterKeys) if (query[key]) check(row[key] === query[key]);
    check(new Date(Number(published / 1000n)).toISOString().slice(0, 10) === new Date(Number(cutoff / 1000n)).toISOString().slice(0, 10));
  }
  return row as unknown as Item;
}
export function monitoringPath(query: Query): string {
  check(Object.hasOwn(paths, query.kind) && text(query.source_id)); instant(query.as_of);
  const page = query.page ?? 1, size = query.page_size ?? 50;
  check(integer(page, 1, 100000) && integer(size, 1, 50));
  if (query.kind === 'popularity') check(text(query.ranking_id)); else check(query.ranking_id === undefined);
  if (query.kind === 'flash') check(oneOf(query.publisher, ['cls', 'jin10'])); else check(query.publisher === undefined);
  if (query.batch_id !== undefined) check(/^[a-f0-9]{64}$/.test(query.batch_id));
  const params = new URLSearchParams({ source_id: query.source_id, as_of: query.as_of, page: String(page), page_size: String(size) });
  for (const key of ['batch_id', 'ranking_id', 'publisher', ...filterKeys] as const) {
    const value = query[key];
    if (value !== undefined) {
      check(text(value));
      if (filterKeys.includes(key as typeof filterKeys[number])) check(query.kind === 'events');
      params.set(key, value);
    }
  }
  if (query.scope !== undefined) check(oneOf(query.scope, scopes));
  if (query.event_type !== undefined) check(oneOf(query.event_type, eventTypes));
  if (query.direction !== undefined) check(oneOf(query.direction, directions));
  return `${paths[query.kind]}?${params}`;
}
export function parseArchive(value: unknown, query: Query): ArchiveResponse {
  monitoringPath(query);
  const root = object(value); keys(root, ['data', 'quality_flags']);
  check(Array.isArray(root.quality_flags) && root.quality_flags.every(text));
  if (root.data === null) {
    check(root.quality_flags.length === 1 && root.quality_flags[0] === 'input_unavailable');
    return { data: null, quality_flags: ['input_unavailable'] };
  }
  const data = object(root.data);
  keys(data, ['batch_id', 'source_batch_id', 'source_id', 'kind', 'cutoff', 'ingested_at', 'complete', 'unavailable_reason',
    'page', 'page_size', 'total', 'stats', 'items', 'filters', 'publisher', 'ranking_id']);
  check(typeof data.batch_id === 'string' && /^[a-f0-9]{64}$/.test(data.batch_id));
  check(!query.batch_id || data.batch_id === query.batch_id);
  check(text(data.source_batch_id) && data.source_id === query.source_id && data.kind === query.kind);
  const cutoff = microseconds(data.cutoff), ingested = microseconds(data.ingested_at);
  check(cutoff <= ingested && ingested <= microseconds(query.as_of));
  check(typeof data.complete === 'boolean' && nullableText(data.unavailable_reason));
  check(data.complete ? data.unavailable_reason === null && root.quality_flags.length === 0
    : text(data.unavailable_reason) && root.quality_flags.length === 1 && root.quality_flags[0] === data.unavailable_reason);
  check(data.page === (query.page ?? 1) && data.page_size === (query.page_size ?? 50) && integer(data.total));
  check(data.publisher === (query.publisher ?? null) && data.ranking_id === (query.ranking_id ?? null));
  const filters = object(data.filters); keys(filters, filterKeys);
  for (const key of filterKeys) check(filters[key] === (query[key] ?? null));
  check(Array.isArray(data.items));
  const expected = Math.max(0, Math.min(query.page_size ?? 50, data.total - ((query.page ?? 1) - 1) * (query.page_size ?? 50)));
  check(data.items.length === expected);
  const items = data.items.map(item => parseItem(item, query, cutoff));
  check(new Set(items.map(item => item.record_id)).size === items.length);
  if (query.kind === 'events') {
    const stats = object(data.stats); keys(stats, ['total', 'buy', 'sell', 'seal_break']);
    check(Object.values(stats).every(value => integer(value, 0, data.total as number)) && stats.total === data.total);
    check((stats.buy as number) + (stats.sell as number) <= data.total);
    for (const key of ['buy', 'sell', 'seal_break'] as const) {
      const count = items.filter(item => item.record_type === 'events' && (key === 'seal_break'
        ? item.event_type === 'seal' || item.event_type === 'break' : item.direction === key)).length;
      check((stats[key] as number) >= count);
      if (items.length === data.total) check(stats[key] === count);
    }
  } else check(data.stats === null);
  if (query.kind === 'overseas') {
    check(data.total === 5);
    check(new Set(items.map(item => item.record_type === 'overseas' && item.series)).size === items.length);
  }
  if (query.kind === 'popularity') {
    check(data.total <= 50 && (!data.complete || data.total === 50));
    const ranks = items.map(item => item.record_type === 'popularity' ? item.rank : 0);
    check(ranks.every((rank, index) => index === 0 || rank > ranks[index - 1]));
    check(new Set(items.map(item => item.record_type === 'popularity' && item.subject_id)).size === items.length);
  }
  return root as unknown as ArchiveResponse;
}
export async function readMonitoring(query: Query, signal?: AbortSignal): Promise<ArchiveResponse> {
  return parseArchive(await request<unknown>(monitoringPath(query), { signal }), query);
}
