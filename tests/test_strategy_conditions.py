from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from dragon_radar.strategies.conditions import (
    FACTOR_SPECS,
    Condition,
    ConditionSet,
    evaluate_conditions,
)


def condition(**overrides):
    return Condition.model_validate(
        {
            "factor": "turnover",
            "operator": "ge",
            "value": "0.03",
            "unit": "fraction",
            **overrides,
        }
    )


def test_whitelist_exact_units_and_frozen_conditions():
    assert tuple(FACTOR_SPECS) == (
        "close",
        "turnover",
        "amount",
        "volume_ratio",
        "momentum20",
        "rsi14",
        "pe_ttm",
        "pb",
        "net_flow",
        "roe",
        "drawdown60",
    )
    item = condition()
    assert item.value == D(".03")
    with pytest.raises(ValidationError):
        item.value = D(".05")
    with pytest.raises(TypeError):
        FACTOR_SPECS["sql"] = FACTOR_SPECS["close"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"factor": "__import__('os')"},
        {"factor": "a.b"},
        {"operator": "OR"},
        {"operator": "sql"},
        {"unit": "percent"},
        {"value": 0.03},
        {"value": True},
        {"value": "NaN"},
        {"value": "Infinity"},
        {"value": "-0.01"},
        {"value": "1.01"},
        {"sql": "select 1"},
        {"factor": "rsi14", "unit": "points", "value": "101"},
        {"factor": "amount", "unit": "currency", "value": "-1"},
    ],
)
def test_invalid_conditions_rejected(overrides):
    with pytest.raises(ValidationError):
        condition(**overrides)


@pytest.mark.parametrize(
    "op,value,expected",
    [
        ("gt", ".03", "miss"),
        ("ge", ".03", "hit"),
        ("lt", ".03", "miss"),
        ("le", ".03", "hit"),
        ("eq", ".03", "hit"),
        ("eq", ".04", "miss"),
    ],
)
def test_operators(op, value, expected):
    rules = ConditionSet(conditions=(condition(operator=op, value=value),))
    assert evaluate_conditions(rules, {"turnover": D(".03")}).status == expected


def test_all_missing_inputs_reported_even_after_false_condition():
    rules = ConditionSet(
        conditions=(
            condition(),
            condition(factor="close", unit="currency", value="3"),
            condition(factor="rsi14", unit="points", value="30"),
        )
    )
    result = evaluate_conditions(rules, {"turnover": D(".01")})
    assert result.status == "input_unavailable"
    assert result.missing_inputs == ("close", "rsi14")


def test_maximum_sixteen_and_nonempty_and_only():
    ConditionSet(conditions=(condition(),) * 16)
    for items in ((), (condition(),) * 17):
        with pytest.raises(ValidationError):
            ConditionSet(conditions=items)
    with pytest.raises(ValidationError):
        ConditionSet(conditions=(condition(),), combinator="OR")


def test_signed_factors_and_input_validation():
    for name, unit in (("momentum20", "fraction"), ("net_flow", "currency")):
        condition(factor=name, unit=unit, value="-3")
    rules = ConditionSet(conditions=(condition(),))
    for bad in (1.0, True, D("NaN"), D(2)):
        with pytest.raises(ValueError):
            evaluate_conditions(rules, {"turnover": bad})


def test_condition_json_roundtrip_and_explicit_null():
    rules = ConditionSet(conditions=(condition(),))
    assert ConditionSet.model_validate_json(rules.model_dump_json()) == rules
    result = evaluate_conditions(rules, {"turnover": None})
    assert result.status == "input_unavailable"
    assert result.matched == (None,)
    with pytest.raises(ValidationError):
        rules.conditions = ()


@pytest.mark.parametrize(
    "factor,unit,threshold,observed,expected",
    [
        ("roe", "fraction", ".1", "1.5", "hit"),
        ("roe", "fraction", ".1", "-.1", "miss"),
        ("roe", "fraction", ".1", ".1", "hit"),
        ("pe_ttm", "ratio", "20", "-5", "miss"),
        ("pb", "ratio", "2", "-1", "miss"),
    ],
)
def test_financial_observations_are_not_thresholds(
    factor,
    unit,
    threshold,
    observed,
    expected,
):
    rules = ConditionSet(
        conditions=(condition(factor=factor, unit=unit, value=threshold),)
    )
    result = evaluate_conditions(rules, {factor: D(observed)})
    assert result.status == expected
    assert result.matched == (expected == "hit",)
    assert result.missing_inputs == ()


@pytest.mark.parametrize(
    "factor,unit,value",
    [
        ("roe", "fraction", "1.5"),
        ("roe", "fraction", "-.1"),
        ("pe_ttm", "ratio", "-5"),
        ("pb", "ratio", "-1"),
    ],
)
def test_financial_threshold_restrictions_remain(factor, unit, value):
    with pytest.raises(ValidationError):
        condition(factor=factor, unit=unit, value=value)


@pytest.mark.parametrize(
    "factor,unit,value",
    [
        ("close", "currency", "0"),
        ("close", "currency", "-1"),
        ("amount", "currency", "-1"),
        ("volume_ratio", "ratio", "-1"),
        ("turnover", "fraction", "-.1"),
        ("turnover", "fraction", "1.1"),
        ("rsi14", "points", "-1"),
        ("rsi14", "points", "101"),
        ("drawdown60", "fraction", "-.1"),
        ("drawdown60", "fraction", "1.1"),
    ],
)
def test_impossible_physical_observations_rejected(factor, unit, value):
    rules = ConditionSet(conditions=(condition(factor=factor, unit=unit, value="0"),))
    with pytest.raises(ValueError):
        evaluate_conditions(rules, {factor: D(value)})


@pytest.mark.parametrize(
    "bad",
    [
        ".1",
        1,
        0.1,
        True,
        D("NaN"),
        D("sNaN"),
        D("Infinity"),
        D("-Infinity"),
    ],
)
def test_unbounded_financial_observations_still_require_finite_decimal(bad):
    rules = ConditionSet(conditions=(condition(factor="roe", value=".1"),))
    with pytest.raises(ValueError):
        evaluate_conditions(rules, {"roe": bad})
