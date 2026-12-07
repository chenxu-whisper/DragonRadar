"""Immutable strategy inputs and outputs.

Use model_validate/model_validate_json at trust boundaries, never unchecked
model_construct or model_copy(update=...). Source metadata is not authorization:
assemblers must independently enforce grants and select point-in-time revisions.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Annotated, Literal, Self

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.domain.models import FrozenModel, UTCDateTime


def decimal_input(value: object) -> Decimal:
    """Exact JSON strings/integers are accepted; binary floats and bools are not."""
    if not isinstance(value, (Decimal, str, int)) or isinstance(value, bool):
        raise ValueError("number must be an exact Decimal, integer or decimal string")
    try:
        number = Decimal(value)
    except ArithmeticError as exc:
        raise ValueError("invalid decimal") from exc
    if not number.is_finite():
        raise ValueError("number must be finite")
    return number


FiniteDecimal = Annotated[Decimal, BeforeValidator(decimal_input)]
PositiveDecimal = Annotated[FiniteDecimal, Field(gt=0)]
NonnegativeDecimal = Annotated[FiniteDecimal, Field(ge=0)]
Fraction = Annotated[FiniteDecimal, Field(ge=0, le=1)]
Identifier = Annotated[str, Field(min_length=1, pattern=r"\S")]
StrategyID = Annotated[str, Field(pattern=r"^ST(?:0[1-9]|[12][0-9]|3[01])$")]
Status = Literal["hit", "miss", "input_unavailable", "not_applicable"]
Scope = Literal["D", "E", "M"]
Unit = Literal[
    "currency",
    "fraction",
    "ratio",
    "points",
    "count",
    "bars",
    "hours",
    "minute_of_day",
    "share",
]


class StrategyModel(FrozenModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, validate_default=True)


class RunIdentity(StrategyModel):
    publication_id: Identifier
    market_snapshot_id: Identifier
    topic_snapshot_id: Identifier
    role_rule_version: Identifier
    strategy_rule_version: Identifier
    compute_version: Identifier
    definition_revision: Annotated[StrictInt, Field(ge=1)]
    config_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    cutoff: UTCDateTime
    pool_version: Identifier
    calendar_version: Identifier
    adjustment_version: Identifier


class InputProvenance(StrategyModel):
    source_id: Identifier
    source_version: Identifier
    available_at: UTCDateTime


class AdjustedOHLC(StrategyModel):
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal


class Candle(InputProvenance):
    """Completed RAW candle. Apply adjustment_factor to all four prices once.

    Share/ETF-unit normalization happens at ingestion. A stock uses share,
    an ETF uses fund_unit; amounts remain currency, turnover remains fraction.
    Raw limits and previous_close must never be multiplied for limit detection.
    """

    security_id: Identifier
    trade_date: date
    timeframe: Literal["daily", "minute"]
    end_at: UTCDateTime
    completed: StrictBool = True
    batch_id: Identifier | None = None
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal
    volume: NonnegativeDecimal | None = None
    amount: NonnegativeDecimal | None = None
    turnover: Fraction | None = None
    adjustment_factor: PositiveDecimal
    adjustment_version: Identifier
    currency: Identifier
    price_unit: Literal["currency_per_share", "currency_per_fund_unit"]
    volume_unit: Literal["share", "fund_unit"]
    previous_close: PositiveDecimal | None = None
    limit_status: Literal["limited", "no_limit", "unknown"] = "unknown"
    limit_date: date | None = None
    limit_up: PositiveDecimal | None = None
    limit_down: PositiveDecimal | None = None
    first_limit_at: UTCDateTime | None = None

    @model_validator(mode="after")
    def coherent(self) -> Self:
        if not self.completed:
            raise ValueError("only completed candles are accepted")
        if (
            not self.low
            <= min(self.open, self.close)
            <= max(self.open, self.close)
            <= self.high
        ):
            raise ValueError("inconsistent OHLC interval")
        if self.available_at < self.end_at:
            raise ValueError("completed candle cannot be available before its end")
        if self.timeframe == "minute" and self.batch_id is None:
            raise ValueError("minute candle requires source batch_id")
        if self.limit_status == "limited":
            if (
                self.limit_down is None
                or self.limit_up is None
                or not self.limit_down < self.limit_up
                or self.limit_date != self.trade_date
            ):
                raise ValueError("limited candle requires valid dated raw limits")
        elif any(
            value is not None
            for value in (self.limit_up, self.limit_down, self.limit_date)
        ):
            raise ValueError("limits require limited status")
        if self.first_limit_at is not None and self.first_limit_at > self.end_at:
            raise ValueError("first limit time exceeds candle end")
        if (self.price_unit, self.volume_unit) not in (
            ("currency_per_share", "share"),
            ("currency_per_fund_unit", "fund_unit"),
        ):
            raise ValueError("inconsistent price and volume units")
        return self

    def adjusted_ohlc(self) -> AdjustedOHLC:
        with localcontext(_decimal_context()):
            return AdjustedOHLC(
                **{
                    name: getattr(self, name) * self.adjustment_factor
                    for name in ("open", "high", "low", "close")
                }
            )


def validate_candles(
    candles: Sequence[Candle],
    identity: RunIdentity,
    expected_end_times: Sequence[datetime],
) -> tuple[Candle, ...]:
    """Validate one security's exact calendar window, never fill or skip gaps.

    expected_end_times must come from the calendar_version in identity. This
    pure contract cannot verify the external calendar or current source grants.
    """
    bars, ends = tuple(candles), tuple(expected_end_times)
    if not bars or not ends or tuple(sorted(set(ends))) != ends:
        raise ValueError("expected calendar must be nonempty, ordered and unique")
    if any(t.tzinfo is None or t.utcoffset() is None for t in ends):
        raise ValueError("calendar endpoints must be timezone aware")
    if tuple(b.end_at for b in bars) != ends:
        raise ValueError("missing, duplicate or out-of-order candle")
    if (
        len(
            {
                (b.security_id, b.timeframe, b.currency, b.price_unit, b.volume_unit)
                for b in bars
            }
        )
        != 1
    ):
        raise ValueError("security, timeframe or units differ")
    for bar in bars:
        if bar.end_at > identity.cutoff or bar.available_at > identity.cutoff:
            raise ValueError("candle is not available at cutoff")
        if bar.adjustment_version != identity.adjustment_version:
            raise ValueError("adjustment version differs from identity")
    return bars


class FinancialFact(InputProvenance):
    issuer_id: Identifier
    metric: Identifier
    fiscal_period: Identifier
    period_type: Literal["annual", "quarter", "ttm", "instant"]
    accounting_basis: Identifier
    currency: Identifier
    revision: Identifier
    value: FiniteDecimal
    kind: Literal["actual", "expectation"] = "actual"
    first_available_at: UTCDateTime | None = None

    @model_validator(mode="after")
    def first_publication(self) -> Self:
        if (
            self.first_available_at is not None
            and self.first_available_at > self.available_at
        ):
            raise ValueError("first publication exceeds revision availability")
        return self


class EventFact(InputProvenance):
    event_id: Identifier
    security_id: Identifier
    event_type: Literal["earnings", "policy", "product", "contract", "news"]
    source_grant_id: Identifier
    association_basis: Identifier
    directly_related: StrictBool
    confirmed: StrictBool
    direction: Literal["positive", "negative", "neutral", "unknown"]
    first_available_at: UTCDateTime
    valid_from: UTCDateTime
    valid_until: UTCDateTime | None = None
    revision: Identifier

    @model_validator(mode="after")
    def interval(self) -> Self:
        if self.first_available_at > self.available_at:
            raise ValueError("first availability exceeds revision availability")
        if self.valid_until is not None and self.valid_until <= self.valid_from:
            raise ValueError("invalid half-open event interval")
        return self


class Evidence(StrategyModel):
    name: Identifier
    value: Decimal | str
    unit: Unit | Literal["text", "timestamp"] = "text"

    @model_validator(mode="before")
    @classmethod
    def value_by_unit(cls, data: object) -> object:
        if not isinstance(data, Mapping) or "value" not in data:
            return data
        value = data["value"]
        if data.get("unit", "text") in ("text", "timestamp"):
            if not isinstance(value, str):
                raise ValueError("text and timestamp evidence require a string")
        else:
            value = decimal_input(value)
        return {**data, "value": value}


class RoleCandidate(InputProvenance):
    publication_id: Identifier
    market_snapshot_id: Identifier
    topic_snapshot_id: Identifier
    role_rule_version: Identifier
    security_id: Identifier
    role: Identifier
    eligible: StrictBool
    degradation_reasons: tuple[Identifier, ...] = ()
    evidence: tuple[Evidence, ...] = ()


class InputCoverage(StrategyModel):
    expected: Annotated[StrictInt, Field(ge=0)]
    valid: Annotated[StrictInt, Field(ge=0)]
    missing: Annotated[StrictInt, Field(ge=0)]

    @model_validator(mode="after")
    def partition(self) -> Self:
        if self.valid + self.missing != self.expected:
            raise ValueError("coverage must partition expected inputs")
        return self


class StrategyResult(StrategyModel):
    identity: RunIdentity
    strategy_id: StrategyID
    security_id: Identifier
    status: Status
    coverage: InputCoverage
    missing_inputs: tuple[Identifier, ...] = ()
    reasons: tuple[Identifier, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    score: FiniteDecimal | None = None

    @model_validator(mode="after")
    def result_constraints(self) -> Self:
        if self.score is not None and (
            self.strategy_id not in ("ST26", "ST30")
            or self.status not in ("hit", "miss")
            or self.coverage.missing
            or not Decimal(0) <= self.score <= Decimal(100)
        ):
            raise ValueError("score requires a complete ST26/ST30 result in [0,100]")
        if self.status == "input_unavailable":
            if not self.missing_inputs and not self.reasons:
                raise ValueError("unavailable result requires missing reasons")
        elif self.status in ("hit", "miss") and (
            self.coverage.missing or self.missing_inputs
        ):
            raise ValueError("hit/miss requires complete inputs")
        return self
