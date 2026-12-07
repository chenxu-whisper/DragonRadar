"""Product examples must use the actual archive query and response contracts."""

import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from starlette.requests import Request

from dragon_radar.domain.models import Provenance
from dragon_radar.http.routes.realtime import realtime_sector_flow
from dragon_radar.http.serialization import DecimalJSONResponse
from dragon_radar.monitoring.models import OverseasIndex
from dragon_radar.readmodels.ladder_contract import LadderSummary
from dragon_radar.realtime.models import (
    SectorFlowPoint,
    SectorFlowReadResult,
    SectorFlowRecord,
    SourceCompleteness,
)
from dragon_radar.realtime.repository import RealtimeRepository

PRD = Path(__file__).parents[1] / "docs/DragonRadar_开发需求PRD.md"


class ArchivedIndex(OverseasIndex):
    source_version: str
    provenance: Provenance


def example(number, **json_options):
    document = PRD.read_text(encoding="utf-8")
    section = re.search(
        rf"#### 端点 {number} `GET ([^`]+)`(.*?)(?=\n###|\Z)",
        document,
        re.S,
    )
    assert section
    block = re.search(r"```json\n(.*?)\n```", section[2], re.S)
    return parse_qs(urlsplit(section[1]).query), json.loads(block[1], **json_options)


def test_flow_example_pins_actual_archive_query_and_explicit_semantics():
    query, response = example(39)
    assert set(query) == {"date", "sector", "as_of", "source_id", "batch_id"}
    assert response["snapshot_id"] is None
    assert response["data"]["status"] == "complete"
    for point in response["data"]["points"]:
        assert point["sector"] == query["sector"][0]
        assert point["source_id"] == query["source_id"][0]
        assert point["batch_id"] == query["batch_id"][0]
        assert point["basis"] == point["interval_basis"] == "interval"
        assert point["interval_net_inflow"] == point["net_inflow"]
        assert point["interval_unavailable_reason"] is None


@pytest.fixture
def flow_wire():
    query, documented = example(39, parse_float=Decimal)
    points = documented["data"]["points"]
    # list_sector_flow assigns the parent batch clock to every returned point.
    available_at = max(datetime.fromisoformat(p["available_at"]) for p in points)
    records = []
    for point in points:
        fields = {
            name: point[name]
            for name in SectorFlowPoint.model_fields
            if name != "sector_id"
        }
        fields["sector_id"] = point["sector"]
        fields["net_inflow"] = Decimal(fields["net_inflow"])
        for name in ("event_at", "interval_start_at"):
            fields[name] = datetime.fromisoformat(fields[name])
        records.append(
            SectorFlowRecord(
                batch_id=point["batch_id"],
                source_id=point["source_id"],
                source_version=point["source_version"],
                available_at=available_at,
                point=SectorFlowPoint(**fields),
                interval_net_inflow=Decimal(point["interval_net_inflow"]),
                interval_unavailable_reason=point["interval_unavailable_reason"],
            )
        )
    repository = Mock(spec=RealtimeRepository)
    repository.list_sector_flow.return_value = SectorFlowReadResult(
        as_of=datetime.fromisoformat(query["as_of"][0]),
        batch_id=query["batch_id"][0],
        items=tuple(records),
        completeness=SourceCompleteness(
            status="complete", expected_count=len(records), received_count=len(records)
        ),
    )
    request = Request(
        {
            "type": "http",
            "query_string": urlencode(query, doseq=True).encode(),
            "app": SimpleNamespace(
                state=SimpleNamespace(realtime_repository=repository)
            ),
        }
    )
    response = realtime_sector_flow(request)
    assert response.status_code == 200
    repository.list_sector_flow.assert_called_once()
    selection = repository.list_sector_flow.call_args.kwargs
    assert selection["batch_id"] == query["batch_id"][0]
    assert selection["source_id"] == query["source_id"][0]
    assert selection["sector_id"] == query["sector"][0]
    assert selection["as_of"] == datetime.fromisoformat(query["as_of"][0])
    return documented, json.loads(response.body, parse_float=Decimal)


@pytest.mark.parametrize("field", ["net_inflow", "amount", "interval_net_inflow"])
def test_flow_example_numbers_match_real_handler_wire(flow_wire, field):
    documented, actual = flow_wire
    for point, wire in zip(
        documented["data"]["points"], actual["data"]["points"], strict=True
    ):
        assert type(wire[field]) in (int, Decimal)
        assert type(point[field]) in (int, Decimal)
        assert point[field] == wire[field]


def test_flow_example_same_batch_has_one_available_clock(flow_wire):
    documented, actual = flow_wire
    points = documented["data"]["points"]
    assert len({point["batch_id"] for point in points}) == 1
    clocks = {datetime.fromisoformat(point["available_at"]) for point in points}
    assert len(clocks) == 1
    assert clocks == {
        datetime.fromisoformat(point["available_at"])
        for point in actual["data"]["points"]
    }
    assert max(datetime.fromisoformat(point["event_at"]) for point in points) <= min(
        clocks
    )
    assert max(clocks) <= datetime.fromisoformat(documented["as_of"])


def test_overseas_example_is_independent_archive_with_valid_observations():
    query, response = example(40)
    assert set(query) == {"source_id", "as_of", "batch_id"}
    data = response["data"]
    assert data["source_id"] == query["source_id"][0]
    assert data["batch_id"] == query["batch_id"][0]
    assert data["kind"] == "overseas"
    assert len(data["batch_id"]) == 64
    records = [
        ArchivedIndex.model_validate_json(json.dumps(row)) for row in data["items"]
    ]
    assert {row.series for row in records} == {"DJI", "IXIC", "SPX", "N225", "KOSPI"}
    assert data["total"] == len(records) == 5


def test_ladder_example_validates_actual_materialized_contract():
    query, response = example(41, parse_float=Decimal)
    summary = LadderSummary.model_validate(response["data"])
    assert str(summary.trade_date) == query["date"][0]
    assert summary.denominator == summary.observed_limit_up_count == 2


def test_ladder_example_ratios_match_real_serializer_wire():
    _, documented = example(41, parse_float=Decimal)
    summary = LadderSummary.model_validate(documented["data"])
    response = DecimalJSONResponse(summary.model_dump(mode="python"))
    actual = json.loads(response.body, parse_float=Decimal)
    for bucket, wire in zip(
        documented["data"]["buckets"], actual["buckets"], strict=True
    ):
        assert type(wire["ratio"]) in (int, Decimal)
        assert type(bucket["ratio"]) in (int, Decimal)
        assert bucket["ratio"] == wire["ratio"]
