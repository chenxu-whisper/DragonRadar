"""Pure PIT selection over repository-assembled, versioned canonical bundles.

No provider, SQL, clock reads, or inferred market facts live here. A repository
must authenticate publication and dataset references before creating a bundle.
"""

from collections import defaultdict
from datetime import date
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, StrictBool, StrictInt, model_validator

from dragon_radar.domain.models import SecurityState, UTCDateTime
from dragon_radar.strategies.models import (
    Candle,
    EventFact,
    FinancialFact,
    FiniteDecimal,
    Fraction,
    Identifier,
    InputProvenance,
    NonnegativeDecimal,
    PositiveDecimal,
    RoleCandidate,
    RunIdentity,
    StrategyModel,
    validate_candles,
)

FactKind = Literal[
    "security",
    "candles",
    "financial",
    "valuations",
    "flows",
    "events",
    "roles",
    "topics",
    "auctions",
    "emotions",
]
FACT_KINDS = (
    "security",
    "candles",
    "financial",
    "valuations",
    "flows",
    "events",
    "roles",
    "topics",
    "auctions",
    "emotions",
)


class SecurityDirectoryFact(SecurityState):
    """Explicit research directory categories without altering shared role inputs."""

    model_config = StrategyModel.model_config
    schema_version: Literal["strategy-security-v1"] = "strategy-security-v1"
    board_category: (
        Literal[
            "sh_main",
            "sz_main",
            "star",
            "chinext",
            "beijing",
            "other",
            "synthetic_test",
        ]
        | None
    ) = None


class SourcePermission(StrategyModel):
    grant_id: Identifier
    source_id: Identifier
    kinds: tuple[FactKind, ...]
    approved: StrictBool
    local_storage: StrictBool
    compute: StrictBool
    starts_at: UTCDateTime
    expires_at: UTCDateTime | None = None
    revoked_at: UTCDateTime | None = None

    @model_validator(mode="after")
    def interval(self) -> Self:
        if self.expires_at is not None and self.expires_at <= self.starts_at:
            raise ValueError("grant expiry must follow its start")
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("duplicate grant kinds")
        return self


class DatasetManifest(InputProvenance):
    """Immutable archive binding, authenticated by the downstream repository."""

    dataset_id: Identifier
    kind: FactKind
    publication_id: Identifier
    market_snapshot_id: Identifier
    topic_snapshot_id: Identifier
    complete: StrictBool


class CalendarInput(StrategyModel):
    version: Identifier
    exchange: Identifier
    timezone: Identifier
    timeframe: Literal["daily", "minute"]
    trade_date: date
    end_times: tuple[UTCDateTime, ...]
    auction_times: tuple[UTCDateTime, ...]

    @model_validator(mode="after")
    def ordered(self) -> Self:
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("calendar timezone must be a known IANA timezone") from exc
        for endpoints in (self.end_times, self.auction_times):
            if tuple(sorted(set(endpoints))) != endpoints:
                raise ValueError("calendar endpoints must be ordered and unique")
            if any(t.astimezone(zone).date() > self.trade_date for t in endpoints):
                raise ValueError("calendar extends beyond target trade date")
        if any(
            (
                t.astimezone(zone).hour,
                t.astimezone(zone).minute,
                t.second,
                t.microsecond,
            )
            != (9, 25, 0, 0)
            for t in self.auction_times
        ):
            raise ValueError("auction calendar must explicitly identify 09:25")
        if self.timeframe == "daily" and len(
            {t.astimezone(zone).date() for t in self.end_times}
        ) != len(self.end_times):
            raise ValueError("daily calendar has duplicate sessions")
        return self


class FinancialPeriod(InputProvenance):
    issuer_id: Identifier
    fiscal_period: Identifier
    fiscal_year: Annotated[StrictInt, Field(ge=1900, le=9999)]
    period_end: date
    period_type: Literal["annual", "quarter", "ttm", "instant"]
    accounting_basis: Identifier
    currency: Identifier
    complete: StrictBool


class ValuationFact(InputProvenance):
    security_id: Identifier
    trade_date: date
    currency: Identifier
    accounting_basis: Identifier
    fiscal_period: Identifier
    revision: Identifier
    pe_ttm: FiniteDecimal | None
    pb: FiniteDecimal | None
    net_profit: FiniteDecimal | None


class FlowFact(InputProvenance):
    security_id: Identifier
    trade_date: date
    start_at: UTCDateTime
    end_at: UTCDateTime
    currency: Identifier
    net_flow: FiniteDecimal
    source_grant_id: Identifier
    measurement: Literal["actual_net_flow"]
    revision: Identifier

    @model_validator(mode="after")
    def interval(self) -> Self:
        if not self.start_at < self.end_at <= self.available_at:
            raise ValueError("flow must be a completed observed interval")
        return self


class PublicationFact(InputProvenance):
    publication_id: Identifier
    market_snapshot_id: Identifier
    topic_snapshot_id: Identifier


class TopicFact(PublicationFact):
    security_id: Identifier
    topic_id: Identifier
    momentum_window: Annotated[StrictInt, Field(ge=2, le=250)]
    excess: FiniteDecimal
    strength_percentile: Fraction | None
    revision: Identifier


class AuctionFact(InputProvenance):
    security_id: Identifier
    trade_date: date
    end_at: UTCDateTime
    stage: Literal["09:25"]
    completed: StrictBool
    volume: NonnegativeDecimal
    price: PositiveDecimal
    previous_close: PositiveDecimal
    currency: Identifier
    volume_unit: Literal["share"]

    @model_validator(mode="after")
    def completed_stage(self) -> Self:
        local = self.end_at.astimezone(ZoneInfo("Asia/Shanghai"))
        if (
            not self.completed
            or self.end_at > self.available_at
            or local.date() != self.trade_date
            or (local.hour, local.minute, local.second, local.microsecond)
            != (9, 25, 0, 0)
        ):
            raise ValueError("completed dated 09:25 auction required")
        return self


class EmotionFact(PublicationFact):
    record_id: Identifier
    trade_date: date
    materialized: Literal[True]
    market_pool_version: Identifier
    eligible_count: Annotated[StrictInt, Field(gt=0)]
    limit_up_count: Annotated[StrictInt, Field(ge=0)]
    limit_down_count: Annotated[StrictInt, Field(ge=0)]
    failed_board_count: Annotated[StrictInt, Field(ge=0)]

    @model_validator(mode="after")
    def counts(self) -> Self:
        if (
            self.limit_up_count + self.limit_down_count > self.eligible_count
            or self.failed_board_count + self.limit_up_count > self.eligible_count
        ):
            raise ValueError("market counts exceed the explicit denominator")
        return self


class StrategyInputs(StrategyModel):
    schema_version: Literal["strategy-inputs-v1"] = "strategy-inputs-v1"
    identity: RunIdentity
    clock: UTCDateTime
    calendar: CalendarInput
    grants: tuple[SourcePermission, ...]
    datasets: tuple[DatasetManifest, ...]
    pool_security_ids: tuple[Identifier, ...]
    security_id: Identifier
    security_states: tuple[SecurityState | SecurityDirectoryFact, ...]
    candles: tuple[Candle, ...] = ()
    financial_facts: tuple[FinancialFact, ...] = ()
    financial_periods: tuple[FinancialPeriod, ...] = ()
    valuations: tuple[ValuationFact, ...] = ()
    flows: tuple[FlowFact, ...] = ()
    events: tuple[EventFact, ...] = ()
    roles: tuple[RoleCandidate, ...] = ()
    topics: tuple[TopicFact, ...] = ()
    auctions: tuple[AuctionFact, ...] = ()
    emotions: tuple[EmotionFact, ...] = ()

    @model_validator(mode="after")
    def shared_identity(self) -> Self:
        if self.clock < self.identity.cutoff:
            raise ValueError("operation clock precedes cutoff")
        if self.calendar.version != self.identity.calendar_version:
            raise ValueError("calendar version differs from run identity")
        if (
            self.calendar.trade_date
            > self.identity.cutoff.astimezone(ZoneInfo(self.calendar.timezone)).date()
        ):
            raise ValueError("target trading session is after cutoff")
        if (
            not self.pool_security_ids
            or len(set(self.pool_security_ids)) != len(self.pool_security_ids)
            or self.security_id not in self.pool_security_ids
        ):
            raise ValueError("explicit unique pool must contain security")
        if len({g.grant_id for g in self.grants}) != len(self.grants):
            raise ValueError("duplicate grant identities")
        return self


# One canonical representation, two descriptive public names.
InputBundle = StrategyInputs


class PreparedInputs(StrategyModel):
    identity: RunIdentity
    calendar: CalendarInput
    security_id: Identifier
    scope: Literal["D", "E", "M", "unsupported"] | None
    security: SecurityState | SecurityDirectoryFact | None
    candles: tuple[Candle, ...]
    financial_facts: tuple[FinancialFact, ...]
    financial_periods: tuple[FinancialPeriod, ...]
    surprises: tuple[tuple[FinancialFact, FinancialFact], ...]
    valuations: tuple[ValuationFact, ...]
    flows: tuple[FlowFact, ...]
    events: tuple[EventFact, ...]
    roles: tuple[RoleCandidate, ...]
    topics: tuple[TopicFact, ...]
    auctions: tuple[AuctionFact, ...]
    emotions: tuple[EmotionFact, ...]
    problems: tuple[tuple[str, str], ...]


def _same_publication(row, identity: RunIdentity) -> bool:
    return all(
        getattr(row, key) == getattr(identity, key)
        for key in ("publication_id", "market_snapshot_id", "topic_snapshot_id")
    )


def _authorized(raw: StrategyInputs, row, kind: str) -> bool:
    return any(
        g.source_id == row.source_id
        and kind in g.kinds
        and g.approved
        and g.local_storage
        and g.compute
        and (not hasattr(row, "source_grant_id") or row.source_grant_id == g.grant_id)
        and all(
            g.starts_at <= clock
            and (g.expires_at is None or clock < g.expires_at)
            and (g.revoked_at is None or clock < g.revoked_at)
            for clock in (raw.identity.cutoff, raw.clock)
        )
        for g in raw.grants
    )


def _latest(rows, key, kind, problems):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    selected = []
    for group_key in sorted(groups):
        group = groups[group_key]
        newest = max(row.available_at for row in group)
        candidates = [row for row in group if row.available_at == newest]
        # Revision/source names do not resolve conflicting same-time values.
        payloads = [
            r.model_dump(exclude={"revision", "source_version", "source_id"})
            for r in candidates
        ]
        if any(p != payloads[0] for p in payloads[1:]):
            problems[kind] = "ambiguous_same_time_revision"
        else:
            selected.append(min(candidates, key=lambda r: r.model_dump_json()))
    return tuple(selected)


def assemble_inputs(inputs: StrategyInputs) -> PreparedInputs:
    """Select visible licensed facts; preserve missingness and original evidence."""
    if not isinstance(inputs, StrategyInputs):
        raise TypeError("expected validated canonical StrategyInputs")
    raw = inputs
    cutoff = raw.identity.cutoff
    problems: dict[str, str] = {}
    manifests = {}
    for kind in FACT_KINDS:
        manifests[kind] = tuple(
            m
            for m in raw.datasets
            if m.kind == kind
            and m.available_at <= cutoff
            and _same_publication(m, raw.identity)
            and m.complete
            and _authorized(raw, m, kind)
        )
        if not manifests[kind]:
            problems[kind] = "missing_complete_authorized_dataset"

    def visible(rows, kind):
        result = []
        for row in rows:
            if row.available_at > cutoff:
                continue
            if not _authorized(raw, row, kind):
                problems[kind] = "source_not_authorized"
                continue
            if not any(
                m.source_id == row.source_id and m.source_version == row.source_version
                for m in manifests[kind]
            ):
                problems[kind] = "fact_not_bound_to_dataset"
                continue
            if hasattr(row, "publication_id") and not _same_publication(
                row, raw.identity
            ):
                problems[kind] = "publication_identity_mismatch"
                continue
            if getattr(row, "security_id", raw.security_id) != raw.security_id:
                continue
            if getattr(row, "issuer_id", raw.security_id) != raw.security_id:
                continue
            result.append(row)
        return tuple(result)

    states = visible(raw.security_states, "security")
    security = None
    scope = None
    dates = {
        t.astimezone(ZoneInfo(raw.calendar.timezone)).date()
        for t in raw.calendar.end_times
        if t <= cutoff
    }
    dates.add(raw.calendar.trade_date)
    for day in sorted(dates):
        candidates = tuple(
            s
            for s in states
            if s.effective_from <= day
            and (s.effective_to is None or day < s.effective_to)
        )
        selected = _latest(candidates, lambda s: s.security_id, "security", problems)
        if not selected:
            problems["security"] = "missing_directory_state"
            continue
        state = selected[0]
        if (
            state.suspended is not False
            or state.security_type is None
            or state.pool_version != raw.identity.pool_version
            or state.exchange != raw.calendar.exchange
        ):
            problems["security"] = "unknown_suspended_or_mismatched_security"
        if day == raw.calendar.trade_date:
            security = state
    if security and security.security_type is not None:
        scope = (
            "unsupported"
            if security.security_type not in ("stock", "etf")
            else "M"
            if raw.calendar.timeframe == "minute"
            else "E"
            if security.security_type == "etf"
            else "D"
        )
    ends = tuple(t for t in raw.calendar.end_times if t <= cutoff)
    bars = tuple(b for b in visible(raw.candles, "candles") if b.end_at <= cutoff)
    try:
        validate_candles(bars, raw.identity, ends)
        zone = ZoneInfo(raw.calendar.timezone)
        if any(
            b.timeframe != raw.calendar.timeframe
            or b.trade_date != b.end_at.astimezone(zone).date()
            or security
            and b.volume_unit
            != ("fund_unit" if security.security_type == "etf" else "share")
            for b in bars
        ):
            raise ValueError("candle timeframe/date/security units differ")
    except ValueError as exc:
        problems["candles"] = str(exc)

    facts = visible(raw.financial_facts, "financial")
    key = lambda f: (  # noqa: E731
        f.issuer_id,
        f.metric,
        f.fiscal_period,
        f.accounting_basis,
        f.currency,
        f.period_type,
    )
    actuals = _latest(
        tuple(f for f in facts if f.kind == "actual"), key, "financial", problems
    )
    surprises = []
    grouped = defaultdict(list)
    for fact in facts:
        grouped[key(fact)].append(fact)
    for group_key in sorted(grouped):
        group = grouped[group_key]
        released = [f for f in group if f.kind == "actual"]
        # A forecast for one metric does not imply forecasts for every report field.
        if not released or not any(f.kind == "expectation" for f in group):
            continue
        first_times = {f.first_available_at for f in released}
        if None in first_times or len(first_times) != 1:
            problems["surprises"] = "missing_or_ambiguous_first_release"
            continue
        first = next(iter(first_times))
        originals = _latest(
            [f for f in released if f.available_at == first],
            key,
            "surprises",
            problems,
        )
        expectations = _latest(
            [f for f in group if f.kind == "expectation" and f.available_at < first],
            key,
            "surprises",
            problems,
        )
        if not originals or not expectations:
            problems["surprises"] = "missing_original_actual_or_prior_expectation"
        else:
            surprises.append((originals[0], expectations[0]))

    periods = _latest(
        visible(raw.financial_periods, "financial"),
        lambda f: (f.issuer_id, f.fiscal_period, f.accounting_basis, f.currency),
        "financial",
        problems,
    )
    valuations = _latest(
        [
            v
            for v in visible(raw.valuations, "valuations")
            if v.trade_date == raw.calendar.trade_date
        ],
        lambda v: v.security_id,
        "valuations",
        problems,
    )
    flows = _latest(
        [
            f
            for f in visible(raw.flows, "flows")
            if f.trade_date == raw.calendar.trade_date and f.end_at <= cutoff
        ],
        lambda f: f.security_id,
        "flows",
        problems,
    )
    events = _latest(
        visible(raw.events, "events"), lambda e: e.event_id, "events", problems
    )
    roles = _latest(
        visible(raw.roles, "roles"),
        lambda r: (r.security_id, r.role),
        "roles",
        problems,
    )
    if any(r.role_rule_version != raw.identity.role_rule_version for r in roles):
        problems["roles"] = "role_rule_identity_mismatch"
    topics = _latest(
        visible(raw.topics, "topics"),
        lambda t: (t.security_id, t.topic_id, t.momentum_window),
        "topics",
        problems,
    )
    auctions = _latest(
        [a for a in visible(raw.auctions, "auctions") if a.end_at <= cutoff],
        lambda a: a.end_at,
        "auctions",
        problems,
    )
    emotions = _latest(
        visible(raw.emotions, "emotions"),
        lambda e: e.trade_date,
        "emotions",
        problems,
    )
    return PreparedInputs(
        identity=raw.identity,
        calendar=raw.calendar,
        security_id=raw.security_id,
        scope=scope,
        security=security,
        candles=bars,
        financial_facts=actuals,
        financial_periods=periods,
        surprises=tuple(surprises),
        valuations=valuations,
        flows=flows,
        events=events,
        roles=roles,
        topics=topics,
        auctions=auctions,
        emotions=emotions,
        problems=tuple(sorted(problems.items())),
    )
