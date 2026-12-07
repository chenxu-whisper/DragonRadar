"""Finite, explicitly unit-checked AND conditions. No executable expressions."""

import operator
from collections.abc import Mapping
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from dragon_radar.strategies.models import (
    FiniteDecimal,
    Identifier,
    StrategyModel,
    Unit,
    decimal_input,
)


class FactorSpec(StrategyModel):
    unit: Unit
    # Configuration thresholds and measured financial values have different domains.
    minimum: FiniteDecimal | None = Decimal(0)
    maximum: FiniteDecimal | None = None
    observation_minimum: FiniteDecimal | None = None
    observation_maximum: FiniteDecimal | None = None
    observation_minimum_exclusive: bool = False

    def validate_value(self, value: object) -> Decimal:
        number = decimal_input(value)
        if (
            self.minimum is not None
            and number < self.minimum
            or self.maximum is not None
            and number > self.maximum
        ):
            raise ValueError("value outside factor range")
        return number

    def validate_observation(self, value: Decimal) -> Decimal:
        if not isinstance(value, Decimal):
            raise ValueError("factor inputs must be Decimal, never float/bool")
        number = decimal_input(value)
        if (
            self.observation_minimum is not None
            and (
                number < self.observation_minimum
                or self.observation_minimum_exclusive
                and number == self.observation_minimum
            )
            or self.observation_maximum is not None
            and number > self.observation_maximum
        ):
            raise ValueError("observation outside physical factor range")
        return number


FACTOR_SPECS: Mapping[str, FactorSpec] = MappingProxyType(
    {
        "close": FactorSpec(
            unit="currency",
            observation_minimum=Decimal(0),
            observation_minimum_exclusive=True,
        ),
        "turnover": FactorSpec(
            unit="fraction",
            maximum=Decimal(1),
            observation_minimum=Decimal(0),
            observation_maximum=Decimal(1),
        ),
        "amount": FactorSpec(unit="currency", observation_minimum=Decimal(0)),
        "volume_ratio": FactorSpec(unit="ratio", observation_minimum=Decimal(0)),
        "momentum20": FactorSpec(unit="fraction", minimum=None),
        "rsi14": FactorSpec(
            unit="points",
            maximum=Decimal(100),
            observation_minimum=Decimal(0),
            observation_maximum=Decimal(100),
        ),
        "pe_ttm": FactorSpec(unit="ratio"),
        "pb": FactorSpec(unit="ratio"),
        "net_flow": FactorSpec(unit="currency", minimum=None),
        "roe": FactorSpec(unit="fraction", maximum=Decimal(1)),
        "drawdown60": FactorSpec(
            unit="fraction",
            maximum=Decimal(1),
            observation_minimum=Decimal(0),
            observation_maximum=Decimal(1),
        ),
    }
)
_OPERATORS = MappingProxyType(
    {
        "gt": operator.gt,
        "ge": operator.ge,
        "lt": operator.lt,
        "le": operator.le,
        "eq": operator.eq,
    }
)


class Condition(StrategyModel):
    factor: Identifier
    operator: Literal["gt", "ge", "lt", "le", "eq"]
    value: FiniteDecimal
    unit: Unit

    @model_validator(mode="after")
    def allowed(self) -> Self:
        spec = FACTOR_SPECS.get(self.factor)
        if spec is None:
            raise ValueError("factor is not whitelisted")
        if self.unit != spec.unit:
            raise ValueError("factor unit mismatch")
        spec.validate_value(self.value)
        return self


class ConditionSet(StrategyModel):
    combinator: Literal["AND"] = "AND"
    conditions: Annotated[tuple[Condition, ...], Field(min_length=1, max_length=16)]


class ConditionResult(StrategyModel):
    status: Literal["hit", "miss", "input_unavailable"]
    missing_inputs: tuple[str, ...] = ()
    matched: tuple[bool | None, ...]


def evaluate_conditions(
    rules: ConditionSet,
    factors: Mapping[str, Decimal | None],
) -> ConditionResult:
    missing: list[str] = []
    matched: list[bool | None] = []
    for condition in rules.conditions:
        value = factors.get(condition.factor)
        if value is None:
            if condition.factor not in missing:
                missing.append(condition.factor)
            matched.append(None)
        else:
            number = FACTOR_SPECS[condition.factor].validate_observation(value)
            matched.append(_OPERATORS[condition.operator](number, condition.value))
    return ConditionResult(
        status="input_unavailable" if missing else "hit" if all(matched) else "miss",
        missing_inputs=tuple(missing),
        matched=tuple(matched),
    )
