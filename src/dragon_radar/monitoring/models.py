"""Immutable PIT contracts. Revalidate at every repository trust boundary."""

from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, Field, StrictBool, StrictInt, model_validator

from dragon_radar.domain.models import (
    ExactDecimal,
    FrozenModel,
    Identifier,
    Provenance,
    SourceGrant,
    UTCDateTime,
)

Kind = Literal["overseas", "popularity", "flash", "events"]
Scope = Literal["stock", "sector", "market"]
EventType = Literal[
    "rapid_rise", "rapid_fall", "volume", "seal", "break", "large_order"
]
Direction = Literal["buy", "sell", "neutral"]
OVERSEAS_SERIES = ("DJI", "IXIC", "SPX", "N225", "KOSPI")
OVERSEAS_MARKETS = {
    "DJI": ("America/New_York", "USD"),
    "IXIC": ("America/New_York", "USD"),
    "SPX": ("America/New_York", "USD"),
    "N225": ("Asia/Tokyo", "JPY"),
    "KOSPI": ("Asia/Seoul", "KRW"),
}


def _finite(value):
    if not value.is_finite():
        raise ValueError("Financial values must be finite")
    if len(value.as_tuple().digits) > 38 or abs(value.as_tuple().exponent) > 18:
        raise ValueError("Financial value exceeds precision bounds")
    # NUMERIC(56, 18) leaves 38 integer digits, including exponent expansion.
    if not value.is_zero() and value.adjusted() + 1 > 38:
        raise ValueError("Financial value exceeds precision bounds")
    return value


Number = Annotated[ExactDecimal, AfterValidator(_finite)]
Positive = Annotated[Number, Field(gt=0)]
Nonnegative = Annotated[Number, Field(ge=0)]
Revision = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]


class RevisionRecord(FrozenModel):
    record_id: Identifier
    revision: Revision
    published_at: UTCDateTime
    fetched_at: UTCDateTime
    first_available_at: UTCDateTime

    @model_validator(mode="after")
    def chronology(self):
        if not self.published_at <= self.fetched_at <= self.first_available_at:
            raise ValueError("Require published <= fetched <= first available")
        return self


class SparkPoint(FrozenModel):
    at: UTCDateTime
    price: Positive


class OverseasIndex(RevisionRecord):
    record_type: Literal["overseas"] = "overseas"
    series: Literal["DJI", "IXIC", "SPX", "N225", "KOSPI"]
    local_date: date
    timezone: Identifier
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    price_basis: Literal["price_index", "total_return_index"]
    market_status: Literal["open", "closed", "holiday", "halted", "unavailable"]
    price: Positive | None
    previous_close: Positive | None = None
    change_ratio: Number | None = None
    open: Positive | None = None
    high: Positive | None = None
    low: Positive | None = None
    sparkline: tuple[SparkPoint, ...] = Field(default=(), max_length=500)
    unavailable_reason: Identifier | None = None

    @model_validator(mode="after")
    def local_basis(self):
        if (self.timezone, self.currency) != OVERSEAS_MARKETS[self.series]:
            raise ValueError("Series requires its declared local market basis")
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown IANA timezone") from exc
        if self.published_at.astimezone(zone).date() != self.local_date:
            raise ValueError("Local date must describe the quoted observation")
        if self.price is None and self.unavailable_reason is None:
            raise ValueError("Missing price requires an unavailable reason")
        if self.market_status == "unavailable" and not self.unavailable_reason:
            raise ValueError("Unavailable market requires a reason")
        if (self.high is None) != (self.low is None):
            raise ValueError("High and low must be supplied together")
        if self.high is not None:
            if self.low > self.high or any(
                value is not None and not self.low <= value <= self.high
                for value in (self.price, self.open)
            ):
                raise ValueError("Invalid OHLC range")
        times = tuple(point.at for point in self.sparkline)
        if times != tuple(sorted(set(times))) or any(
            at > self.published_at for at in times
        ):
            raise ValueError("Sparkline must be ordered, unique and not future")
        return self


class PopularityRank(RevisionRecord):
    record_type: Literal["popularity"] = "popularity"
    ranking_id: Identifier
    subject_id: Identifier
    rank: Annotated[StrictInt, Field(ge=1, le=50)]
    heat: Nonnegative | None
    heat_unit: Identifier


class FlashNews(RevisionRecord):
    record_type: Literal["flash"] = "flash"
    publisher: Literal["cls", "jin10"]
    title: Annotated[str, Field(min_length=1, max_length=2000)]
    url: Annotated[str, Field(pattern=r"^https://", max_length=4000)]
    content: Annotated[str, Field(max_length=100000)] | None = None
    content_license: Identifier | None = None

    @model_validator(mode="after")
    def licensed_text(self):
        if self.content is not None and self.content_license is None:
            raise ValueError("Original content requires a license reference")
        return self


class UnusualEvent(RevisionRecord):
    record_type: Literal["events"] = "events"
    scope: Scope
    security_id: Identifier | None = None
    sector_id: Identifier | None = None
    event_type: EventType
    direction: Direction
    rule_version: Identifier
    value: Number
    threshold: Nonnegative
    unit: Identifier
    evidence_kind: Literal["calculated_observation"] = "calculated_observation"

    @model_validator(mode="after")
    def scope_identity(self):
        if self.scope == "stock" and self.security_id is None:
            raise ValueError("Stock event requires security identity")
        if self.scope == "sector" and self.sector_id is None:
            raise ValueError("Sector event requires sector identity")
        if self.scope != "stock" and self.security_id is not None:
            raise ValueError("Non-stock event cannot bind one security")
        return self


Record = Annotated[
    OverseasIndex | PopularityRank | FlashNews | UnusualEvent,
    Field(discriminator="record_type"),
]


class MonitoringBatch(FrozenModel):
    batch_id: Identifier
    source_id: Identifier
    source_version: Identifier
    kind: Kind
    cutoff: UTCDateTime
    grant: SourceGrant
    provenance: Provenance
    complete: StrictBool
    unavailable_reason: Identifier | None = None
    owner_id: Identifier | None = None
    published: StrictBool = False
    ranking_id: Identifier | None = None
    records: tuple[Record, ...] = Field(max_length=10000)

    @model_validator(mode="after")
    def consistent(self):
        if self.grant.source_id != self.source_id:
            raise ValueError("Grant source mismatch")
        if self.complete == (self.unavailable_reason is not None):
            raise ValueError("Incomplete input requires a reason; complete forbids it")
        if self.owner_id is not None and self.published:
            raise ValueError("Private batches cannot be publicly published")
        if any(
            row.record_type != self.kind or row.first_available_at > self.cutoff
            for row in self.records
        ):
            raise ValueError("Wrong record kind or future availability")
        identities = [
            (getattr(row, "publisher", None), row.record_id, row.revision)
            for row in self.records
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("Duplicate record revision")
        if self.kind == "overseas":
            if sorted(row.series for row in self.records) != sorted(OVERSEAS_SERIES):
                raise ValueError("Overseas batches require exactly the five series")
        if self.kind == "popularity":
            ranks = [row.rank for row in self.records]
            subjects = [row.subject_id for row in self.records]
            if (
                not self.ranking_id
                or any(row.ranking_id != self.ranking_id for row in self.records)
                or len(ranks) != len(set(ranks))
                or len(subjects) != len(set(subjects))
                or (self.complete and sorted(ranks) != list(range(1, 51)))
            ):
                raise ValueError("Ranking requires unique top50 and explicit coverage")
        elif self.ranking_id is not None:
            raise ValueError("Ranking identity applies only to popularity")
        return self


class EventFilters(FrozenModel):
    security_id: Identifier | None = None
    sector_id: Identifier | None = None
    scope: Scope | None = None
    event_type: EventType | None = None
    direction: Direction | None = None
