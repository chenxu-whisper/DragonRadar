"""Pure engine regression tests against the frozen rule contracts."""

import importlib
import importlib.util
from datetime import timedelta
from decimal import Decimal as D
from decimal import localcontext

import pytest
from test_strategy_inputs import (
    NOW,
    api,
    bundle,
    changed,
    financial,
    period,
    provenance,
)

from dragon_radar.strategies.models import EventFact, Evidence, RoleCandidate

IDS = tuple(f"ST{i:02}" for i in range(1, 32) if i not in (15, 16))


def engine():
    name = "dragon_radar.strategies.engine"
    assert importlib.util.find_spec(name), "pure engine module is required"
    return importlib.import_module(name)


def last(raw, **patch):
    return changed(raw, candles=raw.candles[:-1] + (changed(raw.candles[-1], **patch),))


def valuation(**patch):
    return api().ValuationFact(
        **{
            **provenance(),
            "security_id": "s1",
            "trade_date": NOW.date(),
            "currency": "CNY",
            "accounting_basis": "GAAP",
            "fiscal_period": "TTM",
            "revision": "v1",
            "pe_ttm": "10",
            "pb": "1",
            "net_profit": "100",
            **patch,
        }
    )


def flow(**patch):
    return api().FlowFact(
        **{
            **provenance(),
            "security_id": "s1",
            "trade_date": NOW.date(),
            "currency": "CNY",
            "net_flow": "10000000",
            "source_grant_id": "grant",
            "measurement": "actual_net_flow",
            "revision": "f1",
            "start_at": NOW - timedelta(hours=6),
            "end_at": NOW,
            **patch,
        }
    )


@pytest.mark.parametrize("sid", IDS)
def test_dispatch_scores_and_future_invariance(sid):
    raw = bundle()
    result = engine().evaluate(sid, raw)
    assert result.strategy_id == sid
    assert result.identity == raw.identity
    assert result.score is None
    future = changed(
        raw.candles[-1],
        end_at=NOW + timedelta(days=1),
        available_at=NOW + timedelta(days=1),
        trade_date=NOW.date() + timedelta(days=1),
    )
    assert (
        engine().evaluate(
            sid,
            changed(
                raw,
                candles=raw.candles + (future,),
                financial_facts=(financial(available_at=NOW + timedelta(days=1)),),
            ),
        )
        == result
    )


@pytest.mark.parametrize("sid", IDS)
def test_missing_calendar_and_unlicensed_sources_fail_closed(sid):
    raw = bundle()
    for invalid in (
        changed(raw, candles=raw.candles[1:]),
        changed(raw, grants=(changed(raw.grants[0], compute=False),)),
    ):
        result = engine().evaluate(sid, invalid)
        assert result.status == "input_unavailable"
        assert result.coverage.missing > 0


def test_factor_snapshot_exact_immutable_and_pit():
    raw = bundle(
        valuations=(valuation(),),
        flows=(flow(),),
        financial_periods=(period(),),
        financial_facts=(financial("roe", value=".12"),),
    )
    values = engine().factor_values(raw)
    assert set(values) == {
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
    }
    assert values["close"] == D(10)
    assert values["roe"] == D(".12")
    with pytest.raises(TypeError):
        values["close"] = D(1)
    snapshot = engine().factor_snapshot(raw)
    assert type(snapshot).model_validate_json(snapshot.model_dump_json()) == snapshot
    assert all(o.provenance for o in snapshot.observations if o.value is not None)
    denied = changed(raw, grants=(changed(raw.grants[0], compute=False),))
    assert all(v is None for v in engine().factor_values(denied).values())


def test_technical_breakout_boundaries_and_decimal_isolation():
    raw = last(bundle(), open="10", high="11", close="11", volume="150")
    expected = engine().evaluate("ST05", raw)
    assert expected.status == "hit"
    assert engine().evaluate("ST05", last(raw, volume="149.99")).status == "miss"
    assert engine().evaluate("ST05", last(raw, close="10.1")).status == "miss"
    assert (
        engine().evaluate("ST05", last(raw, volume=None)).status == "input_unavailable"
    )
    with localcontext() as ctx:
        ctx.prec = 4
        assert engine().evaluate("ST05", raw) == expected


def test_complete_pool_required_and_fixed_tied_percentiles():
    a = bundle(valuations=(valuation(),), flows=(flow(),))
    b = bundle(
        security_id="s2",
        valuations=(valuation(security_id="s2"),),
        flows=(flow(security_id="s2"),),
    )
    assert engine().evaluate("ST30", a).status == "input_unavailable"
    results = engine().evaluate_pool("ST30", (a, b), {"top_n": 1})
    assert [r.status for r in results] == ["hit", "hit"]
    assert [r.score for r in results] == [D(50), D(50)]
    assert engine().evaluate_pool("ST30", (a,))[0].status == "input_unavailable"
    with pytest.raises(ValueError):
        engine().evaluate_pool("ST30", (a, a))


def patch_at(raw, index, **patch):
    bars = list(raw.candles)
    bars[index] = changed(bars[index], **patch)
    return changed(raw, candles=tuple(bars))


def limited(raw, index, up=None):
    bar = raw.candles[index]
    return patch_at(
        raw,
        index,
        limit_status="limited",
        limit_date=bar.trade_date,
        limit_up=up or bar.close,
        limit_down=bar.low - D(1),
    )


def topic(**patch):
    return api().TopicFact(
        **{
            **provenance(),
            "publication_id": "pub",
            "market_snapshot_id": "market",
            "topic_snapshot_id": "topic",
            "security_id": "s1",
            "topic_id": "theme",
            "momentum_window": 20,
            "excess": ".1",
            "strength_percentile": ".8",
            "revision": "t1",
            **patch,
        }
    )


def event(**patch):
    return EventFact(
        **{
            **provenance(),
            "event_id": "event",
            "security_id": "s1",
            "event_type": "news",
            "source_grant_id": "grant",
            "association_basis": "direct issuer announcement",
            "directly_related": True,
            "confirmed": True,
            "direction": "positive",
            "first_available_at": NOW,
            "valid_from": NOW,
            "revision": "e1",
            **patch,
        }
    )


def role(**patch):
    return RoleCandidate(
        **{
            **provenance(),
            "publication_id": "pub",
            "market_snapshot_id": "market",
            "topic_snapshot_id": "topic",
            "role_rule_version": "role-v1",
            "security_id": "s1",
            "role": "emotion",
            "eligible": True,
            "evidence": (Evidence(name="original", value="00123"),),
            **patch,
        }
    )


def quality_facts():
    return (
        financial("roe", value=".12"),
        financial("net_profit", value="120"),
        financial("operating_cf", value="96"),
        financial("revenue", value="115"),
        financial("net_profit", value="100", fiscal_period="FY24"),
        financial("revenue", value="100", fiscal_period="FY24"),
    )


def hit_fixture(sid):
    raw = bundle()
    rising = [D(10) + D(i) / 100 for i in range(81)]
    if sid == "ST01":
        return last(
            changed(raw, roles=(role(),)), first_limit_at=NOW.replace(hour=2, minute=30)
        )
    if sid == "ST02":
        return last(
            changed(raw, topics=(topic(),)),
            close="11",
            high="11",
            first_limit_at=NOW.replace(hour=2, minute=30),
        )
    if sid == "ST03":
        return limited(limited(raw, -2), -3)
    if sid == "ST04":
        return last(
            bundle([D(20)] * 61 + [D(10)] * 19 + [D("10.1")]), open="10", volume="200"
        )
    if sid == "ST05":
        return last(raw, close="11", high="11", volume="150")
    if sid == "ST06":
        return last(bundle(rising, flows=(flow(),)), volume="150")
    if sid == "ST07":
        return bundle(
            rising, financial_periods=(period(),), financial_facts=quality_facts()
        )
    if sid in ("ST08", "ST25"):
        return changed(raw, valuations=(valuation(),))
    if sid == "ST09":
        return last(bundle([D(10)] * 71 + [D(9)] * 9 + [D(14)]), volume="120")
    if sid == "ST10":
        return bundle(rising)
    if sid == "ST11":
        return last(bundle(rising), low="10.7", volume="80")
    if sid in ("ST12", "ST13"):
        bars = tuple(
            changed(
                b,
                high="10.9" if sid == "ST12" else "11",
                low="9.9" if sid == "ST12" else "9",
            )
            for b in raw.candles
        )
        raw = changed(raw, candles=bars)
        return (
            raw
            if sid == "ST12"
            else limited(
                last(
                    raw,
                    close="12",
                    high="12",
                    volume="150",
                ),
                -1,
            )
        )
    if sid == "ST14":
        raw = patch_at(
            raw, -4, open="10", close="10.4", high="10.6", low="9.9", volume="200"
        )
        for i in (-3, -2, -1):
            raw = patch_at(raw, i, open="10.4", close="10.3", high="10.5", low="10.1")
        return raw
    if sid == "ST17":
        raw = patch_at(
            raw, -5, open="10", close="11", high="11.1", low="9.9", volume="200"
        )
        for i in (-4, -3, -2):
            raw = patch_at(raw, i, open="11", close="11", high="11.1", low="10.5")
        return last(raw, open="11.1", close="11.2", high="11.3", low="11", volume="240")
    if sid == "ST18":
        for i in (-30, -20):
            raw = patch_at(raw, i, open="9", close="9", low="8.9", high="9.1")
        return last(raw, close="11", high="11", volume="150")
    if sid == "ST19":
        return last(
            bundle([D(20)] * 66 + [D(19 - i) for i in range(14)] + [D(14)]),
            open="13",
            low="13",
        )
    if sid == "ST20":
        return last(raw, close="11", high="11")
    if sid == "ST21":
        return changed(raw, topics=(topic(),), events=(event(),))
    if sid == "ST22":
        return last(
            changed(raw, events=(event(event_type="contract"),)), close="11", high="11"
        )
    if sid == "ST23":
        return changed(
            raw,
            financial_facts=(
                financial(value="110"),
                financial(
                    value="100",
                    kind="expectation",
                    revision="expected",
                    available_at=NOW - timedelta(hours=1),
                    first_available_at=None,
                ),
            ),
        )
    if sid == "ST24":
        return changed(
            raw,
            financial_periods=(period(), period(2024)),
            financial_facts=quality_facts(),
        )
    if sid == "ST26":
        return bundle([D(20)] * 22 + [D(10)] * 58 + [D("10.1")])
    if sid == "ST27":
        return last(limited(raw, -2), volume="80")
    if sid == "ST28":
        raw = limited(limited(raw, -2), -3)
        auctions = tuple(
            api().AuctionFact(
                **provenance(available_at=t),
                security_id="s1",
                trade_date=t.date(),
                end_at=t,
                stage="09:25",
                completed=True,
                volume="200" if i == 5 else "100",
                price="10.1",
                previous_close="10",
                currency="CNY",
                volume_unit="share",
            )
            for i, t in enumerate(raw.calendar.auction_times)
        )
        return changed(raw, auctions=auctions)
    if sid == "ST29":
        emotions = tuple(
            api().EmotionFact(
                **provenance(available_at=t),
                publication_id="pub",
                market_snapshot_id="market",
                topic_snapshot_id="topic",
                record_id=f"e{i}",
                trade_date=t.date(),
                materialized=True,
                market_pool_version="whole-market",
                eligible_count=100,
                limit_up_count=i + 1,
                limit_down_count=0,
                failed_board_count=0,
            )
            for i, t in enumerate(raw.calendar.end_times[-3:])
        )
        return last(changed(raw, emotions=emotions), close="11", high="11")
    if sid == "ST30":
        return changed(raw, valuations=(valuation(),), flows=(flow(),))
    if sid == "ST31":
        return last(changed(raw, valuations=(valuation(),)), volume="120")
    raise AssertionError(sid)


def twin(raw):
    updates = {"security_id": "s2"}
    for field in ("candles", "security_states", "valuations", "flows"):
        updates[field] = tuple(
            changed(row, security_id="s2") for row in getattr(raw, field)
        )
    return changed(raw, **updates)


@pytest.mark.parametrize("sid", IDS)
def test_every_rule_default_positive_and_required_data_negative(sid):
    raw = hit_fixture(sid)
    result = (
        engine().evaluate_pool(sid, (raw, twin(raw)))[0]
        if sid in ("ST26", "ST30")
        else engine().evaluate(sid, raw)
    )
    assert result.status == "hit", (sid, result)
    assert result.score == (D(50) if sid in ("ST26", "ST30") else None)
    assert result.coverage.missing == 0
    assert (
        engine().evaluate(sid, changed(raw, candles=())).status == "input_unavailable"
    )


MISS_PARAMS = {
    "ST01": {"turnover_min": ".06"},
    "ST02": {"excess_min": ".1"},
    "ST03": {"limit_count_min": 3},
    "ST04": {"volume_ratio_min": "2.01"},
    "ST05": {"volume_ratio_min": "1.51"},
    "ST06": {"flow_ratio_min": ".11"},
    "ST07": {"roe_min": ".13"},
    "ST08": {"pe_max": "9"},
    "ST09": {"volume_ratio_min": "1.21"},
    "ST11": {"volume_ratio_max": ".79"},
    "ST12": {"position_max": ".09"},
    "ST13": {"volume_ratio_min": "1.51"},
    "ST14": {"bullish_return_min": ".041"},
    "ST17": {"volume_ratio_min": "2.01"},
    "ST18": {"volume_ratio_min": "1.51"},
    "ST19": {"oversold_level": "100"},
    "ST21": {"strength_percentile_min": ".81"},
    "ST22": {"max_age_hours": 1},
    "ST23": {"surprise_min": ".101"},
    "ST24": {"roe_min": ".13"},
    "ST25": {"pe_max": "9"},
    "ST26": {"price_min": "11"},
    "ST27": {"volume_ratio_max": ".79"},
    "ST28": {"auction_volume_ratio_min": "2.01"},
    "ST29": {},
    "ST31": {"volume_ratio_min": "1.21"},
}


@pytest.mark.parametrize("sid", IDS)
def test_every_rule_complete_negative(sid):
    raw = hit_fixture(sid)
    params = MISS_PARAMS.get(sid)
    if sid in ("ST10", "ST20"):
        raw = bundle()
    elif sid == "ST22":
        raw = changed(
            raw,
            events=(
                changed(raw.events[0], first_available_at=NOW - timedelta(hours=2)),
            ),
        )
    elif sid == "ST29":
        raw = changed(
            raw, emotions=tuple(changed(e, limit_up_count=1) for e in raw.emotions)
        )
    elif sid == "ST30":
        raw = changed(
            raw, valuations=(valuation(pe_ttm="20"),), flows=(flow(net_flow="0"),)
        )
        other = twin(hit_fixture(sid))
        result = engine().evaluate_pool(sid, (raw, other), {"top_n": 1})[0]
        assert result.status == "miss"
        assert result.score == D(25)
        return
    result = (
        engine().evaluate_pool(sid, (raw, twin(raw)), params)[0]
        if sid == "ST26"
        else engine().evaluate(sid, raw, params)
    )
    assert result.status == "miss", (sid, result)


@pytest.mark.parametrize("sid", IDS)
def test_positive_runs_are_future_and_decimal_context_invariant(sid):
    raw = hit_fixture(sid)

    def run(value):
        return (
            engine().evaluate_pool(sid, (value, twin(value)))[0]
            if sid in ("ST26", "ST30")
            else engine().evaluate(sid, value)
        )

    expected = run(raw)
    future = changed(
        raw.candles[-1],
        end_at=NOW + timedelta(days=1),
        available_at=NOW + timedelta(days=1),
        trade_date=NOW.date() + timedelta(days=1),
        limit_status="no_limit",
        limit_up=None,
        limit_down=None,
        limit_date=None,
        first_limit_at=None,
    )
    assert run(changed(raw, candles=raw.candles + (future,))) == expected
    with localcontext() as context:
        context.prec = 3
        assert run(raw) == expected


@pytest.mark.parametrize("sid", ["ST01", "ST02"])
def test_seal_and_turnover_closed_boundaries(sid):
    raw = hit_fixture(sid)
    for turnover in (".03", ".25"):
        assert engine().evaluate(sid, last(raw, turnover=turnover)).status == "hit"
    for turnover in (".029999", ".250001"):
        assert engine().evaluate(sid, last(raw, turnover=turnover)).status == "miss"
    assert (
        engine()
        .evaluate(
            sid, last(raw, first_limit_at=(NOW.replace(hour=2, minute=30, second=1)))
        )
        .status
        == "miss"
    )
    assert (
        engine()
        .evaluate(sid, last(raw, turnover=None, first_limit_at=None))
        .coverage.missing
        >= 2
    )


def test_original_role_evidence_order_and_degradation_are_immutable():
    raw = hit_fixture("ST01")
    original = raw.roles[0]
    result = engine().evaluate("ST01", raw)
    assert result.evidence[: len(original.evidence)] == original.evidence
    assert result.evidence[0].value == "00123"
    degraded = changed(original, degradation_reasons=("coverage_gap",))
    result = engine().evaluate("ST01", changed(raw, roles=(degraded,)))
    assert result.status == "miss"
    assert result.reasons == ("coverage_gap",)
    assert raw.roles[0] == original
    for field in (
        "publication_id",
        "market_snapshot_id",
        "topic_snapshot_id",
        "role_rule_version",
    ):
        result = engine().evaluate(
            "ST01",
            changed(
                raw,
                roles=(changed(original, **{field: "wrong"}),),
            ),
        )
        assert result.status == "input_unavailable"


@pytest.mark.parametrize("sid", ["ST21", "ST22"])
def test_event_age_inclusive_expiry_exclusive_and_confirmation(sid):
    raw = hit_fixture(sid)
    original = raw.events[0]
    boundary = changed(original, first_available_at=NOW - timedelta(hours=72))
    assert engine().evaluate(sid, changed(raw, events=(boundary,))).status == "hit"
    for patch in (
        {"first_available_at": NOW - timedelta(hours=72, microseconds=1)},
        {"confirmed": False},
        {"directly_related": False},
        {"direction": "unknown"},
        {"valid_until": NOW, "valid_from": NOW - timedelta(days=1)},
    ):
        assert (
            engine()
            .evaluate(sid, changed(raw, events=(changed(original, **patch),)))
            .status
            == "miss"
        )
    denied = changed(original, source_grant_id="not-granted")
    assert (
        engine().evaluate(sid, changed(raw, events=(denied,))).status
        == "input_unavailable"
    )


def test_financial_complete_annual_comparability_and_corrected_versions():
    raw = hit_fixture("ST24")
    assert engine().evaluate("ST24", raw).status == "hit"
    quarterly = tuple(changed(f, period_type="quarter") for f in raw.financial_facts)
    assert (
        engine()
        .evaluate(
            "ST24",
            changed(
                raw,
                financial_facts=quarterly,
            ),
        )
        .status
        == "input_unavailable"
    )
    incompatible = changed(raw.financial_periods[1], accounting_basis="different")
    assert (
        engine()
        .evaluate(
            "ST24",
            changed(
                raw,
                financial_periods=(raw.financial_periods[0], incompatible),
            ),
        )
        .status
        == "input_unavailable"
    )
    old = tuple(
        changed(
            f,
            available_at=NOW - timedelta(days=1),
            first_available_at=NOW - timedelta(days=1),
        )
        for f in raw.financial_facts
    )
    correction = changed(old[0], value=".01", available_at=NOW, revision="corrected")
    result = engine().evaluate(
        "ST24", changed(raw, financial_facts=old + (correction,))
    )
    assert result.status == "miss"
    assert "corrected" in [e.value for e in result.evidence]


@pytest.mark.parametrize("sid", ["ST08", "ST25", "ST30", "ST31"])
def test_nonpositive_profit_is_not_applicable(sid):
    raw = hit_fixture(sid)
    assert (
        engine()
        .evaluate(
            sid,
            changed(
                raw,
                valuations=(changed(raw.valuations[0], net_profit="0"),),
            ),
        )
        .status
        == "not_applicable"
    )


def test_surprise_corrections_do_not_rewrite_first_release():
    raw = hit_fixture("ST23")
    actual, expected = raw.financial_facts
    actual = changed(
        actual,
        available_at=NOW - timedelta(hours=1),
        first_available_at=NOW - timedelta(hours=1),
    )
    expected = changed(expected, available_at=NOW - timedelta(hours=2))
    correction = changed(actual, available_at=NOW, revision="r2", value="1")
    late_expected = changed(expected, available_at=NOW, revision="e2", value="999")
    result = engine().evaluate(
        "ST23",
        changed(
            raw,
            financial_facts=(actual, expected, correction, late_expected),
        ),
    )
    assert result.status == "hit"
    assert (
        engine()
        .evaluate(
            "ST23",
            changed(
                raw,
                financial_facts=(correction, expected),
            ),
        )
        .status
        == "input_unavailable"
    )


def test_auction_streak_boundary_same_stage_and_missing_samples():
    raw = hit_fixture("ST28")
    for price in ("10.1", "10.3"):
        auctions = raw.auctions[:-1] + (changed(raw.auctions[-1], price=price),)
        assert (
            engine().evaluate("ST28", changed(raw, auctions=auctions)).status == "hit"
        )
    assert engine().evaluate("ST28", limited(raw, -4)).status == "miss"
    assert engine().evaluate(
        "ST28", changed(raw, auctions=raw.auctions[1:])
    ).status == ("input_unavailable")
    assert (
        engine().evaluate("ST28", changed(raw, auctions=())).status
        == "input_unavailable"
    )
    auctions = (
        tuple(changed(a, volume="0") for a in raw.auctions[:-1]) + raw.auctions[-1:]
    )
    assert (
        engine().evaluate("ST28", changed(raw, auctions=auctions)).status
        == "input_unavailable"
    )


def test_pool_missing_dimensions_block_every_score_and_mixed_identity_rejected():
    raw = hit_fixture("ST30")
    missing = changed(twin(raw), flows=())
    results = engine().evaluate_pool("ST30", (raw, missing))
    assert all(r.status == "input_unavailable" and r.score is None for r in results)
    for patch in (
        {"clock": NOW + timedelta(seconds=1)},
        {"identity": changed(raw.identity, config_hash="b" * 64)},
        {"calendar": changed(raw.calendar, end_times=raw.calendar.end_times[1:])},
    ):
        with pytest.raises(ValueError):
            engine().evaluate_pool("ST30", (raw, changed(twin(raw), **patch)))


def test_ranking_eligible_pool_excludes_known_nonpositive_profit_and_ties():
    a = hit_fixture("ST30")
    b = twin(a)
    c = changed(
        b,
        security_id="s3",
        pool_security_ids=("s1", "s2", "s3"),
        security_states=tuple(changed(s, security_id="s3") for s in b.security_states),
        candles=tuple(changed(s, security_id="s3") for s in b.candles),
        flows=(flow(security_id="s3"),),
        valuations=(valuation(security_id="s3", net_profit="0"),),
    )
    a, b = (changed(row, pool_security_ids=c.pool_security_ids) for row in (a, b))
    results = engine().evaluate_pool("ST30", (c, b, a), {"top_n": 1})
    assert [r.security_id for r in results] == ["s1", "s2", "s3"]
    assert [r.score for r in results] == [D(50), D(50), None]
    assert results[-1].status == "not_applicable"


@pytest.mark.parametrize("sid", tuple(sid for sid in IDS if sid != "ST28"))
def test_no_prior_session_can_impersonate_current_target(sid):
    raw = hit_fixture(sid)
    stale = changed(
        raw,
        candles=raw.candles[:-1],
        calendar=changed(raw.calendar, end_times=raw.calendar.end_times[:-1]),
    )
    assert engine().evaluate(sid, stale).status == "input_unavailable"
    assert all(value is None for value in engine().factor_values(stale).values())


def test_auction_can_run_before_daily_close_without_future_daily_candle():
    raw = hit_fixture("ST28")
    morning = NOW.replace(hour=1, minute=26)
    raw = changed(
        raw,
        identity=changed(raw.identity, cutoff=morning),
        clock=morning,
        candles=raw.candles[:-1],
        datasets=tuple(changed(d, available_at=morning) for d in raw.datasets),
    )
    assert engine().evaluate("ST28", raw).status == "hit"


def test_mixed_shanghai_shenzhen_main_board_pool_uses_shared_calendar_endpoints():
    raw = hit_fixture("ST26")
    other = twin(raw)
    other = changed(
        other,
        calendar=changed(other.calendar, exchange="XSHE"),
        security_states=tuple(
            changed(s, exchange="XSHE", board_category="sz_main")
            for s in other.security_states
        ),
    )
    results = engine().evaluate_pool("ST26", (raw, other))
    assert all(result.status == "hit" and result.score == D(50) for result in results)


@pytest.mark.parametrize("sid", IDS)
def test_explicit_etf_scope_is_never_inferred_from_security_id(sid):
    from dragon_radar.strategies.catalog import get_strategy

    raw = hit_fixture(sid)
    etf = changed(
        raw,
        security_states=tuple(
            changed(s, security_type="etf") for s in raw.security_states
        ),
        candles=tuple(
            changed(b, price_unit="currency_per_fund_unit", volume_unit="fund_unit")
            for b in raw.candles
        ),
    )
    result = engine().evaluate(sid, etf)
    assert result.status == (
        "hit" if "E" in get_strategy(sid).scopes else "not_applicable"
    )


def test_factor_provenance_negative_roe_and_missing_flow_do_not_invent_values():
    raw = bundle(
        financial_periods=(period(),),
        financial_facts=(financial("roe", value="-.2"),),
    )
    values = engine().factor_values(raw)
    assert values["roe"] == D("-.2")
    assert values["net_flow"] is None
    assert values["pe_ttm"] is None
    observation = next(
        o for o in engine().factor_snapshot(raw).observations if o.factor == "roe"
    )
    assert observation.provenance == (engine().InputProvenance(**provenance()),)


@pytest.mark.parametrize("sid", tuple(sid for sid in IDS if sid != "ST01"))
def test_catalog_sort_evidence_is_materialized(sid):
    from dragon_radar.strategies.catalog import get_strategy

    raw = hit_fixture(sid)
    result = (
        engine().evaluate_pool(sid, (raw, twin(raw)))[0]
        if sid in ("ST26", "ST30")
        else engine().evaluate(sid, raw)
    )
    names = {e.name for e in result.evidence}
    assert all(
        field.field in names
        for field in get_strategy(sid).sort_fields
        if field.field not in ("score", "security_id")
    )


@pytest.mark.parametrize("sid", IDS)
def test_minute_scope_only_allows_declared_rules(sid):
    from dragon_radar.strategies.catalog import get_strategy

    raw = hit_fixture(sid)
    ends = tuple(
        NOW - timedelta(minutes=len(raw.candles) - i - 1)
        for i in range(len(raw.candles))
    )
    bars = tuple(
        changed(
            bar,
            end_at=end,
            available_at=end,
            trade_date=NOW.date(),
            timeframe="minute",
            batch_id=f"batch-{i}",
            limit_date=NOW.date() if bar.limit_status == "limited" else None,
        )
        for i, (bar, end) in enumerate(zip(raw.candles, ends, strict=True))
    )
    raw = changed(
        raw,
        candles=bars,
        calendar=changed(raw.calendar, timeframe="minute", end_times=ends),
    )
    result = engine().evaluate(sid, raw)
    assert result.status == (
        "hit" if "M" in get_strategy(sid).scopes else "not_applicable"
    )


def test_rejected_auxiliary_dataset_emits_actionable_reason():
    raw = hit_fixture("ST06")
    raw = changed(raw, flows=(changed(raw.flows[0], source_grant_id="wrong"),))
    result = engine().evaluate("ST06", raw)
    assert result.status == "input_unavailable"
    assert "flows:source_not_authorized" in result.reasons


def test_raw_limit_events_do_not_use_adjusted_prices():
    raw = hit_fixture("ST03")
    adjusted = changed(
        raw,
        candles=tuple(
            changed(
                b,
                adjustment_factor="2",
            )
            for b in raw.candles
        ),
    )
    result = engine().evaluate("ST03", adjusted)
    assert result.status == "hit"
    assert next(e.value for e in result.evidence if e.name == "limit_count") == D(2)


@pytest.mark.parametrize("sid", ["ST03", "ST13", "ST27", "ST28"])
def test_one_unknown_limit_cannot_be_treated_as_no_limit(sid):
    raw = hit_fixture(sid)
    b = raw.candles[-3]
    raw = patch_at(
        raw,
        -3,
        limit_status="unknown",
        limit_up=None,
        limit_down=None,
        limit_date=None,
        first_limit_at=None,
    )
    assert b.limit_status != "unknown"
    assert engine().evaluate(sid, raw).status == "input_unavailable"


@pytest.mark.parametrize("sid", ["ST26", "ST30"])
def test_known_ineligible_members_do_not_require_ranking_dimensions(sid):
    a = hit_fixture(sid)
    b = twin(a)
    c = changed(
        b,
        security_id="s3",
        pool_security_ids=("s1", "s2", "s3"),
        security_states=tuple(
            api().SecurityDirectoryFact.model_validate(
                {
                    **s.model_dump(),
                    "security_id": "s3",
                    "board_category": "star" if sid == "ST26" else "sh_main",
                }
            )
            for s in b.security_states
        ),
        candles=tuple(
            changed(bar, security_id="s3", turnover=None, amount=None)
            for bar in b.candles
        ),
        flows=(),
        valuations=(valuation(security_id="s3", net_profit="0", pe_ttm=None, pb=None),),
    )
    a, b = (changed(row, pool_security_ids=c.pool_security_ids) for row in (a, b))
    result = engine().evaluate_pool(sid, (a, b, c))
    assert [r.score for r in result] == [D(50), D(50), None]
    assert result[-1].status == "not_applicable"


def test_surprise_does_not_require_forecasts_for_unrelated_actual_metrics():
    raw = hit_fixture("ST23")
    raw = changed(
        raw,
        financial_facts=raw.financial_facts
        + (
            financial("operating_cf", value="90"),
            financial("roe", value=".12", first_available_at=None),
        ),
    )
    assert engine().evaluate("ST23", raw).status == "hit"
