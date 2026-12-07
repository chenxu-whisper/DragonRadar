export type Density = 'hidden' | 'compact' | 'standard' | 'detailed';
export type Asset = 'stock' | 'etf';
export type Period = 'all' | 'day' | 'minute';
export type RunStatus = 'pending' | 'running' | 'succeeded' | 'failed';
export interface ArchiveQuality { quality_flags?: string[]; as_of?: string | null }
export type StrategyList = Strategy[] & ArchiveQuality;
export interface Selection {
  snapshot: string; date: string; strategy: string; run: string;
  page: number; density: Density; q: string;
}
export interface Strategy {
  strategy_id: string; name: string; strategy_type: 'builtin' | 'custom' | 'ai_generated';
  revision: number; visibility: 'public' | 'private'; enabled: boolean;
  asset_type: Asset; period: Period;
  run: { run_id: string; status: RunStatus; hit_count: number | null;
    duration_ms: number | null; finished_at: string | null } | null;
}
export interface ResultRow {
  security_id: string; code: string | null; name: string | null; score: string | null;
  score_status?: string; close?: string | null; change_pct: string | null;
  amount: string | null; volume_ratio: string | null; rsi14: string | null;
  momentum_60d: string | null; continuity_boards: number | null;
  signal_tags: string[]; concept_tags: string[]; industry: string | null;
  factors?: Factor[];
  unavailable_reasons?: Record<string, string>;
}
export interface Results extends ArchiveQuality {
  strategy_id: string; strategy_revision: number; run_id: string; publication_id: string;
  status: RunStatus; page: number; size: number; total: number | null;
  results: ResultRow[] | null; duration_ms?: number | null; failure_reason?: string | null;
  market_snapshot_id?: string; topic_snapshot_id?: string; config_hash?: string; compute_version?: string;
  coverage?: { expected: number; valid: number; excluded: number; missing: number };
}
export interface Factor { factor: string; value: string | null; unit: string; status: string; reason?: string | null }
export interface FactorDetail extends ArchiveQuality {
  run_id: string; strategy_id: string; strategy_revision: number; security_id: string;
  code: string; factors: Factor[]; role_evidence: Record<string, unknown> | null;
  score: string | null; score_status: string;
  display?: unknown;
}
export interface Condition { factor: string; operator: string; value: string; unit: string }
export interface Config {
  strategy_id: string; revision: number; enabled: boolean; params_json: Record<string, unknown>;
  factor_conditions_json?: unknown[]; config_hash?: string;
}
