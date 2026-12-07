# Monitoring UI Integration

Task 9 implements shared, read-only monitoring panels. No owner modules, provider
adapters, sample data or licensing identifiers are imported into this feature.
All four clients use the existing `request` transport and then validate unknown
JSON against `docs/contracts/monitoring-v1.md` and the backend models.

## Explicit Configuration

Set `VITE_MONITORING_SOURCES` to a JSON object **at build/start time**. It is public
application configuration, not a credential or an authorization grant. Never put
tokens, secrets or license text into it. Omitted configuration is equivalent to:

```json
{"overseas":[],"popularity":[],"flash":[],"events":[]}
```

Each key is optional. Each array accepts up to 20 explicit bindings:

| Key | Binding fields |
| --- | --- |
| `overseas` | `source_id`, `label` |
| `events` | `source_id`, `label` |
| `popularity` | `source_id`, `label`, `ranking_id` |
| `flash` | `source_id`, `label`, `publisher` (`cls` or `jin10`) |

Identifiers and labels are nonempty strings, at most 200 characters. Unknown
fields, duplicate bindings, malformed JSON and missing required fields fail
closed for the whole configuration. There is no URL parameter, local-storage,
automatic discovery or hard-coded production source fallback. The actual source
IDs, ranking IDs and grants must be supplied by the operator. Display labels
do not establish rights; backend operation-time authorization remains authoritative.

## Publication And Polling

- Overview and News pass the selected publication's `publicationAsOf`, snapshot
  identity and date into monitoring. Missing cutoff prevents all monitoring reads.
- Default is historical mode, including on today's page. Every request uses the
  selected publication cutoff. Once read, historical refresh pins its archive hash.
- An explicit checkbox enables latest monitoring only when the selected date
  equals the current Beijing date. It does not patch App state, publication,
  snapshot, date or top-level refresh. No latest toggle is available on older dates.
  Latest mode expires at Beijing midnight and cannot reuse its live batch as a
  historical pin; the next read returns to the publication cutoff.
- Latest flash, popularity and events refresh every 30 seconds after completion;
  overseas every 300 seconds. One request per stream is active at a time.
  Failed reads clear displayed content, double the delay, and cap at 32 intervals.
  Success resets backoff. Hidden/offline pauses abort active requests, preserves
  the retry deadline and fences late results. Unmount and selection changes fence
  all pending results.
- Pagination binds both the returned archive hash and the successful request's
  `as_of`; latest polling pauses off page 1. Filters are submitted atomically and
  reset paging. Four event counters come from the full server-filtered archive,
  never from the page contents.
- Financial fields stay strings. Decimal arithmetic is confined to percentage
  display and normalized sparkline geometry; exact raw values remain available.
  UTC timestamps are compared at microsecond precision.
- Completeness is not an online badge. Archive cutoff, ingestion time and row
  publication/fetch/availability times are labeled. Closed/holiday markets are
  distinct from unavailable providers. Historical freshness is evaluated against
  the requested historical cutoff, never the wall clock.

## Parent Integration

The parent owns `api.ts`, App/state, application mounts, Caddy and build config.
The shared transport must allow:

```text
/api/market/overseas-index
/api/market/unusual-events
/api/news/popularity
/api/news/flash
```

Exclude flash/popularity from the legacy article validator. Required request
selectors are `source_id` and `as_of`; popularity adds `ranking_id`, flash adds
`publisher`. Do not pass `snapshot` to `request`: monitoring has independent
archive identity, not a publication-envelope `snapshot_id`. The client checks
source/kind/filter/page identities, pinned hashes, PIT clocks and record models.

The existing reset-workbench gate lazy-loads the panels; empty configuration
still displays explicit unavailable states and sends no monitoring requests.
No changes to App/state or build configuration are needed for the UI wiring.
Regulator deep links keep the publication/date/security and show separately
filtered regulator archives with an observation-versus-official-fact warning.
Global regulator coverage remains explicitly global.

## Verification

From `web`, run `npx vitest run tests/unit/monitoring-*.test.ts` (PowerShell users
can enumerate matching files), `npx tsc --noEmit`, and `npm run build`.
The dedicated browser suite is `tests/e2e/monitoring.spec.ts`, invoked with
`playwright.config.ts`, `VITE_RESET_WORKBENCH=1`, `VITE_PUBLIC_SHARING=1`, and
explicit test-only configuration matching that file's `test-*` sources.
Those fixture names have no production defaults or licensed-provider meaning.
Select these configured cases with `--grep-invert unconfigured`.
Use `VITE_MONITORING_SOURCES={}` with `--grep "unconfigured"` for the no-provider
case. No test requires a database or a live provider.

Evidence commands and results are in
`DragonRadar-PRD21-Evidence-20261125/task9-ui*.log`.
