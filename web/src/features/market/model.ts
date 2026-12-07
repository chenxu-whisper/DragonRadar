import Decimal from 'decimal.js';
import { ApiError } from '../../api';
import type { RoleCandidate } from '../roles/types';

export interface PublicationSelection { date: string; snapshot: string; sector?: string }
export interface Coverage { expected: number; valid: number; excluded: number; missing: number }
export interface SectorDisplay { sector_id: string; name: string | null; change_ratio: number }
export interface SectorColumns { gainers: SectorDisplay[]; losers: SectorDisplay[] }
export interface LadderBucket { boards: number; at_least: boolean; count: number; security_ids: string[]; ratio: number | null }
export interface LadderSummary {
  rule_version: 'ladder-summary-v1'; trade_date: string; sector_id?: string;
  denominator: number | null; observed_limit_up_count: number; reason: string | null;
  coverage: Coverage; buckets: LadderBucket[];
}
export interface ScoreComponent { raw: string; percentile: string; weight: string; contribution: string }
export interface DisplayMember {
  security_id: string; score: string | null; reason: string | null;
  components: Record<string, ScoreComponent>;
}
export interface DisplayTopic {
  sector_id: string; rule_version: 'leader-display-v1'; coverage: Coverage;
  reason: string | null; members: DisplayMember[];
}
export interface LeaderDisplay { rule_version: 'leader-display-v1'; topics: DisplayTopic[] }

function fail(): never { throw new ApiError(502, '归档展示数据格式无效，已丢弃该响应。', 'malformed_response'); }
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return fail();
  return value as Record<string, unknown>;
}
function text(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) return fail();
  return value;
}
function nullableText(value: unknown): string | null { return value === null ? null : text(value); }
function count(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) return fail();
  return value;
}
function array(value: unknown): unknown[] { return Array.isArray(value) ? value : fail(); }
function unique(values: string[]) { if (new Set(values).size !== values.length) fail(); }
function coverage(value: unknown): Coverage {
  const row = object(value);
  const result = { expected: count(row.expected), valid: count(row.valid), excluded: count(row.excluded), missing: count(row.missing) };
  if (result.expected !== result.valid + result.excluded + result.missing) fail();
  return result;
}
function decimal(value: unknown, min?: number, max?: number): string {
  if (typeof value !== 'string' || value.length > 128 || !/^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value)) return fail();
  const number = new Decimal(value);
  if (!number.isFinite() || (min !== undefined && number.lt(min)) || (max !== undefined && number.gt(max))) fail();
  return value;
}
function boundData(raw: unknown, selection: PublicationSelection) {
  const envelope = object(raw);
  if (envelope.snapshot_id !== selection.snapshot || envelope.trade_date !== selection.date) {
    throw new ApiError(409, '响应日期或发布快照与当前选择不匹配，已丢弃该响应。');
  }
  return envelope.data === null ? null : object(envelope.data);
}
export function ladderSummaryPath(selection: PublicationSelection): string {
  const query = new URLSearchParams({ date: selection.date, snapshot_id: selection.snapshot });
  if (selection.sector) query.set('sector', selection.sector);
  return `/api/limit-up/ladder-summary?${query}`;
}
export function publicationLink(selection: PublicationSelection, extra: { sector?: string; security?: string } = {}): string {
  return `?${new URLSearchParams({ view: 'leaders', snapshot: selection.snapshot, date: selection.date,
    sector: extra.sector ?? selection.sector ?? '', ...(extra.security ? { security: extra.security } : {}) })}`;
}
export function validateSectorColumns(raw: unknown, selection: PublicationSelection): SectorColumns | null {
  const data = boundData(raw, selection);
  if (!data || (data.gainers == null && data.losers == null)) return null;
  const side = (value: unknown, positive: boolean): SectorDisplay[] => {
    const rows = array(value).map(item => {
      const row = object(item);
      if (typeof row.change_ratio !== 'number' || !Number.isFinite(row.change_ratio)
        || (positive ? row.change_ratio <= 0 : row.change_ratio >= 0)) return fail();
      return { sector_id: text(row.sector_id), name: nullableText(row.name), change_ratio: row.change_ratio };
    });
    if (rows.length > 10) fail();
    unique(rows.map(row => row.sector_id));
    for (let i = 1; i < rows.length; i++) {
      const previous = rows[i - 1], current = rows[i];
      if ((positive ? previous.change_ratio < current.change_ratio : previous.change_ratio > current.change_ratio)
        || (previous.change_ratio === current.change_ratio && previous.sector_id > current.sector_id)) fail();
    }
    return rows;
  };
  const result = { gainers: side(data.gainers, true), losers: side(data.losers, false) };
  unique([...result.gainers, ...result.losers].map(row => row.sector_id));
  return result;
}
export function validateLadderSummary(raw: unknown, selection: PublicationSelection): LadderSummary | null {
  const data = boundData(raw, selection);
  if (!data) return null;
  if (data.rule_version !== 'ladder-summary-v1' || data.trade_date !== selection.date
    || (data.sector_id ?? '') !== (selection.sector ?? '')) fail();
  const denominator = data.denominator === null ? null : count(data.denominator);
  const pool = coverage(data.coverage);
  const buckets = array(data.buckets).map((item, index) => {
    const row = object(item);
    if (row.boards !== 5 - index || row.at_least !== (index === 0)) fail();
    const ids = array(row.security_ids).map(text);
    if (count(row.count) !== ids.length) fail();
    const ratio = row.ratio === null ? null : typeof row.ratio === 'number' && Number.isFinite(row.ratio)
      && row.ratio >= 0 && row.ratio <= 1 ? row.ratio : fail();
    if (denominator === null || denominator === 0) { if (ratio !== null) fail(); }
    else if (ratio === null || Math.abs(ratio - ids.length / denominator) > 1e-12) fail();
    return { boards: row.boards as number, at_least: row.at_least as boolean, count: ids.length, security_ids: ids, ratio };
  });
  const ids = buckets.flatMap(bucket => bucket.security_ids);
  unique(ids);
  if (buckets.length !== 5 || count(data.observed_limit_up_count) !== ids.length || ids.length > pool.valid) fail();
  const reason = nullableText(data.reason);
  if (denominator === null) {
    if (reason !== 'incomplete_limit_event_coverage') fail();
  } else if (denominator !== ids.length || pool.missing !== 0
    || reason !== (denominator === 0 ? 'no_limit_up_members' : null)) fail();
  return { rule_version: 'ladder-summary-v1', trade_date: selection.date,
    ...(selection.sector ? { sector_id: selection.sector } : {}),
    denominator, observed_limit_up_count: ids.length, coverage: pool, reason, buckets };
}
export function validateLeaderDisplay(raw: unknown): LeaderDisplay | null {
  if (raw == null) return null;
  const block = object(raw);
  if (block.rule_version !== 'leader-display-v1') fail();
  const topics = array(block.topics).map(item => {
    const topic = object(item), pool = coverage(topic.coverage), reason = nullableText(topic.reason);
    if (topic.rule_version !== 'leader-display-v1') fail();
    const members = array(topic.members).map(item => {
      const member = object(item), components = object(member.components);
      const result: DisplayMember = { security_id: text(member.security_id),
        score: member.score === null ? null : decimal(member.score, 0, 100),
        reason: nullableText(member.reason), components: {} };
      if (result.reason !== reason) fail();
      if (result.score === null) {
        if (!result.reason || Object.keys(components).length) fail();
      } else {
        if (result.reason !== null || Object.keys(components).length !== 3) fail();
        for (const [key, weight] of [['change_ratio', '0.40'], ['turnover', '0.30'], ['amount', '0.30']]) {
          const component = object(components[key]);
          result.components[key] = { raw: decimal(component.raw), percentile: decimal(component.percentile, 0, 1),
            weight: decimal(component.weight, 0, 1), contribution: decimal(component.contribution, 0, 100) };
          if (!new Decimal(result.components[key].weight).eq(weight)) fail();
        }
      }
      return result;
    });
    unique(members.map(member => member.security_id));
    if (reason === null && (pool.missing || pool.valid < 2 || members.length !== pool.valid)) fail();
    return { sector_id: text(topic.sector_id), rule_version: 'leader-display-v1' as const, coverage: pool, reason, members };
  });
  unique(topics.map(topic => topic.sector_id));
  return { rule_version: 'leader-display-v1', topics };
}
export function candidateSlots(candidates: readonly RoleCandidate[], display: LeaderDisplay | null) {
  return Array.from({ length: 3 }, (_, index) => {
    const candidate = candidates[index] ?? null;
    const topic = display?.topics.find(topic => topic.sector_id === candidate?.sector_id) ?? null;
    return { candidate, topic, display: topic?.members.find(member => member.security_id === candidate?.security_id) ?? null,
      tied: candidate !== null && candidates.some((other, otherIndex) => otherIndex !== index
        && other.rank === candidate.rank && other.sector_id === candidate.sector_id) };
  });
}
