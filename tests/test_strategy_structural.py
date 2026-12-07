"""Frozen structural rules: real OHLC fixtures, no mocked recognition."""

import importlib
import importlib.util
import json
import random
from dataclasses import replace
from datetime import timedelta
from decimal import ROUND_UP, Inexact, localcontext
from decimal import Decimal as D

import pytest
from test_strategy_inputs import NOW, bundle, changed

from dragon_radar.strategies.catalog import validate_parameters
from dragon_radar.strategies.engine import evaluate


def structural():
    name = "dragon_radar.strategies.structural"
    assert importlib.util.find_spec(name), "structural evaluator must exist"
    return importlib.import_module(name)


def path(vertices, spacing=4):
    values = [D(str(v)) for v in vertices]
    prices = [values[0] + 2, values[0] + 1]
    for a, b in zip(values, values[1:], strict=False):
        prices.extend(a + (b - a) * i / spacing for i in range(spacing))
    return prices + [values[-1], values[-1] + 1, values[-1] + 2]


def raw_prices(prices):
    raw = bundle(prices)
    return changed(
        raw,
        candles=tuple(changed(b, high=b.close, low=b.close) for b in raw.candles),
    )


def wave_fixture(vertices=None, spacing=4):
    return raw_prices(path(vertices or [10, 20, 15, 35, 27, 45, 32, 38, 31], spacing))


def payload(evidence):
    return json.loads(next(e.value for e in evidence if e.name == "structure"))


def run(sid, raw, parameters=None):
    return structural().evaluate_structural(
        sid, raw.candles, validate_parameters(sid, parameters)
    )


def test_wave_real_engine_positive_exact_targets_and_confirmation():
    structural()
    raw = wave_fixture()
    result = evaluate("ST16", raw)
    assert result.status == "hit"
    assert result.score is None and result.coverage.missing == 0
    data = payload(result.evidence)
    assert data["algorithm"] == "wave-confirmed-v1"
    assert len(data["solutions"]) == 1
    solution = data["solutions"][0]
    assert solution["indices"] == list(range(2, 35, 4))
    assert solution["confirmed_index"] == 36
    assert solution["confirmed_at"] == NOW.isoformat()
    assert list(map(D, solution["target_interval"])) == [D("52.630"), D(66)]
    assert D(solution["invalidation_price"]) == D(27)


@pytest.mark.parametrize(
    "vertices",
    [
        [10, 20, 10, 35, 27, 45, 32, 38, 31],  # wave 2 touches origin
        [10, 20, 15, 35, 20, 45, 32, 38, 31],  # wave 4 overlap
        [10, 20, 15, 23, 21, 32, 25, 28, 24],  # wave 3 shortest
        [10, 20, 19, 35, 27, 45, 32, 38, 31],  # shallow wave 2
        [10, 20, 15, 35, 34, 45, 38, 40, 37],  # shallow wave 4
        [10, 20, 15, 35, 27, 45, 32, 46, 31],  # B above impulse
        [10, 20, 15, 35, 27, 45, 32, 38, 33],  # C above A
        [10, 20, 15, 35, 27, 45, 30, 38, 27],  # C touches invalidation
    ],
)
def test_wave_rejects_constraint_violations(vertices):
    status, evidence = run("ST16", wave_fixture(vertices))
    assert status == "miss"
    assert payload(evidence)["reason"] == "no_valid_wave_solution"


def test_wave_unconfirmed_tail_equal_extreme_and_no_repeated_hit():
    raw = wave_fixture()
    assert run("ST16", changed(raw, candles=raw.candles[:-1]))[0] == "miss"
    equal = list(raw.candles)
    equal[-1] = changed(equal[-1], open="31", high="31", low="31", close="31")
    assert run("ST16", changed(raw, candles=tuple(equal)))[0] == "miss"
    longer = raw_prices(path([10, 20, 15, 35, 27, 45, 32, 38, 31]) + [D(34)])
    status, evidence = run("ST16", longer)
    assert status == "miss"
    assert len(payload(evidence)["solutions"]) == 1
    assert payload(evidence)["reason"] == "no_confirmation_on_last_bar"


def test_wave_multiple_solutions_retained_and_invalidation_recorded():
    prices = path([10, 20, 15, 35, 27, 45, 32, 38, 31])
    prices += [p + 50 for p in path([10, 20, 15, 35, 27, 45, 32, 38, 31])]
    status, evidence = run("ST16", raw_prices(prices))
    data = payload(evidence)
    assert status == "hit"
    assert len(data["solutions"]) == 2
    assert [s["indices"][0] for s in data["solutions"]] == [2, 39]
    broken = raw_prices(prices + [D(26)])
    status, evidence = run("ST16", broken)
    assert status == "miss"
    assert all(s["invalidated_index"] == 74 for s in payload(evidence)["solutions"])


def test_wave_lookback_boundaries_and_parameter_use():
    raw = wave_fixture()
    assert run("ST16", raw, {"lookback_window": 35})[0] == "hit"
    assert run("ST16", raw, {"lookback_window": 34})[0] == "miss"
    assert run("ST16", raw, {"wave2_retrace_min": ".500001"})[0] == "miss"
    status, evidence = run("ST16", raw, {"target_ratio_min": ".5"})
    assert status == "hit"
    assert D(payload(evidence)["solutions"][0]["target_interval"][0]) == D("48.5")


def test_wave_adjusts_all_ohlc_once_and_decimal_context_is_independent():
    raw = wave_fixture()
    baseline = run("ST16", raw)
    bars = tuple(
        changed(
            b,
            **{
                name: getattr(b, name) / (2 if i % 2 else 4)
                for name in ("open", "high", "low", "close")
            },
            adjustment_factor=2 if i % 2 else 4,
        )
        for i, b in enumerate(raw.candles)
    )
    adjusted = changed(raw, candles=bars)
    assert run("ST16", adjusted) == baseline
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_UP
        context.traps[Inexact] = True
        assert run("ST16", adjusted) == baseline


def test_wave_engine_future_mutation_and_missing_calendar():
    structural()
    raw = wave_fixture()
    expected = evaluate("ST16", raw)
    future = changed(
        raw.candles[-1],
        end_at=NOW + timedelta(days=1),
        available_at=NOW + timedelta(days=1),
        trade_date=NOW.date() + timedelta(days=1),
        open="1",
        high="1",
        low="1",
        close="1",
    )
    assert evaluate("ST16", changed(raw, candles=raw.candles + (future,))) == expected
    delayed = changed(raw.candles[-1], available_at=NOW + timedelta(seconds=1))
    for bars in (raw.candles[:-1], raw.candles[:-1] + (delayed,)):
        result = evaluate("ST16", changed(raw, candles=bars))
        assert result.status == "input_unavailable"
        assert result.coverage.missing > 0 and result.reasons


@pytest.mark.parametrize("sid", ["ST15", "ST16"])
def test_empty_data_differs_from_complete_insufficient_structure(sid):
    status, evidence = run(sid, changed(bundle(), candles=()))
    assert status == "input_unavailable"
    assert payload(evidence)["reason"] == "missing_candles"
    status, evidence = run(sid, raw_prices([D(10)] * 10))
    assert status == "miss"
    assert payload(evidence)["reason"] == "insufficient_confirmed_structure"


def test_normalization_direction_unknown_containment_clamp_and_lineage():
    module = structural()
    raw = bundle([D(5)] * 4)
    bars = tuple(
        changed(b, low=str(lo), high=str(hi), open=str(op), close=str(cl))
        for b, (lo, hi, op, cl) in zip(
            raw.candles,
            [(1, 10, 1, 10), (2, 9, 2, 9), (3, 8, 3, 8), (4, 11, 4, 11)],
            strict=True,
        )
    )
    assert module.normalize_candles(bars[:3]).direction == 0
    normalized = module.normalize_candles(bars)
    assert normalized.direction == 1
    assert len(normalized.bars) == 2
    first = normalized.bars[0]
    assert (first.low, first.high, first.open, first.close) == (D(3), D(10), D(3), D(8))
    assert (first.raw_start, first.raw_end) == (0, 2)
    assert first.available_at == bars[2].available_at


def test_normalization_down_direction_and_strict_fractals():
    module = structural()
    raw = raw_prices([D(v) for v in (10, 12, 11, 8, 9)])
    normalized = module.normalize_candles(raw.candles)
    fractals = module.confirmed_fractals(normalized.bars)
    assert [(f.kind, f.index, f.confirmed_index) for f in fractals] == [
        ("high", 1, 2),
        ("low", 3, 4),
    ]
    equal = list(normalized.bars)
    equal[2] = replace(equal[2], high=D(12))
    assert all(f.kind != "high" for f in module.confirmed_fractals(equal))


@pytest.mark.parametrize(
    "vertices,hit",
    [
        ([10, 20, "16.18", 35, 27, 45, 32, 38, 31], True),
        ([10, 20, "16.18001", 35, 27, 45, 32, 38, 31], False),
        ([10, 20, "12.14", 35, 27, 45, 32, 38, 31], True),
        ([10, 20, "12.13999", 35, 27, 45, 32, 38, 31], False),
        ([10, 20, 15, 35, "30.28", 45, 32, 38, 31], True),
        ([10, 20, 15, 35, "30.28001", 45, 32, 38, 31], False),
        ([10, 20, 15, 35, 25, 45, 32, 38, 31], True),
        ([10, 20, 15, 35, "24.99999", 45, 32, 38, 31], False),
        ([10, 20, 15, 35, 27, 45, 38, 40, "36.74"], True),
        ([10, 20, 15, 35, 27, 45, 38, 40, "36.74001"], False),
        ([10, 12, 11, 30, 21, 45, 25, 35, "23.37"], True),
        ([10, 12, 11, 30, 21, 45, 25, 35, "23.36999"], False),
        ([10, 20, 15, 35, 27, 45, 31, 38, 31], True),
    ],
)
def test_wave_frozen_closed_boundaries(vertices, hit):
    assert (run("ST16", wave_fixture(vertices))[0] == "hit") is hit


@pytest.mark.parametrize("scope", ["E", "M"])
def test_wave_engine_etf_and_minute_positive(scope):
    structural()
    raw = wave_fixture()
    if scope == "E":
        raw = changed(
            raw,
            security_states=tuple(
                changed(s, security_type="etf") for s in raw.security_states
            ),
            candles=tuple(
                changed(b, price_unit="currency_per_fund_unit", volume_unit="fund_unit")
                for b in raw.candles
            ),
        )
    else:
        ends = tuple(
            NOW - timedelta(minutes=len(raw.candles) - 1 - i)
            for i in range(len(raw.candles))
        )
        raw = changed(
            raw,
            candles=tuple(
                changed(
                    b,
                    end_at=end,
                    available_at=end,
                    trade_date=NOW.date(),
                    timeframe="minute",
                    batch_id=f"batch-{i}",
                )
                for i, (b, end) in enumerate(zip(raw.candles, ends, strict=True))
            ),
            calendar=changed(raw.calendar, timeframe="minute", end_times=ends),
        )
    assert evaluate("ST16", raw).status == "hit"


def test_stroke_spacing_same_type_extreme_tie_and_illegal_direction():
    module = structural()

    def point(kind, index, price):
        return module.TurningPoint(kind, index, D(price), index, index + 1, NOW)

    points = (
        point("low", 1, 10),
        point("high", 4, 15),  # too close
        point("low", 5, 9),
        point("low", 6, 9),  # earlier tie
        point("high", 9, 8),  # illegal price direction
        point("high", 10, 20),
        point("low", 14, 12),
    )
    strokes, tail = module.confirmed_strokes(points)
    assert [(s.start.index, s.end.index) for s in strokes] == [(5, 10), (10, 14)]
    assert [s.direction for s in strokes] == [1, -1]
    assert [s.confirmed_index for s in strokes] == [11, 15]
    assert tail.index == 14
    assert module.confirmed_strokes(points[:2])[0] == ()


def test_strokes_formed_from_ohlc_fractals_not_synthetic_points():
    module = structural()
    raw = raw_prices(path([10, 20, 15, 30]))
    fractals = module.confirmed_fractals(module.normalize_candles(raw.candles).bars)
    strokes, _ = module.confirmed_strokes(fractals)
    assert [(s.start.price, s.end.price) for s in strokes] == [
        (D(10), D(20)),
        (D(20), D(15)),
    ]


def strokes_from_prices(vertices, spacing=4):
    module = structural()
    # Confirm either kind of final endpoint with one right-hand bar.
    prices = path(vertices, spacing)[:-2]
    prices.append(prices[-1] + (1 if vertices[-1] < vertices[-2] else -1))
    raw = raw_prices(prices)
    fractals = module.confirmed_fractals(module.normalize_candles(raw.candles).bars)
    return module.confirmed_strokes(fractals)[0]


def test_segments_need_overlap_break_and_followthrough_not_just_three_strokes():
    module = structural()
    strokes = strokes_from_prices([10, 20, 15, 25, 8, 18, 6])
    assert len(strokes) == 6
    for count in (3, 4, 5):
        segments, tail = module.confirmed_segments(strokes[:count])
        assert segments == ()
        assert tail is not None
    segments, tail = module.confirmed_segments(strokes)
    assert [(s.start.price, s.end.price) for s in segments] == [
        (D(10), D(25)),
        (D(25), D(6)),
    ]
    assert all(s.confirmed_index == strokes[-1].confirmed_index for s in segments)
    assert tail is None
    no_overlap = strokes_from_prices([10, 20, 5, 8])
    assert len(no_overlap) == 3
    assert module.confirmed_segments(no_overlap)[0] == ()


@pytest.mark.parametrize("last", [8, 9])
def test_segment_followthrough_is_strict(last):
    segments, tail = structural().confirmed_segments(
        strokes_from_prices([10, 20, 15, 25, 8, 18, last])
    )
    assert segments == ()
    assert tail is not None


def segment(start, end, start_index, end_index, confirmed_index=None):
    module = structural()
    direction = 1 if end > start else -1
    a = module.TurningPoint(
        "low" if direction == 1 else "high",
        start_index,
        D(str(start)),
        start_index,
        start_index + 1,
        NOW,
    )
    b = module.TurningPoint(
        "high" if direction == 1 else "low",
        end_index,
        D(str(end)),
        end_index,
        end_index + 1,
        NOW,
    )
    return module.Segment(
        a,
        b,
        direction,
        end_index + 1 if confirmed_index is None else confirmed_index,
        NOW,
    )


def test_centers_fixed_bounds_strict_intersection_and_disjoint_restart():
    module = structural()
    segments = (
        segment(10, 25, 0, 12),
        segment(25, 6, 12, 24),
        segment(6, 21, 24, 36),
        segment(21, 4, 36, 48),
        segment(30, 40, 48, 60),
        segment(40, 32, 60, 72),
        segment(32, 42, 72, 84),
    )
    centers = module.confirmed_centers(segments)
    assert [(c.low, c.high) for c in centers] == [(D(10), D(21)), (D(32), D(40))]
    assert centers[0].segment_indices == (0, 1, 2, 3)
    assert centers[0].confirmed_index == 37
    touching = (segment(1, 2, 0, 12), segment(3, 2, 12, 24), segment(2, 4, 24, 36))
    assert module.confirmed_centers(touching) == ()


def signal_segments():
    return (
        segment(20, 40, 0, 12),
        segment(40, 10, 12, 24),
        segment(10, 35, 24, 36),
        segment(35, 8, 36, 60),
        segment(8, 30, 60, 72),
        segment(30, 9, 72, 84),
    )


@pytest.mark.parametrize("mirror", [False, True])
def test_first_and_second_points_confirm_after_following_structure(mirror):
    module = structural()
    segments = signal_segments()
    if mirror:
        segments = tuple(
            segment(
                100 - s.start.price,
                100 - s.end.price,
                s.start.raw_index,
                s.end.raw_index,
            )
            for s in segments
        )
    next_stroke = module.Stroke(
        segments[-1].end,
        segment(9 if not mirror else 91, 20 if not mirror else 80, 84, 88).end,
        -1 if mirror else 1,
        89,
        NOW,
    )
    centers = module.confirmed_centers(segments)
    before = module.confirmed_points(segments[:4], (), centers)
    assert before == ()
    points = module.confirmed_points(segments, (next_stroke,), centers)
    side = "sell" if mirror else "buy"
    assert [(p["kind"], p["confirmed_index"]) for p in points] == [
        (f"{side}1", 73),
        (f"{side}2", 89),
    ]
    assert points[0]["raw_index"] == 60
    assert points[1]["raw_index"] == 84


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("pullback,expected", [(36, True), (35, False), (34, False)])
def test_third_point_strict_center_boundary_and_symmetric_sell(
    mirror, pullback, expected
):
    module = structural()
    segments = signal_segments()[:3] + (
        segment(35, 22, 36, 48),
        segment(22, 50, 48, 60),
        segment(50, pullback, 60, 72),
    )
    if mirror:
        segments = tuple(
            segment(
                100 - s.start.price,
                100 - s.end.price,
                s.start.raw_index,
                s.end.raw_index,
            )
            for s in segments
        )
    last = segments[-1].end
    end = segment(last.price, last.price + (-5 if mirror else 5), 72, 76).end
    stroke = module.Stroke(last, end, -1 if mirror else 1, 77, NOW)
    points = module.confirmed_points(
        segments, (stroke,), module.confirmed_centers(segments)
    )
    third = [p for p in points if p["kind"].endswith("3")]
    assert bool(third) is expected
    if expected:
        assert third[0]["kind"] == ("sell3" if mirror else "buy3")
        assert third[0]["confirmed_index"] == 77
        assert third[0]["raw_index"] == 72
    assert (
        module.confirmed_points(segments, (), module.confirmed_centers(segments)) == ()
    )


def chan_fixture():
    vertices = [10, 20, 15, 25, 8, 18, 6, 16, 11, 21, 5, 14, 4, 14, 9, 19, 3, 12, 2]
    return raw_prices(path(vertices)[:-1])


def test_chan_real_engine_buy_confirmation_not_pivot_or_tail():
    raw = chan_fixture()
    result = evaluate("ST15", raw)
    assert result.status == "hit"
    assert result.score is None and result.coverage.missing == 0
    data = payload(result.evidence)
    assert data["algorithm"] == "chan-confirmed-v1"
    assert len(data["segments"]) == 6
    assert D(data["centers"][0]["low"]) == D(10)
    assert D(data["centers"][0]["high"]) == D(21)
    buys = [p for p in data["points"] if p["kind"] == "buy1"]
    assert len(buys) == 1
    assert buys[0]["raw_index"] == 50
    assert buys[0]["confirmed_index"] == len(raw.candles) - 1 == 75
    assert buys[0]["confirmed_at"] == NOW.isoformat()
    assert run("ST15", changed(raw, candles=raw.candles[:-1]))[0] == "miss"
    longer = raw_prices([b.close for b in raw.candles] + [D(4)])
    status, evidence = run("ST15", longer)
    assert status == "miss"
    assert payload(evidence)["points"] == []
    assert payload(evidence)["point_history"][0]["confirmed_index"] == 75


@pytest.mark.parametrize(
    "sid,fixture", [("ST15", chan_fixture), ("ST16", wave_fixture)]
)
def test_structural_pit_permissions_calendar_and_future_invariance(sid, fixture):
    raw = fixture()
    baseline = evaluate(sid, raw)
    assert baseline.status == "hit"
    for i in (0, len(raw.candles) // 2, len(raw.candles) - 1):
        bars = raw.candles[:i] + raw.candles[i + 1 :]
        result = evaluate(sid, changed(raw, candles=bars))
        assert result.status == "input_unavailable"
        assert result.coverage.missing > 0
    delayed = changed(raw.candles[-1], available_at=NOW + timedelta(seconds=1))
    assert (
        evaluate(sid, changed(raw, candles=raw.candles[:-1] + (delayed,))).status
        == "input_unavailable"
    )
    denied = changed(raw, grants=tuple(changed(g, compute=False) for g in raw.grants))
    assert evaluate(sid, denied).status == "input_unavailable"
    for value in ("1", "1000"):
        future = changed(
            raw.candles[-1],
            end_at=NOW + timedelta(days=1),
            available_at=NOW + timedelta(days=1),
            trade_date=NOW.date() + timedelta(days=1),
            open=value,
            high=value,
            low=value,
            close=value,
        )
        assert evaluate(sid, changed(raw, candles=raw.candles + (future,))) == baseline


def test_chan_prefix_replay_never_backfills_or_rewrites_points():
    raw = chan_fixture()
    history = []
    for end in range(1, len(raw.candles) + 1):
        _, evidence = run("ST15", changed(raw, candles=raw.candles[:end]))
        data = payload(evidence)
        assert data["point_history"][: len(history)] == history
        assert all(p["confirmed_index"] == end - 1 for p in data["points"])
        history = data["point_history"]
    assert history


def test_wave_outside_bar_preserves_both_interpretations_without_same_bar_order():
    raw = wave_fixture()
    bars = list(raw.candles)
    # B can independently be interpreted as a high or a low, but not both in
    # one ordered path. The high interpretation still gives the valid solution.
    bars[30] = changed(bars[30], low="28")
    status, evidence = run("ST16", changed(raw, candles=tuple(bars)))
    assert status == "hit"
    data = payload(evidence)
    assert len(data["swings"]) == 2
    for sequence in data["swings"]:
        assert len({p["index"] for p in sequence}) == len(sequence)
    assert data["solutions"][0]["indices"] == list(range(2, 35, 4))


@pytest.mark.parametrize("scope", ["E", "M"])
def test_chan_engine_etf_minute_positive(scope):
    raw = chan_fixture()
    if scope == "E":
        raw = changed(
            raw,
            security_states=tuple(
                changed(s, security_type="etf") for s in raw.security_states
            ),
            candles=tuple(
                changed(b, price_unit="currency_per_fund_unit", volume_unit="fund_unit")
                for b in raw.candles
            ),
        )
    else:
        ends = tuple(
            NOW - timedelta(minutes=len(raw.candles) - 1 - i)
            for i in range(len(raw.candles))
        )
        raw = changed(
            raw,
            candles=tuple(
                changed(
                    b,
                    end_at=end,
                    available_at=end,
                    trade_date=NOW.date(),
                    timeframe="minute",
                    batch_id=f"batch-{i}",
                )
                for i, (b, end) in enumerate(zip(raw.candles, ends, strict=True))
            ),
            calendar=changed(raw.calendar, timeframe="minute", end_times=ends),
        )
    assert evaluate("ST15", raw).status == "hit"


def test_chan_adjustment_and_hostile_decimal_context_and_sell_only_miss():
    raw = chan_fixture()
    expected = run("ST15", raw)
    bars = tuple(
        changed(
            bar,
            **{k: getattr(bar, k) / 4 for k in ("open", "high", "low", "close")},
            adjustment_factor=4,
        )
        for bar in raw.candles
    )
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_UP
        context.traps[Inexact] = True
        assert run("ST15", changed(raw, candles=bars)) == expected
    mirrored = raw_prices([100 - b.close for b in raw.candles])
    status, evidence = run("ST15", mirrored)
    assert status == "miss"
    assert payload(evidence)["reason"] == "confirmed_chan_sell"
    assert [p["kind"] for p in payload(evidence)["points"]] == ["sell1"]


@pytest.mark.parametrize(
    "end,end_index,expected",
    [(10, 60, False), (8, 60, True), (8, 46, False), (5, 48, False)],
)
def test_first_point_requires_new_extreme_and_strictly_weaker_raw_bar_speed(
    end,
    end_index,
    expected,
):
    module = structural()
    segments = signal_segments()[:3] + (
        segment(35, end, 36, end_index),
        segment(end, 30, end_index, end_index + 12),
    )
    points = module.confirmed_points(segments, (), module.confirmed_centers(segments))
    assert any(p["kind"] == "buy1" for p in points) is expected


@pytest.mark.parametrize("low", [8, 7])
def test_second_point_cannot_touch_first_low_or_rescue_failed_first_pullback(low):
    module = structural()
    segments = signal_segments()[:5] + (
        segment(30, low, 72, 84),
        segment(low, 31, 84, 96),
        segment(31, 9, 96, 108),
    )
    strokes = (
        module.Stroke(
            segments[-1].end,
            segment(9, 20, 108, 112).end,
            1,
            113,
            NOW,
        ),
    )
    points = module.confirmed_points(
        segments, strokes, module.confirmed_centers(segments)
    )
    assert not any(p["kind"] == "buy2" for p in points)


def test_wave_invalidation_is_strict_and_retains_original_solution():
    prices = path([10, 20, 15, 35, 27, 45, 32, 38, 31])
    for price, invalidated in [(D(27), None), (D("26.999"), len(prices))]:
        raw = raw_prices(prices + [price])
        prefix = changed(raw, candles=raw.candles[:-1])
        original = payload(run("ST16", prefix)[1])["solutions"][0]
        status, evidence = run("ST16", raw)
        solution = payload(evidence)["solutions"][0]
        assert status == "miss"
        assert solution == {**original, "invalidated_index": invalidated}


def test_structural_rejects_wrong_strategy_id():
    with pytest.raises(ValueError, match="ST15 or ST16"):
        structural().evaluate_structural("ST14", ())


@pytest.mark.parametrize(
    "kind,vertices,pivot,confirmation",
    [
        (
            "2",
            [
                110,
                120,
                115,
                125,
                108,
                118,
                106,
                116,
                111,
                121,
                105,
                114,
                104,
                114,
                99,
                102,
                98,
                115,
                103,
                117,
                105,
                110,
                "104.5",
                118,
                108,
                120,
                110,
                122,
            ],
            90,
            111,
        ),
        (
            "3",
            [
                110,
                120,
                115,
                125,
                108,
                118,
                106,
                116,
                101,
                104,
                100,
                117,
                105,
                119,
                117,
                118,
                "116.5",
                120,
                "117.5",
                121,
                118,
                122,
            ],
            66,
            87,
        ),
    ],
)
@pytest.mark.parametrize("mirror", [False, True])
def test_second_third_points_from_real_ohlc_with_symmetric_sells(
    kind,
    vertices,
    pivot,
    confirmation,
    mirror,
):
    prices = path(vertices)[:-2]
    prices.append(prices[-1] - 1)
    if mirror:
        prices = [300 - p for p in prices]
    raw = raw_prices(prices)
    result = evaluate("ST15", raw)
    assert result.status == ("miss" if mirror else "hit")
    points = payload(result.evidence)["points"]
    point = next(p for p in points if p["kind"] == ("sell" if mirror else "buy") + kind)
    assert point["raw_index"] == pivot
    assert point["confirmed_index"] == confirmation == len(prices) - 1
    assert point["confirmed_at"] == NOW.isoformat()
    before = payload(run("ST15", changed(raw, candles=raw.candles[:-1]))[1])
    assert not any(p["kind"] == point["kind"] for p in before["points"])


def test_wave_solution_confirmation_includes_all_swing_availability():
    prices = path([10, 20, 15, 35, 27, 45, 32, 38, 31]) + [D(34)]
    raw = raw_prices(prices)
    bars = list(raw.candles)
    bars[2] = changed(bars[2], available_at=NOW)
    result = evaluate("ST16", changed(raw, candles=tuple(bars)))
    assert result.status == "miss"
    solution = payload(result.evidence)["solutions"][0]
    assert solution["confirmed_index"] == 36
    assert solution["confirmed_at"] == NOW.isoformat()


def test_segment_same_direction_extension_uses_latest_extreme():
    strokes = strokes_from_prices([10, 20, 15, 25, 16, 30, 8, 18, 6])
    segments, tail = structural().confirmed_segments(strokes)
    assert tail is None
    assert [(s.start.price, s.end.price) for s in segments] == [
        (D(10), D(30)),
        (D(30), D(6)),
    ]
    assert segments[0].confirmed_index == strokes[-1].confirmed_index


def test_chan_later_containment_cannot_rewrite_an_emitted_point():
    raw = chan_fixture()
    original = payload(run("ST15", raw)[1])["point_history"]
    extra = changed(
        raw.candles[-1],
        end_at=NOW + timedelta(days=1),
        available_at=NOW + timedelta(days=1),
        trade_date=NOW.date() + timedelta(days=1),
        open="3",
        high="20",
        low="1",
        close="4",
    )
    _, evidence = run("ST15", changed(raw, candles=raw.candles + (extra,)))
    data = payload(evidence)
    assert data["point_history"][: len(original)] == original
    assert not any(p["kind"] == "buy1" and p["raw_index"] == 50 for p in data["points"])


@pytest.mark.parametrize("mirror", [False, True])
def test_second_point_inherits_late_first_point_confirmation(mirror):
    vertices = [
        110, 120, 115, 125, 108, 118, 106, 116, 111, 121, 105, 114, 104, 114,
        99, 102, 98, 115, 103, 117, 105, 110, D("104.5"), 118, 108, 120, 110, 122,
    ]
    prices = path(vertices)[:-2]
    prices.extend([prices[-1] - 1, prices[-1] - 2])
    if mirror:
        prices = [300 - p for p in prices]
    raw = raw_prices(prices)
    bars = list(raw.candles)
    bars[53] = changed(bars[53], available_at=NOW)
    result = evaluate("ST15", changed(raw, candles=tuple(bars)))
    assert result.coverage.missing == 0
    history = payload(result.evidence)["point_history"]
    side = "sell" if mirror else "buy"
    first = next(p for p in history if p["kind"] == side + "1")
    second = next(p for p in history if p["kind"] == side + "2")
    assert (first["confirmed_index"], second["confirmed_index"]) == (79, 111)
    assert second["confirmed_at"] == first["confirmed_at"] == NOW.isoformat()


@pytest.mark.parametrize("mirror", [False, True])
def test_segment_reversal_after_internal_non_extreme_stroke(mirror):
    prices = path([10, 25, 15, 20, 8, 18, 6])[:-1]
    if mirror:
        prices = [100 - p for p in prices]
    module = structural()
    raw = raw_prices(prices)
    fractals = module.confirmed_fractals(module.normalize_candles(raw.candles).bars)
    strokes, _ = module.confirmed_strokes(fractals)
    assert len(strokes) == 6
    for end in (3, 4, 5):
        assert module.confirmed_segments(strokes[:end])[0] == ()
    segments, tail = module.confirmed_segments(strokes)
    expected = [(10, 25), (25, 6)]
    if mirror:
        expected = [(100 - a, 100 - b) for a, b in expected]
    assert [(s.start.price, s.end.price) for s in segments] == expected
    assert tail is None
    assert all(s.confirmed_index == strokes[-1].confirmed_index for s in segments)


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("tie", [False, True])
def test_containment_fractal_tracks_extreme_source_not_group_tail(mirror, tie):
    intervals = [(5, 8), (9, 15), (10, 15 if tie else 14), (6, 9)]
    if mirror:
        intervals = [(30 - hi, 30 - lo) for lo, hi in intervals]
    raw = bundle([D(10)] * 4)
    bars = tuple(
        changed(b, open=str(lo), close=str(hi), low=str(lo), high=str(hi))
        for b, (lo, hi) in zip(raw.candles, intervals, strict=True)
    )
    module = structural()
    normalized = module.normalize_candles(bars)
    assert (normalized.bars[1].raw_start, normalized.bars[1].raw_end) == (1, 2)
    point, = module.confirmed_fractals(normalized.bars)
    assert point.kind == ("low" if mirror else "high")
    assert point.price == D(15)
    assert point.raw_index == 1
    assert point.confirmed_index == 3
    assert point.confirmed_at == bars[3].available_at


def outside_fixture(count):
    raw = raw_prices([D(15)] * count)
    return changed(
        raw,
        candles=tuple(
            changed(b, high="20", low="10") if i % 3 == 2
            else changed(b, high="16", low="14")
            for i, b in enumerate(raw.candles)
        ),
    )


def test_wave_outside_no_solution_does_not_expand_invalid_path_evidence():
    result = evaluate("ST16", outside_fixture(26))
    assert result.status == "miss" and result.coverage.missing == 0
    data = payload(result.evidence)
    assert data["solutions"] == []
    encoded = next(e.value for e in result.evidence if e.name == "structure")
    # A safety regression bound for this tiny fixture, not a product SLA.
    assert len(encoded.encode()) < 50_000


def test_wave_multiple_solutions_sorted_by_actual_availability():
    base = path([10, 20, 15, 35, 27, 45, 32, 38, 31])
    raw = raw_prices(base + [p + 50 for p in base] + [D(84)])
    bars = list(raw.candles)
    bars[2] = changed(bars[2], available_at=NOW)
    result = evaluate("ST16", changed(raw, candles=tuple(bars)))
    assert result.coverage.missing == 0
    solutions = payload(result.evidence)["solutions"]
    assert len(solutions) == 2
    assert [s["indices"][0] for s in solutions] == [39, 2]
    assert [s["confirmed_index"] for s in solutions] == [73, 36]
    assert solutions[0]["confirmed_at"] < solutions[1]["confirmed_at"]


def exhaustive_wave_solutions(raw, params):
    """Small-fixture oracle: expand every interpretation, with no prefix pruning."""
    module = structural()
    bars = module._adjusted(raw.candles)
    radius = params["swing_radius"]
    start = max(radius, len(bars) - params["lookback_window"])
    paths = {()}
    solutions = {}
    for i in range(start, len(bars) - radius):
        candidates = module._swing_at(bars, i, radius)
        if not candidates:
            continue
        updated = set()
        for points in paths:
            for point in candidates:
                if points and point.kind == points[-1].kind:
                    more_extreme = (
                        point.price > points[-1].price if point.kind == "high"
                        else point.price < points[-1].price
                    )
                    sequence = points[:-1] + (point,) if more_extreme else points
                else:
                    sequence = points + (point,)
                sequence = sequence[-9:]
                updated.add(sequence)
                if sequence[-1] == point:
                    solution = module._wave_solution(sequence, params)
                    if solution is not None:
                        solutions[solution["indices"]] = solution
        paths = updated
    ordered = sorted(
        solutions.values(),
        key=lambda s: (s["confirmed_at"], s["indices"][0], s["indices"]),
    )
    for solution in ordered:
        solution["invalidated_index"] = next(
            (
                i for i in range(solution["confirmed_index"] + 1, len(bars))
                if bars[i].low < solution["invalidation_price"]
            ),
            None,
        )
    return json.loads(json.dumps(ordered, default=module._json_default))


@pytest.mark.parametrize("seed", range(24))
def test_wave_bounded_enumeration_matches_exhaustive_ohlc_oracle(seed):
    rng = random.Random(seed)
    raw = wave_fixture()
    bars = list(raw.candles)
    for i in range(2, len(bars) - 2, 4):
        if rng.choice((False, True)):
            neighborhood = bars[i - 2:i + 3]
            bars[i] = changed(
                bars[i],
                high=max(b.high for b in neighborhood) + rng.randrange(1, 4),
                low=min(b.low for b in neighborhood) - rng.randrange(1, 4),
            )
    raw = changed(raw, candles=tuple(bars))
    params = validate_parameters("ST16", None)
    with localcontext(structural()._decimal_context()):
        expected = exhaustive_wave_solutions(raw, params)
    status, evidence = run("ST16", raw)
    actual = payload(evidence)["solutions"]
    assert actual == expected
    assert status == (
        "hit" if any(s["confirmed_index"] == len(bars) - 1 for s in expected)
        else "miss"
    )


@pytest.mark.parametrize(
    "limit",
    ["_WAVE_MAX_TRANSITIONS", "_WAVE_MAX_STATES", "_WAVE_MAX_SOLUTIONS"],
)
def test_wave_budget_exhaustion_is_explicit_not_false_no_solution(monkeypatch, limit):
    # Only lower the work budget; recognition and real OHLC stay untouched.
    monkeypatch.setattr(structural(), limit, 0, raising=False)
    with pytest.raises(RuntimeError, match="wave_enumeration_limit") as error:
        evaluate("ST16", wave_fixture())
    data = payload(error.value.evidence)
    assert data["reason"] == "wave_enumeration_limit"
    assert data["enumeration_complete"] is False
    assert data["solutions"] is None
    assert data["solution_count"] is None


@pytest.mark.parametrize(
    "begin,lows,pivot,replacement",
    [(7, [19, 18, 19, 19, 15, 19], 2, 11), (15, [34, 32, 34, 34, 27, 34], 4, 19)],
)
def test_wave_pending_shallow_tail_can_recover_without_losing_solution(
    begin, lows, pivot, replacement
):
    raw = wave_fixture()
    bars = list(raw.candles)
    high = str(max(lows))
    for i, low in enumerate(lows, begin):
        bars[i] = changed(bars[i], high=high, low=str(low), open=high, close=high)
    raw = changed(raw, candles=tuple(bars))
    params = validate_parameters("ST16", None)
    with localcontext(structural()._decimal_context()):
        expected = exhaustive_wave_solutions(raw, params)
    result = evaluate("ST16", raw)
    assert result.status == "hit"
    data = payload(result.evidence)
    assert data["enumeration_complete"] is True
    assert data["solution_count"] == 1
    assert data["solutions"] == expected
    assert data["solutions"][0]["indices"][pivot] == replacement


def test_wave_outside_interpretations_preserve_original_and_updated_c_solutions():
    raw = raw_prices(
        path([10, 20, 15, 35, 27, 45, 32, 38, 31]) + [D(32), D(30), D(32), D(33)]
    )
    bars = list(raw.candles)
    bars[30] = changed(bars[30], low="28")
    for i in range(31, len(bars)):
        bars[i] = changed(bars[i], high="37")
    raw = changed(raw, candles=tuple(bars))
    params = validate_parameters("ST16", None)
    with localcontext(structural()._decimal_context()):
        expected = exhaustive_wave_solutions(raw, params)
    result = evaluate("ST16", raw)
    data = payload(result.evidence)
    assert result.status == "hit"
    assert data["enumeration_complete"] is True
    assert data["solution_count"] == 2
    assert data["solutions"] == expected
    assert [s["indices"][-1] for s in data["solutions"]] == [34, 38]


def test_wave_complete_outside_no_solution_is_distinct_from_budget_failure():
    result = evaluate("ST16", outside_fixture(32))
    data = payload(result.evidence)
    assert result.status == "miss"
    assert data["reason"] == "no_valid_wave_solution"
    assert data["enumeration_complete"] is True
    assert data["solutions"] == []
    assert data["solution_count"] == 0
