export type Kind = 'overseas' | 'popularity' | 'flash' | 'events';
export type Publisher = 'cls' | 'jin10';
export type Scope = 'stock' | 'sector' | 'market';
export type EventType = 'rapid_rise' | 'rapid_fall' | 'volume' | 'seal' | 'break' | 'large_order';
export type Direction = 'buy' | 'sell' | 'neutral';
export interface Filters {
  security_id?: string; sector_id?: string; scope?: Scope; event_type?: EventType; direction?: Direction;
}
export interface Query extends Filters {
  kind: Kind; source_id: string; as_of: string; batch_id?: string;
  page?: number; page_size?: number; ranking_id?: string; publisher?: Publisher;
}
interface Revision {
  record_id: string; revision: number; published_at: string; fetched_at: string; first_available_at: string;
  source_version: string; provenance: 'contemporaneous' | 'retrospective';
}
export const SERIES = ['DJI', 'IXIC', 'SPX', 'N225', 'KOSPI'] as const;
export interface Overseas extends Revision {
  record_type: 'overseas'; series: typeof SERIES[number]; local_date: string; timezone: string; currency: string;
  price_basis: 'price_index' | 'total_return_index';
  market_status: 'open' | 'closed' | 'holiday' | 'halted' | 'unavailable';
  price: string | null; previous_close: string | null; change_ratio: string | null;
  open: string | null; high: string | null; low: string | null;
  sparkline: { at: string; price: string }[]; unavailable_reason: string | null;
}
export interface Popularity extends Revision {
  record_type: 'popularity'; ranking_id: string; subject_id: string; rank: number;
  heat: string | null; heat_unit: string;
}
export interface Flash extends Revision {
  record_type: 'flash'; publisher: Publisher; title: string; url: string;
  content: string | null; content_license: string | null;
}
export interface UnusualEvent extends Revision {
  record_type: 'events'; scope: Scope; security_id: string | null; sector_id: string | null;
  event_type: EventType; direction: Direction; rule_version: string; value: string; threshold: string;
  unit: string; evidence_kind: 'calculated_observation';
}
export type Item = Overseas | Popularity | Flash | UnusualEvent;
export interface Archive {
  batch_id: string; source_batch_id: string; source_id: string; kind: Kind; cutoff: string; ingested_at: string;
  complete: boolean; unavailable_reason: string | null; page: number; page_size: number; total: number;
  stats: { total: number; buy: number; sell: number; seal_break: number } | null;
  items: Item[]; filters: { [K in keyof Filters]-?: Exclude<Filters[K], undefined> | null };
  publisher: Publisher | null; ranking_id: string | null;
}
export interface ArchiveResponse { data: Archive | null; quality_flags: string[] }
