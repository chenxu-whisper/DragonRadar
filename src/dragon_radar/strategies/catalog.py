"""Fixed research-rule catalog, in public UI order.

The rule text and parameter schema are data, never executable expressions.
Security scope and input integrity cannot be overridden through parameters.
"""

from collections.abc import Mapping
from decimal import Decimal
from types import MappingProxyType
from typing import Literal, Self

from pydantic import StrictInt, model_validator

from dragon_radar.strategies import STRATEGY_RULE_VERSION
from dragon_radar.strategies.models import (
    FiniteDecimal,
    Identifier,
    Scope,
    StrategyID,
    StrategyModel,
    Unit,
    decimal_input,
)


class ParameterSpec(StrategyModel):
    name: Identifier
    kind: Literal["integer", "decimal"]
    unit: Unit
    default: StrictInt | FiniteDecimal
    minimum: FiniteDecimal | None = None
    maximum: FiniteDecimal | None = None
    description: Identifier

    def validate_value(self, value: object) -> int | Decimal:
        if self.kind == "integer":
            if type(value) is not int:
                raise ValueError(f"{self.name} requires a strict integer")
            number = value
        else:
            number = decimal_input(value)
        if (
            self.minimum is not None
            and number < self.minimum
            or self.maximum is not None
            and number > self.maximum
        ):
            raise ValueError(f"{self.name} outside declared parameter range")
        return number

    @model_validator(mode="after")
    def valid_default(self) -> Self:
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("invalid parameter bounds")
        self.validate_value(self.default)
        return self


class SortField(StrategyModel):
    field: Identifier
    direction: Literal["asc", "desc"]


class StrategyDefinition(StrategyModel):
    strategy_id: StrategyID
    name: Identifier
    rule_version: Identifier = STRATEGY_RULE_VERSION
    scopes: tuple[Scope, ...]
    required_inputs: tuple[Identifier, ...]
    rule: Identifier
    parameters: tuple[ParameterSpec, ...]
    sort_fields: tuple[SortField, ...]
    score_formula: str | None = None
    algorithm_version: Identifier | None = None
    constraints: tuple[str, ...] = (
        "Completed and cutoff-visible inputs only; explicit contiguous calendar.",
        "Same publication/snapshot identity for role and topic observations.",
        "All OHLC share one adjustment version, currency and price unit.",
        "Missing input is input_unavailable; unsupported scope is not_applicable.",
        "No missing-weight redistribution or inferred security classification.",
    )
    # Ordered parameter pairs that must satisfy strict increasing periods.
    increasing_pairs: tuple[tuple[str, str], ...] = ()

    @property
    def defaults(self) -> Mapping[str, int | Decimal]:
        return MappingProxyType({p.name: p.default for p in self.parameters})

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if len({p.name for p in self.parameters}) != len(self.parameters):
            raise ValueError("duplicate parameter name")
        if not self.scopes or len(set(self.scopes)) != len(self.scopes):
            raise ValueError("scopes must be nonempty and unique")
        _validate_relations(self, self.defaults)
        return self


def _validate_relations(
    definition: StrategyDefinition,
    values: Mapping[str, int | Decimal],
) -> None:
    for first, second in definition.increasing_pairs:
        if values[first] >= values[second]:
            raise ValueError(f"{first} must be less than {second}")
    for name, value in values.items():
        if name.endswith("_min"):
            upper = name[:-4] + "_max"
            if upper in values and value > values[upper]:
                raise ValueError(f"{name} must not exceed {upper}")


def _window(name: str, default: int, *, maximum: int = 250) -> ParameterSpec:
    return ParameterSpec(
        name=name,
        kind="integer",
        unit="bars",
        default=default,
        minimum=Decimal(2),
        maximum=Decimal(maximum),
        description=f"{name}: completed bars; daily scopes use trading sessions",
    )


def _integer(
    name: str,
    default: int,
    unit: Unit = "count",
    minimum: int = 1,
    maximum: int = 250,
) -> ParameterSpec:
    return ParameterSpec(
        name=name,
        kind="integer",
        unit=unit,
        default=default,
        minimum=Decimal(minimum),
        maximum=Decimal(maximum),
        description=name,
    )


def _threshold(
    name: str,
    default: str,
    unit: Unit = "fraction",
    minimum: str | None = "0",
    maximum: str | None = None,
) -> ParameterSpec:
    if maximum is None and unit == "fraction":
        maximum = "1"
    return ParameterSpec(
        name=name,
        kind="decimal",
        unit=unit,
        default=Decimal(default),
        minimum=Decimal(minimum) if minimum is not None else None,
        maximum=Decimal(maximum) if maximum is not None else None,
        description=f"{name}: {unit}; exact decimal",
    )


def _vr(default: str = "1.5") -> tuple[ParameterSpec, ...]:
    return (
        _window("volume_window", 5),
        _threshold("volume_ratio_min", default, "ratio"),
    )


def _turnover(low: str = ".03", high: str = ".25") -> tuple[ParameterSpec, ...]:
    return (_threshold("turnover_min", low), _threshold("turnover_max", high))


def _seal() -> ParameterSpec:
    return _integer("first_limit_minute_max", 630, "minute_of_day", 0, 1439)


def _amount(value: str = "100000000") -> ParameterSpec:
    return _threshold("amount_min", value, "currency")


def _age() -> ParameterSpec:
    return _integer("max_age_hours", 72, "hours", 1, 72)


def _weights(*names: str) -> tuple[ParameterSpec, ...]:
    return tuple(
        _threshold(name, ".25", minimum=".25", maximum=".25") for name in names
    )


def _make(
    number: int,
    name: str,
    scopes: tuple[Scope, ...],
    inputs: tuple[str, ...],
    rule: str,
    parameters: tuple[ParameterSpec, ...],
    sort: tuple[tuple[str, str], ...],
    *,
    score: str | None = None,
    algorithm: str | None = None,
    pairs: tuple[tuple[str, str], ...] = (),
) -> StrategyDefinition:
    return StrategyDefinition(
        strategy_id=f"ST{number:02d}",
        name=name,
        scopes=scopes,
        required_inputs=inputs,
        rule=rule,
        parameters=parameters,
        sort_fields=tuple(SortField(field=f, direction=d) for f, d in sort)
        + (SortField(field="security_id", direction="asc"),),
        score_formula=score,
        algorithm_version=algorithm,
        increasing_pairs=pairs,
    )


D = ("D",)
DE = ("D", "E")
DEM = ("D", "E", "M")

STRATEGIES: tuple[StrategyDefinition, ...] = (
    _make(
        1,
        "情绪龙头",
        D,
        ("published_emotion_candidate", "first_limit_at", "turnover"),
        "Same-identity published emotion candidate, eligible and no degradation; "
        "first_limit_at <= 10:30, turnover in [0.03,0.25]. Preserve original "
        "candidate evidence ordering and degradation reasons.",
        (_seal(), *_turnover()),
        (("role_evidence_order", "asc"),),
    ),
    _make(
        2,
        "龙头策略",
        D,
        ("topic_excess20", "first_limit_at", "turnover", "amount", "close"),
        "Same-topic excess20 > 0; first limit <= 10:30; turnover in [0.03,0.25]; "
        "amount >= 100000000; close > MA20.",
        (
            _window("momentum_window", 20),
            _threshold("excess_min", "0"),
            _seal(),
            *_turnover(),
            _amount(),
            _window("ma_window", 20),
        ),
        (("excess20", "desc"),),
    ),
    _make(
        3,
        "涨停基因",
        D,
        ("closing_limit_events", "ohlc"),
        "All 20 inclusive closing-limit events known, at least 2 closing ups; "
        "low <= MA10*1.02, close >= MA10, close >= open.",
        (
            _window("limit_window", 20),
            _integer("limit_count_min", 2),
            _window("ma_window", 10),
            _threshold("ma_touch_ratio", "1.02", "ratio"),
        ),
        (("limit_count", "desc"),),
    ),
    _make(
        4,
        "底部放量",
        DE,
        ("ohlc", "volume"),
        "MOM20 <= -0.15; close in bottom 30% of prior 20-bar high/low range "
        "excluding current; VR5 >= 2; each prior 5 bar VR5 < 2; close > open.",
        (
            _window("momentum_window", 20),
            _threshold("momentum_max", "-.15", minimum=None),
            _window("range_window", 20),
            _threshold("position_max", ".30"),
            *_vr("2"),
            _window("quiet_window", 5),
        ),
        (("volume_ratio", "desc"),),
    ),
    _make(
        5,
        "放量突破",
        DEM,
        ("ohlc", "volume"),
        "close > max(high of previous 20 bars excluding current); VR5 >= 1.5.",
        (_window("breakout_window", 20), *_vr()),
        (("breakout_return", "desc"),),
    ),
    _make(
        6,
        "资金热度",
        D,
        ("authorized_net_flow", "amount", "volume", "close"),
        "Real authorized net flow > 0; amount > 0; net_flow/amount >= 0.05; "
        "VR5 >= 1.5; close > MA20. No estimated proxy for flow.",
        (_threshold("flow_ratio_min", ".05"), *_vr(), _window("ma_window", 20)),
        (("flow_ratio", "desc"),),
    ),
    _make(
        7,
        "趋势质量",
        D,
        ("close", "amount", "annual_roe", "annual_net_profit", "annual_operating_cf"),
        "close > MA20 > MA60; MA20 rising; amount >= 100000000; latest visible "
        "complete annual ROE >= .10, net profit > 0, operating_cf/profit >= .8.",
        (
            _window("short_window", 20),
            _window("long_window", 60),
            _window("momentum_window", 20),
            _amount(),
            _threshold("roe_min", ".10"),
            _threshold("cashflow_profit_min", ".8", "ratio"),
        ),
        (("momentum20", "desc"),),
        pairs=(("short_window", "long_window"),),
    ),
    _make(
        8,
        "低波质量",
        D,
        ("close", "pe_ttm", "net_profit"),
        "VOL20 <= .02, MDD20 <= .10, 0 < PE_TTM <= 30, net profit > 0. "
        "VOL uses 20 one-bar returns (21 prices), population standard deviation.",
        (
            _window("volatility_window", 20),
            _threshold("volatility_max", ".02"),
            _window("drawdown_window", 20),
            _threshold("drawdown_max", ".10"),
            _threshold("pe_max", "30", "ratio"),
        ),
        (("volatility20", "asc"),),
    ),
    _make(
        9,
        "均线金叉",
        DEM,
        ("close", "volume"),
        "MA5 now > MA10 now, MA5 prior <= MA10 prior; MA5 now > MA20 now; VR5 >= 1.2.",
        (
            _window("short_window", 5),
            _window("long_window", 10),
            _window("trend_window", 20),
            *_vr("1.2"),
        ),
        (("ma_spread", "desc"),),
        pairs=(("short_window", "long_window"), ("long_window", "trend_window")),
    ),
    _make(
        10,
        "均线多头",
        DEM,
        ("close",),
        "close > MA5 > MA10 > MA20; each of the three MAs strictly rising.",
        (
            _window("short_window", 5),
            _window("middle_window", 10),
            _window("long_window", 20),
            _window("momentum_window", 20),
        ),
        (("momentum20", "desc"),),
        pairs=(("short_window", "middle_window"), ("middle_window", "long_window")),
    ),
    _make(
        11,
        "缩量回踩",
        DEM,
        ("ohlc", "volume"),
        "MA10 > MA20, MA20 rising; low <= MA10*1.01 and low >= MA20*.98; "
        "close >= MA10; VR5 <= .8.",
        (
            _window("short_window", 10),
            _window("long_window", 20),
            _threshold("upper_touch_ratio", "1.01", "ratio"),
            _threshold("lower_support_ratio", ".98", "ratio"),
            _window("volume_window", 5),
            _threshold("volume_ratio_max", ".8", "ratio"),
        ),
        (("ma_distance", "desc"),),
        pairs=(("short_window", "long_window"),),
    ),
    _make(
        12,
        "箱体震荡",
        DEM,
        ("ohlc",),
        "Prior 20-bar U=max high, B=min low, excluding current; U/B-1 in "
        "[.05,.20]; close in [B,U]; (close-B)/(U-B) <= .30; U > B.",
        (
            _window("box_window", 20),
            _threshold("width_min", ".05"),
            _threshold("width_max", ".20"),
            _threshold("position_max", ".30"),
        ),
        (("box_position", "asc"),),
    ),
    _make(
        13,
        "箱体首板突破",
        D,
        ("ohlc", "closing_limit_events", "volume"),
        "Prior 20-bar U/B-1 in [.15,.25]; prior 20 known closing-limit events "
        "contain no up; current closes at raw up limit; close > U; VR5 >= 1.5.",
        (
            _window("box_window", 20),
            _threshold("width_min", ".15"),
            _threshold("width_max", ".25"),
            *_vr(),
        ),
        (("breakout_return", "desc"),),
    ),
    _make(
        14,
        "一阳夹三阴",
        DE,
        ("ohlc", "volume"),
        "Bar t-3 bullish with close/open-1 >= .04; next 3 bars close < open, "
        "1-close/open <= .02, each volume < bullish volume, low >= bullish open, "
        "high <= bullish high.",
        (
            _integer("bearish_bars", 3, "bars", 3, 3),
            _threshold("bullish_return_min", ".04"),
            _threshold("bearish_decline_max", ".02"),
        ),
        (("bullish_return", "desc"),),
    ),
    _make(
        15,
        "缠论",
        DEM,
        ("ohlc", "available_at"),
        "chan-confirmed-v1: fold inclusion using last non-inclusion direction "
        "(up=max H/max L, down=min H/min L); defer unknown initial direction. "
        "Retain raw index ranges and latest availability; clamp first-open/last-"
        "close to merged range; consume only H/L for structure. Strict three-"
        "bar fractals confirmed by right bar. Same-type extremes retain earlier "
        "ties; alternating fractals require >=4 merged-index spacing and legal "
        "price direction for confirmed strokes. >=3 alternating strokes with "
        "strict interval overlap seed segment; opposing endpoint crosses segment "
        "start then next confirmed same-direction continuation exceeds its prior "
        "endpoint to finish segment. >=3 confirmed segments with ZD<ZG form "
        "center; overlapping extension preserves original bounds. Buy1: lower "
        "downward departure low and weaker per-raw-bar absolute decline than "
        "prior down segment, confirmed at following up-segment end. Buy2: first "
        "confirmed down segment after buy1 stays above buy1 low, next up-stroke "
        "end confirms. Buy3: first down segment after confirmed upward departure "
        "stays above ZG, next up-stroke end confirms. Sells symmetric. Only "
        "points confirmed at last bar hit; retain unconfirmed tails separately; "
        "complete history with no structure is miss; gaps unavailable.",
        (
            _integer("fractal_bars", 3, "bars", 3, 3),
            _integer("stroke_spacing", 4, "bars", 4, 4),
            _integer("segment_strokes_min", 3, minimum=3, maximum=3),
            _integer("center_segments_min", 3, minimum=3, maximum=3),
        ),
        (),
        algorithm="chan-confirmed-v1",
    ),
    _make(
        16,
        "波浪理论",
        DEM,
        ("ohlc", "available_at"),
        "wave-confirmed-v1: strict extrema with 2 completed bars each side; "
        "equal prices are not extrema; same-type swings retain more extreme. "
        "Enumerate every consecutive low/high six-point impulse p0..p5 in last "
        "80 bars: p2>p0,p3>p1,p4>p1,p5>p3; wave3 not strictly shorter than both "
        "wave1 and wave5; wave2 retrace [.382,.786], wave4 [.236,.5]. Subsequent "
        "consecutive A-low B-high C-low satisfy B<p5,C<=A,C>p4 and "
        "(p5-C)/(p5-p0) in [.236,.618]. Hit only at C right-bar confirmation. "
        "Keep every interpretation, stable order C confirmation then p0 index; "
        "target [C+.618*(p5-p0),C+1*(p5-p0)], invalidation below p4. "
        "Complete no-solution is miss; unconfirmed tail never hits.",
        (
            _window("lookback_window", 80),
            _integer("swing_radius", 2, "bars", 2, 2),
            _threshold("wave2_retrace_min", ".382"),
            _threshold("wave2_retrace_max", ".786"),
            _threshold("wave4_retrace_min", ".236"),
            _threshold("wave4_retrace_max", ".5"),
            _threshold("correction_retrace_min", ".236"),
            _threshold("correction_retrace_max", ".618"),
            _threshold("target_ratio_min", ".618", "ratio"),
            _threshold("target_ratio_max", "1", "ratio"),
        ),
        (),
        algorithm="wave-confirmed-v1",
    ),
    _make(
        17,
        "L1-L2 量价共振",
        DE,
        ("ohlc", "volume"),
        "L1=t-4 close > preceding20 high and VR5>=1.5; t-3..t-1 each volume "
        "<= L1 volume*.7 and low>=L1 open; L2=t close>L1 high and VR5>=1.5.",
        (
            _window("breakout_window", 20),
            _integer("consolidation_bars", 3, "bars", 3, 3),
            _threshold("consolidation_volume_max", ".7", "ratio"),
            *_vr(),
        ),
        (("l2_volume_ratio", "desc"),),
    ),
    _make(
        18,
        "W 底突破",
        DE,
        ("ohlc", "volume"),
        "Local fractal lows in prior40 bars, separated 5..25 bars, "
        "abs(low1-low2)/min(low1,low2)<=.05. Neckline=max high between bottoms; "
        "previous close<=neckline, current close>neckline, VR5>=1.5. Keep all "
        "qualifying pairs, not a selected best fit.",
        (
            _window("lookback_window", 40),
            _integer("separation_min", 5, "bars", 2),
            _integer("separation_max", 25, "bars", 2),
            _threshold("bottom_difference_max", ".05"),
            *_vr(),
        ),
        (("breakout_return", "desc"),),
    ),
    _make(
        19,
        "RSI 超卖反转",
        DEM,
        ("ohlc",),
        "Prior RSI14 < 30; current RSI14 >= 30 and rising; close > open. "
        "Wilder seeded RSI: constant=50, only gains=100, only losses=0.",
        (
            _window("rsi_period", 14, maximum=100),
            _threshold("oversold_level", "30", "points", maximum="100"),
        ),
        (("rsi_change", "desc"),),
    ),
    _make(
        20,
        "MACD 金叉",
        DEM,
        ("close",),
        "MACD(12,26,9): prior DIF<=DEA, current DIF>DEA; prior histogram<=0, "
        "current histogram>0. EMA seeds are initial period MA; histogram="
        "2*(DIF-DEA); at least 34 bars for first complete MACD point.",
        (
            _window("fast_period", 12),
            _window("slow_period", 26),
            _window("signal_period", 9),
        ),
        (("histogram_close_ratio", "desc"),),
        pairs=(("fast_period", "slow_period"),),
    ),
    _make(
        21,
        "热点题材",
        D,
        ("published_topic_strength_percentile", "topic_excess20", "news_events"),
        "Same-publication topic strength percentile >= .80, security excess20>0; "
        "direct confirmed positive news first available <=cutoff and <=72h old.",
        (
            _threshold("strength_percentile_min", ".80"),
            _window("momentum_window", 20),
            _threshold("excess_min", "0"),
            _age(),
        ),
        (("strength_percentile", "desc"), ("excess20", "desc")),
    ),
    _make(
        22,
        "事件驱动",
        D,
        ("events", "close"),
        "Direct, confirmed, positive, currently valid event with source grant and "
        "association evidence; earnings/policy/product/contract only; first "
        "available <=cutoff and <=72h old; close>MA5.",
        (_age(), _window("ma_window", 5)),
        (("event_first_available", "desc"),),
    ),
    _make(
        23,
        "预期重估",
        D,
        ("actual_fact", "expectation_fact"),
        "Match metric/currency/fiscal period; expectation >0 and latest available "
        "strictly before actual first availability; actual/expectation-1 >= .10; "
        "actual first available <=cutoff, <=72h old. Later expectation or actual "
        "revisions never rewrite first-release surprise.",
        (_threshold("surprise_min", ".10"), _age()),
        (("surprise", "desc"),),
    ),
    _make(
        24,
        "成长质量",
        D,
        (
            "annual_revenue",
            "prior_annual_revenue",
            "annual_net_profit",
            "prior_annual_net_profit",
            "annual_roe",
            "annual_operating_cf",
        ),
        "Latest cutoff-visible complete annual and comparable prior annual same "
        "basis; revenue YoY>=.15, net profit YoY>=.20, ROE>=.12; both profits>0; "
        "operating_cf/profit>=.8. Quarters never substitute for annuals.",
        (
            _threshold("revenue_growth_min", ".15"),
            _threshold("profit_growth_min", ".20"),
            _threshold("roe_min", ".12"),
            _threshold("cashflow_profit_min", ".8", "ratio"),
        ),
        (("profit_growth", "desc"),),
    ),
    _make(
        25,
        "稳健价值",
        D,
        ("net_profit", "pe_ttm", "pb", "amount", "close"),
        "Net profit>0, 0<PE_TTM<=20, 0<PB<=2, amount>=50000000; close>=MA20, "
        "MA20 nondecreasing. Nonpositive profit is not_applicable.",
        (
            _threshold("pe_max", "20", "ratio"),
            _threshold("pb_max", "2", "ratio"),
            _amount("50000000"),
            _window("ma_window", 20),
        ),
        (("pe_ttm", "asc"),),
    ),
    _make(
        26,
        "低位反弹精选",
        D,
        (
            "explicit_board_category",
            "close",
            "amount",
            "turnover",
            "complete_main_pool",
        ),
        "Explicit sh_main/sz_main; close in [3,30], amount>=50000000, turnover "
        "in [.01,.15], MDD60 in [.20,.60], close>MA5. Complete eligible main-board "
        "pool for four average-rank percentiles; N>=2; no weight redistribution.",
        (
            _threshold("price_min", "3", "currency"),
            _threshold("price_max", "30", "currency"),
            _amount("50000000"),
            *_turnover(".01", ".15"),
            _window("drawdown_window", 60),
            _threshold("drawdown_min", ".20"),
            _threshold("drawdown_max", ".60"),
            _window("ma_window", 5),
            *_weights(
                "price_weight", "amount_weight", "turnover_weight", "drawdown_weight"
            ),
        ),
        (("score", "desc"),),
        score="100*(.25*P(-close)+.25*P(amount)+.25*P(turnover)+.25*P(MDD60))",
    ),
    _make(
        27,
        "打板涨停回调",
        D,
        ("closing_limit_events", "ohlc", "volume"),
        "All prior5 limit events known, >=1 closing up; current not closing up; "
        "MA5>=MA10, low<=MA5*1.02, close>=MA10, VR5<=.8.",
        (
            _window("limit_window", 5),
            _integer("limit_count_min", 1),
            _window("short_window", 5),
            _window("long_window", 10),
            _threshold("ma_touch_ratio", "1.02", "ratio"),
            _window("volume_window", 5),
            _threshold("volume_ratio_max", ".8", "ratio"),
        ),
        (("ma_distance", "desc"),),
        pairs=(("short_window", "long_window"),),
    ),
    _make(
        28,
        "二进三竞价爆量",
        D,
        (
            "closing_limit_events",
            "auction_0925",
            "prior_auction_0925",
            "effective_previous_close",
        ),
        "Prior closing-up streak exactly2; current 09:25 auction completed; "
        "auction shares/mean(previous5 trading-day 09:25 shares)>=2; auction "
        "raw price/effective previous raw close-1 in [.01,.03]; every same-stage "
        "sample required; daily volume cannot substitute.",
        (
            _integer("prior_limit_streak", 2, minimum=2, maximum=2),
            _integer("auction_minute", 565, "minute_of_day", 565, 565),
            _window("auction_window", 5),
            _threshold("auction_volume_ratio_min", "2", "ratio"),
            _threshold("auction_return_min", ".01"),
            _threshold("auction_return_max", ".03"),
        ),
        (("auction_volume_ratio", "desc"),),
    ),
    _make(
        29,
        "情绪周期",
        D,
        (
            "materialized_market_emotion",
            "explicit_market_denominator",
            "ohlc",
            "effective_previous_close",
        ),
        "Same-publication latest3 materialized records each with explicit "
        "market denominator/up/down/failed boards; Q=(up-down)/eligible_count; "
        "Q[t-2]<Q[t-1]<Q[t], Q[t]>0; failed-board rate<=.30; security raw daily "
        "return>0 and close>MA5. Not FAC-M01.",
        (
            _integer("emotion_records", 3, minimum=3, maximum=3),
            _threshold("failed_board_rate_max", ".30"),
            _window("ma_window", 5),
        ),
        (("temperature", "desc"), ("daily_return", "desc")),
    ),
    _make(
        30,
        "均衡多因子",
        D,
        (
            "complete_same_day_pool",
            "net_profit",
            "pe_ttm",
            "authorized_net_flow",
            "amount",
            "close",
        ),
        "Complete same-day eligible pool; net profit>0, PE>0, real flow/amount, "
        "MOM20 and VOL20 all present; four equally weighted average-rank "
        "percentiles, N>=2; default Top20 with every boundary tie retained.",
        (
            _window("momentum_window", 20),
            _window("volatility_window", 20),
            _integer("top_n", 20, maximum=250),
            *_weights(
                "value_weight", "flow_weight", "momentum_weight", "volatility_weight"
            ),
        ),
        (("score", "desc"),),
        score="100*(.25*P(-PE)+.25*P(net_flow/amount)+.25*P(MOM20)+.25*P(-VOL20))",
    ),
    _make(
        31,
        "双低选股",
        D,
        ("net_profit", "pe_ttm", "pb", "turnover", "volume"),
        "Low valuation plus activity, NOT convertible-bond double-low: profit>0, "
        "0<PE_TTM<=20, 0<PB<=2; turnover in [.03,.15]; VR5>=1.2.",
        (
            _threshold("pe_max", "20", "ratio"),
            _threshold("pb_max", "2", "ratio"),
            *_turnover(".03", ".15"),
            *_vr("1.2"),
        ),
        (("pe_ttm", "asc"), ("turnover", "desc")),
    ),
)

_BY_ID = MappingProxyType({strategy.strategy_id: strategy for strategy in STRATEGIES})


def get_strategy(strategy_id: str) -> StrategyDefinition:
    return _BY_ID[strategy_id]


def validate_parameters(
    strategy_id: str,
    overrides: Mapping[str, object] | None = None,
) -> Mapping[str, int | Decimal]:
    """Merge typed overrides with all defaults, validate, return frozen values."""
    definition = get_strategy(strategy_id)
    specs = {p.name: p for p in definition.parameters}
    supplied = {} if overrides is None else overrides
    if unknown := set(supplied) - set(specs):
        raise ValueError(f"unknown or nonconfigurable parameters: {sorted(unknown)}")
    values = dict(definition.defaults)
    values.update(
        {key: specs[key].validate_value(value) for key, value in supplied.items()}
    )
    _validate_relations(definition, values)
    return MappingProxyType(values)
