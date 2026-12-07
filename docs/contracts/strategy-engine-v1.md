# Strategy Engine And Canonical Inputs v1

Status: the canonical assembler, factor materialization, pool evaluator and
29 non-structural rules are implemented. ST15/ST16 are independently owned in
`structural.py`; the engine integration below is wired, with combined acceptance
pending that module's delivery. Mathematical authority is `strategy-rules-v1.md`;
no external provider is enabled.

## Public Signatures

```python
from dragon_radar.strategies.inputs import StrategyInputs, assemble_inputs
from dragon_radar.strategies.engine import evaluate, evaluate_pool

assemble_inputs(inputs: StrategyInputs) -> PreparedInputs
evaluate(strategy_id: str, inputs: StrategyInputs,
         parameters: Mapping[str, object] | None = None) -> StrategyResult
evaluate_pool(strategy_id: str, inputs: tuple[StrategyInputs, ...],
              parameters: Mapping[str, object] | None = None
              ) -> tuple[StrategyResult, ...]

from dragon_radar.strategies.engine import factor_values, factor_snapshot
factor_values(inputs: StrategyInputs) -> Mapping[str, Decimal | None]
factor_snapshot(inputs: StrategyInputs) -> FactorSnapshot
```

The factor mapping is immutable and contains exactly the existing condition
whitelist: close, turnover, amount, volume_ratio, momentum20, rsi14, pe_ttm,
pb, net_flow, roe, drawdown60. It uses the same PIT/grant/calendar selection as
builtins. Missing or unauthorized observations remain None.
`FactorSnapshot` is a frozen JSON contract with `identity`, `security_id`,
`observations: tuple[FactorObservation, ...]`; each observation has `factor`,
`value: Decimal | None`, `provenance: tuple[InputProvenance, ...]` and
`missing_reason: str | None`. Persist this alongside custom condition results.
Custom evaluation uses existing `evaluate_conditions`; do not widen builtin
`StrategyResult.strategy_id`, which remains ST01 through ST31.

`InputBundle` is an alias for `StrategyInputs`, not a second representation.
There is no arbitrary-facts HTTP request contract. Task4 requests identify
publication, definition revision, pool and authorized archived auxiliary dataset
IDs. Its adapter reads the existing publication-bound price history and these
immutable datasets, constructs the bundle, freezes `model_dump(mode="json")`,
and the worker restores using strict `InputBundle.model_validate_json(...)`.
Repository authentication of those references is mandatory; this pure engine
cannot prove that a caller's claimed publication exists.

`evaluate` is a pure worker operation, never a GET operation. It accepts the
canonical bundle, not a repository/session/provider. `evaluate_pool` is required
for ST26/ST30 scores and ST30 TopN selection. A single-security ST26/ST30
evaluation has no score; missing pool evaluation is reported explicitly.
All other scores are null. Parameters are validated with the existing catalog.

## Persistence Boundary

Persist `StrategyInputs.model_dump_json()` as the canonical versioned input
document; restore using `StrategyInputs.model_validate_json()`. Do not reconstruct
historical runs from current provider tables or unchecked `model_construct`.
The repository must store the complete bundle and frozen parameter defaults plus
overrides, not just candle foreign keys. Bundle version is `strategy-inputs-v1`.

Each bundle has:

- `identity: RunIdentity`, unchanged from Task2.
- `clock: datetime`, explicit operation-time authorization clock, >= cutoff.
- `calendar: CalendarInput`, version, exchange, timezone, timeframe, target
  trade_date, ordered exact candle `end_times` and independent `auction_times`.
- `grants: tuple[SourcePermission, ...]`, explicit source, grant ID, permitted
  fact kinds, validity/revocation intervals and approved/storage/compute flags.
- `datasets: tuple[DatasetManifest, ...]`, mandatory immutable archive bindings
  with dataset ID, kind, publication/market/topic IDs, source/version/available_at
  and completeness. Each selected fact must match an authorized complete
  manifest. An empty but complete event dataset means no matching events;
  an absent/incomplete dataset is unavailable. New auxiliary ingestion stores
  these versioned archives, not mutable current-fact substitutions.
- `pool_security_ids: tuple[str, ...]`, complete declared pool, never inferred.
- `security_id: str`,
  `security_states: tuple[SecurityState | SecurityDirectoryFact, ...]`.
- `candles`, `financial_facts`, `financial_periods`, `valuations`, `flows`,
  `events`, `roles`, `topics`, `auctions`, `emotions`: immutable tuples.

Auxiliary facts carry source/version/available_at. `FinancialPeriod` explicitly
identifies fiscal year, period end, type, basis/currency and completeness;
quarterly facts cannot masquerade as annual reports. `ValuationFact` binds
PE/PB and profit to one as-of date/basis/currency. `FlowFact` records real
net flow with its own interval and grant. `TopicFact` binds excess-window,
strength percentile and all publication/snapshot IDs. `AuctionFact` binds
09:25 end, shares, raw price and effective previous close. `EmotionFact`
binds materialized record ID, all publication/snapshot IDs, session, explicit
whole-market eligible denominator and up/down/failed counts.

Bundle identity, calendar, clock, pool and grants must agree across a pool run.
Missing pool members make scores unavailable; extra or duplicate members and
mixed identities are invalid requests. Security classification comes only from
visible directory states, never code prefixes. No inferred calendar sessions,
source permissions, financial periods, auction volumes or market denominators.

Calendar agreement means identical version, timezone, timeframe, target session,
candle endpoints and auction endpoints. Exchange labels can differ for a combined
Shanghai/Shenzhen pool; each security's directory exchange must match its own
calendar. Results are returned in ascending security ID order. Consumers can use
the catalog's declared evidence sort fields for display without recalculating.

`security_states` accepts existing `SecurityState` records and the additive
`SecurityDirectoryFact` contract (`schema_version="strategy-security-v1"`).
The latter extends explicit board categories to `star`, `chinext`, `beijing`
and `other`, without modifying the shared directory/role model. None means
unknown, not a non-main board. Existing canonical bundles remain valid.

Annual metric identifiers are `net_profit`, `revenue`, `operating_cf` and `roe`.
Select the latest visible complete annual period by `period_end`; ties across
incompatible bases are unavailable. Annual comparisons require exactly the
previous fiscal year, same accounting basis and currency. Financial issuer IDs
in this contract identify the bundle's security; upstream adapters must provide
that explicit association, not infer it from a ticker prefix.

ST26 ranks all fully covered, explicitly classified main-board members, including
members missing its price/drawdown/turnover signal thresholds; those thresholds
determine hit/miss, not the percentile denominator. ST30 ranks members with
positive profit and PE. Known ineligible members return not_applicable before
requesting irrelevant ranking dimensions. Unknown eligibility or a missing
required dimension in an eligible member invalidates all pool scores. At least
two eligible members are required. Four equal weights remain fixed at .25;
ST30 retains every score tied at the TopN boundary.

## PIT And Errors

Future facts are ignored before selection. Revisions are selected only at the
frozen cutoff; identical-time conflicting facts are unavailable, not arbitrarily
resolved. ST23 requires the original actual release and the latest expectation
strictly before it; corrections never rewrite the first-release surprise.
Selected revision identifiers are emitted as evidence.

Authorization is checked at both cutoff and explicit operation clock. The
downstream worker must refresh grants before publication and persist the
authorization decision. A frozen grant alone does not prove present permission.
Revocation or missing permission fails closed. Original role evidence remains
immutable and in original order, with degradation reasons retained.

Malformed contracts raise validation errors. Missing/ambiguous/unlicensed
required observations return `input_unavailable`; unsupported known security
scope returns `not_applicable`. Complete structural data without a confirmed
signal returns `miss`. Coverage counts required observations actually checked,
not hit percentage. Missing requirements are collected without condition
short-circuiting. All arithmetic uses the isolated Decimal34 half-even context.

All rules except ST28 require the latest completed candle to belong to the
explicit target session. The custom-factor snapshot has the same requirement.
ST28 can run after the completed 09:25 auction but before the current daily
candle is available, using its three prior closing-limit observations and five
prior same-stage auction observations. A target session after cutoff is invalid.

ST15 structural evidence includes folded candles, fractals, confirmed strokes,
confirmed segments, separate unconfirmed tail, fixed-boundary centers and
confirmed symmetric buy/sell points. ST16 retains every valid interpretation,
targets and invalidation level, sorted by confirmation time then start index.
Only signals confirmed on the last available candle hit.

## Structural Integration

The separately owned implementation exports:

```python
evaluate_structural(
    strategy_id: str,
    candles: tuple[Candle, ...],
    params: Mapping[str, int | Decimal],
) -> tuple[Literal["hit", "miss"], tuple[Evidence, ...]]
```

The engine passes PIT-selected, authorized, calendar-validated raw candles and
fully validated catalog parameters. The structural module applies adjusted OHLC,
isolates Decimal34 arithmetic, and retains deterministic detailed evidence.
The engine owns coverage and final `StrategyResult`. Complete but insufficient
structure is miss; it must not invent an input requirement or an unimplemented
status. Its files are `src/dragon_radar/strategies/structural.py` and
`tests/test_strategy_structural.py`; no other rule-group file is delegated.

## Verification And Limits

The non-structural suite covers every rule's default positive and complete
negative path, missing calendar/source guards, future invariance and isolated
Decimal context; targeted cases cover financial revisions, exact thresholds,
raw limits, source grants, original role evidence, scope, incomplete pools and
boundary ties. Evidence logs are `engine-*.log` under the parent-provided
`DragonRadar-PRD21-Evidence-20261125` directory.

This layer does not authenticate a claimed publication or external dataset,
refresh a source's real-world grant, contact providers, run a repository query,
or compute inside GET. Those responsibilities remain with the downstream
repository and bounded worker. Tests use explicit synthetic calendars; they
do not claim verification of an exchange calendar feed or live provider data.
