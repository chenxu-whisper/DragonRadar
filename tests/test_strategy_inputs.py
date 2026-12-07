"""Canonical input and PIT regression fixtures; no provider or database."""

import importlib
import importlib.util
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from dragon_radar.domain.models import SecurityState
from dragon_radar.strategies.models import Candle, FinancialFact, RunIdentity

NOW = datetime(2026, 11, 25, 7, tzinfo=UTC)


def api():
    name = "dragon_radar.strategies.inputs"
    assert importlib.util.find_spec(name), "canonical PIT inputs module is required"
    return importlib.import_module(name)


def changed(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def identity(**changes):
    return RunIdentity(
        **{
            "publication_id": "pub",
            "market_snapshot_id": "market",
            "topic_snapshot_id": "topic",
            "role_rule_version": "role-v1",
            "strategy_rule_version": "strategy-research-v1",
            "compute_version": "engine-v1",
            "definition_revision": 1,
            "config_hash": "a" * 64,
            "cutoff": NOW,
            "pool_version": "pool",
            "calendar_version": "calendar",
            "adjustment_version": "adj",
            **changes,
        }
    )


def provenance(**changes):
    return {
        "source_id": "licensed",
        "source_version": "v1",
        "available_at": NOW,
        **changes,
    }


def bundle(prices=None, *, security_id="s1", **changes):
    module = api()
    prices = prices if prices is not None else [D(10)] * 81
    ends = tuple(NOW - timedelta(days=len(prices) - i - 1) for i in range(len(prices)))
    bars = tuple(
        Candle(
            **provenance(available_at=end),
            security_id=security_id,
            trade_date=end.date(),
            timeframe="daily",
            end_at=end,
            open=value,
            high=value + D(".1"),
            low=value - D(".1"),
            close=value,
            volume="100",
            amount="100000000",
            turnover=".05",
            adjustment_factor="1",
            adjustment_version="adj",
            currency="CNY",
            price_unit="currency_per_share",
            volume_unit="share",
            previous_close=prices[max(i - 1, 0)],
            limit_status="no_limit",
        )
        for i, (end, value) in enumerate(zip(ends, prices, strict=True))
    )
    state = SecurityState(
        security_id=security_id,
        name="Test",
        board="main",
        security_type="stock",
        board_category="sh_main",
        exchange="XSHG",
        effective_from=ends[0].date(),
        available_at=ends[0],
        suspended=False,
        is_st=False,
        is_delisting=False,
        source_id="licensed",
        source_version="v1",
        pool_version="pool",
    )
    grant = module.SourcePermission(
        grant_id="grant",
        source_id="licensed",
        approved=True,
        local_storage=True,
        compute=True,
        starts_at=ends[0] - timedelta(days=400),
        kinds=module.FACT_KINDS,
    )
    calendar = module.CalendarInput(
        version="calendar",
        exchange="XSHG",
        timezone="Asia/Shanghai",
        timeframe="daily",
        trade_date=NOW.date(),
        end_times=ends,
        auction_times=tuple(
            (NOW - timedelta(days=i)).replace(hour=1, minute=25)
            for i in reversed(range(6))
        ),
    )
    return module.StrategyInputs(
        **{
            "identity": identity(),
            "clock": NOW,
            "calendar": calendar,
            "grants": (grant,),
            "pool_security_ids": ("s1", "s2"),
            "datasets": tuple(
                module.DatasetManifest(
                    **provenance(),
                    dataset_id=f"archive-{kind}",
                    kind=kind,
                    publication_id="pub",
                    market_snapshot_id="market",
                    topic_snapshot_id="topic",
                    complete=True,
                )
                for kind in module.FACT_KINDS
            ),
            "security_id": security_id,
            "security_states": (state,),
            "candles": bars,
            **changes,
        }
    )


def financial(metric="net_profit", *, value="100", **changes):
    return FinancialFact(
        **{
            **provenance(),
            "issuer_id": "s1",
            "metric": metric,
            "fiscal_period": "FY25",
            "period_type": "annual",
            "accounting_basis": "GAAP",
            "currency": "CNY",
            "revision": "r1",
            "value": value,
            "first_available_at": NOW,
            **changes,
        }
    )


def period(year=2025, **changes):
    return api().FinancialPeriod(
        **{
            **provenance(),
            "issuer_id": "s1",
            "fiscal_period": f"FY{year % 100}",
            "fiscal_year": year,
            "period_end": date(year, 12, 31),
            "period_type": "annual",
            "accounting_basis": "GAAP",
            "currency": "CNY",
            "complete": True,
            **changes,
        }
    )


def test_canonical_roundtrip_frozen_and_explicit_contract():
    module = api()
    raw = bundle()
    assert module.StrategyInputs.model_validate_json(raw.model_dump_json()) == raw
    assert raw.schema_version == "strategy-inputs-v1"
    with pytest.raises(ValidationError):
        raw.clock = NOW
    for field in ("clock", "calendar", "grants", "pool_security_ids"):
        data = raw.model_dump()
        del data[field]
        with pytest.raises(ValidationError):
            module.StrategyInputs.model_validate(data)
    ready = module.assemble_inputs(raw)
    assert ready.candles == raw.candles
    assert ready.scope == "D"
    assert not ready.problems


def test_future_invariance_and_exact_calendar_gaps():
    module = api()
    raw = bundle()
    future = changed(
        raw.candles[-1],
        end_at=NOW + timedelta(days=1),
        available_at=NOW + timedelta(days=1),
        trade_date=NOW.date() + timedelta(days=1),
        close="10.05",
    )
    assert module.assemble_inputs(changed(raw, candles=raw.candles + (future,))) == (
        module.assemble_inputs(raw)
    )
    ready = module.assemble_inputs(changed(raw, candles=raw.candles[1:]))
    assert "candles" in dict(ready.problems)
    assert "candles" in dict(
        module.assemble_inputs(
            changed(raw, candles=raw.candles + raw.candles[-1:])
        ).problems
    )


@pytest.mark.parametrize(
    "change",
    [
        {"approved": False},
        {"compute": False},
        {"local_storage": False},
        {"expires_at": NOW},
        {"revoked_at": NOW},
        {"kinds": ("events",)},
    ],
)
def test_grants_fail_closed_at_both_clocks(change):
    raw = bundle()
    raw = changed(raw, grants=(changed(raw.grants[0], **change),))
    assert "candles" in dict(api().assemble_inputs(raw).problems)


def test_operation_clock_revocation_and_future_grant_do_not_authorize_history():
    raw = bundle()
    grant = changed(raw.grants[0], revoked_at=NOW + timedelta(seconds=1))
    assert "candles" in dict(
        api()
        .assemble_inputs(
            changed(raw, clock=NOW + timedelta(seconds=2), grants=(grant,))
        )
        .problems
    )
    grant = changed(raw.grants[0], starts_at=NOW + timedelta(seconds=1))
    assert "candles" in dict(
        api().assemble_inputs(changed(raw, grants=(grant,))).problems
    )


def test_directory_scope_suspension_units_and_versions_are_not_inferred():
    raw = bundle()
    for patch in (
        {"suspended": None},
        {"suspended": True},
        {"security_type": None},
        {"pool_version": "wrong"},
    ):
        ready = api().assemble_inputs(
            changed(raw, security_states=(changed(raw.security_states[0], **patch),))
        )
        assert "security" in dict(ready.problems)
    bad = changed(raw.candles[-1], adjustment_version="wrong")
    assert "candles" in dict(
        api().assemble_inputs(changed(raw, candles=raw.candles[:-1] + (bad,))).problems
    )


def test_financial_revisions_visible_ambiguity_and_complete_annual_selection():
    module = api()
    original = financial(
        available_at=NOW - timedelta(days=1), first_available_at=NOW - timedelta(days=1)
    )
    correction = changed(original, available_at=NOW, revision="r2", value="120")
    future = changed(correction, available_at=NOW + timedelta(days=1), value="999")
    raw = bundle(
        financial_facts=(original, correction, future), financial_periods=(period(),)
    )
    ready = module.assemble_inputs(raw)
    assert ready.financial_facts == (correction,)
    conflict = changed(correction, revision="conflict", value="121")
    ready = module.assemble_inputs(
        changed(raw, financial_facts=(original, correction, conflict))
    )
    assert "financial" in dict(ready.problems)
    assert module.assemble_inputs(
        changed(
            raw, financial_facts=(original, correction, changed(future, value="555"))
        )
    ) == module.assemble_inputs(raw)


def test_first_surprise_keeps_original_actual_and_pre_release_expectation():
    module = api()
    release = NOW - timedelta(hours=1)
    actual = financial(available_at=release, first_available_at=release)
    correction = changed(actual, available_at=NOW, revision="r2", value="10")
    early = changed(
        actual,
        kind="expectation",
        value="80",
        revision="e1",
        available_at=release - timedelta(hours=1),
        first_available_at=None,
    )
    late = changed(early, available_at=NOW, revision="e2", value="999")
    ready = module.assemble_inputs(
        bundle(
            financial_facts=(actual, correction, early, late),
        )
    )
    assert ready.surprises == ((actual, early),)
    ready = module.assemble_inputs(bundle(financial_facts=(correction, early)))
    assert not ready.surprises
    assert "surprises" in dict(ready.problems)


@pytest.mark.parametrize(
    "field,value",
    [
        ("volume", True),
        ("price", 1.0),
        ("previous_close", "NaN"),
        ("stage", "close"),
        ("end_at", NOW),
        ("completed", False),
    ],
)
def test_auction_strict_separate_stage_contract(field, value):
    module = api()
    kwargs = {
        **provenance(),
        "security_id": "s1",
        "trade_date": NOW.date(),
        "end_at": NOW.replace(hour=1, minute=25),
        "stage": "09:25",
        "volume": "100",
        "price": "10.2",
        "previous_close": "10",
        "currency": "CNY",
        "volume_unit": "share",
        "completed": True,
    }
    with pytest.raises(ValidationError):
        module.AuctionFact.model_validate({**kwargs, field: value})


def test_calendar_and_pool_identity_reject_malformed_requests():
    raw = bundle()
    with pytest.raises(ValidationError):
        changed(raw, clock=NOW - timedelta(seconds=1))
    with pytest.raises(ValidationError):
        changed(raw, pool_security_ids=("s1", "s1"))
    with pytest.raises(ValidationError):
        changed(raw, calendar=changed(raw.calendar, version="wrong"))
    with pytest.raises(ValidationError):
        changed(raw.calendar, end_times=tuple(reversed(raw.calendar.end_times)))


def test_target_session_cannot_be_in_future_of_cutoff():
    raw = bundle()
    with pytest.raises(ValidationError):
        changed(
            raw,
            calendar=changed(
                raw.calendar,
                trade_date=NOW.date() + timedelta(days=1),
            ),
        )


def test_source_manifest_publication_completeness_and_currency_are_enforced():
    raw = bundle()
    for patch in (
        {"complete": False},
        {"publication_id": "other"},
        {"market_snapshot_id": "other"},
        {"source_version": "other"},
    ):
        manifests = tuple(
            changed(d, **patch) if d.kind == "candles" else d for d in raw.datasets
        )
        assert "candles" in dict(
            api()
            .assemble_inputs(
                changed(raw, datasets=manifests),
            )
            .problems
        )
    for patch in ({"currency": "USD"}, {"timeframe": "minute", "batch_id": "batch"}):
        bars = raw.candles[:-1] + (changed(raw.candles[-1], **patch),)
        assert "candles" in dict(
            api().assemble_inputs(changed(raw, candles=bars)).problems
        )


def test_calendar_timezone_is_a_validated_contract_error():
    raw = bundle()
    with pytest.raises(ValidationError):
        changed(raw.calendar, timezone="not/a-timezone")


def test_versioned_nonmain_directory_does_not_infer_category_or_change_shared_model():
    raw = bundle()
    directory = api().SecurityDirectoryFact.model_validate(
        {
            **raw.security_states[0].model_dump(),
            "board_category": "star",
        }
    )
    raw = changed(raw, security_states=(directory,))
    assert api().StrategyInputs.model_validate_json(raw.model_dump_json()) == raw
    assert api().assemble_inputs(raw).security.board_category == "star"
    with pytest.raises(ValidationError):
        SecurityState.model_validate(directory.model_dump())
