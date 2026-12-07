"""Publication-time v2.1 observations; no GET-time scoring or fake coverage."""

from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext

import pytest
from factories import DAYS, NOW, bar, batch, state
from pydantic import ValidationError
from topic_factories import coverage_cell, topic_batch, topic_membership

from dragon_radar.domain.models import LimitUpEvent
from dragon_radar.readmodels.ladder_contract import LadderBlock, LeaderDisplayBlock
from dragon_radar.readmodels.market import materialize_market

D = Decimal


def _inputs(*, missing_turnover=False, future_bar=False):
    ids = ("A", "B", "C")
    market = batch(
        expected_security_ids=ids,
        security_states=tuple(state(sid) for sid in ids),
        bars=tuple(
            bar(
                sid,
                close=close,
                previous_close=D("10"),
                turnover_rate=None if missing_turnover and sid == "C" else turnover,
                amount=amount,
                available_at=NOW + timedelta(seconds=1)
                if future_bar and sid == "C"
                else NOW,
            )
            for sid, close, turnover, amount in (
                ("A", D("11"), D(".05"), D("100")),
                ("B", D("10"), D(".10"), D("200")),
                ("C", D("9"), D(".10"), D("300")),
            )
        ),
        limit_up_events=tuple(
            LimitUpEvent(
                security_id=sid,
                trade_date=DAYS[-1],
                available_at=NOW,
                source_id="synthetic",
                source_version="s1",
                is_limit_up=True,
                touched_limit=True,
                continuous_boards=boards,
            )
            for sid, boards in (("A", 1), ("B", 5), ("C", 8))
        ),
    )
    topics = topic_batch(
        memberships=tuple(topic_membership(security_id=sid) for sid in ids),
        coverage_cells=(
            coverage_cell(expected_member_count=3, received_member_count=3),
        ),
    )
    return market, topics


def test_ladder_groups_five_and_above_and_preserves_exact_members():
    market, topics = _inputs()
    summary = materialize_market(market, topics)["ladder_summary"]
    assert summary["rule_version"] == "ladder-summary-v1"
    assert summary["denominator"] == 3
    assert [item["boards"] for item in summary["buckets"]] == [5, 4, 3, 2, 1]
    assert [item["count"] for item in summary["buckets"]] == [2, 0, 0, 0, 1]
    assert summary["buckets"][0]["at_least"] is True
    assert summary["buckets"][0]["security_ids"] == ["B", "C"]
    assert summary["buckets"][0]["ratio"] == D("0.6666666666666666666666666666666667")
    assert summary["coverage"] == {
        "expected": 3,
        "valid": 3,
        "excluded": 0,
        "missing": 0,
    }


def test_unknown_events_do_not_make_a_complete_or_zero_denominator():
    market, topics = _inputs()
    market = market.model_copy(update={"limit_up_events": market.limit_up_events[:1]})
    summary = materialize_market(market, topics)["ladder_summary"]
    assert summary["denominator"] is None
    assert summary["observed_limit_up_count"] == 1
    assert summary["coverage"]["missing"] == 2
    assert all(item["ratio"] is None for item in summary["buckets"])


def test_empty_ladder_has_zero_known_denominator_but_no_ratio():
    market = batch(
        limit_up_events=(
            LimitUpEvent(
                security_id="A",
                trade_date=DAYS[-1],
                available_at=NOW,
                source_id="synthetic",
                source_version="s1",
                is_limit_up=False,
                continuous_boards=0,
            ),
        )
    )
    summary = materialize_market(market, None)["ladder_summary"]
    assert summary["denominator"] == 0
    assert summary["reason"] == "no_limit_up_members"
    assert all(item["ratio"] is None for item in summary["buckets"])


def test_display_score_uses_average_ranks_and_does_not_reorder_members():
    market, topics = _inputs()
    scores = materialize_market(market, topics)["leader_display"]["topics"][0]
    assert scores["rule_version"] == "leader-display-v1"
    assert scores["coverage"]["valid"] == 3
    assert [item["security_id"] for item in scores["members"]] == ["A", "B", "C"]
    # Return ranks: 1,.5,0; turnover: 0,.75,.75; amount: 0,.5,1.
    assert [item["score"] for item in scores["members"]] == [
        D("40"),
        D("57.5"),
        D("52.5"),
    ]
    assert scores["members"][1]["components"]["turnover"]["percentile"] == D(".75")
    assert scores["members"][1]["components"]["turnover"]["weight"] == D(".30")
    assert scores["members"][1]["components"]["turnover"]["contribution"] == D("22.5")


@pytest.mark.parametrize("change", ["missing_turnover", "future_bar"])
def test_display_score_fails_closed_for_incomplete_pool(change):
    market, topics = _inputs(**{change: True})
    scores = materialize_market(market, topics)["leader_display"]["topics"][0]
    assert scores["coverage"]["missing"] == 1
    assert all(item["score"] is None for item in scores["members"])
    assert scores["reason"] == "incomplete_member_inputs"


def test_display_score_requires_two_members_and_complete_membership():
    payload = materialize_market(batch(), topic_batch())
    scores = payload["leader_display"]["topics"][0]
    assert scores["members"][0]["score"] is None
    market, topics = _inputs()
    topics = topics.model_copy(update={"coverage_cells": ()})
    scores = materialize_market(market, topics)["leader_display"]["topics"][0]
    assert scores["reason"] == "topic_coverage_unavailable"
    assert all(item["score"] is None for item in scores["members"])


def test_score_and_ladder_are_independent_of_decimal_context():
    market, topics = _inputs()
    expected = materialize_market(market, topics)
    with localcontext() as ctx:
        ctx.prec = 4
        actual = materialize_market(market, topics)
    assert actual["leader_display"] == expected["leader_display"]
    assert actual["ladder_summary"] == expected["ladder_summary"]


def test_topic_rankings_keep_both_tails_and_exclude_zero_and_unknown():
    from dragon_radar.readmodels.ladder_summary import sector_movers

    sectors = (
        [{"sector_id": f"up-{i:02}", "change_ratio": D(i) / 100} for i in range(1, 16)]
        + [
            {"sector_id": f"down-{i:02}", "change_ratio": -D(i) / 100}
            for i in range(1, 16)
        ]
        + [
            {"sector_id": "flat", "change_ratio": D(0)},
            {"sector_id": "missing", "change_ratio": None},
        ]
    )
    movers = sector_movers(sectors)
    assert len(movers["gainers"]) == len(movers["losers"]) == 10
    assert movers["gainers"][0]["sector_id"] == "up-15"
    assert movers["losers"][0]["sector_id"] == "down-15"
    assert movers["gainers"][-1]["sector_id"] == "up-06"
    assert movers["losers"][-1]["sector_id"] == "down-06"
    assert all(item["change_ratio"] > 0 for item in movers["gainers"])
    assert all(item["change_ratio"] < 0 for item in movers["losers"])


def test_joint_topic_cutoff_applies_to_prior_return_reference_and_limit_events():
    market, topics = _inputs()
    cutoff = NOW - timedelta(hours=1)
    topics = topics.model_copy(update={"as_of": cutoff})
    market = market.model_copy(
        update={
            "bars": tuple(
                row.model_copy(
                    update={
                        "available_at": cutoff,
                        "previous_close": None,
                    }
                )
                for row in market.bars
            )
            + tuple(
                bar(sid, trade_date=DAYS[-2], available_at=NOW)
                for sid in ("A", "B", "C")
            ),
        }
    )
    result = materialize_market(market, topics)
    display = result["leader_display"]["topics"][0]
    assert display["coverage"]["valid"] == 0
    assert all(member["score"] is None for member in display["members"])
    assert result["ladder_summary"]["topics"][0]["denominator"] is None


@pytest.mark.parametrize("topic", [False, True])
def test_archived_ladder_rejects_inconsistent_ratio(topic):
    market, topics = _inputs()
    archived = materialize_market(market, topics)["ladder_summary"]
    summary = archived["topics"][0] if topic else archived
    summary["buckets"][0]["ratio"] = D(".01")
    with pytest.raises(ValidationError, match="ratio"):
        LadderBlock.model_validate(archived)


@pytest.mark.parametrize("corruption", ["score", "contribution"])
def test_archived_display_rejects_inconsistent_arithmetic(corruption):
    market, topics = _inputs()
    archived = materialize_market(market, topics)["leader_display"]
    member = archived["topics"][0]["members"][0]
    if corruption == "score":
        member["score"] = D("99")
    else:
        member["components"]["change_ratio"]["contribution"] = D("39")
        member["score"] = D("39")
    with pytest.raises(ValidationError, match="score|contribution"):
        LeaderDisplayBlock.model_validate(archived)


def test_archive_validation_uses_decimal34_and_preserves_unavailable_values():
    for changes in ({}, {"missing_turnover": True}):
        market, topics = _inputs(**changes)
        archived = materialize_market(market, topics)
        with localcontext() as ctx:
            ctx.prec = 4
            ctx.rounding = ROUND_DOWN
            ctx.traps[Inexact] = True
            ladder = LadderBlock.model_validate(archived["ladder_summary"])
            display = LeaderDisplayBlock.model_validate(archived["leader_display"])
        assert ladder.buckets[0].ratio == D("0.6666666666666666666666666666666667")
        assert (
            display.model_dump(mode="python")["topics"][0]["members"][0]["score"]
            == archived["leader_display"]["topics"][0]["members"][0]["score"]
        )
