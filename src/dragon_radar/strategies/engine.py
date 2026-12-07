"""Pure worker-side strategy evaluation over immutable canonical PIT bundles."""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import Self

from pydantic import model_validator

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.strategies import STRATEGY_RULE_VERSION
from dragon_radar.strategies import indicators as ind
from dragon_radar.strategies.catalog import get_strategy, validate_parameters
from dragon_radar.strategies.conditions import FACTOR_SPECS
from dragon_radar.strategies.events import evaluate_events
from dragon_radar.strategies.fundamental import (
    annual_period,
    annual_value,
    evaluate_fundamental,
)
from dragon_radar.strategies.inputs import StrategyInputs, assemble_inputs
from dragon_radar.strategies.models import (
    Evidence,
    FiniteDecimal,
    Identifier,
    InputCoverage,
    InputProvenance,
    RunIdentity,
    StrategyModel,
    StrategyResult,
)
from dragon_radar.strategies.technical import Outcome, RuleContext, evaluate_technical

_TECHNICAL = {
    "ST03",
    "ST04",
    "ST05",
    "ST09",
    "ST10",
    "ST11",
    "ST12",
    "ST13",
    "ST14",
    "ST17",
    "ST18",
    "ST19",
    "ST20",
    "ST27",
}
_FUNDAMENTAL = {"ST06", "ST07", "ST08", "ST24", "ST25", "ST26", "ST30", "ST31"}
_POOL = {"ST26", "ST30"}


def _evaluate(strategy_id, inputs, parameters):
    definition = get_strategy(strategy_id)
    ready = assemble_inputs(inputs)
    requirements = tuple(
        (f"dataset:{kind}", kind not in dict(ready.problems))
        for kind in ("security", "candles")
    )
    requirements += (
        (
            "strategy_rule_version",
            inputs.identity.strategy_rule_version == STRATEGY_RULE_VERSION,
        ),
    )
    if strategy_id != "ST28":
        requirements += (
            (
                "target_session",
                bool(ready.candles)
                and ready.candles[-1].trade_date == ready.calendar.trade_date,
            ),
        )
    if any(not valid for _, valid in requirements):
        return Outcome(
            "input_unavailable",
            (),
            requirements,
            tuple(
                reason
                for kind, reason in ready.problems
                if kind in ("security", "candles")
            ),
        )
    if ready.scope not in definition.scopes:
        return Outcome("not_applicable", (), requirements, ("unsupported_scope",))
    ctx = RuleContext(ready, parameters)
    ctx.requirements.update(requirements)
    if strategy_id in _TECHNICAL:
        return evaluate_technical(strategy_id, ctx)
    if strategy_id in _FUNDAMENTAL:
        return evaluate_fundamental(strategy_id, ctx)
    if strategy_id in ("ST15", "ST16"):
        from dragon_radar.strategies.structural import evaluate_structural

        status, evidence = evaluate_structural(strategy_id, ready.candles, parameters)
        return Outcome(status, evidence, tuple(ctx.requirements.items()))
    return evaluate_events(strategy_id, ctx)


def _result(strategy_id, inputs, outcome, score=None):
    missing = tuple(name for name, valid in outcome.requirements if not valid)
    return StrategyResult(
        identity=inputs.identity,
        strategy_id=strategy_id,
        security_id=inputs.security_id,
        status=outcome.status,
        evidence=outcome.evidence,
        reasons=outcome.reasons,
        score=score,
        missing_inputs=missing,
        coverage=InputCoverage(
            expected=len(outcome.requirements),
            valid=len(outcome.requirements) - len(missing),
            missing=len(missing),
        ),
    )


def _unavailable(outcome, reason):
    return replace(
        outcome,
        status="input_unavailable",
        requirements=outcome.requirements + ((reason, False),),
        reasons=outcome.reasons + (reason,),
        dimensions=(),
    )


def evaluate(
    strategy_id: str,
    inputs: StrategyInputs,
    parameters: Mapping[str, object] | None = None,
) -> StrategyResult:
    """Evaluate one builtin; percentile strategies require evaluate_pool."""
    params = validate_parameters(strategy_id, parameters)
    with localcontext(_decimal_context()):
        outcome = _evaluate(strategy_id, inputs, params)
        if strategy_id in _POOL and outcome.status in ("hit", "miss"):
            outcome = _unavailable(outcome, "complete_pool_evaluation_required")
        return _result(strategy_id, inputs, outcome)


def evaluate_pool(
    strategy_id: str,
    inputs: tuple[StrategyInputs, ...],
    parameters: Mapping[str, object] | None = None,
) -> tuple[StrategyResult, ...]:
    """Return security-ID ordered results; rank only a complete eligible pool."""
    params = validate_parameters(strategy_id, parameters)
    if not isinstance(inputs, tuple) or not inputs:
        raise ValueError("nonempty immutable input pool required")
    first = inputs[0]
    expected = set(first.pool_security_ids)
    actual = [row.security_id for row in inputs]
    if len(set(actual)) != len(actual) or set(actual) - expected:
        raise ValueError("duplicate or extra pool security")
    for row in inputs:
        if (
            row.identity != first.identity
            or row.clock != first.clock
            or row.grants != first.grants
            or set(row.pool_security_ids) != expected
            or row.calendar.model_dump(exclude={"exchange"})
            != first.calendar.model_dump(exclude={"exchange"})
        ):
            raise ValueError("mixed pool identity/calendar/clock/grants")
    ordered = tuple(sorted(inputs, key=lambda row: row.security_id))
    with localcontext(_decimal_context()):
        outcomes = tuple(_evaluate(strategy_id, row, params) for row in ordered)
        if strategy_id not in _POOL:
            return tuple(
                _result(strategy_id, row, result)
                for row, result in zip(ordered, outcomes, strict=True)
            )
        eligible = {
            row.security_id: result
            for row, result in zip(ordered, outcomes, strict=True)
            if result.status in ("hit", "miss")
        }
        incomplete = set(actual) != expected or any(
            result.status == "input_unavailable" for result in outcomes
        )
        if incomplete or len(eligible) < 2:
            reason = "incomplete_pool" if incomplete else "eligible_pool_size_below_two"
            return tuple(
                _result(
                    strategy_id,
                    row,
                    _unavailable(result, reason)
                    if result.status in ("hit", "miss")
                    else result,
                )
                for row, result in zip(ordered, outcomes, strict=True)
            )
        ranks = tuple(
            ind.rank_percentiles(
                {sid: result.dimensions[i] for sid, result in eligible.items()},
                tuple(eligible),
            )
            for i in range(4)
        )
        scores = {
            sid: Decimal(25) * sum((rank[sid] for rank in ranks), Decimal(0))
            for sid in eligible
        }
        threshold = None
        if strategy_id == "ST30":
            ranked = sorted(scores.values(), reverse=True)
            threshold = ranked[min(params["top_n"], len(ranked)) - 1]
        results = []
        for row, outcome in zip(ordered, outcomes, strict=True):
            score = scores.get(row.security_id)
            if score is not None:
                outcome = replace(
                    outcome,
                    evidence=outcome.evidence
                    + tuple(
                        Evidence(
                            name=f"factor_percentile:{i}",
                            value=rank[row.security_id],
                            unit="fraction",
                        )
                        for i, rank in enumerate(ranks)
                    ),
                )
                if threshold is not None:
                    outcome = replace(
                        outcome, status="hit" if score >= threshold else "miss"
                    )
            results.append(_result(strategy_id, row, outcome, score))
        return tuple(results)


class FactorObservation(StrategyModel):
    factor: Identifier
    value: FiniteDecimal | None
    provenance: tuple[InputProvenance, ...]
    missing_reason: str | None

    @model_validator(mode="after")
    def coherent(self) -> Self:
        if self.factor not in FACTOR_SPECS:
            raise ValueError("factor is not whitelisted")
        if self.value is None:
            if not self.missing_reason:
                raise ValueError("missing observation requires reason")
        else:
            FACTOR_SPECS[self.factor].validate_observation(self.value)
            if self.missing_reason is not None or not self.provenance:
                raise ValueError(
                    "available observation requires provenance and no error"
                )
        return self


class FactorSnapshot(StrategyModel):
    identity: RunIdentity
    security_id: Identifier
    observations: tuple[FactorObservation, ...]

    @model_validator(mode="after")
    def whitelist(self) -> Self:
        if tuple(o.factor for o in self.observations) != tuple(FACTOR_SPECS):
            raise ValueError(
                "snapshot must contain the ordered complete factor whitelist"
            )
        return self


def _provenance(rows):
    unique = {
        (row.source_id, row.source_version, row.available_at): InputProvenance(
            source_id=row.source_id,
            source_version=row.source_version,
            available_at=row.available_at,
        )
        for row in rows
    }
    return tuple(unique[key] for key in sorted(unique))


def factor_snapshot(inputs: StrategyInputs) -> FactorSnapshot:
    """Materialize only whitelisted measured factors; never fill absent data."""
    ready = assemble_inputs(inputs)
    problems = dict(ready.problems)
    common = any(kind in problems for kind in ("security", "candles"))
    common = common or ready.scope not in ("D", "E", "M")
    common = common or inputs.identity.strategy_rule_version != STRATEGY_RULE_VERSION
    common = (
        common
        or not ready.candles
        or (ready.candles[-1].trade_date != ready.calendar.trade_date)
    )
    observations = []
    with localcontext(_decimal_context()):
        ctx = RuleContext(ready, {}) if not common else None
        for factor in FACTOR_SPECS:
            value, rows, reason = None, (), "missing_or_undefined_observation"
            if common:
                reason = "unavailable_calendar_security_or_source"
            elif factor in ("close", "turnover", "amount"):
                value = (
                    ctx.closes[-1]
                    if factor == "close"
                    else getattr(
                        ready.candles[-1],
                        factor,
                    )
                )
                rows = ready.candles[-1:]
            elif factor in ("volume_ratio", "momentum20", "rsi14", "drawdown60"):
                value = {
                    "volume_ratio": lambda: ctx.vr(5),
                    "momentum20": lambda: ind.momentum(ctx.closes, 20),
                    "rsi14": lambda: ind.rsi(ctx.closes, 14),
                    "drawdown60": lambda: ind.maximum_drawdown(ctx.closes, 60),
                }[factor]()
                rows = ready.candles
            elif ready.scope != "D":
                reason = "factor_not_applicable_to_scope"
            elif factor in ("pe_ttm", "pb"):
                rows = tuple(
                    v
                    for v in ready.valuations
                    if v.currency == ready.candles[-1].currency
                )
                if "valuations" not in problems and len(rows) == 1:
                    value = getattr(rows[0], factor)
                else:
                    reason = problems.get("valuations", reason)
            elif factor == "net_flow":
                rows = tuple(
                    f for f in ready.flows if f.currency == ready.candles[-1].currency
                )
                if "flows" not in problems and len(rows) == 1:
                    value = rows[0].net_flow
                else:
                    reason = problems.get("flows", reason)
            elif factor == "roe":
                annual = annual_period(ctx)
                value = annual_value(ctx, annual, "roe")
                if "financial" in problems:
                    value, reason = None, problems["financial"]
                rows = (
                    ()
                    if annual is None
                    else (annual,)
                    + tuple(
                        f
                        for f in ready.financial_facts
                        if f.metric == "roe"
                        and f.fiscal_period == annual.fiscal_period
                        and f.accounting_basis == annual.accounting_basis
                        and f.currency == annual.currency
                        and f.period_type == "annual"
                    )
                )
            observations.append(
                FactorObservation(
                    factor=factor,
                    value=value,
                    provenance=_provenance(rows) if value is not None else (),
                    missing_reason=reason if value is None else None,
                )
            )
    return FactorSnapshot(
        identity=inputs.identity,
        security_id=inputs.security_id,
        observations=tuple(observations),
    )


def factor_values(inputs: StrategyInputs) -> Mapping[str, Decimal | None]:
    return MappingProxyType(
        {item.factor: item.value for item in factor_snapshot(inputs).observations}
    )
