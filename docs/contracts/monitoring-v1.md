# Monitoring v1 Integration Contract

Status: implemented independent Task 8 package; parent integration pending.
No provider is enabled by default. Missing grants, adapters, calendars or
archived inputs fail closed. Test fixtures are not production data.

## Parent Registration

- `dragon_radar.monitoring.tables.register_tables(metadata) -> tuple[Table, ...]`
  explicitly copies the isolated monitoring tables into parent metadata.
  Importing the package does not mutate shared metadata.
- Parent owns migrations and schema manifest updates. Tables:
  `monitoring_batches`, `monitoring_records`, `monitoring_views`,
  `monitoring_commands`, `monitoring_schedules`.
- `MonitoringRepository(database, market_repository=None, *, clock=None,
  require_public_sharing=True, owner_repository=None, content_authorizer=None)`
  uses `database.engine`
  and existing `Repository._source` for operation-time source grants.
- `install_monitoring_routes(app, *, repository=None, owner=False)` installs
  read-only routes. Owner mode requires the existing owner middleware and
  transaction-time `OwnerContext.authorize`. Public mode always requires
  source sharing, regardless of repository construction.
- `MonitoringWorker(repository, adapters, *, worker_id, trading_schedule=None)`
  performs one bounded `run_once()`; parent owns process lifecycle.
- `MonitoringScheduler(repository).configure(*, source_id, kind, enabled=True)`
  explicitly enables one schedule. Repeating configuration does not reset its
  due time, failure count or lease. `claim(worker_id) -> Lease | None`,
  `complete(lease, batch) -> str`, `fail(lease, reason) -> datetime`, and
  `defer(lease, until)` implement the durable transitions.
- `TradingSchedule(windows=tuple[(aware_start, aware_end), ...])` requires
  sorted, nonoverlapping half-open windows. No default calendar is provided.
- `scan_events(observation: EventObservation, rules: EventRules, *,
  cutoff: datetime) -> EventScan` is the worker-side pure rule evaluator.
  Its `events` and `unavailable_reasons` are frozen tuples. Adapters must
  preserve unavailable reasons when constructing an incomplete event batch.

Register fixed routes before any conflicting dynamic `/api/news/{...}` paths.
The parent must add all four paths below to its public allowlist/Caddy rules
and mount owner routes behind the existing owner boundary middleware.
There are no HTTP ingest endpoints or automatic provider/scheduler startup.

`tables.TABLES` and `tables.metadata` contain only these five new tables.
The source identity is checked through the existing locked `source_grants`
repository; no shared table definition or migration is changed by this package.
Financial `numeric_value` is `Numeric(56, 18)`; JSON/JSONB keeps exact decimal
strings. `stream_revision` is monotonically allocated under the existing
source advisory lock, with a database uniqueness constraint. Other constraints
bind view/record/command rows to immutable archives, reject invalid clocks and
negative revisions, and fence schedules by source/kind primary key.

## Input And Archive Identity

`MonitoringBatch` binds source/version, grant, provenance, immutable batch ID,
kind, UTC cutoff, explicit completeness and optional owner. Rows have source
record identity, positive revision, event/published time, fetched time and
first-available time. All times are aware and normalize to UTC.
Every row must be available by cutoff; cutoff cannot exceed ingestion time.
No float or nonfinite financial input is accepted; JSON decimals are strings.
Same source/kind/key and payload replays; changed payload conflicts. Revisions
are immutable and source-separated. Backdated receipt cannot become visible
before the local archive's ingestion time.

Overseas series are `DJI`, `IXIC`, `SPX`, `N225`, `KOSPI`, each with its own
local date, IANA timezone, currency, price basis, market status and timestamped
sparkline. Batches contain all five series; unavailable values carry a reason.
Popularity snapshots are one explicitly named provider ranking, ranks 1..50,
unique subjects/ranks, with coverage stated rather than fabricated missing rows.
Flash publishers are `cls` and `jin10`; original text requires an explicit
content-license reference in addition to storage/display/sharing grants.
The repository also requires a live injected authorization callback:
`content_authorizer(connection, *, source_id, publisher, reference, now,
storage, public) -> bool`. Only literal `True` authorizes original text.
No callback means original content is denied, including on idempotent replay.
The callback must consult the approved, revocable license record under the
same transaction; a license string supplied by an adapter is not authorization.
No cross-source popularity summation or flash deduplication is performed.
Within a source, flash identity includes publisher, article ID and revision.

## Read Contract

Paths: `/api/market/overseas-index`, `/api/news/popularity`,
`/api/news/flash`, `/api/market/unusual-events`.
Required `source_id`, `as_of`; optional `batch_id` pins pagination.
`page` starts at 1; `page_size` is 1..50. Event filters are
`security_id`, `sector_id`, `scope`, `event_type`, `direction`.
Popularity additionally requires `ranking_id`; flash requires `publisher`.
Responses include archive ID, cutoff, ingestion time, completeness, source,
page metadata, archived items and event statistics.
No archive returns `data:null`, `quality_flags:["input_unavailable"]`.
Unauthorized explicit sources return 403, never an unauthorized fallback.
GET never fetches a provider, evaluates a rule or calculates statistics.
Historical reads select only archives whose cutoff AND ingestion time are
at/before `as_of`; future `as_of` is rejected. Revisions are selected before
materialization. Page traversal should pin the returned batch ID.
The returned `batch_id` is the immutable archive hash, distinct from
`source_batch_id`. Readers pass the hash back as `batch_id`.

Flash views cover the trailing 24 hours by publication time; events cover
the cutoff's UTC calendar day. All raw revisions and earlier materializations
remain archived. Window filtering follows latest-eligible-revision selection,
so revisions cannot resurrect superseded facts. Popularity/overseas views use
only the explicit batch members, never stale members from preceding batches.
Views are limited to 10,000 records and 32 MiB materialized JSON. Oversized
ingestions roll back atomically instead of truncating the denominator.

Do not interpret `complete` as a realtime-online badge. The response exposes
cutoff/ingestion time and each observation's published/fetched/available times.
Clients evaluate freshness from those timestamps and the documented intervals;
closed/holiday market status is not a provider outage. No freshness is invented
by a running timer, and GET does not compute current market data.

Four event counters (`total`, `buy`, `sell`, `seal_break`) use exactly the same
cutoff, revisions and filters as the full unpaginated event set. Filter views
are materialized at ingestion. Events are observations/calculations only;
they are not official regulator facts and never enter regulator fact tables.
Supported versioned rules use explicit rapid-rise/fall price baselines,
volume ratios, seal transitions and licensed signed large-order amounts.
Missing prerequisites emit no invented events.
Rules use inclusive thresholds, an explicit baseline window, and a private
96-digit Decimal context. Price threshold decisions use exact cross-products;
rounding the displayed ratio to 18 places cannot promote a subthreshold event.
Seal/break requires both explicit boolean states, volume requires a supplied
ratio, and large-order values require the rule's declared currency.

## Authorization And Scheduling

Both embedded and current grants are checked at ingest/read, including
idempotent replay. Public reads require both grants' sharing permission.
Private batches require the matching transaction-authorized owner.
Ingesting a retrospective archive does not rewrite historical knowledge.

Schedules are unique by source/kind, explicitly configured, durable, leased,
and token-fenced. News interval is 30 seconds; overseas is 300 seconds.
Event scans require injected trading windows, including holidays and breaks.
Failures use capped exponential backoff; an expired worker cannot publish.
Adapters implement `fetch(*, source_id, kind, cutoff, deadline) ->
MonitoringBatch`, must honor their deadline and must not fabricate inputs.
The requested cutoff is the lease deadline (an upper collection horizon);
the returned batch uses its actual completed cutoff, no later than local
ingestion time. The 20-second lease is checked both before and after archive
materialization in the committing transaction. Deadline enforcement inside a
network adapter is its responsibility; late results cannot publish.
Missing adapter/calendar is a recorded unavailable result, not a network probe.

## Operator Process

`dragon-radar monitoring import <batch.json> --key <idempotency-key>` validates
and imports an explicitly licensed local archive. `monitoring schedule
--source-id <source> --kind <overseas|popularity|flash|events>` enables a durable
schedule; adding `--disable` pauses it without deleting its state.

`dragon-radar monitoring worker --config <worker.json> --max-runs 10000
--poll-seconds 1` runs a bounded process that can be restarted by a supervisor.
The default is one iteration. Polling is 1–60 seconds; the persisted per-stream
due time, lease and backoff determine actual collection. Starting a worker
does not enable schedules or migrate storage. CLI output is JSON with outcome
counts; provider failures remain recorded by the scheduler.

The config shape is `{"adapters":[{"source_id":"licensed","kind":"flash",
"path":"archives/flash.json"}]}` with optional `trading_schedule.windows`
containing explicit UTC start/end pairs. Paths are relative to the config
directory. Only the built-in bounded local JSON adapter is accepted; there
is no module-name import, inferred URL, automatic vendor access or default
synthetic provider. A separately authorized upstream collector may atomically
replace its current archive file. The adapter preserves all source identity,
cutoff, grant and availability fields, and checks its deadline before and
after reading. Repository ingestion still rechecks current grants.

Configuration, archives and their containing directory must have private
permissions. On Windows use the existing `Initialize-PrivateDirectory` and
`Set-PrivateFileAcl` helpers; on POSIX use directory mode 0700 and file mode
0600. Input size is capped at 16 MiB; duplicate JSON keys, unsafe paths, links,
unexpected provider fields and duplicate source/kind bindings are rejected.
Validation failures emit fixed error codes without file content or credentials.
The CLI supplies no full-text license resolver: licensed original news content
still requires an explicitly integrated live resolver before ingestion.

## Verification Evidence

Test files are `tests/test_monitoring_models.py`, `test_monitoring_events.py`,
`test_monitoring_repository.py`, `test_monitoring_worker.py`,
`test_monitoring_routes.py`, and `test_monitoring_postgres.py`.
PostgreSQL tests use the existing `database_url` disposable-schema fixture,
create only monitoring tables plus the prerequisite source-grant table, and
use the real source repository and PostgreSQL locks.

Verified on the parent-provided PostgreSQL 17 instance: JSONB/table creation,
exact Numeric persistence, current grant revocation, concurrent idempotency,
conflicting concurrent payloads, single-winner lease claims, lease replacement,
bounded backoff, rollback, PIT revisions, full-denominator statistics and
pinned pagination. No container creation or daily database access.

Evidence is captured in `DragonRadar-PRD21-Evidence-20261125/monitoring-*.log`
alongside `monitoring-coverage.json`.
Final scoped run: **68 passed**, including **18 PostgreSQL cases**, **90%**
combined statement/branch coverage; Ruff passed. The run reported two existing
third-party deprecations from Starlette/httpx/AnyIO, no failed or skipped tests.
See `monitoring-final-tests.log` and `monitoring-lint-verified.log`.
Remaining parent work: shared metadata registration, migration/head/manifest,
application mounts, gateway/Caddy allowlists, deployed owner-session and
public-bundle checks, process supervisor and independently measured performance.
Real licensed provider adapters, live full-text license resolution and approved
trading calendars must be supplied before production collection is enabled.
This package does not establish vendor licensing or end-to-end deployment
acceptance. An independent parent review remains required.
