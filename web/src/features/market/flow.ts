import { decimalForChart } from '../realtime/client';
import type { SectorFlowPoint, SectorFlowSelection } from '../realtime/types';
import { beijingDate } from '../monitoring/context';

export interface FlowSemantics {
  basis?: 'unknown' | 'cumulative' | 'interval';
  amount?: string | null;
  currency?: string | null;
  interval_start_at?: string | null;
  source_sequence?: number | null;
  session_id?: string | null;
  counter_id?: string | null;
  continuity?: 'unknown' | 'contiguous' | 'gap' | 'reset';
  raw_unavailable_reason?: string | null;
  interval_basis?: 'interval';
  interval_net_inflow?: string | null;
  interval_unavailable_reason?: string | null;
}
export type FlowPoint = SectorFlowPoint & FlowSemantics;
export type FlowMode = 'raw' | 'interval';
export function publicationRealtimeSelection(
  publication: { snapshot?: string; asOf?: string },
  pins: { sourceId?: string; flowBatchId?: string; asOf?: string },
) {
  if (!publication.snapshot) return { valid: true, asOf: pins.asOf, flowEnabled: true };
  const cutoff = publication.asOf ? Date.parse(publication.asOf) : NaN;
  const asOf = pins.asOf || publication.asOf;
  const selected = asOf ? Date.parse(asOf) : NaN;
  const valid = Number.isFinite(cutoff) && Number.isFinite(selected) && selected <= cutoff;
  return { valid, asOf, flowEnabled: valid && Boolean(pins.sourceId && pins.flowBatchId) };
}
export function flowReadSelection(
  date: string, sectorId: string | undefined,
  publication: { snapshot?: string; asOf?: string },
  pins: { sourceId?: string; flowBatchId?: string; asOf?: string },
  live: boolean, now = new Date(),
): SectorFlowSelection | null {
  if (!sectorId || !pins.sourceId) return null;
  if (live) return date === beijingDate(now) ? { date, sectorId, sourceId: pins.sourceId } : null;
  const bound = publicationRealtimeSelection(publication, pins);
  if (!bound.valid || !pins.flowBatchId) return null;
  return { date, sectorId, sourceId: pins.sourceId, batchId: pins.flowBatchId, asOf: bound.asOf };
}
export interface FlowChartGroup {
  key: string; source: string; version: string; batch: string; currency: string; unit: string;
  basis: 'cumulative' | 'interval'; points: FlowPoint[]; values: (number | null)[]; min: number; max: number;
}
export function flowChartGroups(points: readonly FlowPoint[], mode: FlowMode): FlowChartGroup[] {
  const groups = new Map<string, FlowChartGroup>();
  for (const point of points) {
    if (!point.currency || !point.basis || point.basis === 'unknown') continue;
    const basis = mode === 'interval' ? 'interval' : point.basis;
    const key = JSON.stringify([point.source_id, point.source_version, point.batch_id, point.sector,
      point.currency, point.unit, basis, point.basis, point.session_id, point.counter_id]);
    let group = groups.get(key);
    if (!group) {
      group = { key, source: point.source_id, version: point.source_version, batch: point.batch_id,
        currency: point.currency, unit: point.unit, basis, points: [], values: [], min: 0, max: 0 };
      groups.set(key, group);
    }
    group.points.push(point);
  }
  for (const group of groups.values()) {
    group.points.sort((a, b) => Date.parse(a.event_at) - Date.parse(b.event_at));
    group.values = group.points.map(point => {
      const raw = mode === 'interval' ? point.interval_net_inflow : point.net_inflow;
      const reason = mode === 'interval' ? point.interval_unavailable_reason : point.unavailable_reason;
      return raw == null || reason ? null : decimalForChart(raw);
    });
    const valid = group.values.filter((value): value is number => value !== null);
    group.min = Math.min(0, ...valid);
    group.max = Math.max(0, ...valid);
  }
  return [...groups.values()];
}
