# PRD v2.1 API Contract

Status: Task1 contract baseline, 2026-11-25. This document does not claim that
strategy sources, workers, algorithms, migrations, or UI have been implemented.
The approved integration design remains unchanged.

## Baseline And Evidence

- Exactly 58 explicit REQ IDs, including `ST01`.
- Exactly 41 product registry items: 37 HTTP operations and four browser Repo
  operations (`26` through `29`). This is not the complete app HTTP inventory.
- Preserve the method, path, and number of `01` through `38`; append only
  `39`, `40`, and `41`. PUT and GET of the same path are distinct operations.
- The PRD has eight page specifications, including the stock detail drawer and
  new strategy page. It does not imply eight independent top-level routes.
- Section 6.2 has 16 conceptual tables (13 original plus three strategy tables).
  The existing packaged baseline has 95 physical tables in
  `src/dragon_radar/storage/schema_contract.json`, at
  `src/dragon_radar/storage/database.py::SCHEMA_REVISION = 0018_research_contract`.
  `src/dragon_radar/migrations/release_manifest.json` is the migration inventory.
  Later migrations must extend the real schema, not replace it with 16 tables.
- `scripts/check_prd_contracts.py` checks the actual PRD, pins all 41 entries,
  rejects missing/duplicate REQs and entries, verifies example methods/paths,
  strictly parses JSON, and preserves coverage and financial arithmetic checks.
  Markdown identifier escapes and optional heading spaces are presentation only.
- `tests/test_reset_full_scope.py::REQ_REGISTRY["ST01"]` is `contract_only`,
  with `implementation_status = pending`. Its evidence is this document and
  `tests/test_prd_contracts.py`, not nonexistent strategy source files.

## Product Additions

Success JSON for every item below is in PRD section 7.3, numbered identically.
Items 01-29 retain their original product contract and arithmetic fixtures.

| ID | Method | Path | Success | Read/Write Boundary |
| --- | --- | --- | --- | --- |
| 30 | GET | `/api/strategies` | 200, definitions and run metadata | Public builtins only for guest |
| 31 | POST | `/api/strategies/{id}/run` | 202, `run_id` | Owner, asynchronous |
| 32 | POST | `/api/strategies/reload-all` | 202, `batch_id`, individual `run_id`s | Owner, asynchronous |
| 33 | GET | `/api/strategies/{id}/results` | 200, fixed run and stable page | Guest only for authorized published builtin results |
| 34 | GET | `/api/strategies/{id}/config` | 200, immutable revision | Guest only for public builtin definitions |
| 35 | PUT | `/api/strategies/{id}/config` | 200, new revision | Owner, expected revision required |
| 36 | POST | `/api/strategies/custom` | 201, private disabled definition | Owner, typed whitelist AND conditions |
| 37 | POST | `/api/strategies/ai-create` | 202, `task_id`, `kind=strategy_create` | Owner, draft only |
| 38 | GET | `/api/stock/{code}/factor-detail` | 200, archived run/security evidence | Same object authorization as 33 |
| 39 | GET | `/api/market/fund-flow-intraday` | 200, frozen flow batch | Authorized published input only |
| 40 | GET | `/api/market/overseas-index` | 200, frozen overseas batch | Authorized published input only |
| 41 | GET | `/api/limit-up/ladder-summary` | 200, exclusive board buckets | Same publication and pool as 05 |

## Immutable Identity And Execution

`snapshot_id` in read requests is the selected publication identity, not a
request to recompute the latest data. Daily strategy runs freeze
`publication_id + market_snapshot_id + topic_snapshot_id + strategy_revision +
config_hash + rule_version + compute_version`, complete configuration, universe,
calendar, adjustment basis, input authorization, and input cutoff.
Minute runs additionally freeze source, batch, window, and completed-minute
cutoff; they never overwrite a daily run or masquerade as daily results.

Definitions use `(strategy_id, revision)`. Edits append revisions. Existing runs
and published results never resolve configuration from the mutable latest head.
Results are unique by `(run_id, security_id)` and bind the exact definition
revision. A new run does not mutate an existing publication.

POST 31/32 returns quickly. Workers advance `pending -> running ->
succeeded/failed`, using bounded work, leases, and atomic result publication.
No partial result is marked succeeded. Retries, timeout, lease expiry, and
authorization withdrawal cannot double-publish. Same principal/key/input replay
returns the same identity; same key with a different input returns 409.
Batch requests freeze the explicit authorized enabled revision set and preserve
per-strategy outcomes. `enabled` changes also create revisions.

GET never scans, recomputes, schedules, or fetches upstream input. Item 30 exposes
run metadata and 33 exposes the requested run state. Pending/running responses
have `results:null`, not a zero-hit success; failed responses retain the run
identity and a safe failure reason. A completed zero-hit run uses `results:[]`
and `total:0`. Pages bind `run_id`, selected publication, stable order and
security-ID tie breaking. Unknown or mismatched run/publication identities fail
closed; they never fall back to the newest run.

Definition GET 34 is revision-addressed, not a market read-model envelope.
Strategy result reads and 41 carry the publication envelope. Realtime 39 has
its own envelope with `snapshot_id:null`; monitoring 40 returns the independent
archive envelope (`data`, `quality_flags`). Neither accepts a publication ID as
a substitute for its own source, cutoff and batch identity.
Financial values use Decimal/Numeric and precise string transport where shown.
Unavailable values remain null with a reason; unknown inputs never reduce the
coverage denominator. Condition-only strategies may have `score:null`; this is
not zero and not an implied win rate.

## Privacy And AI Confirmation

All strategy writes require the existing owner session, Origin and CSRF checks.
Public listeners reject POST/PUT. Guest GET filters at the object level, not
just the route level: only public builtin definitions and authorized published
builtin results are visible. Custom/AI definitions, draft natural language,
private runs, and their factor details remain owner-only. Caches cannot mix
owner and guest data. Inaccessible object reads return the same safe 404 as
unknown objects, without revealing private IDs, counts or configuration.

Install fixed `/custom`, `/reload-all`, and `/ai-create` routes before dynamic
`/{id}` routes. Resolve stock `code` through the security catalog; ambiguous
codes are 400, not guesses based on a prefix. Item 38 requires `run_id` and
security identity; optional `strategy_id` is not a substitute.

AI creation adds a separate `strategy_create` task kind. It shares task
polling/cancel/review (23-25), evidence validation, and human review mechanics,
but does not reuse the `topic_suggest` output schema. Content, verification
status, and review status remain separate. Item 37 creates no definition.

After a draft is validated and reviewed, explicit human confirmation calls 36
with `task_id`, `reviewed_revision`, `human_confirmed:true`, and an idempotency
key. The server verifies task ownership, kind, accepted current revision and
validation outcome, not merely the client's boolean. It creates an
`ai_generated`, private, disabled revision. No automatic enable or execution.
Rejected/cancelled/stale drafts cannot create configuration. Failure retains
the input for manual editing. Whitelist conditions allow typed AND predicates,
not executable Python, JavaScript, SQL or arbitrary expressions.

## New Market Reads

39 reuses the existing sector-flow batch identity and authorization boundary.
The query accepts only `sector,date,as_of,source_id,batch_id`; historical UI reads
must explicitly pin source and batch, with `as_of` no later than the selected
publication cutoff. There is no `snapshot_id` or `interval` resampling parameter.
The response has `data.status` and `data.points`; every point identifies
`sector,event_at,available_at,batch_id,source_id,source_version`, preserves raw
`net_inflow` and separately carries `interval_start_at,interval_net_inflow` and
its unavailable reason. Currency, unit, basis and continuity remain explicit.
Missing values are not zero. Cumulative differences require consecutive valid
same-source observations; do not bridge lunch breaks or gaps.

40 requires `source_id,as_of`, accepts a frozen `batch_id` archive hash and
`page,page_size`, and rejects `date,snapshot_id`. The historical UI supplies the
selected publication cutoff as `as_of`; both archive cutoff and ingestion must
already be visible. Its independent envelope has `data.items`, archive identity,
cutoff, ingestion, completeness and pagination. Each index uses
`series` (DJI/IXIC/SPX/N225/KOSPI), `local_date`, timezone, currency, price basis,
market state, `price`, OHLC, observation clocks, source version/provenance and
`sparkline:[{at,price}]`. Closed markets are not outages. Missing archives return
200 with null data and an unavailable flag; revoked grants return 403/F09.
Five-minute polling reads archives only; collectors are separate workers.

41 shares the ladder's publication, security pool and filters. Buckets are
1, 2, 3, 4 and 5-or-more boards, mutually exclusive and exhaustive. Their sum
equals the sealed-stock denominator; zero denominator produces null ratios.
Missing or unknown limit state affects coverage, never an invented bucket.
`data` is a `ladder-summary-v1` object with trade date, coverage, nullable
denominator, `observed_limit_up_count`, reason and five descending buckets.
Buckets contain `boards,at_least,count,security_ids,ratio`; only the 5-board
bucket has `at_least:true`. There is no `total`, label or boards_min/max field.

## Failure Examples

These are failure contracts, not claims about already implemented routes.
Responses contain no credentials, private payloads, or stack traces.

The canonical catalog is **section 7.5 of
[the PRD](../DragonRadar_开发需求PRD.md)**: 41 explicit item mappings (01-41)
reference 12 fenced, strict JSON error objects (F01-F12). Keeping the payloads
and mappings together lets `scripts/check_prd_contracts.py` validate the actual
examples, not just prose or inline snippets.

F01-F09 specify HTTP status and body separately: parameter errors, owner
authorization, inaccessible objects, idempotency and revision conflicts, task
quota, unavailable read dependencies, AI review confirmation, and forbidden
source access or comparison limits. Item-specific triggers in the mapping
include every strategy write's 400 case, required definition revision (34),
factor validation and executable-expression rejection (36), stale or unreviewed
AI drafts (36), and quota rejection (37).

F10-F12 are **non-HTTP Repo rejection examples** for 26-29: local storage/read
transaction failure, local `VERSION_CONFLICT`, and unverified commit readback.
They do not create HTTP routes or assign HTTP status codes. Reads must not
masquerade as empty lists on failure. Writes retain input, avoid partial
revisions and never overwrite a conflicting version. The existing
`workbench-api.md` rule remains: same key/different input is a local
`VERSION_CONFLICT`, not an HTTP idempotency response.

No-data current-selection reads may use the existing PRD `200 + data:null +
quality_flags:["no_data"]` policy. Explicit unknown historical identities are
404. Neither state is a successful empty strategy run or a recomputation signal.

The common envelope and all 29 original success payloads are pinned to parsed
JSON from baseline `0d3f67540345a30c8056b471a1549d29a5cbc6ae`. The checker uses
per-payload canonical SHA-256 fingerprints, allowing JSON formatting and object
key ordering changes but rejecting altered values, fields or array order.
Endpoint 08 retains `盘中封单明细（来源未授权）`. Success examples for 30-41 and
failure examples are additions, not replacements for those 30 original objects.

## Engineering Extension Ledger

The existing EX01-EX16 registry remains in `docs/contracts/workbench-api.md`
and `tests/test_reset_full_scope.py`. They are outside the 41 product items.
PRD 39 is an alias contract over the existing intraday sector-flow domain,
not permission to duplicate collection or to remove EX07.

| Extension | Proposed Method/Path | Status | Required Acceptance Before Delivery |
| --- | --- | --- | --- |
| V21-EX01 | GET `/api/strategies/runs/{run_id}` | Reserved, optional; not implemented by Task1 | Archived state only, exact run/publication binding, object privacy, no GET recompute, automated route/privacy tests |
| V21-EX02 | GET `/api/strategies/batches/{batch_id}` | Reserved, optional; not implemented by Task1 | Owner-only batch state, frozen membership, per-run outcomes, no private ID leakage, automated authorization tests |

Items 30/33 already carry run metadata, so these monitoring routes are not
required just to satisfy the product baseline. If later implementation needs
them, first update this ledger with actual method/path, listener, owner, tests,
and delivery status. Do not silently renumber the product list or claim that
41 equals all application HTTP operations.

Future popularity/flash/anomaly APIs likewise need an explicit engineering
ledger entry and acceptance mapping when their concrete routes are selected.
Reusing existing EX routes is preferred where their semantics match; no guessed
future source paths or engine-presence assertions belong in Task1 acceptance.
