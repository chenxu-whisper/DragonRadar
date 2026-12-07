# Fund Flow v1

## Migration Handoff

Add to `realtime_sector_flow_points` only. Existing primary/foreign/unique
constraints and raw `net_inflow`, `unit`, `unavailable_reason` remain unchanged.
Source/version identity comes from the existing immutable parent batch.

| Column | PostgreSQL type | Null | Server default |
| --- | --- | --- | --- |
| currency | TEXT | yes | none |
| basis | TEXT | no | 'unknown' |
| interval_start_at | TIMESTAMPTZ | yes | none |
| source_sequence | BIGINT | yes | none |
| session_id | TEXT | yes | none |
| counter_id | TEXT | yes | none |
| continuity | TEXT | no | 'unknown' |
| interval_net_inflow | NUMERIC | yes | none |
| interval_unavailable_reason | TEXT | yes | 'basis_unknown' |

Add these named CHECK constraints (exact SQL):

```sql
CONSTRAINT realtime_sector_flow_basis
  CHECK (basis IN ('unknown', 'cumulative', 'interval')),
CONSTRAINT realtime_sector_flow_currency
  CHECK (currency IS NULL OR currency ~ '^[A-Z]{3}$'),
CONSTRAINT realtime_sector_flow_continuity
  CHECK (continuity IN ('unknown', 'contiguous', 'gap', 'reset')),
CONSTRAINT realtime_sector_flow_sequence
  CHECK (source_sequence IS NULL OR source_sequence >= 0),
CONSTRAINT realtime_sector_flow_interval_order
  CHECK (interval_start_at IS NULL OR interval_start_at < event_at),
CONSTRAINT realtime_sector_flow_identity
  CHECK ((session_id IS NULL OR session_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$')
     AND (counter_id IS NULL OR counter_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$')),
CONSTRAINT realtime_sector_flow_interval_availability
  CHECK ((interval_net_inflow IS NULL
          AND interval_unavailable_reason IS NOT NULL
          AND interval_unavailable_reason !~ '^[[:space:]]*$')
      OR (interval_net_inflow IS NOT NULL
          AND interval_unavailable_reason IS NULL
          AND interval_net_inflow > '-Infinity'::numeric
          AND interval_net_inflow < 'Infinity'::numeric
          AND net_inflow IS NOT NULL
          AND currency IS NOT NULL
          AND basis IN ('cumulative', 'interval')
          AND interval_start_at IS NOT NULL
          AND session_id IS NOT NULL
          AND continuity = 'contiguous'))
```

No backfill of financial values or inferred currency/basis. Old rows retain
unknown basis and unavailable intervals. No additional index or FK is needed:
v1 intentionally derives within one atomic batch, never across batches.
The parent owns the actual migration and registration edits.

## Ingestion

New optional point fields: `currency` (three uppercase letters), `basis`
(`unknown` default, `cumulative`, `interval`), `interval_start_at`,
`source_sequence` (nonnegative signed BIGINT), `session_id`, `counter_id`,
`continuity` (`unknown` default, `contiguous`, `gap`, `reset`).
`counter_id` identifies the provider's counter definition AND reset epoch;
adapters must change it on resets or counter-definition changes.
`source_sequence` is the sample ordinal for this sector/counter stream, not
an unrelated global feed-message index.

All amounts are finite Decimal, never float. Negative net values and negative
deltas are legitimate, not inferred resets. Raw values are never overwritten.
`unit` is the raw amount scale; currency is separate and never inferred.

Cumulative derivation is performed once during ingestion, sorted by sector and
event time, using the immediate prior point for that sector in this batch.
Both points must be valid cumulative values with identical currency, unit,
session_id and counter_id, with explicit sequential source_sequence values.
The current point must say `contiguous`, and its `interval_start_at` must equal
the previous event timestamp. Both timestamps must be in the same date and
same Asia/Shanghai morning (09:30-11:30) or afternoon (13:00-15:00) segment.
No first-point zero baseline, skipping missing observations, lunch bridging,
cross-batch carry, interpolation, resampling, or turnover-derived flow.

A native `interval` amount is retained as the interval result only with explicit
currency, session_id, contiguous status and a nonempty start/end interval
within one trading segment. It needs no cumulative predecessor.
Missing metadata retains the raw evidence but makes the interval unavailable.
An explicit gap/reset point cannot produce an interval, but its valid raw
cumulative counter may establish a baseline for the next contiguous point.

Old batch payload hashes are preserved: before hashing, omit only new point
fields equal to their legacy defaults. Never omit legacy fields/defaults.
Explicit unknown/null new fields therefore replay as the legacy payload;
nondefault metadata changes the hash and cannot mutate an existing batch.
Derived output fields are not accepted as ingestion fields or hashed.

## API

`GET /api/market/fund-flow-intraday` aliases
`GET /api/market/sector-flow/intraday` using the exact same handler.
Parameters remain `sector`, `date`, optional `as_of`, `source_id`, `batch_id`.
Explicit batch requires source. Authorization, cutoff, trading windows,
unknown-query rejection, empty/not-found behavior and latest-batch selection
remain the existing contracts. GET reads stored results without subtraction.

Each `data.points[]` preserves all old fields and adds:

```json
{
  "basis": "cumulative",
  "amount": 125.25,
  "currency": "CNY",
  "interval_start_at": "2026-10-09T01:30:00+00:00",
  "source_sequence": 2,
  "session_id": "2026-10-09.am",
  "counter_id": "main-net-v1.epoch1",
  "continuity": "contiguous",
  "raw_unavailable_reason": null,
  "interval_basis": "interval",
  "interval_net_inflow": -4.75,
  "interval_unavailable_reason": null
}
```

`amount` is an alias of raw `net_inflow` in `basis` and `unit`; it is NOT the
interval amount. The interval shares that unit and currency. JSON numbers use
the existing exact Decimal serializer. The envelope currency is set only when
every returned point has the same explicit currency. Raw completeness remains
unchanged for compatibility; interval availability is per point.

Interval reasons: `basis_unknown`, `raw_unavailable`, `currency_unknown`,
`session_unknown`, `continuity_unknown`, `stream_gap`, `counter_reset`,
`interval_start_unknown`, `session_boundary`, `counter_unknown`,
`sequence_unknown`, `first_point`, `previous_unavailable`, `identity_mismatch`,
`sequence_gap`, `timestamp_gap`. The raw provider reason is separately retained.

## Integration Verification

The dedicated PostgreSQL suite `tests/test_v21_fund_flow.py` passes 71 cases,
with no skips, using the WORK virtualenv. Its fixture adds missing columns and
checks only within the disposable schema from `tests/conftest.py`; after the
parent migration supplies them it performs no interim ALTERs.

Evidence: `task7-flow-red.log`, `task7-flow-integration-red.log`,
`task7-flow-verified.log` under the supplied EVID directory. Ruff check and
format check pass for all six Python files owned by this task.

The existing regression `test_ex07_sector_flow_preserves_source_value_unit_and_null_reason`
in `tests/test_reset_realtime.py:5468` asserts the old exact nine-field set.
It requires a parent-owned expectation update for the additive API contract;
it was not edited here. The partial existing regression run records 136 passes,
one exact-shape failure, 26 skips and 63 deselections, not a full PG regression.
Full migration and existing-suite PostgreSQL verification remain parent tasks.
