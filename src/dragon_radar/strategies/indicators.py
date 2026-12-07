"""Decimal34 indicators. None means insufficient history or undefined baseline.

Every supplied observation is validated, including values outside the requested
window. Missing bars must be caught by validate_candles before extracting values.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal, localcontext

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.strategies.models import FiniteDecimal, StrategyModel


def _period(period: int, maximum: int = 250) -> int:
    if type(period) is not int or not 2 <= period <= maximum:
        raise ValueError(f"period must be an integer in [2,{maximum}]")
    return period


def _values(values: Sequence[Decimal], *, volume: bool = False) -> tuple[Decimal, ...]:
    result = tuple(values)
    if any(
        not isinstance(v, Decimal) or not v.is_finite() or (v < 0 if volume else v <= 0)
        for v in result
    ):
        raise ValueError("finite Decimal observations with valid sign required")
    return result


def ma(values: Sequence[Decimal], period: int = 20) -> Decimal | None:
    values = _values(values)
    _period(period)
    if len(values) < period:
        return None
    with localcontext(_decimal_context()):
        return sum(values[-period:], Decimal(0)) / period


def _ema_series(values: tuple[Decimal, ...], period: int) -> tuple[Decimal | None, ...]:
    if len(values) < period:
        return (None,) * len(values)
    with localcontext(_decimal_context()):
        value = sum(values[:period], Decimal(0)) / period
        result = [None] * (period - 1) + [value]
        alpha = Decimal(2) / (period + 1)
        for observation in values[period:]:
            value = alpha * observation + (1 - alpha) * value
            result.append(value)
    return tuple(result)


def ema_series(
    values: Sequence[Decimal],
    period: int = 20,
) -> tuple[Decimal | None, ...]:
    """Aligned output; first period-1 entries are None, not zero."""
    return _ema_series(_values(values), _period(period))


def ema(values: Sequence[Decimal], period: int = 20) -> Decimal | None:
    result = ema_series(values, period)
    return result[-1] if result else None


def rsi(values: Sequence[Decimal], period: int = 14) -> Decimal | None:
    values = _values(values)
    _period(period, 100)
    if len(values) <= period:
        return None
    with localcontext(_decimal_context()):
        changes = tuple(b - a for a, b in zip(values, values[1:], strict=False))
        gains = tuple(max(c, Decimal(0)) for c in changes)
        losses = tuple(max(-c, Decimal(0)) for c in changes)
        up = sum(gains[:period], Decimal(0)) / period
        down = sum(losses[:period], Decimal(0)) / period
        for gain, loss in zip(gains[period:], losses[period:], strict=True):
            up = (up * (period - 1) + gain) / period
            down = (down * (period - 1) + loss) / period
        if up == down == 0:
            return Decimal(50)
        if down == 0:
            return Decimal(100)
        return 100 - 100 / (1 + up / down)


class MACDPoint(StrategyModel):
    dif: FiniteDecimal
    dea: FiniteDecimal
    histogram: FiniteDecimal


def macd(
    values: Sequence[Decimal],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> MACDPoint | None:
    values = _values(values)
    for period in (fast, slow, signal):
        _period(period)
    if fast >= slow:
        raise ValueError("fast period must be less than slow period")
    if len(values) < slow + signal - 1:
        return None
    short, long = _ema_series(values, fast), _ema_series(values, slow)
    with localcontext(_decimal_context()):
        difs = tuple(short[i] - long[i] for i in range(slow - 1, len(values)))
        dea = _ema_series(difs, signal)[-1]
        return MACDPoint(dif=difs[-1], dea=dea, histogram=2 * (difs[-1] - dea))


def volume_ratio(values: Sequence[Decimal], period: int = 5) -> Decimal | None:
    values = _values(values, volume=True)
    _period(period)
    if len(values) <= period:
        return None
    with localcontext(_decimal_context()):
        baseline = sum(values[-period - 1 : -1], Decimal(0)) / period
        return values[-1] / baseline if baseline else None


def momentum(values: Sequence[Decimal], period: int = 20) -> Decimal | None:
    values = _values(values)
    _period(period)
    if len(values) <= period:
        return None
    with localcontext(_decimal_context()):
        return values[-1] / values[-period - 1] - 1


def maximum_drawdown(values: Sequence[Decimal], period: int = 20) -> Decimal | None:
    values = _values(values)
    _period(period)
    if len(values) < period:
        return None
    window = values[-period:]
    peak, worst = window[0], Decimal(0)
    with localcontext(_decimal_context()):
        for value in window:
            peak = max(peak, value)
            worst = max(worst, 1 - value / peak)
    return worst


def volatility(values: Sequence[Decimal], period: int = 20) -> Decimal | None:
    values = _values(values)
    _period(period)
    if len(values) <= period:
        return None
    window = values[-period - 1 :]
    with localcontext(_decimal_context()):
        returns = tuple(b / a - 1 for a, b in zip(window, window[1:], strict=False))
        mean = sum(returns, Decimal(0)) / period
        variance = sum(((v - mean) ** 2 for v in returns), Decimal(0)) / period
        return variance.sqrt()


def rank_percentiles(
    values: Mapping[str, Decimal | None],
    expected_security_ids: Sequence[str] | None = None,
) -> dict[str, Decimal] | None:
    """Ascending average ranks over an explicitly complete pool; ties stay tied."""
    expected = (
        tuple(values) if expected_security_ids is None else tuple(expected_security_ids)
    )
    if len(set(expected)) != len(expected) or any(
        not isinstance(sid, str) or not sid.strip() for sid in expected
    ):
        raise ValueError("expected pool IDs must be unique nonempty strings")
    for value in values.values():
        if value is not None and (
            not isinstance(value, Decimal) or not value.is_finite()
        ):
            raise ValueError("rank values must be finite Decimals")
    if (
        len(expected) < 2
        or set(values) != set(expected)
        or any(value is None for value in values.values())
    ):
        return None
    ordered = sorted(values, key=lambda sid: (values[sid], sid))
    result = {}
    start = 0
    with localcontext(_decimal_context()):
        while start < len(ordered):
            end = start + 1
            while end < len(ordered) and values[ordered[end]] == values[ordered[start]]:
                end += 1
            percentile = Decimal(start + end - 1) / 2 / (len(ordered) - 1)
            for sid in ordered[start:end]:
                result[sid] = percentile
            start = end
    return {sid: result[sid] for sid in sorted(result)}
