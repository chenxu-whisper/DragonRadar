"""Batch-local fund-flow derivation. Never called by a read path."""

from datetime import time
from decimal import MAX_EMAX, MIN_EMIN, Decimal, localcontext
from zoneinfo import ZoneInfo

from dragon_radar.realtime.models import (
    SectorFlowBatchInput,
    SectorFlowPoint,
    SectorFlowRecord,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")

# Only these added defaults are omitted from hashing; legacy defaults stay intact.
FLOW_INPUT_DEFAULTS = {
    "currency": None,
    "basis": "unknown",
    "interval_start_at": None,
    "source_sequence": None,
    "session_id": None,
    "counter_id": None,
    "continuity": "unknown",
}


def _same_trading_segment(point: SectorFlowPoint) -> bool:
    start = point.interval_start_at.astimezone(_SHANGHAI)
    end = point.event_at.astimezone(_SHANGHAI)
    if start.date() != end.date():
        return False
    return any(
        left <= start.time() < end.time() <= right
        for left, right in ((time(9, 30), time(11, 30)), (time(13), time(15)))
    )


def _interval(
    point: SectorFlowPoint, previous: SectorFlowPoint | None
) -> tuple[Decimal | None, str | None]:
    if point.basis == "unknown":
        return None, "basis_unknown"
    if point.net_inflow is None:
        return None, "raw_unavailable"
    if point.currency is None:
        return None, "currency_unknown"
    if point.session_id is None:
        return None, "session_unknown"
    if point.continuity != "contiguous":
        return None, {
            "unknown": "continuity_unknown",
            "gap": "stream_gap",
            "reset": "counter_reset",
        }[point.continuity]
    if point.interval_start_at is None:
        return None, "interval_start_unknown"
    if not _same_trading_segment(point):
        return None, "session_boundary"
    if point.basis == "interval":
        return point.net_inflow, None
    if point.counter_id is None:
        return None, "counter_unknown"
    if point.source_sequence is None:
        return None, "sequence_unknown"
    if previous is None:
        return None, "first_point"
    if previous.net_inflow is None or previous.basis != "cumulative":
        return None, "previous_unavailable"
    if any(
        getattr(point, name) != getattr(previous, name)
        for name in ("sector_id", "currency", "unit", "session_id", "counter_id")
    ):
        return None, "identity_mismatch"
    if previous.source_sequence is None:
        return None, "sequence_unknown"
    if point.source_sequence != previous.source_sequence + 1:
        return None, "sequence_gap"
    if point.interval_start_at != previous.event_at:
        return None, "timestamp_gap"
    # Exact subtraction must not inherit a caller's low Decimal precision.
    left, right = point.net_inflow, previous.net_inflow
    exponent = min(left.as_tuple().exponent, right.as_tuple().exponent)
    with localcontext() as context:
        context.prec = max(28, max(left.adjusted(), right.adjusted()) - exponent + 2)
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        return left - right, None


def derive_flow_intervals(batch: SectorFlowBatchInput) -> tuple[SectorFlowRecord, ...]:
    """Freeze interval evidence within one source/version/batch, without carry."""
    batch = SectorFlowBatchInput.model_validate(batch.model_dump())
    previous_by_sector: dict[str, SectorFlowPoint] = {}
    result = []
    for point in sorted(batch.points, key=lambda item: (item.event_at, item.sector_id)):
        amount, reason = _interval(point, previous_by_sector.get(point.sector_id))
        result.append(
            SectorFlowRecord(
                batch_id=batch.batch_id,
                source_id=batch.source_id,
                source_version=batch.source_version,
                available_at=batch.available_at,
                point=point,
                interval_net_inflow=amount,
                interval_unavailable_reason=reason,
            )
        )
        previous_by_sector[point.sector_id] = point
    return tuple(result)
