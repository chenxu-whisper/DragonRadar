from decimal import ROUND_DOWN, Inexact, localcontext
from decimal import Decimal as D

import pytest

from dragon_radar.strategies.indicators import (
    ema,
    ema_series,
    ma,
    macd,
    maximum_drawdown,
    momentum,
    rank_percentiles,
    rsi,
    volatility,
    volume_ratio,
)


def test_ma_and_seeded_ema():
    values = tuple(map(D, ("1", "2", "3", "4", "8")))
    assert ma(values, 3) == D(5)
    assert ema_series(values, 3) == (None, None, D(2), D(3), D("5.5"))
    assert ema(values, 3) == D("5.5")


@pytest.mark.parametrize(
    "value,expected",
    [
        (tuple(D(10) for _ in range(30)), D(50)),
        (tuple(D(i) for i in range(1, 31)), D(100)),
        (tuple(D(i) for i in range(30, 0, -1)), D(0)),
    ],
)
def test_rsi_constant_rising_falling(value, expected):
    assert rsi(value) == expected


def test_wilder_seed_and_recursion():
    assert rsi(tuple(map(D, ("10", "12", "11"))), 2) == D(
        "66.66666666666666666666666666666667"
    )
    assert rsi(tuple(map(D, ("10", "12", "11", "12"))), 2) == D(80)


def test_macd_full_alignment_and_minimum_history():
    assert macd((D(10),) * 33) is None
    assert macd((D(10),) * 34).model_dump() == {
        "dif": D(0),
        "dea": D(0),
        "histogram": D(0),
    }
    point = macd(tuple(D(i) for i in range(1, 35)))
    assert (point.dif, point.dea, point.histogram) == (D(7), D(7), D(0))


def test_volume_base_excludes_current():
    assert volume_ratio((D(10),) * 5 + (D(30),)) == D(3)
    assert volume_ratio((D(0),) * 5 + (D(30),)) is None
    assert volume_ratio((D(10),) * 5) is None
    assert volume_ratio((D(10),) * 5 + (D(0),)) == D(0)


def test_momentum_volatility_and_drawdown():
    prices = tuple(map(D, ("4", "6", "3")))
    assert momentum(prices, 2) == D("-0.25")
    assert volatility(prices, 2) == D("0.5")
    assert maximum_drawdown(prices, 3) == D("0.5")
    assert volatility((D(10),) * 21, 20) == D(0)
    assert maximum_drawdown(tuple(map(D, ("1", "2", "3"))), 3) == D(0)


@pytest.mark.parametrize("fn", [ma, ema, rsi, momentum, volatility, maximum_drawdown])
def test_short_history_is_unavailable(fn):
    assert fn((D(10),), 2) is None


def test_ranks_ties_complete_pool_and_stable_order():
    assert rank_percentiles({"c": D(2), "b": D(1), "a": D(1)}) == {
        "a": D(".25"),
        "b": D(".25"),
        "c": D(1),
    }
    assert rank_percentiles({"a": D(1), "b": None}) is None
    assert rank_percentiles({"a": D(1)}) is None
    assert rank_percentiles({"a": D(1), "b": D(1)}) == {"a": D(".5"), "b": D(".5")}
    assert rank_percentiles({"a": D(1), "b": D(2)}, ("a", "b", "c")) is None


@pytest.mark.parametrize("bad", [1.0, True, D("NaN"), D("Infinity"), D("-Infinity")])
@pytest.mark.parametrize("fn", [ma, ema, rsi, macd, volume_ratio, momentum, volatility])
def test_invalid_numeric_inputs_rejected_even_outside_window(fn, bad):
    with pytest.raises(ValueError):
        fn((bad,) + (D(10),) * 260)


@pytest.mark.parametrize("period", [True, 1, 251, 2.0])
def test_periods_are_strict_bounded_integers(period):
    with pytest.raises(ValueError):
        ma((D(10),) * 260, period)


def test_caller_decimal_context_cannot_change_outputs():
    prices = tuple(D(i * i + 1) for i in range(1, 60))
    funcs = (ma, ema, rsi, macd, momentum, volatility, volume_ratio)
    expected = tuple(fn(prices) for fn in funcs)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_DOWN
        ctx.traps[Inexact] = True
        assert tuple(fn(prices) for fn in funcs) == expected


def test_nonpositive_prices_and_negative_volume_rejected():
    for bad in (D(0), D(-1)):
        with pytest.raises(ValueError):
            momentum((D(1), bad), 2)
    with pytest.raises(ValueError):
        volume_ratio((D(-1),) * 6)
    with pytest.raises(ValueError):
        macd((D(1),) * 100, fast=26, slow=12)


def test_nontrivial_macd_seed_golden():
    # Fast2=[1.5,2.5,3.5,4.5,5.5], slow3=[2,3,4,5] on a linear rise.
    # The final 9 gives EMA2=47/6 and EMA3=7 before Decimal34 rounding.
    point = macd(tuple(map(D, ("1", "2", "3", "4", "5", "6", "9"))), 2, 3, 2)
    assert point.dif == D("0.833333333333333333333333333333333")
    assert point.dea == D("0.7222222222222222222222222222222221")
    assert point.histogram == D("0.2222222222222222222222222222222218")


def test_empty_history_and_ranking_context():
    for fn in (ma, ema, rsi, macd, volume_ratio, momentum, volatility):
        assert fn(()) is None
    assert ema_series((), 2) == ()
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        ranks = rank_percentiles({str(i): D(i) for i in range(4)})
    assert ranks["1"] == D("0.3333333333333333333333333333333333")
    for values in ({"a": True, "b": D(1)}, {"a": D("NaN"), "b": D(1)}):
        with pytest.raises(ValueError):
            rank_percentiles(values)
    with pytest.raises(ValueError):
        rank_percentiles({"a": D(1)}, ("a", "a"))
