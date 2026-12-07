"""Task7 flow semantics; all fixtures are synthetic test evidence."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, event, inspect, select, text
from sqlalchemy.schema import AddConstraint, CreateColumn

from dragon_radar.realtime.models import (
    PermissionSnapshot,
    SectorFlowBatchInput,
    SectorFlowPoint,
)

T0 = datetime(2026, 10, 9, 1, 30, tzinfo=UTC)
NEW_DEFAULTS = {
    "currency": None,
    "basis": "unknown",
    "interval_start_at": None,
    "source_sequence": None,
    "session_id": None,
    "counter_id": None,
    "continuity": "unknown",
}


def point(minute=0, amount="100", **overrides):
    values = {
        "sector_id": "sector-1",
        "event_at": T0 + timedelta(minutes=minute),
        "net_inflow": Decimal(amount) if amount is not None else None,
        "unit": "yuan",
        "unavailable_reason": "provider_missing" if amount is None else None,
        "currency": "CNY",
        "basis": "cumulative",
        "interval_start_at": T0 + timedelta(minutes=minute - 1),
        "source_sequence": minute,
        "session_id": "2026-10-09.am",
        "counter_id": "main-net-v1.epoch1",
        "continuity": "contiguous",
    }
    return SectorFlowPoint(**(values | overrides))


def batch(points, batch_id="flow-1", **overrides):
    return SectorFlowBatchInput(
        **(
            {
                "batch_id": batch_id,
                "source_id": "licensed-feed",
                "source_version": "v1",
                "source_event_at": T0,
                "received_at": T0 + timedelta(hours=6),
                "available_at": T0 + timedelta(hours=6),
                "permission": PermissionSnapshot(
                    permission_id="permission-1",
                    state="authorized",
                    captured_at=T0,
                ),
                "session_start": T0,
                "session_end": T0 + timedelta(hours=25),
                "points": tuple(points),
            }
            | overrides
        )
    )


def derive(points):
    from dragon_radar.realtime.flow import derive_flow_intervals

    return derive_flow_intervals(batch(points))


def test_legacy_basis_is_explicitly_unknown():
    raw = SectorFlowPoint(
        sector_id="sector-1", event_at=T0, net_inflow=Decimal("0"), unit="CNY"
    )
    assert raw.model_dump().items() >= NEW_DEFAULTS.items()


@pytest.mark.parametrize(
    "overrides",
    [
        {"currency": "cny"},
        {"basis": "daily"},
        {"source_sequence": -1},
        {"source_sequence": 2**63},
        {"source_sequence": True},
        {"interval_start_at": T0},
        {"interval_start_at": T0.replace(tzinfo=None)},
        {"continuity": "yes"},
        {"counter_id": ""},
        {"net_inflow": 1.5},
        {"net_inflow": Decimal("NaN")},
        {"net_inflow": Decimal("Infinity")},
    ],
)
def test_flow_input_rejects_invalid_contract(overrides):
    with pytest.raises(ValidationError):
        point(**overrides)


@pytest.mark.parametrize(
    "amount,expected", [("125.25", "25.25"), ("90", "-10"), ("100", "0")]
)
def test_cumulative_positive_negative_and_zero(amount, expected):
    result = derive([point(), point(1, amount)])
    assert result[0].interval_net_inflow is None
    assert result[0].interval_unavailable_reason == "session_boundary"
    assert result[1].interval_net_inflow == Decimal(expected)
    assert result[1].interval_unavailable_reason is None
    assert result[1].point.net_inflow == Decimal(amount)


def test_first_point_never_uses_fake_zero_baseline():
    result = derive([point(1)])[0]
    assert result.interval_net_inflow is None
    assert result.interval_unavailable_reason == "first_point"


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"basis": "unknown"}, "basis_unknown"),
        ({"currency": None}, "currency_unknown"),
        ({"session_id": None}, "session_unknown"),
        ({"counter_id": None}, "counter_unknown"),
        ({"source_sequence": None}, "sequence_unknown"),
        ({"continuity": "unknown"}, "continuity_unknown"),
        ({"continuity": "gap"}, "stream_gap"),
        ({"continuity": "reset"}, "counter_reset"),
        ({"interval_start_at": None}, "interval_start_unknown"),
        ({"currency": "USD"}, "identity_mismatch"),
        ({"unit": "ten-thousand-yuan"}, "identity_mismatch"),
        ({"session_id": "different"}, "identity_mismatch"),
        ({"counter_id": "main-net-v2"}, "identity_mismatch"),
        ({"source_sequence": 3}, "sequence_gap"),
        ({"interval_start_at": T0 + timedelta(seconds=30)}, "timestamp_gap"),
        ({"sector_id": "sector-2"}, "first_point"),
    ],
)
def test_missing_metadata_and_discontinuity_never_create_flows(overrides, reason):
    result = derive([point(), point(1, **overrides)])[1]
    assert result.interval_net_inflow is None
    assert result.interval_unavailable_reason == reason
    assert result.point.net_inflow == Decimal("100")


def test_missing_raw_and_missing_previous_are_not_skipped():
    result = derive([point(), point(1, None), point(2, "110")])
    assert [item.interval_net_inflow for item in result] == [None, None, None]
    assert result[1].point.unavailable_reason == "provider_missing"
    assert result[1].interval_unavailable_reason == "raw_unavailable"
    assert result[2].interval_unavailable_reason == "previous_unavailable"


@pytest.mark.parametrize("minute", [210, 1440])
def test_lunch_and_next_day_cannot_be_bridged(minute):
    result = derive(
        [
            point(119),
            point(
                minute,
                "200",
                interval_start_at=T0 + timedelta(minutes=119),
                source_sequence=120,
            ),
        ]
    )
    assert result[-1].interval_net_inflow is None
    assert result[-1].interval_unavailable_reason == "session_boundary"


def test_explicit_sequence_gap_is_not_a_multi_minute_flow():
    result = derive([point(), point(2, "200", interval_start_at=T0)])
    assert result[-1].interval_net_inflow is None
    assert result[-1].interval_unavailable_reason == "sequence_gap"


@pytest.mark.parametrize("amount", ["10", "-10", "0"])
def test_native_interval_requires_no_previous_cumulative_point(amount):
    result = derive([point(1, amount, basis="interval", counter_id=None)])[0]
    assert result.interval_net_inflow == Decimal(amount)
    assert result.interval_unavailable_reason is None


def test_derivation_is_independent_of_decimal_context_and_input_order():
    points = [
        point(1, "9007199254740993.0123456789"),
        point(2, "9007199254740993.0123456790"),
    ]
    with localcontext() as context:
        context.prec = 2
        result = derive(list(reversed(points)))
    assert result[-1].interval_net_inflow == Decimal("0.0000000001")


def test_unknown_predecessor_and_counter_reset_do_not_subtract():
    result = derive([point(basis="unknown"), point(1)])
    assert result[-1].interval_unavailable_reason == "previous_unavailable"
    result = derive(
        [
            point(),
            point(1, "0", continuity="reset", counter_id="epoch2"),
            point(2, "5", counter_id="epoch2"),
        ]
    )
    assert result[1].interval_unavailable_reason == "counter_reset"
    assert result[2].interval_net_inflow == Decimal("5")


@pytest.fixture
def flow_repository(database):
    from factories import grant

    from dragon_radar.realtime.repository import RealtimeRepository
    from dragon_radar.realtime.tables import realtime_sector_flow_points as table
    from dragon_radar.storage.repository import Repository

    # Interim integration only: database fixture owns a disposable test schema.
    # Once the parent migration exists these ALTERs are automatically unnecessary.
    with database.engine.begin() as connection:
        inspector = inspect(connection)
        columns = {item["name"] for item in inspector.get_columns(table.name)}
        constraints = {
            item["name"] for item in inspector.get_check_constraints(table.name)
        }
        for column in table.columns:
            if column.name not in columns:
                ddl = str(CreateColumn(column).compile(dialect=connection.dialect))
                connection.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {ddl}"))
        for constraint in table.constraints:
            if (
                isinstance(constraint, CheckConstraint)
                and constraint.name not in constraints
            ):
                connection.execute(AddConstraint(constraint))

    def clock():
        return T0 + timedelta(hours=7)

    sources = Repository(database, clock=clock)
    for source in ("licensed-feed", "backup-feed"):
        sources.register_source(grant(source_id=source))
    return RealtimeRepository(database, clock=clock)


def read(repository, **overrides):
    return repository.list_sector_flow(
        **(
            {
                "sector_id": "sector-1",
                "session_start": T0,
                "session_end": T0 + timedelta(hours=6),
                "as_of": T0 + timedelta(hours=7),
                "source_id": "licensed-feed",
                "batch_id": "flow-1",
            }
            | overrides
        )
    )


def client_for(repository):
    from dragon_radar.http.errors import register_error_handlers
    from dragon_radar.http.routes.realtime import router

    app = FastAPI()
    app.state.realtime_repository = repository
    register_error_handlers(app)
    app.include_router(router)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_ingestion_stores_interval_and_get_never_derives(flow_repository, monkeypatch):
    from dragon_radar.realtime import flow
    from dragon_radar.realtime.tables import realtime_sector_flow_points as table

    flow_repository.ingest_sector_flow_batch(
        batch([point(), point(1, "90")]), key="store"
    )
    with flow_repository.database.engine.connect() as connection:
        rows = (
            connection.execute(select(table).order_by(table.c.event_at))
            .mappings()
            .all()
        )
    assert rows[1]["interval_net_inflow"] == Decimal("-10")
    assert rows[1]["interval_unavailable_reason"] is None

    def forbidden_derivation(*args, **kwargs):
        pytest.fail("GET must not derive intervals")

    monkeypatch.setattr(flow, "derive_flow_intervals", forbidden_derivation)
    statements = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)
        assert statement.lstrip().split()[0].upper() not in {
            "INSERT",
            "UPDATE",
            "DELETE",
        }

    event.listen(flow_repository.database.engine, "before_cursor_execute", capture)
    try:
        result = read(flow_repository)
    finally:
        event.remove(flow_repository.database.engine, "before_cursor_execute", capture)
    assert len(statements) <= 5
    assert result.items[1].interval_net_inflow == Decimal("-10")
    assert result.items[1].point.net_inflow == Decimal("90")


def test_legacy_hash_and_explicit_defaults_replay_unchanged(flow_repository):
    from dragon_radar.realtime.repository import _canonical_hash
    from dragon_radar.storage.repository import Conflict

    old_point = SectorFlowPoint(
        sector_id="sector-1", event_at=T0, net_inflow=Decimal("9"), unit="CNY"
    )
    old_batch = batch([old_point])
    payload = old_batch.model_dump()
    payload["points"] = [
        {
            key: value
            for key, value in old_point.model_dump().items()
            if key not in NEW_DEFAULTS
        }
    ]
    legacy_hash = _canonical_hash({"kind": "sector_flow", "batch": payload})
    first = flow_repository.ingest_sector_flow_batch(old_batch, key="legacy")
    assert first.payload_hash == legacy_hash
    explicit = SectorFlowPoint(**(old_point.model_dump() | NEW_DEFAULTS))
    replay = flow_repository.ingest_sector_flow_batch(batch([explicit]), key="legacy")
    assert replay.status == "duplicate"
    assert replay.payload_hash == legacy_hash
    stored = read(flow_repository).items[0]
    assert stored.point.net_inflow == Decimal("9")
    assert stored.point.basis == "unknown"
    assert stored.point.currency is None
    assert stored.interval_net_inflow is None
    assert stored.interval_unavailable_reason == "basis_unknown"
    with pytest.raises(Conflict):
        flow_repository.ingest_sector_flow_batch(
            batch(
                [SectorFlowPoint(**(explicit.model_dump() | {"basis": "cumulative"}))]
            ),
            key="new-metadata",
        )


@pytest.mark.parametrize(
    "source,version,currency",
    [
        ("licensed-feed", "v1", "CNY"),
        ("backup-feed", "v1", "CNY"),
        ("licensed-feed", "v2", "CNY"),
        ("licensed-feed", "v1", "USD"),
    ],
)
def test_no_cross_batch_source_version_currency_baseline(
    flow_repository, source, version, currency
):
    flow_repository.ingest_sector_flow_batch(batch([point(1)]), key="first")
    second = batch(
        [point(2, "150", currency=currency)],
        batch_id="flow-2",
        source_id=source,
        source_version=version,
    )
    flow_repository.ingest_sector_flow_batch(second, key="second")
    result = read(flow_repository, batch_id="flow-2", source_id=source).items[0]
    assert result.interval_net_inflow is None
    assert result.interval_unavailable_reason == "first_point"
    assert result.point.net_inflow == Decimal("150")


@pytest.mark.anyio
async def test_alias_exact_decimal_shape_and_authorization(flow_repository):
    from dragon_radar.storage.repository import Repository

    flow_repository.ingest_sector_flow_batch(
        batch([point(1, "9007199254740993.01"), point(2, "9007199254740992.99")]),
        key="api",
    )
    params = {
        "sector": "sector-1",
        "date": "2026-10-09",
        "source_id": "licensed-feed",
        "batch_id": "flow-1",
    }
    paths = ("/api/market/sector-flow/intraday", "/api/market/fund-flow-intraday")
    async with client_for(flow_repository) as client:
        responses = [await client.get(path, params=params) for path in paths]
        assert [response.status_code for response in responses] == [200, 200]
        assert responses[0].content == responses[1].content
        payload = json.loads(responses[1].content, parse_float=Decimal)
        result = payload["data"]["points"][1]
        assert result["basis"] == "cumulative"
        assert (
            result["amount"] == result["net_inflow"] == Decimal("9007199254740992.99")
        )
        assert result["interval_net_inflow"] == Decimal("-0.02")
        assert result["interval_basis"] == "interval"
        assert result["currency"] == payload["basis"]["currency"] == "CNY"
        assert (
            result["raw_unavailable_reason"]
            is result["interval_unavailable_reason"]
            is None
        )
        assert result["counter_id"] == "main-net-v1.epoch1"
        assert result["interval_start_at"].startswith("2026-10-09T01:31:00")
        for path in paths:
            response = await client.get(path, params=params | {"as_of": T0.isoformat()})
            assert response.status_code == 404
        Repository(flow_repository.database, clock=flow_repository.clock).revoke_source(
            "licensed-feed"
        )
        assert [
            (await client.get(path, params=params)).status_code for path in paths
        ] == [403, 403]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "params",
    [
        {"sector": "sector-1", "date": "2026-10-09", "batch_id": "flow-1"},
        {"sector": "sector-1", "date": "bad"},
        {"sector": "sector-1", "date": "2026-10-09", "as_of": "2026-10-09T01:30:00"},
        {"sector": "sector-1", "date": "2026-10-09", "unexpected": "1"},
        [("sector", "sector-1"), ("sector", "sector-2"), ("date", "2026-10-09")],
    ],
)
async def test_alias_preserves_strict_query_validation(params):
    repository = SimpleNamespace(
        clock=lambda: T0,
        list_sector_flow=lambda **_: pytest.fail("invalid query reached read"),
    )
    async with client_for(repository) as client:
        response = await client.get("/api/market/fund-flow-intraday", params=params)
    assert response.status_code == 400


@pytest.mark.anyio
async def test_mixed_currency_batch_does_not_infer_envelope_currency(flow_repository):
    flow_repository.ingest_sector_flow_batch(
        batch([point(1), point(2, currency="USD")]), key="mixed"
    )
    async with client_for(flow_repository) as client:
        response = await client.get(
            "/api/market/fund-flow-intraday",
            params={"sector": "sector-1", "date": "2026-10-09"},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["basis"]["currency"] is None
    assert (
        payload["data"]["points"][1]["interval_unavailable_reason"]
        == "identity_mismatch"
    )


@pytest.mark.anyio
async def test_alias_filters_lunch_and_retains_raw_missing_reasons(flow_repository):
    flow_repository.ingest_sector_flow_batch(
        batch([point(1, None), point(150, "8"), point(211, "0", basis="interval")]),
        key="lunch",
    )
    async with client_for(flow_repository) as client:
        response = await client.get(
            "/api/market/fund-flow-intraday",
            params={"sector": "sector-1", "date": "2026-10-09"},
        )
    assert response.status_code == 200
    points = response.json()["data"]["points"]
    assert len(points) == 2
    assert points[0]["amount"] is None
    assert points[0]["raw_unavailable_reason"] == "provider_missing"
    assert points[0]["interval_unavailable_reason"] == "raw_unavailable"
    assert points[1]["interval_net_inflow"] == 0


@pytest.mark.anyio
async def test_alias_empty_store_and_unknown_batch_preserve_responses(flow_repository):
    async with client_for(flow_repository) as client:
        params = {"sector": "sector-1", "date": "2026-10-09"}
        empty = await client.get("/api/market/fund-flow-intraday", params=params)
        unknown = await client.get(
            "/api/market/fund-flow-intraday",
            params=params | {"source_id": "licensed-feed", "batch_id": "unknown"},
        )
    assert empty.status_code == 200
    assert empty.json()["data"] is None
    assert unknown.status_code == 404


@pytest.mark.parametrize(
    "changes",
    [
        {"basis": "daily"},
        {"currency": "cny"},
        {"source_sequence": -1},
        {"continuity": "yes"},
        {"interval_start_at": T0 + timedelta(minutes=1)},
        {"session_id": ""},
        {"counter_id": ""},
        {"interval_net_inflow": Decimal("NaN"), "interval_unavailable_reason": None},
        {
            "interval_net_inflow": Decimal("Infinity"),
            "interval_unavailable_reason": None,
        },
        {
            "interval_net_inflow": Decimal("-Infinity"),
            "interval_unavailable_reason": None,
        },
        {"interval_net_inflow": None, "interval_unavailable_reason": None},
        {"interval_net_inflow": Decimal("1"), "interval_unavailable_reason": "missing"},
    ],
)
def test_pg_constraints_reject_invalid_flow_states(flow_repository, changes):
    from sqlalchemy import insert
    from sqlalchemy.exc import IntegrityError

    from dragon_radar.realtime.tables import realtime_sector_flow_points as table

    flow_repository.ingest_sector_flow_batch(
        batch([point(1, basis="interval")]), key="constraints"
    )
    with flow_repository.database.engine.connect() as connection:
        valid = dict(connection.execute(select(table)).mappings().one())
    invalid = valid | {"id": uuid4(), "sector_id": "constraint-probe"} | changes
    with pytest.raises(IntegrityError) as error:
        with flow_repository.database.engine.begin() as connection:
            connection.execute(insert(table).values(**invalid))
    assert error.value.orig.sqlstate == "23514"


def test_cumulative_interleaved_sectors_keep_separate_baselines():
    result = derive(
        [
            point(1, "10"),
            point(1, "500", sector_id="sector-2"),
            point(2, "9"),
            point(2, "520", sector_id="sector-2"),
        ]
    )
    assert [item.interval_net_inflow for item in result] == [
        None,
        None,
        Decimal("-1"),
        Decimal("20"),
    ]


def test_missing_intermediate_metadata_is_not_skipped():
    result = derive([point(), point(1, currency=None), point(2)])
    assert result[1].interval_unavailable_reason == "currency_unknown"
    assert result[2].interval_unavailable_reason == "identity_mismatch"
