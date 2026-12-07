"""Causal structural research rules over canonical, complete PIT candles."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.strategies.catalog import validate_parameters
from dragon_radar.strategies.models import Candle, Evidence


@dataclass(frozen=True)
class NormalizedBar:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    raw_start: int
    raw_end: int
    available_at: datetime
    high_raw_index: int
    low_raw_index: int


@dataclass(frozen=True)
class Normalization:
    bars: tuple[NormalizedBar, ...]
    direction: int


@dataclass(frozen=True)
class TurningPoint:
    kind: Literal["low", "high"]
    index: int
    price: Decimal
    raw_index: int
    confirmed_index: int
    confirmed_at: datetime


@dataclass(frozen=True)
class Stroke:
    start: TurningPoint
    end: TurningPoint
    direction: int
    confirmed_index: int
    confirmed_at: datetime

    @property
    def low(self) -> Decimal:
        return min(self.start.price, self.end.price)

    @property
    def high(self) -> Decimal:
        return max(self.start.price, self.end.price)


def _adjusted(candles: Sequence[Candle]) -> tuple[NormalizedBar, ...]:
    return tuple(
        NormalizedBar(
            **bar.adjusted_ohlc().model_dump(),
            raw_start=i,
            raw_end=i,
            available_at=bar.available_at,
            high_raw_index=i,
            low_raw_index=i,
        )
        for i, bar in enumerate(candles)
    )


def _contains(a: NormalizedBar, b: NormalizedBar) -> bool:
    return (a.high >= b.high and a.low <= b.low) or (
        b.high >= a.high and b.low <= a.low
    )


def _merge(a: NormalizedBar, b: NormalizedBar, direction: int) -> NormalizedBar:
    choose = max if direction == 1 else min
    high, low = choose(a.high, b.high), choose(a.low, b.low)
    return NormalizedBar(
        min(high, max(low, a.open)),
        high,
        low,
        min(high, max(low, b.close)),
        a.raw_start,
        b.raw_end,
        max(a.available_at, b.available_at),
        a.high_raw_index if high == a.high else b.high_raw_index,
        a.low_raw_index if low == a.low else b.low_raw_index,
    )


def normalize_candles(candles: Sequence[Candle]) -> Normalization:
    """Fold containment only after a non-containing direction becomes known."""
    return _normalize_bars(_adjusted(candles))


def _normalize_bars(bars: tuple[NormalizedBar, ...]) -> Normalization:
    direction = next(
        (
            1 if b.high > a.high else -1
            for a, b in zip(bars, bars[1:], strict=False)
            if not _contains(a, b)
        ),
        0,
    )
    if not direction:
        return Normalization(bars, 0)
    result: list[NormalizedBar] = []
    for bar in bars:
        if result and _contains(result[-1], bar):
            result[-1] = _merge(result[-1], bar, direction)
        else:
            if result:
                direction = 1 if bar.high > result[-1].high else -1
            result.append(bar)
    return Normalization(tuple(result), direction)


def confirmed_fractals(bars: Sequence[NormalizedBar]) -> tuple[TurningPoint, ...]:
    """Three normalized H/L intervals; both coordinates must be strict."""
    points = []
    for i in range(1, len(bars) - 1):
        left, mid, right = bars[i - 1 : i + 2]
        kind = None
        if mid.high > max(left.high, right.high) and mid.low > max(left.low, right.low):
            kind = "high"
        elif mid.high < min(left.high, right.high) and mid.low < min(
            left.low, right.low
        ):
            kind = "low"
        if kind:
            points.append(
                TurningPoint(
                    kind,
                    i,
                    mid.high if kind == "high" else mid.low,
                    mid.high_raw_index if kind == "high" else mid.low_raw_index,
                    right.raw_end,
                    max(b.available_at for b in (left, mid, right)),
                )
            )
    return tuple(points)


def _extreme(previous: TurningPoint, point: TurningPoint) -> bool:
    return (
        point.price > previous.price
        if point.kind == "high"
        else point.price < previous.price
    )


def confirmed_strokes(
    fractals: Sequence[TurningPoint],
    spacing: int = 4,
) -> tuple[tuple[Stroke, ...], TurningPoint | None]:
    """Select alternating endpoints; equal same-type extrema keep the first."""
    endpoints: list[TurningPoint] = []
    for point in fractals:
        if not endpoints:
            endpoints.append(point)
            continue
        previous = endpoints[-1]
        if point.kind == previous.kind:
            if _extreme(previous, point):
                endpoints[-1] = point
        elif point.index - previous.index >= spacing and (
            point.price > previous.price
            if point.kind == "high"
            else point.price < previous.price
        ):
            endpoints.append(point)
    strokes = tuple(
        Stroke(
            a,
            b,
            1 if b.kind == "high" else -1,
            max(a.confirmed_index, b.confirmed_index),
            max(a.confirmed_at, b.confirmed_at),
        )
        for a, b in zip(endpoints, endpoints[1:], strict=False)
    )
    return strokes, endpoints[-1] if endpoints else None


@dataclass(frozen=True)
class Segment(Stroke):
    """A completed segment, dated by its confirming reversal, not its extreme."""


@dataclass(frozen=True)
class Center:
    low: Decimal
    high: Decimal
    segment_indices: tuple[int, ...]
    confirmed_index: int
    confirmed_at: datetime


def _overlap(parts: Sequence[Stroke]) -> bool:
    return max(p.low for p in parts) < min(p.high for p in parts)


def confirmed_segments(
    strokes: Sequence[Stroke],
) -> tuple[tuple[Segment, ...], Segment | None]:
    """Seed three strokes; require a break and a second opposing extension."""
    segments = []
    start = 0
    tail = None
    while start + 2 < len(strokes):
        seed = strokes[start : start + 3]
        if (
            not _overlap(seed)
            or seed[0].direction != seed[2].direction
            or seed[0].direction == seed[1].direction
        ):
            start += 1
            continue
        direction = seed[0].direction
        origin = seed[0].start
        end = max(
            (s.end for s in seed if s.direction == direction),
            key=lambda p: direction * p.price,
        )
        tail = Segment(
            origin,
            end,
            direction,
            seed[-1].confirmed_index,
            seed[-1].confirmed_at,
        )
        for i in range(start + 3, len(strokes)):
            stroke = strokes[i]
            if stroke.direction == direction:
                if direction * (stroke.end.price - end.price) > 0:
                    end = stroke.end
                    tail = Segment(
                        origin,
                        end,
                        direction,
                        stroke.confirmed_index,
                        stroke.confirmed_at,
                    )
                continue
            reversal = strokes[i - 2 : i + 1]
            first = reversal[0]
            if (
                i - 2 <= start + 2
                or first.start.index < end.index
                or first.direction != -direction
                or reversal[1].direction != direction
                or not _overlap(reversal)
                or direction * (first.end.price - origin.price) >= 0
                or direction * (stroke.end.price - first.end.price) >= 0
            ):
                continue
            confirmed_index = max(s.confirmed_index for s in strokes[start : i + 1])
            confirmed_at = max(s.confirmed_at for s in strokes[start : i + 1])
            segments.extend(
                (
                    Segment(origin, end, direction, confirmed_index, confirmed_at),
                    Segment(end, stroke.end, -direction, confirmed_index, confirmed_at),
                )
            )
            start = i + 1
            tail = None
            break
        else:
            break
    return tuple(segments), tail


def confirmed_centers(segments: Sequence[Segment]) -> tuple[Center, ...]:
    """Extend a center without moving its original three-segment intersection."""
    centers: list[Center] = []
    pending: list[int] = []
    active = False
    for i, segment in enumerate(segments):
        if active:
            center = centers[-1]
            if max(center.low, segment.low) < min(center.high, segment.high):
                centers[-1] = replace(
                    center, segment_indices=center.segment_indices + (i,)
                )
                continue
            active = False
            pending = []
        pending.append(i)
        pending = pending[-3:]
        if len(pending) == 3:
            seed = tuple(segments[j] for j in pending)
            if _overlap(seed):
                centers.append(
                    Center(
                        max(s.low for s in seed),
                        min(s.high for s in seed),
                        tuple(pending),
                        max(s.confirmed_index for s in seed),
                        max(s.confirmed_at for s in seed),
                    )
                )
                active = True
    return tuple(centers)


def _point(kind, pivot, confirmation, center, segment_index):
    return {
        "kind": kind,
        "price": pivot.end.price,
        "raw_index": pivot.end.raw_index,
        "segment_index": segment_index,
        "center_seed": center.segment_indices[:3],
        "confirmed_index": max(
            center.confirmed_index,
            pivot.confirmed_index,
            confirmation.confirmed_index,
        ),
        "confirmed_at": max(
            center.confirmed_at,
            pivot.confirmed_at,
            confirmation.confirmed_at,
        ),
    }


def _following_stroke(segment, strokes):
    return next(
        (
            stroke
            for stroke in strokes
            if stroke.direction == -segment.direction
            and stroke.start.raw_index >= segment.end.raw_index
            and stroke.confirmed_index > segment.confirmed_index
        ),
        None,
    )


def confirmed_points(
    segments: Sequence[Segment],
    strokes: Sequence[Stroke],
    centers: Sequence[Center],
) -> tuple[dict, ...]:
    """Symmetric 1/2/3 points, with all confirming structures already available."""
    points = []
    for center in centers:
        seed_end = center.segment_indices[2]
        for direction, side in ((-1, "buy"), (1, "sell")):
            boundary = center.low if direction == -1 else center.high
            for i in range(seed_end + 1, len(segments)):
                departure = segments[i]
                if departure.direction != direction:
                    continue
                previous = next(
                    (s for s in reversed(segments[:i]) if s.direction == direction),
                    None,
                )
                if previous is None:
                    continue
                duration = departure.end.raw_index - departure.start.raw_index
                prior_duration = previous.end.raw_index - previous.start.raw_index
                decline = abs(departure.end.price - departure.start.price)
                prior_decline = abs(previous.end.price - previous.start.price)
                if (
                    direction * (departure.end.price - boundary) <= 0
                    or direction * (departure.end.price - previous.end.price) <= 0
                    or duration <= 0
                    or prior_duration <= 0
                    or decline * prior_duration >= prior_decline * duration
                    or i + 1 >= len(segments)
                    or segments[i + 1].direction != -direction
                ):
                    continue
                rebound = segments[i + 1]
                first = _point(f"{side}1", departure, rebound, center, i)
                points.append(first)
                pullback_index = next(
                    (
                        j
                        for j in range(i + 2, len(segments))
                        if segments[j].direction == direction
                        and segments[j].confirmed_index > first["confirmed_index"]
                    ),
                    None,
                )
                if pullback_index is not None:
                    pullback = segments[pullback_index]
                    confirmation = _following_stroke(pullback, strokes)
                    if (
                        direction * (pullback.end.price - departure.end.price) < 0
                        and confirmation is not None
                    ):
                        second = _point(
                            f"{side}2",
                            pullback,
                            confirmation,
                            center,
                            pullback_index,
                        )
                        second["confirmed_at"] = max(
                            second["confirmed_at"], first["confirmed_at"]
                        )
                        points.append(second)

            # Third points use the first pullback after a departure on the
            # other side of the center; later pullbacks cannot rescue a failure.
            boundary = center.high if direction == -1 else center.low
            for i in range(seed_end + 1, len(segments)):
                departure = segments[i]
                if (
                    departure.direction != -direction
                    or direction * (departure.end.price - boundary) >= 0
                    or direction * (departure.start.price - boundary) < 0
                ):
                    continue
                j = next(
                    (
                        j
                        for j in range(i + 1, len(segments))
                        if segments[j].direction == direction
                    ),
                    None,
                )
                if j is None:
                    continue
                pullback = segments[j]
                confirmation = _following_stroke(pullback, strokes)
                if (
                    direction * (pullback.end.price - boundary) < 0
                    and confirmation is not None
                ):
                    points.append(
                        _point(
                            f"{side}3",
                            pullback,
                            confirmation,
                            center,
                            j,
                        )
                    )
    return tuple(
        sorted(
            points,
            key=lambda p: (
                p["confirmed_index"],
                p["kind"],
                p["raw_index"],
                p["center_seed"],
            ),
        )
    )


def _chan(candles, params):
    history = {}
    adjusted = _adjusted(candles)
    # Inclusion can change the still-forming normalized tail. Replay visible
    # prefixes so first observation, not a later reinterpreted pivot, dates an
    # event. Previously emitted events remain immutable.
    for count in range(1, len(candles) + 1):
        normalized = _normalize_bars(adjusted[:count])
        fractals = confirmed_fractals(normalized.bars) if normalized.direction else ()
        strokes, stroke_tail = confirmed_strokes(fractals, params["stroke_spacing"])
        segments, segment_tail = confirmed_segments(strokes)
        centers = confirmed_centers(segments)
        for point in confirmed_points(segments, strokes, centers):
            key = (point["kind"], point["raw_index"], point["center_seed"])
            if key not in history:
                history[key] = {
                    **point,
                    "confirmed_index": count - 1,
                    "confirmed_at": max(
                        point["confirmed_at"],
                        candles[count - 1].available_at,
                    ),
                }
    points = tuple(
        p for p in history.values() if p["confirmed_index"] == len(candles) - 1
    )
    hit = any(p["kind"].startswith("buy") for p in points)
    reason = (
        "confirmed_chan_buy"
        if hit
        else "confirmed_chan_sell"
        if points
        else "insufficient_confirmed_structure"
        if not centers
        else "no_confirmation_on_last_bar"
    )
    return hit, {
        "algorithm": "chan-confirmed-v1",
        "reason": reason,
        "normalized_bars": tuple(asdict(b) for b in normalized.bars),
        "direction": normalized.direction,
        "fractals": tuple(asdict(p) for p in fractals),
        "strokes": tuple(asdict(s) for s in strokes),
        "stroke_tail": asdict(stroke_tail) if stroke_tail is not None else None,
        "segments": tuple(asdict(s) for s in segments),
        "segment_tail": asdict(segment_tail) if segment_tail is not None else None,
        "centers": tuple(asdict(c) for c in centers),
        "points": points,
        "point_history": tuple(history.values()),
    }


def _swing_at(bars, index, radius):
    neighbors = bars[index - radius : index] + bars[index + 1 : index + radius + 1]
    bar = bars[index]
    high = all(bar.high > b.high for b in neighbors)
    low = all(bar.low < b.low for b in neighbors)
    # An outside bar can be both extrema; without intrabar ordering it is not
    # an ordered pair of swings. The caller preserves both interpretations.
    return tuple(
        TurningPoint(
            kind,
            index,
            bar.high if kind == "high" else bar.low,
            index,
            index + radius,
            max(b.available_at for b in bars[index - radius : index + radius + 1]),
        )
        for kind, valid in (("low", low), ("high", high))
        if valid
    )


def _wave_solution(points, params):
    if len(points) != 9 or tuple(p.kind for p in points) != (
        "low",
        "high",
        "low",
        "high",
        "low",
        "high",
        "low",
        "high",
        "low",
    ):
        return None
    p0, p1, p2, p3, p4, p5, a, b, c = (p.price for p in points)
    if not (p2 > p0 and p3 > p1 and p4 > p1 and p5 > p3):
        return None
    w1, w3, w5 = p1 - p0, p3 - p2, p5 - p4
    if min(w1, w3, w5) <= 0 or (w3 < w1 and w3 < w5):
        return None
    r2, r4 = (p1 - p2) / w1, (p3 - p4) / w3
    correction = (p5 - c) / (p5 - p0)
    if not (
        params["wave2_retrace_min"] <= r2 <= params["wave2_retrace_max"]
        and params["wave4_retrace_min"] <= r4 <= params["wave4_retrace_max"]
        and b < p5
        and c <= a
        and c > p4
        and params["correction_retrace_min"]
        <= correction
        <= params["correction_retrace_max"]
    ):
        return None
    return {
        "indices": tuple(p.index for p in points),
        "prices": tuple(p.price for p in points),
        "confirmed_index": points[-1].confirmed_index,
        "confirmed_at": max(p.confirmed_at for p in points),
        "wave2_retrace": r2,
        "wave4_retrace": r4,
        "correction_retrace": correction,
        "target_interval": (
            c + params["target_ratio_min"] * (p5 - p0),
            c + params["target_ratio_max"] * (p5 - p0),
        ),
        "invalidation_price": p4,
        "invalidated_index": None,
    }


_WAVE_MAX_TRANSITIONS = 1_000_000
_WAVE_MAX_STATES = 32_768
_WAVE_MAX_SOLUTIONS = 4_096


class WaveEnumerationLimit(RuntimeError):
    """Fail the computation rather than publish a truncated set as complete."""

    def __init__(self, evidence: tuple[Evidence, ...]):
        super().__init__("wave_enumeration_limit")
        self.evidence = evidence


def _wave_tail_viable(points, params, *, pending):
    """Earlier points are fixed; a pending low only falls, a high only rises."""
    size = len(points)
    last = points[-1].price
    if size == 2:
        return pending or last > points[0].price
    if size == 3:
        p0, p1 = (p.price for p in points[:2])
        retrace = (p1 - last) / (p1 - p0)
        return last > p0 and retrace <= params["wave2_retrace_max"] and (
            pending or retrace >= params["wave2_retrace_min"]
        )
    if size == 4:
        return pending or last > points[1].price
    if size == 5:
        p1, p2, p3 = (p.price for p in points[1:4])
        retrace = (p3 - last) / (p3 - p2)
        return last > p1 and retrace <= params["wave4_retrace_max"] and (
            pending or retrace >= params["wave4_retrace_min"]
        )
    if size == 6:
        p0, p1, p2, p3, p4 = (p.price for p in points[:5])
        w1, w3, w5 = p1 - p0, p3 - p2, last - p4
        return (pending or last > p3) and not (w3 < w1 and w3 < w5)
    if size == 8:
        return last < points[5].price
    if size == 9:
        p0, p4, p5, a = (points[i].price for i in (0, 4, 5, 6))
        retrace = (p5 - last) / (p5 - p0)
        return last > p4 and retrace <= params["correction_retrace_max"] and (
            pending or (last <= a and retrace >= params["correction_retrace_min"])
        )
    return True


def _wave_witnesses(tails, candidates):
    """One longest witness per terminal point; transitions depend only on it."""
    updated = {}
    for points in tails.values():
        for point in candidates:
            if points and points[-1].kind == point.kind:
                sequence = (
                    points[:-1] + (point,) if _extreme(points[-1], point) else points
                )
            else:
                sequence = (points + (point,))[-9:]
            previous = updated.get(sequence[-1], ())
            if (len(sequence), tuple(p.index for p in sequence)) > (
                len(previous), tuple(p.index for p in previous)
            ):
                updated[sequence[-1]] = sequence
    return updated


def _wave(bars, params):
    radius = params["swing_radius"]
    start = max(radius, len(bars) - params["lookback_window"])
    candidate_groups = tuple(
        candidates
        for i in range(start, len(bars) - radius)
        if (candidates := _swing_at(bars, i, radius))
    )
    tails = {None: ()}
    states: set[tuple[TurningPoint, ...]] = set()
    solutions = {}
    max_points = transitions = peak_states = 0
    complete = True
    for candidates in candidate_groups:
        cost = len(candidates) * (len(tails) + len(states))
        if transitions + cost > _WAVE_MAX_TRANSITIONS:
            complete = False
            break
        transitions += cost
        tails = _wave_witnesses(tails, candidates)
        max_points = max(max_points, *(len(s) for s in tails.values()))
        updated = {(p,) for p in candidates if p.kind == "low" and p in tails}
        # Each state is a suffix starting at a possible p0. Dropping an invalid
        # prefix never drops a later start, which is tracked independently.
        for points in states:
            for point in candidates:
                if points[-1].kind == point.kind:
                    sequence = (
                        points[:-1] + (point,)
                        if _extreme(points[-1], point)
                        else points
                    )
                elif len(points) < 9 and _wave_tail_viable(
                    points, params, pending=False
                ):
                    sequence = points + (point,)
                else:
                    continue
                # Do not reject a shallow retracement while its low can still
                # fall into range. Only irreversible tail failures are pruned.
                if not _wave_tail_viable(sequence, params, pending=True):
                    continue
                updated.add(sequence)
                if len(sequence) == 9 and sequence[-1] == point:
                    solution = _wave_solution(sequence, params)
                    if solution is not None:
                        solutions[solution["indices"]] = solution
        states = updated
        peak_states = max(peak_states, len(states))
        if len(states) > _WAVE_MAX_STATES or len(solutions) > _WAVE_MAX_SOLUTIONS:
            complete = False
            break
    ordered = sorted(
        solutions.values() if complete else (),
        key=lambda s: (s["confirmed_at"], s["indices"][0], s["indices"]),
    )
    for solution in ordered:
        solution["invalidated_index"] = next(
            (
                i
                for i in range(solution["confirmed_index"] + 1, len(bars))
                if bars[i].low < solution["invalidation_price"]
            ),
            None,
        )
    hit = any(s["confirmed_index"] == len(bars) - 1 for s in ordered)
    reason = (
        "wave_enumeration_limit"
        if not complete
        else "confirmed_wave_support"
        if hit
        else "no_confirmation_on_last_bar"
        if ordered
        else "insufficient_confirmed_structure"
        if max_points < 9
        else "no_valid_wave_solution"
    )
    return hit, {
        "algorithm": "wave-confirmed-v1",
        "reason": reason,
        "enumeration_complete": complete,
        "solution_count": len(ordered) if complete else None,
        "solutions": ordered if complete else None,
        "enumeration": {
            "transitions": transitions,
            "peak_states": peak_states,
            "limits": {
                "transitions": _WAVE_MAX_TRANSITIONS,
                "states": _WAVE_MAX_STATES,
                "solutions": _WAVE_MAX_SOLUTIONS,
            },
        },
        "swing_evidence": "candidate-groups-and-terminal-witnesses-v1",
        "swing_candidates": tuple(
            tuple(asdict(p) for p in candidates) for candidates in candidate_groups
        ),
        "swings": tuple(
            tuple(asdict(p) for p in sequence)
            for sequence in sorted(
                tails.values(), key=lambda p: tuple((s.index, s.kind) for s in p)
            )
        ),
    }


def _json_default(value):
    if isinstance(value, Decimal):
        return str(value.normalize(context=_decimal_context()))
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unsupported evidence type: {type(value).__name__}")


def _evidence(data):
    return (
        Evidence(name="structural_reason", value=data["reason"]),
        Evidence(
            name="structure",
            value=json.dumps(
                data,
                default=_json_default,
                sort_keys=True,
                separators=(",", ":"),
            ),
        ),
    )


def evaluate_structural(
    strategy_id: str,
    candles: Sequence[Candle],
    parameters: Mapping[str, object] | None = None,
) -> tuple[str, tuple[Evidence, ...]]:
    """Engine hook: input assembly owns calendar, permission and cutoff checks."""
    if strategy_id not in ("ST15", "ST16"):
        raise ValueError("structural strategy must be ST15 or ST16")
    params = validate_parameters(strategy_id, parameters)
    if not candles:
        return "input_unavailable", _evidence({"reason": "missing_candles"})
    with localcontext(_decimal_context()):
        if strategy_id == "ST16":
            hit, data = _wave(_adjusted(candles), params)
            if not data["enumeration_complete"]:
                raise WaveEnumerationLimit(_evidence(data))
        else:
            hit, data = _chan(candles, params)
    return ("hit" if hit else "miss"), _evidence(data)
