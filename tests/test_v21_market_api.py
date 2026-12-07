"""New market APIs serve immutable materializations and fail closed."""

import json

import pytest
from factories import DAYS, NOW
from test_reset_publication import (
    publication as _publication_fixture,
)
from test_reset_publication import (
    published_inputs as _inputs_fixture,
)
from test_reset_publication import (
    workbench as _base_workbench,
)
from test_reset_role_api import (
    _update_domain_payload,
)
from test_reset_role_api import (
    role_publication as _role_fixture,
)
from test_v21_market_ladder import _inputs
from topic_factories import (
    coverage_cell,
    topic_batch,
    topic_definition,
    topic_membership,
)

from dragon_radar.publication.repository import PublicationRepository
from dragon_radar.readmodels.market import materialize_market

publication = _publication_fixture
published_inputs = _inputs_fixture
role_publication = _role_fixture


def workbench(repository):
    return _base_workbench(
        PublicationRepository(repository.database, repository, clock=lambda: NOW),
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_ladder_summary_is_archived_and_never_recomputed(
    publication,
    repository,
    monkeypatch,
):
    service, command = publication
    published = service.publish(command, key="v21-ladder")

    def unexpected(*args, **kwargs):
        raise AssertionError("GET must not rematerialize")

    monkeypatch.setattr(
        "dragon_radar.readmodels.market.materialize_market",
        unexpected,
    )
    monkeypatch.setattr(
        "dragon_radar.readmodels.ladder_summary.materialize_ladder_summary",
        unexpected,
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/limit-up/ladder-summary?date={DAYS[-1]}&snapshot_id={published.id}",
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["snapshot_id"] == str(published.id)
    assert body["data"]["denominator"] is None
    assert body["data"]["coverage"]["missing"] == 1
    assert len(body["data"]["buckets"]) == 5


@pytest.mark.anyio
async def test_legacy_ladder_summary_is_unavailable_not_reconstructed(
    publication,
    repository,
    database,
):
    service, command = publication
    published = service.publish(command, key="v21-legacy")
    _update_domain_payload(
        database,
        published,
        "market",
        lambda p: p.pop("ladder_summary"),
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/limit-up/ladder-summary?date={DAYS[-1]}&snapshot_id={published.id}",
        )
    assert response.status_code == 200, response.text
    assert response.json()["data"] is None
    assert "materialization_unavailable" in response.json()["quality_flags"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "corruption",
    [
        {"rule_version": "unapproved"},
        {"denominator": -1},
        {"buckets": [{"boards": 5, "count": 9}]},
        {"trade_date": "2000-01-01"},
    ],
)
async def test_corrupt_summary_is_data_unavailable(
    publication,
    repository,
    database,
    corruption,
):
    service, command = publication
    published = service.publish(command, key="v21-corrupt")
    _update_domain_payload(
        database,
        published,
        "market",
        lambda p: p["ladder_summary"].update(corruption),
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/limit-up/ladder-summary?date={DAYS[-1]}&snapshot_id={published.id}",
        )
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "DATA_UNAVAILABLE"


@pytest.mark.anyio
async def test_sector_flow_returns_both_archived_directions(publication, repository):
    service, command = publication
    published = service.publish(command, key="v21-movers")
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/market/sector-flow?date={DAYS[-1]}&snapshot_id={published.id}",
        )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["gainers"] == []
    assert response.json()["data"]["losers"] == []


@pytest.mark.anyio
async def test_candidates_keep_role_ranks_and_separate_display_score(
    role_publication,
    monkeypatch,
):
    # Test-only approval permits checking unchanged tie ordering. Production
    # approval registry remains untouched and historical research stays gated.
    monkeypatch.setattr(
        "dragon_radar.http.routes.roles.RESET_APPROVED_RULE_VERSIONS",
        frozenset({"role-v1"}),
    )
    published, selection, _repository = role_publication
    async with _base_workbench(selection) as client:
        response = await client.get(
            f"/api/role/candidates?date={DAYS[-1]}&snapshot_id={published.id}"
            "&role=trend_leader&sector=topic-a",
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [row["security_id"] for row in data["candidates"]] == ["A", "B"]
    assert [row["rank"] for row in data["candidates"]] == [1, 1]
    assert data["leader_display"]["rule_version"] == "leader-display-v1"
    assert len(data["leader_display"]["topics"]) == 1
    assert all(
        member["score"] is None
        for topic in data["leader_display"]["topics"]
        for member in topic["members"]
    )


def _market_archive():
    market, _topics = _inputs()
    members = {
        "up-a": "A",
        "up-b": "A",
        "down-a": "C",
        "down-b": "C",
        "flat": "B",
        "unknown": "missing",
    }
    topics = topic_batch(
        topics=tuple(topic_definition(tid) for tid in members),
        memberships=tuple(topic_membership(tid, sid) for tid, sid in members.items()),
        coverage_cells=tuple(coverage_cell(tid) for tid in members),
    )
    return json.loads(json.dumps(materialize_market(market, topics), default=str))


@pytest.mark.anyio
@pytest.mark.parametrize("direction", ["gainers", "losers"])
@pytest.mark.parametrize(
    "corruption",
    [
        "string",
        "null",
        "object",
        "record",
        "missing_field",
        "extra_field",
        "float",
        "bool",
        "nonfinite",
        "nested_decimal",
        "count",
        "zero",
        "wrong_sign",
        "unknown_return",
        "rank",
        "tie_rank",
        "duplicate",
        "too_many",
    ],
)
async def test_corrupt_movers_fail_closed_before_top_n(
    publication, repository, database, direction, corruption
):
    service, command = publication
    published = service.publish(command, key="v21-corrupt-movers")
    flow = _market_archive()["sector_flow"]
    rows = flow[direction]
    row = rows[-1]
    if corruption in {"string", "null", "object"}:
        flow[direction] = {"string": "garbage", "null": None, "object": {}}[corruption]
    elif corruption == "record":
        rows[-1] = "garbage"
    elif corruption == "missing_field":
        row.pop("name")
    elif corruption == "extra_field":
        row["unexpected"] = "field"
    elif corruption == "float":
        row["change_ratio"] = 0.1
    elif corruption == "bool":
        row["net_inflow"] = True
    elif corruption == "nonfinite":
        row["median_return"] = "NaN"
    elif corruption == "nested_decimal":
        row["up_ratio"]["value"] = 0.5
    elif corruption == "count":
        row["member_count"] = True
    elif corruption == "zero":
        row["change_ratio"] = "0"
    elif corruption == "wrong_sign":
        row["change_ratio"] = "-0.1" if direction == "gainers" else "0.1"
    elif corruption == "unknown_return":
        row["change_ratio"] = None
    elif corruption == "rank":
        row["change_ratio"] = "0.2" if direction == "gainers" else "-0.2"
    elif corruption == "tie_rank":
        rows.reverse()
    elif corruption == "duplicate":
        rows[-1] = rows[0]
    elif corruption == "too_many":
        flow[direction] = [
            {**rows[0], "sector_id": f"sector-{index:02}"} for index in range(11)
        ]
    _update_domain_payload(
        database, published, "market", lambda p: p.update(sector_flow=flow)
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/market/sector-flow?date={DAYS[-1]}"
            f"&snapshot_id={published.id}&top_n=1",
        )
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "DATA_UNAVAILABLE"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "missing", [(), ("gainers",), ("losers",), ("gainers", "losers")]
)
async def test_movers_preserve_archives_and_legacy_missing(
    publication, repository, database, monkeypatch, missing
):
    service, command = publication
    published = service.publish(command, key="v21-archived-movers")
    flow = _market_archive()["sector_flow"]
    for field in missing:
        flow.pop(field)
    _update_domain_payload(
        database, published, "market", lambda p: p.update(sector_flow=flow)
    )

    def unexpected(*args, **kwargs):
        raise AssertionError("GET must not rematerialize")

    monkeypatch.setattr("dragon_radar.readmodels.market.materialize_market", unexpected)
    monkeypatch.setattr(
        "dragon_radar.readmodels.ladder_summary.sector_movers", unexpected
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/market/sector-flow?date={DAYS[-1]}"
            f"&snapshot_id={published.id}&top_n=1",
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert response.json()["snapshot_id"] == str(published.id)
    assert len(data["sectors"]) == 1
    for field, sid in (("gainers", "up-a"), ("losers", "down-a")):
        if field in missing:
            assert data[field] is None
        else:
            assert [row["sector_id"] for row in data[field]] == [sid]
            assert data[field][0]["name"] == flow[field][0]["name"]


@pytest.mark.anyio
async def test_archived_ladder_arithmetic_corruption_is_data_unavailable(
    publication, repository, database
):
    service, command = publication
    published = service.publish(command, key="v21-ladder-arithmetic")
    summary = _market_archive()["ladder_summary"]
    summary["buckets"][0]["ratio"] = "0.01"
    _update_domain_payload(
        database, published, "market", lambda p: p.update(ladder_summary=summary)
    )
    async with workbench(repository) as client:
        response = await client.get(
            f"/api/limit-up/ladder-summary?date={DAYS[-1]}&snapshot_id={published.id}"
        )
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "DATA_UNAVAILABLE"


@pytest.mark.anyio
@pytest.mark.parametrize("corruption", ["score", "contribution"])
async def test_archived_display_arithmetic_corruption_is_data_unavailable(
    role_publication, database, monkeypatch, corruption
):
    monkeypatch.setattr(
        "dragon_radar.http.routes.roles.RESET_APPROVED_RULE_VERSIONS",
        frozenset({"role-v1"}),
    )
    published, selection, _repository = role_publication
    market, topics = _inputs()
    display = json.loads(
        json.dumps(materialize_market(market, topics)["leader_display"], default=str)
    )
    member = display["topics"][0]["members"][0]
    member["score"] = "99" if corruption == "score" else "39"
    if corruption == "contribution":
        member["components"]["change_ratio"]["contribution"] = "39"
    _update_domain_payload(
        database, published, "market", lambda p: p.update(leader_display=display)
    )
    async with _base_workbench(selection) as client:
        response = await client.get(
            f"/api/role/candidates?date={DAYS[-1]}&snapshot_id={published.id}"
            "&role=trend_leader&sector=topic-a"
        )
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "DATA_UNAVAILABLE"
