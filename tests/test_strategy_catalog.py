import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from decimal import Inexact, localcontext

import pytest
from pydantic import ValidationError

from dragon_radar.strategies.catalog import (
    STRATEGIES,
    STRATEGY_RULE_VERSION,
    get_strategy,
    validate_parameters,
)
from dragon_radar.strategies.models import (
    Candle,
    EventFact,
    Evidence,
    FinancialFact,
    InputCoverage,
    RoleCandidate,
    RunIdentity,
    StrategyResult,
    validate_candles,
)

NAMES = (
    "情绪龙头",
    "龙头策略",
    "涨停基因",
    "底部放量",
    "放量突破",
    "资金热度",
    "趋势质量",
    "低波质量",
    "均线金叉",
    "均线多头",
    "缩量回踩",
    "箱体震荡",
    "箱体首板突破",
    "一阳夹三阴",
    "缠论",
    "波浪理论",
    "L1-L2 量价共振",
    "W 底突破",
    "RSI 超卖反转",
    "MACD 金叉",
    "热点题材",
    "事件驱动",
    "预期重估",
    "成长质量",
    "稳健价值",
    "低位反弹精选",
    "打板涨停回调",
    "二进三竞价爆量",
    "情绪周期",
    "均衡多因子",
    "双低选股",
)
NOW = datetime(2026, 11, 25, 8, tzinfo=UTC)


def identity(**overrides):
    return RunIdentity.model_validate(
        {
            "publication_id": "p1",
            "market_snapshot_id": "m1",
            "topic_snapshot_id": "t1",
            "role_rule_version": "role1",
            "strategy_rule_version": STRATEGY_RULE_VERSION,
            "compute_version": "c1",
            "definition_revision": 1,
            "config_hash": "a" * 64,
            "pool_version": "p1",
            "calendar_version": "c1",
            "adjustment_version": "a1",
            "cutoff": NOW,
            **overrides,
        }
    )


def candle(**overrides):
    return Candle.model_validate(
        {
            "security_id": "s1",
            "trade_date": date(2026, 11, 25),
            "timeframe": "daily",
            "end_at": NOW,
            "available_at": NOW,
            "source_id": "source",
            "source_version": "v1",
            "open": "3",
            "high": "4",
            "low": "2",
            "close": "3",
            "volume": "100",
            "amount": "300",
            "turnover": ".1",
            "adjustment_factor": "1.333333333333333333333333333333333",
            "adjustment_version": "a1",
            "currency": "CNY",
            "price_unit": "currency_per_share",
            "volume_unit": "share",
            **overrides,
        }
    )


def test_exact_31_catalog_and_scope():
    assert STRATEGY_RULE_VERSION == "strategy-research-v1"
    assert tuple(s.strategy_id for s in STRATEGIES) == tuple(
        f"ST{i:02}" for i in range(1, 32)
    )
    assert tuple(s.name for s in STRATEGIES) == NAMES
    minute = {5, 9, 10, 11, 12, 15, 16, 19, 20}
    etf = minute | {4, 14, 17, 18}
    for i, spec in enumerate(STRATEGIES, 1):
        assert spec.scopes == (
            ("D", "E", "M") if i in minute else ("D", "E") if i in etf else ("D",)
        )
        assert spec.rule and spec.required_inputs and spec.sort_fields
        assert bool(spec.score_formula) == (i in {26, 30})
        assert validate_parameters(spec.strategy_id) == spec.defaults
        assert spec.model_dump(mode="json")["parameters"] is not None
    with pytest.raises(ValidationError):
        STRATEGIES[0].name = "changed"
    with pytest.raises(TypeError):
        STRATEGIES[0].defaults["turnover_min"] = D(0)


def test_defaults_and_parameter_validation():
    assert get_strategy("ST05").defaults == {
        "breakout_window": 20,
        "volume_window": 5,
        "volume_ratio_min": D("1.5"),
    }
    assert get_strategy("ST30").defaults["top_n"] == 20
    assert get_strategy("ST19").defaults["rsi_period"] == 14
    assert validate_parameters("ST05", {"breakout_window": 30})["breakout_window"] == 30
    for patch in (
        {"breakout_window": 1},
        {"breakout_window": 251},
        {"breakout_window": True},
        {"volume_ratio_min": 1.5},
        {"volume_ratio_min": "NaN"},
        {"volume_ratio_min": D(-1)},
        {"cutoff": "tomorrow"},
    ):
        with pytest.raises(ValueError):
            validate_parameters("ST05", patch)
    with pytest.raises(ValueError):
        validate_parameters("ST09", {"short_window": 20, "long_window": 10})
    with pytest.raises(ValueError):
        validate_parameters("ST19", {"rsi_period": 101})
    with pytest.raises(ValueError):
        validate_parameters("ST26", {"price_min": D(31), "price_max": D(30)})
    with pytest.raises(KeyError):
        get_strategy("ST32")


@pytest.mark.parametrize(
    "overrides",
    [
        {"definition_revision": True},
        {"definition_revision": 0},
        {"config_hash": "invalid"},
        {"cutoff": datetime(2026, 11, 25)},
        {"calendar_version": ""},
        {"unknown": "bad"},
    ],
)
def test_identity_strictness(overrides):
    with pytest.raises(ValidationError):
        identity(**overrides)


def test_identity_roundtrip_and_immutable():
    run = identity()
    assert RunIdentity.model_validate_json(run.model_dump_json()) == run
    with pytest.raises(ValidationError):
        run.pool_version = "p2"


def test_candle_adjusts_all_ohlc_with_fixed_context_and_preserves_raw():
    bar = candle()
    expected = bar.adjusted_ohlc()
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        assert bar.adjusted_ohlc() == expected
    assert expected.close == D("3.999999999999999999999999999999999")
    assert expected.low == D("2.666666666666666666666666666666666")
    assert bar.close == D(3)
    validate_candles((bar,), identity(), (bar.end_at,))


@pytest.mark.parametrize(
    "overrides",
    [
        {"close": 3.0},
        {"close": True},
        {"volume": "NaN"},
        {"low": "5"},
        {"close": "0"},
        {"completed": False},
        {"adjustment_factor": "-1"},
        {"turnover": "1.1"},
        {"timeframe": "minute"},
        {"available_at": NOW - timedelta(seconds=1)},
    ],
)
def test_invalid_candles_rejected(overrides):
    with pytest.raises(ValidationError):
        candle(**overrides)


def test_candle_window_validates_cutoff_versions_units_and_exact_calendar():
    bar = candle()
    for run, times in (
        (identity(cutoff=NOW - timedelta(seconds=1)), (NOW,)),
        (identity(adjustment_version="a2"), (NOW,)),
        (identity(), (NOW - timedelta(days=1), NOW)),
    ):
        with pytest.raises(ValueError):
            validate_candles((bar,), run, times)
    prior = candle(
        end_at=NOW - timedelta(days=1),
        available_at=NOW - timedelta(days=1),
        trade_date=date(2026, 11, 24),
        currency="USD",
    )
    with pytest.raises(ValueError):
        validate_candles((prior, bar), identity(), (prior.end_at, bar.end_at))
    minute = candle(timeframe="minute", batch_id="batch1")
    validate_candles((minute,), identity(), (NOW,))


def test_fact_and_result_contracts_do_not_allow_nonfinite_or_unknown_status():
    with pytest.raises(ValidationError):
        FinancialFact(
            issuer_id="i",
            metric="profit",
            fiscal_period="2025",
            accounting_basis="gaap",
            currency="CNY",
            period_type="annual",
            revision="1",
            source_id="s",
            source_version="1",
            available_at=NOW,
            value=D("NaN"),
        )
    with pytest.raises(ValidationError):
        StrategyResult(
            identity=identity(),
            strategy_id="ST01",
            security_id="s",
            status="not_implemented",
        )


def test_completed_boolean_and_raw_limit_date_are_strict():
    with pytest.raises(ValidationError):
        candle(completed=1)
    with pytest.raises(ValidationError):
        candle(limit_status="limited", limit_up="4", limit_down="2")
    with pytest.raises(ValidationError):
        candle(
            limit_status="limited",
            limit_up="4",
            limit_down="2",
            limit_date=date(2026, 11, 24),
        )
    bar = candle(
        limit_status="limited",
        limit_up="4",
        limit_down="2",
        limit_date=date(2026, 11, 25),
    )
    assert bar.limit_up == D(4)
    assert bar.adjusted_ohlc().high != bar.limit_up


def test_fixed_scoring_weights_are_frozen_configuration():
    for sid, names in (
        (
            "ST26",
            ("price_weight", "amount_weight", "turnover_weight", "drawdown_weight"),
        ),
        (
            "ST30",
            ("value_weight", "flow_weight", "momentum_weight", "volatility_weight"),
        ),
    ):
        config = validate_parameters(sid)
        assert tuple(config.get(name) for name in names) == (D(".25"),) * 4
        with pytest.raises(ValueError):
            validate_parameters(sid, {names[0]: D(".5")})


def test_result_coverage_and_score_invariants():
    kwargs = {
        "identity": identity(),
        "strategy_id": "ST26",
        "security_id": "s",
        "status": "hit",
        "coverage": InputCoverage(expected=2, valid=2, missing=0),
    }
    result = StrategyResult(**kwargs, score=D("62.5"))
    assert StrategyResult.model_validate_json(result.model_dump_json()) == result
    for overrides in (
        {"strategy_id": "ST01", "score": D(100)},
        {"score": D(101)},
        {"score": D(-1)},
        {"score": True},
        {"score": 62.5},
        {"status": "input_unavailable"},
        {"missing_inputs": ("volume",)},
        {"coverage": InputCoverage(expected=2, valid=1, missing=1)},
    ):
        with pytest.raises(ValidationError):
            StrategyResult.model_validate({**kwargs, **overrides})
    with pytest.raises(ValidationError):
        InputCoverage(expected=2, valid=1, missing=0)
    with pytest.raises(ValidationError):
        InputCoverage(expected=True, valid=1, missing=0)
    unavailable = StrategyResult.model_validate(
        {
            **kwargs,
            "status": "input_unavailable",
            "coverage": InputCoverage(expected=2, valid=1, missing=1),
            "missing_inputs": ("volume",),
        }
    )
    assert unavailable.score is None


def test_pit_scaffolds_are_immutable_and_keep_revisions_and_identity():
    common = {"source_id": "s", "source_version": "1", "available_at": NOW}
    fact = FinancialFact(
        **common,
        issuer_id="issuer",
        metric="net_profit",
        fiscal_period="2025",
        accounting_basis="gaap",
        currency="CNY",
        period_type="annual",
        revision="original",
        value="100",
        first_available_at=NOW,
    )
    event = EventFact(
        **common,
        event_id="e",
        security_id="s",
        event_type="earnings",
        source_grant_id="grant",
        association_basis="issuer announcement",
        directly_related=True,
        confirmed=True,
        direction="positive",
        first_available_at=NOW,
        valid_from=NOW,
        revision="1",
    )
    role = RoleCandidate(
        **common,
        publication_id="p1",
        market_snapshot_id="m1",
        topic_snapshot_id="t1",
        role_rule_version="role1",
        security_id="s",
        role="emotion",
        eligible=True,
    )
    for obj in (fact, event, role, candle()):
        assert type(obj).model_validate_json(obj.model_dump_json()) == obj
        with pytest.raises(ValidationError):
            obj.source_version = "edited"
    for obj, patch in (
        (fact, {"first_available_at": NOW + timedelta(seconds=1)}),
        (event, {"valid_until": NOW}),
        (event, {"confirmed": 1}),
        (role, {"eligible": 1}),
    ):
        with pytest.raises(ValidationError):
            type(obj).model_validate({**obj.model_dump(), **patch})


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "unknown", True, 1.0])
def test_numeric_evidence_cannot_bypass_decimal_validation_via_text_union(bad):
    with pytest.raises(ValidationError):
        Evidence(name="close", value=bad, unit="currency")


def test_evidence_preserves_numeric_and_text_types_in_json():
    evidence = Evidence(name="close", value="3", unit="currency")
    assert evidence.value == D(3)
    assert Evidence.model_validate_json(evidence.model_dump_json()) == evidence
    assert Evidence(name="missing_reason", value="unknown").value == "unknown"


@pytest.mark.parametrize("unit", ["text", "timestamp"])
@pytest.mark.parametrize(
    "value",
    [
        "000001",
        "0001.2300",
        " 000001 ",
        "NaN",
        "2026-11-25T08:00:00Z",
    ],
)
def test_text_evidence_preserves_exact_strings_in_construction_and_json(unit, value):
    evidence = Evidence(name="identifier", value=value, unit=unit)
    assert isinstance(evidence.value, str)
    assert evidence.value == value
    payload = evidence.model_dump_json()
    assert json.loads(payload)["value"] == value
    restored = Evidence.model_validate_json(payload)
    assert isinstance(restored.value, str)
    assert restored.value == value


def test_default_text_evidence_preserves_leading_zero_identifier():
    evidence = Evidence(name="security_id", value="000001")
    assert evidence.value == "000001"
    assert (
        Evidence.model_validate_json('{"name":"security_id","value":"000001"}')
        == evidence
    )


@pytest.mark.parametrize(
    "unit",
    [
        "currency",
        "fraction",
        "ratio",
        "points",
        "count",
        "bars",
        "hours",
        "minute_of_day",
        "share",
    ],
)
def test_numeric_evidence_uses_exact_decimal_by_unit(unit):
    exact = "0001.230000000000000000000000000000000001"
    for value in (exact, D(exact), 1):
        evidence = Evidence(name="observed", value=value, unit=unit)
        assert isinstance(evidence.value, D)
        assert evidence.value == D(value)
        payload = evidence.model_dump_json()
        assert isinstance(json.loads(payload)["value"], str)
        restored = Evidence.model_validate_json(payload)
        assert isinstance(restored.value, D)
        assert restored.value == D(value)


@pytest.mark.parametrize(
    "bad",
    [
        True,
        False,
        1.0,
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "unknown",
        None,
    ],
)
def test_numeric_evidence_rejects_invalid_values_in_python_and_json(bad):
    payload = {"name": "observed", "value": bad, "unit": "ratio"}
    with pytest.raises(ValidationError):
        Evidence.model_validate(payload)
    with pytest.raises(ValidationError):
        Evidence.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("unit", ["text", "timestamp"])
@pytest.mark.parametrize("bad", [1, D(1), 1.0, True])
def test_text_evidence_does_not_coerce_numbers(unit, bad):
    with pytest.raises(ValidationError):
        Evidence(name="identifier", value=bad, unit=unit)
