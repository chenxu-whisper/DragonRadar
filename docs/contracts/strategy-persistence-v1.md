# Strategy Persistence v1

Task4 integration contract. Implementation and verification status are recorded
separately; this document is not a claim that PostgreSQL tests have passed.

## Stable Integration API

`StrategyRepository(database, *, clock=None, owner_repository=None,
market_repository=None)` and `StrategyService(repository)`:

```python
service.list_strategies(*, owner=None, publication_id=None) -> dict
service.get_config(strategy_id, *, revision, owner=None) -> dict
service.update_config(strategy_id, *, owner, expected_revision, config, key) -> dict
service.create_custom(*, owner, name, conditions, key) -> dict
service.create_from_ai(*, owner, ai_service, task_id, reviewed_revision,
                       human_confirmed, key) -> dict
service.enqueue(strategy_id, *, owner, revision, archive_id, key,
                published=False) -> dict
service.enqueue_batch(*, owner, selections, archive_id, key,
                      published=False) -> dict
service.get_results(strategy_id, *, run_id, publication_id, owner=None,
                    page=1, page_size=50, q=None) -> dict
service.factor_detail(*, run_id, publication_id, security_id, owner=None) -> dict
service.resolve_security(*, code, run_id, publication_id, owner=None) -> str
service.resolve_archive(*, snapshot_id, date) -> str
service.enqueue_snapshot(strategy_id, *, owner, revision, snapshot_id, date,
                         key, published=False) -> dict
service.enqueue_batch_snapshot(*, owner, selections, snapshot_id, date,
                               key, published=False) -> dict
```

HTTP POST 31/32 should use the `*_snapshot` methods: their idempotency payload
binds the original snapshot/date request, and replay reauthorizes the previously
selected archive without silently resolving a later archive. Explicit-archive
enqueue methods remain for callers that already carry an archive identity.
`canonical_id("builtin_05") == "ST05"` and `public_id("ST05") == "builtin_05"`.
Methods accept the PRD builtin IDs but return canonical IDs. Parent maps response
IDs and owns `snapshot_envelope` / `{data}` HTTP wrapping.

`owner` is the existing nonserializable `OwnerContext`, never an owner-ID string.
`owner=None` always means public. Public definition reads expose builtins only.
`selections` is an explicit sequence of `{strategy_id, revision}` objects,
not "whatever is latest when the worker runs".
`config` is `{enabled: bool, parameters: {...}}` for builtins, or
`{enabled: bool, conditions: {combinator:"AND", conditions:[...]}}` for custom.
Both also freeze `asset_type: stock|etf` and `period: day|minute`; initial defaults
are stock/day. Updates preserve scope when these fields are omitted. Parameters
are expanded server-side, and builtin scope must belong to the catalog.
Custom creation also accepts optional `asset_type` and `period`, and is always
private/disabled. `create_from_ai` calls
`strategies.ai.confirmed_strategy_definition` on the same transaction before
creation and before replay. Only verified helper values are used, with no
client override. It freezes `{task_id, revision}` in definition `origin` and
creates `kind=ai_generated`, private, disabled, day-period configuration.

Returns are plain JSON-compatible dicts; Decimal values are exact strings.
Configuration rows expose `strategy_id, revision, kind, name, enabled, config,
config_hash, rule_version, compute_version`. Enqueue returns
`{run_id, strategy_id, revision, state:"pending"}`; replay returns current state.
Batch returns `{batch_id, runs:[...]}`. Results expose `run_id, strategy_id,
revision, publication_id, state, failure_reason, results, total, page, page_size,
identity`. `results` and `total` are null until success. Only hit rows appear
in result pages; archived factor detail also retains miss/unavailable outcomes.
Rows include archived `code/name/close/change_pct/amount/turnover/factor_snapshot`.
`change_pct` is percentage points; `turnover` is a fraction. Missing values are
null. `q` is a literal code/name substring filter applied before count/pagination;
wildcard characters do not become SQL wildcards. Coverage retains the full
selected pool with explicit hit/miss/unavailable/not-applicable counts.
List returns `{items:[definition with latest_run or null], total}`, builtin
catalog order before custom. `latest_run` includes `finished_at`, measured
`duration_ms` and actual `hit_count` (null unless succeeded), not estimates.

Exceptions: existing storage `NotFound` (unknown/inaccessible object),
`Forbidden` (command authorization/source), `Conflict` (revision/idempotency),
`ValueError` (invalid input), and `StrategyQuotaExceeded` (bounded queue).
Parent owns HTTP error mapping, CSRF/Origin gate and all route registration.

## Operator And Worker API

```python
repository.seed_builtins() -> int
repository.ingest_inputs(bundles, *, key) -> str  # archive_id
repository.claim(*, worker_id, lease_seconds=60) -> dict | None
repository.load_claim(run_id, lease_token) -> tuple[dict, tuple[StrategyInputs, ...]]
repository.complete(run_id, lease_token, results) -> bool
repository.fail(run_id, lease_token, reason) -> bool
StrategyWorker(repository, *, worker_id, lease_seconds=60).run_once() -> dict | None
```

Operator ingestion is explicit local input, not an upstream downloader or HTTP
permission shortcut. Every source manifest/fact must bind to the selected
published publication and its market/topic snapshots. All source permissions
are reconstructed from registered storage grants; asserted bundle booleans do
not authorize use. Grant IDs must equal registered `SourceGrant.reference`.
There is no independent compute right in existing `SourceGrant`; deterministic
local computation requires both storage and display rights, never AI rights.
Current and archived rights are checked at ingestion, enqueue, load, completion
and reads; public use additionally requires sharing. No GET writes.

Publication source dependencies not named in a bundle are also authenticated
and frozen. Active withdrawals and permanently withdrawn publication archives
fail closed, independently of asserted approval booleans. Security code lookup
uses the exact cutoff-visible archived catalog; unknown/ambiguous codes raise
ValueError. Mixed exchanges are allowed with the same versioned calendar
endpoints; unknown security membership remains in the coverage denominator.

One archive freezes a full pool/calendar/cutoff. The revision's asset/period
selects a pool from that archive, retaining unknown membership as unavailable.
Minute archives retain completed candle source/version/batch/end-times and the
same explicit minute calendar; these remain reachable from run.archive_id
and cannot be replaced by daily data.

`strategy import --file <JSON> --key <key>`, `strategy seed`, and
`strategy worker --worker-id <id> --max-jobs <n>` are module CLI commands.
Parent registers `register_commands(subparsers)` and calls
`run_command(args, database)`; no shared CLI edits belong to Task4.
The JSON file is `{"bundles":[StrategyInputs JSON, ...]}`, limited to 16 MiB
through the existing private bounded-file reader. The repository additionally
limits pools to 5000, candles per security to 1000 and total encoded input to
64 MiB. Register actual source licenses and publish matching market/topic
snapshots first. No synthetic provider is registered by this module.
The operator `seed` command is explicit; application GET/startup never seeds.

Queue capacity is 64 active runs per owner, batches at most 31 distinct strategy
revisions. Run deadline is 15 minutes, each lease 1..300 seconds (default 60),
at most three claims. Evaluation runs in a terminable subprocess. Expired tokens
cannot load or publish; completion checks the token/deadline both before and
after result insertion. Failed/partial attempts publish no result rows.

## Tables And Migration Ownership

Three business tables: `strategy_definitions` (append-only revision rows),
`strategy_runs` (immutable identity/config, mutable lease/state),
`strategy_results` (one immutable outcome per run/security, exact revision FK).
Explicit helper tables: `strategy_input_archives` (immutable complete pool
bundles and source grants), `strategy_commands` (principal/key/payload binding,
including frozen batch membership). No silent additional business table.

`strategies.tables.metadata` is isolated. Parent imports `TABLES` and calls
`register_tables(shared_metadata)` explicitly. Strategy table import does not
mutate shared metadata. Parent creates those exact five tables in `TABLES` order,
then executes each SQL statement in `POSTGRES_DDL`. Production downgrade is
rejected; rollback retains the existing backup/restore-only contract.
`POSTGRES_DROP_DDL` is a disposable-test helper, not a supported rollback.
Trigger definitions are supplied by Task4; migrations, release manifest and
schema generation are owned exclusively by parent.
Migration allocation is `0020_strategies` after `0019_monitoring_flow`.
All five tables reject TRUNCATE. Definitions, archives, commands and results
reject UPDATE/DELETE; run identity/config is immutable and terminal runs cannot
change. Deferred triggers require exactly expected_count results on success,
and zero result rows for every other state. Composite result FK binds exact
run/strategy/revision. Existing publication/source tables are referenced through
validated repository reads rather than copied into this isolated metadata.

## Verification Status

The first authorized standalone PostgreSQL pass completed 12 tests
(`strategy-pg-expanded.log`). Parent integration subsequently passed 146 tests
(`strategy-migrations-pg-green.log`), including all 23 expanded strategy
PostgreSQL cases, fresh/legacy-shaped migration checks, supported baseline
upgrades and AI strategy lifecycle tests.
PG tests use `database_url` disposable schemas and fresh standalone table
fixtures; they do not call parent migrations and then recreate duplicate triggers.
Fresh/upgrade migration-chain validation remains parent-owned. This is
working-tree evidence, not an audited release or completed overall acceptance.
No commit, stage, push or main-worktree writes.
