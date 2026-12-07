"""Technical rules and internal requirement collection for the pure engine."""

import json
from dataclasses import dataclass
from decimal import Decimal

from dragon_radar.strategies import indicators as ind
from dragon_radar.strategies.models import Evidence


@dataclass(frozen=True)
class Outcome:
    status: str
    evidence: tuple[Evidence, ...]
    requirements: tuple[tuple[str, bool], ...]
    reasons: tuple[str, ...] = ()
    dimensions: tuple[Decimal, ...] = ()


class RuleContext:
    """Collect required observations independently of hit/miss predicates."""

    def __init__(self, inputs, params):
        self.inputs = inputs
        self.params = params
        self.bars = inputs.candles
        self.ohlc = tuple(b.adjusted_ohlc() for b in self.bars)
        self.closes = tuple(b.close for b in self.ohlc)
        self.requirements = {}
        self.evidence = []
        self.problems = dict(inputs.problems)
        self.reasons = []

    def require(self, name, value):
        self.requirements[name] = value is not None
        return value

    def dataset(self, name):
        if name in self.problems:
            self.reasons.append(f"{name}:{self.problems[name]}")
        return self.require(
            f"dataset:{name}",
            True if name not in self.problems else None,
        )

    def value(self, name, value, unit="ratio"):
        self.require(name, value)
        if value is not None:
            self.evidence.append(Evidence(name=name, value=value, unit=unit))
        return value

    def text(self, name, value):
        self.evidence.append(Evidence(name=name, value=value))

    def calc(self, name, function, *values, unit="ratio"):
        value = None if any(v is None for v in values) else function(*values)
        return self.value(name, value, unit)

    def history(self, count, offset=0):
        end = len(self.bars) - offset
        return self.require(
            f"history:{count}:{offset}",
            self.bars[end - count : end] if end >= count else None,
        )

    def mean(self, period, offset=0):
        return self.value(
            f"ma:{period}:{offset}",
            ind.ma(self.closes[: len(self.closes) - offset], period),
            "currency",
        )

    def vr(self, period, offset=0):
        bars = self.history(period + 1, offset)
        value = None
        if bars is not None and all(b.volume is not None for b in bars):
            value = ind.volume_ratio(tuple(b.volume for b in bars), period)
        if offset == 0:
            self.value("volume_ratio", value)
        return self.value(f"volume_ratio:{period}:{offset}", value)

    def price_indicator(self, name, function, period, offset=0):
        return self.value(
            name,
            function(
                self.closes[: len(self.closes) - offset],
                period,
            ),
            "fraction",
        )

    def limits(self, count, offset=0):
        bars = self.history(count, offset)
        value = None
        if bars is not None and all(b.limit_status != "unknown" for b in bars):
            value = tuple(
                b.limit_status == "limited" and b.close == b.limit_up for b in bars
            )
        return self.require(f"closing_limits:{count}:{offset}", value)

    def finish(self, predicate, *, reasons=(), dimensions=(), inapplicable=False):
        missing = any(not valid for valid in self.requirements.values())
        status = (
            "input_unavailable"
            if missing
            else "not_applicable"
            if inapplicable
            else "hit"
            if predicate()
            else "miss"
        )
        return Outcome(
            status,
            tuple(self.evidence),
            tuple(self.requirements.items()),
            tuple(dict.fromkeys((*self.reasons, *reasons))),
            tuple(dimensions) if not missing else (),
        )


def evaluate_technical(strategy_id, ctx):
    p, b, x = ctx.params, ctx.bars, ctx.ohlc
    current = x[-1]
    c, o, low = current.close, current.open, current.low
    if strategy_id == "ST03":
        limits = ctx.limits(p["limit_window"])
        mean = ctx.mean(p["ma_window"])
        count = ctx.calc("limit_count", lambda v: Decimal(sum(v)), limits, unit="count")
        return ctx.finish(
            lambda: (
                count >= p["limit_count_min"]
                and low <= mean * p["ma_touch_ratio"]
                and c >= mean
                and c >= o
            )
        )
    if strategy_id == "ST04":
        mom = ctx.price_indicator("momentum", ind.momentum, p["momentum_window"])
        prior = ctx.history(p["range_window"], 1)
        bottom, top = _range(ctx, prior)
        position = ctx.calc(
            "range_position", _position, c, bottom, top, unit="fraction"
        )
        vr = ctx.vr(p["volume_window"])
        quiet = tuple(
            ctx.vr(p["volume_window"], i) for i in range(1, p["quiet_window"] + 1)
        )
        return ctx.finish(
            lambda: (
                mom <= p["momentum_max"]
                and 0 <= position <= p["position_max"]
                and vr >= p["volume_ratio_min"]
                and all(v < p["volume_ratio_min"] for v in quiet)
                and c > o
            )
        )
    if strategy_id == "ST05":
        prior = ctx.history(p["breakout_window"], 1)
        _, top = _range(ctx, prior)
        breakout = ctx.calc(
            "breakout_return", lambda a, h: a / h - 1, c, top, unit="fraction"
        )
        vr = ctx.vr(p["volume_window"])
        return ctx.finish(lambda: breakout > 0 and vr >= p["volume_ratio_min"])
    if strategy_id == "ST09":
        short, long, trend = (
            ctx.mean(p[key])
            for key in (
                "short_window",
                "long_window",
                "trend_window",
            )
        )
        old_short, old_long = (
            ctx.mean(p[key], 1)
            for key in (
                "short_window",
                "long_window",
            )
        )
        vr = ctx.vr(p["volume_window"])
        ctx.calc("ma_spread", lambda a, z: a / z - 1, short, long, unit="fraction")
        return ctx.finish(
            lambda: (
                short > long
                and old_short <= old_long
                and short > trend
                and vr >= p["volume_ratio_min"]
            )
        )
    if strategy_id == "ST10":
        means = tuple(
            ctx.mean(p[key])
            for key in (
                "short_window",
                "middle_window",
                "long_window",
            )
        )
        old = tuple(
            ctx.mean(p[key], 1)
            for key in (
                "short_window",
                "middle_window",
                "long_window",
            )
        )
        ctx.price_indicator("momentum20", ind.momentum, p["momentum_window"])
        return ctx.finish(
            lambda: (
                c > means[0] > means[1] > means[2]
                and all(a > z for a, z in zip(means, old, strict=True))
            )
        )
    if strategy_id == "ST11":
        short, long = ctx.mean(p["short_window"]), ctx.mean(p["long_window"])
        old = ctx.mean(p["long_window"], 1)
        vr = ctx.vr(p["volume_window"])
        ctx.calc("ma_distance", lambda a, z: a / z - 1, c, short, unit="fraction")
        return ctx.finish(
            lambda: (
                short > long > old
                and low <= short * p["upper_touch_ratio"]
                and low >= long * p["lower_support_ratio"]
                and c >= short
                and vr <= p["volume_ratio_max"]
            )
        )
    if strategy_id in ("ST12", "ST13"):
        bottom, top = _range(ctx, ctx.history(p["box_window"], 1))
        width = ctx.calc(
            "box_width", lambda h, lo: h / lo - 1, top, bottom, unit="fraction"
        )
        if strategy_id == "ST12":
            pos = ctx.calc("box_position", _position, c, bottom, top, unit="fraction")
            return ctx.finish(
                lambda: (
                    p["width_min"] <= width <= p["width_max"]
                    and bottom <= c <= top
                    and pos <= p["position_max"]
                )
            )
        limits = ctx.limits(p["box_window"], 1)
        now = ctx.limits(1)
        vr = ctx.vr(p["volume_window"])
        ctx.calc("breakout_return", lambda a, h: a / h - 1, c, top, unit="fraction")
        return ctx.finish(
            lambda: (
                p["width_min"] <= width <= p["width_max"]
                and not any(limits)
                and now[0]
                and c > top
                and vr >= p["volume_ratio_min"]
            )
        )
    if strategy_id == "ST14":
        bars = ctx.history(4)
        bull_return = None
        if bars is not None:
            adjusted = tuple(bar.adjusted_ohlc() for bar in bars)
            bull = adjusted[0]
            bull_return = bull.close / bull.open - 1
            for i, bar in enumerate(bars):
                ctx.value(f"volume:{i}", bar.volume, "share")
        ctx.value("bullish_return", bull_return, "fraction")
        return ctx.finish(
            lambda: (
                bull_return >= p["bullish_return_min"]
                and all(
                    a.close < a.open
                    and 1 - a.close / a.open <= p["bearish_decline_max"]
                    and bar.volume < bars[0].volume
                    and a.low >= bull.open
                    and a.high <= bull.high
                    for a, bar in zip(adjusted[1:], bars[1:], strict=True)
                )
            )
        )
    if strategy_id == "ST17":
        bars = ctx.history(5)
        _, top = _range(ctx, ctx.history(p["breakout_window"], 5))
        l1vr = ctx.vr(p["volume_window"], 4)
        l2vr = ctx.vr(p["volume_window"])
        if bars is not None:
            for i, bar in enumerate(bars):
                ctx.value(f"volume:{i}", bar.volume, "share")
            l1 = bars[0].adjusted_ohlc()
        ctx.value("l2_volume_ratio", l2vr)
        return ctx.finish(
            lambda: (
                l1.close > top
                and l1vr >= p["volume_ratio_min"]
                and all(
                    bar.volume <= bars[0].volume * p["consolidation_volume_max"]
                    and bar.adjusted_ohlc().low >= l1.open
                    for bar in bars[1:4]
                )
                and c > l1.high
                and l2vr >= p["volume_ratio_min"]
            )
        )
    if strategy_id == "ST18":
        prior = ctx.history(p["lookback_window"], 1)
        vr = ctx.vr(p["volume_window"])
        pairs = []
        if prior is not None:
            a = tuple(bar.adjusted_ohlc() for bar in prior)
            lows = [
                i
                for i in range(1, len(a) - 1)
                if a[i].low < min(a[i - 1].low, a[i + 1].low)
                and a[i].high < min(a[i - 1].high, a[i + 1].high)
            ]
            for k, i in enumerate(lows):
                for j in lows[k + 1 :]:
                    if not p["separation_min"] <= j - i <= p["separation_max"]:
                        continue
                    if (
                        abs(a[i].low - a[j].low) / min(a[i].low, a[j].low)
                        > (p["bottom_difference_max"])
                    ):
                        continue
                    neck = max(bar.high for bar in a[i + 1 : j])
                    if x[-2].close <= neck < c:
                        pairs.append(
                            {
                                "first_index": len(b) - len(a) - 1 + i,
                                "second_index": len(b) - len(a) - 1 + j,
                                "neckline": str(neck),
                                "breakout_return": str(c / neck - 1),
                            }
                        )
        ctx.text(
            "bottom_pairs", json.dumps(pairs, sort_keys=True, separators=(",", ":"))
        )
        if pairs:
            ctx.value(
                "breakout_return",
                max(Decimal(pair["breakout_return"]) for pair in pairs),
                "fraction",
            )
        return ctx.finish(lambda: bool(pairs) and vr >= p["volume_ratio_min"])
    if strategy_id == "ST19":
        now = ctx.value("rsi", ind.rsi(ctx.closes, p["rsi_period"]), "points")
        old = ctx.value(
            "previous_rsi", ind.rsi(ctx.closes[:-1], p["rsi_period"]), "points"
        )
        ctx.calc("rsi_change", lambda a, z: a - z, now, old, unit="points")
        return ctx.finish(
            lambda: old < p["oversold_level"] <= now and now > old and c > o
        )
    if strategy_id == "ST20":
        periods = tuple(p[k] for k in ("fast_period", "slow_period", "signal_period"))
        now = ctx.require("macd", ind.macd(ctx.closes, *periods))
        old = ctx.require("previous_macd", ind.macd(ctx.closes[:-1], *periods))
        if now is not None:
            ctx.value("histogram_close_ratio", now.histogram / c, "fraction")
            ctx.value("dif", now.dif, "currency")
            ctx.value("dea", now.dea, "currency")
        return ctx.finish(
            lambda: (
                old.dif <= old.dea
                and now.dif > now.dea
                and old.histogram <= 0 < now.histogram
            )
        )
    if strategy_id == "ST27":
        prior, now = ctx.limits(p["limit_window"], 1), ctx.limits(1)
        short, long = ctx.mean(p["short_window"]), ctx.mean(p["long_window"])
        vr = ctx.vr(p["volume_window"])
        ctx.calc("ma_distance", lambda a, z: a / z - 1, c, long, unit="fraction")
        return ctx.finish(
            lambda: (
                sum(prior) >= p["limit_count_min"]
                and not now[0]
                and short >= long
                and low <= short * p["ma_touch_ratio"]
                and c >= long
                and vr <= p["volume_ratio_max"]
            )
        )
    raise ValueError(f"not a technical rule: {strategy_id}")


def _range(ctx, bars):
    adjusted = None if bars is None else tuple(b.adjusted_ohlc() for b in bars)
    low = ctx.value(
        "range_low", min(b.low for b in adjusted) if adjusted else None, "currency"
    )
    high = ctx.value(
        "range_high", max(b.high for b in adjusted) if adjusted else None, "currency"
    )
    return low, high


def _position(close, low, high):
    return (close - low) / (high - low) if high > low else None
