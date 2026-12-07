"""Versioned observation rules, explicitly separate from regulator facts."""

from datetime import timedelta
from decimal import Context, Decimal, localcontext

from pydantic import Field, StrictBool, StrictInt, model_validator

from dragon_radar.domain.models import FrozenModel, Identifier, UTCDateTime
from dragon_radar.monitoring.materialize import digest
from dragon_radar.monitoring.models import (
    Nonnegative,
    Number,
    Positive,
    Scope,
    UnusualEvent,
)
from dragon_radar.monitoring.repository import utc


class EventObservation(FrozenModel):
    observation_id: Identifier
    scope: Scope
    security_id: Identifier | None = None
    sector_id: Identifier | None = None
    event_at: UTCDateTime
    available_at: UTCDateTime
    fetched_at: UTCDateTime
    baseline_at: UTCDateTime | None = None
    baseline_price: Positive | None = None
    price: Positive | None = None
    volume_ratio: Nonnegative | None = None
    was_sealed: StrictBool | None = None
    is_sealed: StrictBool | None = None
    large_order_net: Number | None = None
    currency: Identifier | None = None

    @model_validator(mode="after")
    def chronology(self):
        if not self.event_at <= self.fetched_at <= self.available_at:
            raise ValueError("Observation chronology invalid")
        if self.baseline_at is not None and self.baseline_at >= self.event_at:
            raise ValueError("Baseline must precede observation")
        if self.scope == "stock" and self.security_id is None:
            raise ValueError("Stock requires security identity")
        if self.scope == "sector" and self.sector_id is None:
            raise ValueError("Sector requires identity")
        return self


class EventRules(FrozenModel):
    version: Identifier
    rapid_ratio: Positive
    volume_ratio: Positive
    large_order_amount: Positive
    currency: Identifier
    baseline_window_seconds: StrictInt = Field(ge=1, le=86400)


class EventScan(FrozenModel):
    events: tuple[UnusualEvent, ...]
    unavailable_reasons: tuple[str, ...]


def scan_events(
    observation: EventObservation, rules: EventRules, *, cutoff
) -> EventScan:
    """Inclusive thresholds; no missing-value fill or implicit source inference."""
    observation = EventObservation.model_validate(observation.model_dump())
    rules = EventRules.model_validate(rules.model_dump())
    if observation.available_at > utc(cutoff):
        raise ValueError("Future observation is not eligible")
    rows, reasons = [], []

    def emit(kind, direction, value, threshold, unit):
        rows.append(
            UnusualEvent(
                record_id=digest([observation.observation_id, rules.version, kind]),
                revision=1,
                published_at=observation.event_at,
                fetched_at=observation.fetched_at,
                first_available_at=observation.available_at,
                scope=observation.scope,
                security_id=observation.security_id,
                sector_id=observation.sector_id,
                event_type=kind,
                direction=direction,
                rule_version=rules.version,
                value=value,
                threshold=threshold,
                unit=unit,
            )
        )

    with localcontext(Context(prec=96)):
        if any(
            value is None
            for value in (
                observation.price,
                observation.baseline_price,
                observation.baseline_at,
            )
        ):
            reasons.append("price_baseline_unavailable")
        elif observation.event_at - observation.baseline_at != timedelta(
            seconds=rules.baseline_window_seconds
        ):
            reasons.append("price_baseline_window_mismatch")
        else:
            delta = observation.price - observation.baseline_price
            boundary = observation.baseline_price * rules.rapid_ratio
            ratio = (delta / observation.baseline_price).quantize(
                Decimal("0.000000000000000001")
            )
            if delta >= boundary:
                emit("rapid_rise", "buy", ratio, rules.rapid_ratio, "fraction")
            elif delta <= -boundary:
                emit("rapid_fall", "sell", ratio, rules.rapid_ratio, "fraction")
        if observation.volume_ratio is None:
            reasons.append("volume_ratio_unavailable")
        elif observation.volume_ratio >= rules.volume_ratio:
            emit(
                "volume",
                "neutral",
                observation.volume_ratio,
                rules.volume_ratio,
                "ratio",
            )
        if observation.was_sealed is None or observation.is_sealed is None:
            reasons.append("seal_transition_unavailable")
        elif observation.was_sealed != observation.is_sealed:
            emit(
                "seal" if observation.is_sealed else "break",
                "buy" if observation.is_sealed else "sell",
                Decimal(1),
                Decimal(1),
                "transition",
            )
        if observation.large_order_net is None:
            reasons.append("large_order_unavailable")
        elif observation.currency != rules.currency:
            reasons.append("large_order_currency_mismatch")
        elif abs(observation.large_order_net) >= rules.large_order_amount:
            emit(
                "large_order",
                "buy" if observation.large_order_net > 0 else "sell",
                observation.large_order_net,
                rules.large_order_amount,
                rules.currency,
            )
    return EventScan(events=tuple(rows), unavailable_reasons=tuple(reasons))
