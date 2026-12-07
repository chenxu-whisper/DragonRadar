"""HTTP contracts using real strategy persistence; no PostgreSQL fixture here."""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_strategy_repository import MARKET, PUB, TOPIC, inputs, owner, seed
from test_strategy_repository import repo as strategy_repo

from dragon_radar.http.app import create_workbench_app
from dragon_radar.http.public_app import create_public_app
from dragon_radar.owner.security import CSRF_COOKIE, SESSION_COOKIE, OwnerGate
from dragon_radar.strategies.routes import install_strategy_routes
from dragon_radar.strategies.service import StrategyService

ORIGIN = "https://localhost:8443"
DATE = inputs().calendar.trade_date.isoformat()
SELECTION = {"date": DATE, "snapshot_id": PUB}
MANUAL = {
    "name": "Volume threshold",
    "asset_type": "stock",
    "factor_conditions_json": [
        {"factor": "volume_ratio", "op": ">=", "value": "1.500"}
    ],
    "idempotency_key": "manual",
}
WRITES = (
    ("POST", "/api/strategies/custom"),
    ("POST", "/api/strategies/ai-create"),
    ("POST", "/api/strategies/reload-all"),
    ("POST", "/api/strategies/builtin_01/run"),
    ("PUT", "/api/strategies/builtin_01/config"),
)
GUEST_ERROR = {
    "code": "FORBIDDEN_GUEST",
    "message": "Owner authorization required",
}


repo = strategy_repo


def snapshot_reader():
    raw = inputs()
    snapshot = SimpleNamespace(
        id=PUB,
        trade_date=raw.calendar.trade_date,
        batch=SimpleNamespace(
            trade_date=raw.calendar.trade_date,
            as_of=raw.identity.cutoff,
            source_id="licensed",
            source_version="v1",
            bars=[SimpleNamespace(currency="CNY")],
        ),
        quality_report={
            "coverage": {"expected": 1, "valid": 1, "legal_excluded": 0, "missing": 0},
            "issues": [],
        },
        manifest={"rule_version": "market-v1"},
    )
    return SimpleNamespace(
        get_snapshot=lambda key: snapshot if str(key) == PUB else None
    )


@contextmanager
def route_client(repository, *, private=True, ai=None):
    app = FastAPI()
    app.state.repository = snapshot_reader()
    app.state.ai_service = ai
    install_strategy_routes(app, service=StrategyService(repository), owner=private)
    if private:
        owners = SimpleNamespace(
            database=repository.database,
            authorize_connection=repository.owners.authorize_connection,
        )
        app.add_middleware(OwnerGate, origin=ORIGIN, owner_repository=owners)
    with TestClient(app, base_url=ORIGIN) as client:
        if private:
            client.cookies.set(SESSION_COOKIE, "owner")
            client.cookies.set(CSRF_COOKIE, "csrf")
            client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": "csrf"})
        yield client


def submit(client, key="run", strategy="builtin_05"):
    return client.post(
        f"/api/strategies/{strategy}/run",
        json={
            **SELECTION,
            "strategy_revision": 1,
            "idempotency_key": key,
        },
    )


@pytest.mark.parametrize("factory", [create_workbench_app, create_public_app])
@pytest.mark.parametrize(
    "path",
    [
        "/api/strategies",
        "/api/strategies?date=2026-11-25&snapshot_id=invalid",
        "/api/strategies/builtin_01/config",
        "/api/strategies/builtin_01/config?revision=0",
        "/api/strategies/builtin_01/config?revision=1&revision=2",
        "/api/strategies/builtin_01/results?run_id=run",
        "/api/stock/000001/factor-detail?run_id=run",
    ],
)
def test_invalid_strategy_queries_rejected_before_storage(factory, path):
    with TestClient(factory()) as client:
        response = client.get(path)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_PARAM"


@pytest.mark.parametrize("factory", [create_workbench_app, create_public_app])
@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/strategies/custom"),
        ("POST", "/api/strategies/ai-create"),
        ("POST", "/api/strategies/reload-all"),
        ("POST", "/api/strategies/builtin_01/run"),
        ("PUT", "/api/strategies/builtin_01/config"),
    ],
)
def test_strategy_writes_never_enter_readonly_listener(factory, method, path):
    with TestClient(factory()) as client:
        response = client.request(method, path, json={})
    assert response.status_code == 403
    assert response.json() == GUEST_ERROR


@pytest.mark.parametrize("factory", [create_workbench_app, create_public_app])
def test_config_missing_storage_is_not_empty_success(factory):
    with TestClient(factory()) as client:
        response = client.get("/api/strategies/builtin_01/config?revision=1")
    assert response.status_code == 503
    assert response.json()["code"] == "STORAGE_UNAVAILABLE"


def test_manual_creation_maps_prd_conditions_and_is_private_disabled(repo):
    with route_client(repo) as client:
        response = client.post("/api/strategies/custom", json=MANUAL)
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["factor_conditions_json"] == MANUAL["factor_conditions_json"]
        assert data["strategy_type"] == "custom"
        assert data["visibility"] == "private" and data["enabled"] is False
        assert data["asset_type"] == "stock" and data["period"] == "day"
        strategy = data["strategy_id"]
        stored = repo.get_config(strategy, revision=1, owner=owner())
        assert stored["config"]["conditions"]["conditions"] == [
            {
                "factor": "volume_ratio",
                "operator": "ge",
                "value": "1.500",
                "unit": "ratio",
            }
        ]
        assert (
            client.post("/api/strategies/custom", json=MANUAL).json() == response.json()
        )
        conflict = client.post(
            "/api/strategies/custom", json={**MANUAL, "name": "Different"}
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with route_client(repo, private=False) as guest:
        assert (
            guest.get(f"/api/strategies/{strategy}/config?revision=1").status_code
            == 404
        )
        assert guest.post("/api/strategies/custom", json=MANUAL).status_code in (
            404,
            405,
        )


@pytest.mark.parametrize(
    "condition",
    [
        {"factor": "unknown", "op": ">=", "value": "1"},
        {"factor": "volume_ratio", "op": "!=", "value": "1"},
        {"factor": "volume_ratio", "op": ">=", "value": True},
        {"factor": "volume_ratio", "op": ">=", "value": 1.5},
        {"factor": "volume_ratio", "op": ">=", "value": "NaN"},
        {"factor": "turnover", "op": ">=", "value": "50"},
        {"factor": "volume_ratio", "op": ">=", "value": "1", "unit": "currency"},
        {"factor": "volume_ratio", "op": ">=", "value": "1", "window": 5},
        {"factor": "volume_ratio", "op": ">=", "value": "1", "expression": "eval(x)"},
    ],
)
def test_manual_condition_rejects_unsupported_fields_without_writing(repo, condition):
    with route_client(repo) as client:
        result = client.post(
            "/api/strategies/custom",
            json={
                **MANUAL,
                "factor_conditions_json": [condition],
            },
        )
    assert result.status_code == 400, result.text
    assert result.json()["code"] == "INVALID_PARAM"
    assert repo.list_strategies(owner=owner())["total"] == 0


def test_config_revision_is_immutable_and_replay_is_idempotent(repo):
    seed(repo)
    with route_client(repo) as client:
        path = "/api/strategies/builtin_05/config"
        old = client.get(path, params={"revision": 1}).json()
        body = {
            "expected_revision": 1,
            "enabled": False,
            "params_json": {"breakout_window": 30},
            "idempotency_key": "edit",
        }
        updated = client.put(path, json=body)
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["revision"] == 2
        assert updated.json()["data"]["previous_revision"] == 1
        assert client.get(path, params={"revision": 1}).json() == old
        assert client.put(path, json=body).json() == updated.json()
        stale = client.put(path, json={**body, "idempotency_key": "stale"})
        assert stale.status_code == 409
        assert stale.json()["code"] == "VERSION_CONFLICT"
        changed = client.put(path, json={**body, "enabled": True})
        assert changed.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_run_and_batch_return_real_frozen_identity_without_running_work(repo):
    seed(repo)
    with route_client(repo) as client:
        result = submit(client)
        assert result.status_code == 202, result.text
        run = result.json()
        assert run["strategy_id"] == "builtin_05" and run["strategy_revision"] == 1
        assert run["publication_id"] == PUB
        assert run["market_snapshot_id"] == MARKET and run["topic_snapshot_id"] == TOPIC
        assert run["config_hash"] == repo.get_config("ST05", revision=1)["config_hash"]
        assert run["rule_version"] and run["compute_version"]
        assert run["status"] == "pending" and run["idempotency_key"] == "run"
        assert submit(client).json() == run
        assert (
            submit(client, strategy="builtin_06").json()["code"]
            == "IDEMPOTENCY_CONFLICT"
        )
        body = {
            **SELECTION,
            "strategy_revisions": [
                {"strategy_id": "builtin_05", "revision": 1},
                {"strategy_id": "builtin_06", "revision": 1},
            ],
            "idempotency_key": "batch",
        }
        batch = client.post("/api/strategies/reload-all", json=body)
        assert batch.status_code == 202, batch.text
        data = batch.json()
        assert data["total"] == 2 and data["publication_id"] == PUB
        assert [r["strategy_id"] for r in data["runs"]] == ["builtin_05", "builtin_06"]
        assert all(
            r["status"] == "pending" and r["run_id"] != run["run_id"]
            for r in data["runs"]
        )
        assert client.post("/api/strategies/reload-all", json=body).json() == data
        pending = client.get(
            "/api/strategies/builtin_05/results",
            params={
                **SELECTION,
                "run_id": run["run_id"],
                "density": "detailed",
            },
        )
        assert pending.status_code == 200, pending.text
        assert pending.json()["data"]["results"] is None
        assert pending.json()["data"]["total"] is None


def test_list_filters_actual_custom_asset_period_and_query(repo):
    seed(repo)
    with route_client(repo) as client:
        created = client.post(
            "/api/strategies/custom",
            json={
                **MANUAL,
                "asset_type": "etf",
                "period": "minute",
            },
        )
        assert created.status_code == 201, created.text
        for asset, period, expected in [
            ("stock", "all", 0),
            ("etf", "day", 0),
            ("etf", "minute", 1),
            ("etf", "all", 1),
        ]:
            response = client.get(
                "/api/strategies",
                params={
                    **SELECTION,
                    "asset_type": asset,
                    "period": period,
                    "q": "Volume",
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["data"]["total"] == expected
            if expected:
                row = response.json()["data"]["strategies"][0]
                assert row["period"] == "minute" and row["asset_type"] == "etf"
                assert row["run"] is None


def test_results_and_factors_use_archived_shapes_and_fraction_transport(repo):
    from test_strategy_inputs import changed

    from dragon_radar.strategies.worker import evaluate_run

    repo.seed_builtins()
    raw = inputs()
    states = tuple(
        changed(s, code="000001", name="Archived name") for s in raw.security_states
    )
    raw = changed(raw, security_states=states)
    archive = repo.ingest_inputs((raw,), key="archive")
    submitted = repo.enqueue(
        "ST05",
        owner=owner(),
        revision=1,
        archive_id=archive,
        key="published",
        published=True,
    )
    claim = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    payloads = evaluate_run(run, bundles)
    # This fixture publishes an evaluated archive, never a route-computed row.
    assert repo.complete(claim["run_id"], claim["lease_token"], payloads)
    with route_client(repo, private=False) as client:
        params = {**SELECTION, "run_id": submitted["run_id"]}
        response = client.get("/api/strategies/builtin_05/results", params=params)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["status"] == "succeeded"
        factor = client.get(
            "/api/stock/000001/factor-detail",
            params={
                **params,
                "strategy_id": "builtin_05",
            },
        )
        assert factor.status_code == 200, factor.text
        detail = factor.json()["data"]
        assert detail["strategy_revision"] == 1
        assert detail["score"] is None and detail["score_status"] == "not_applicable"
        assert isinstance(detail["factors"], list) and detail["factors"]
        assert detail["role_evidence"] is None
        for row in data["results"]:
            assert row["code"] == "000001" and row["name"] == "Archived name"
            assert all(
                field in row
                for field in (
                    "change_pct",
                    "amount",
                    "volume_ratio",
                    "rsi14",
                    "momentum_60d",
                    "continuity_boards",
                    "signal_tags",
                    "concept_tags",
                    "industry",
                )
            )
        for path, extra in [
            ("/api/strategies/builtin_06/results", {}),
            ("/api/strategies/builtin_05/results", {"run_id": str(uuid4())}),
            ("/api/stock/000001/factor-detail", {"strategy_id": "builtin_06"}),
        ]:
            assert client.get(path, params={**params, **extra}).status_code == 404
        assert (
            client.get("/api/stock/s1/factor-detail", params=params).status_code == 400
        )


@pytest.mark.parametrize("kind", ["csrf", "origin", "session"])
@pytest.mark.parametrize("method,path", WRITES)
def test_owner_gate_prevents_write_before_persistence(repo, kind, method, path):
    with route_client(repo) as client:
        if kind == "csrf":
            client.headers.pop("X-CSRF-Token")
        elif kind == "origin":
            client.headers["Origin"] = "https://other.invalid"
        else:
            client.cookies.clear()
        response = client.request(method, path, json=MANUAL)
    assert response.status_code == 403
    assert response.json() == GUEST_ERROR
    assert repo.list_strategies(owner=owner())["total"] == 0


@pytest.mark.parametrize("method,path", WRITES)
@pytest.mark.parametrize("body", ["{", '{"name":"a","name":"b"}', "[]"])
def test_strategy_gate_malformed_json_matches_f01(repo, method, path, body):
    with route_client(repo) as client:
        response = client.request(
            method, path, content=body, headers={"Content-Type": "application/json"}
        )
    assert response.status_code == 400
    assert response.json() == {
        "code": "INVALID_PARAM",
        "message": "Invalid request parameters",
    }
    assert repo.list_strategies(owner=owner())["total"] == 0


@pytest.mark.parametrize("method,path", WRITES)
def test_real_owner_listener_missing_session_matches_f02(method, path):
    from dragon_radar.owner.app import DEFAULT_ORIGIN, create_owner_app

    with TestClient(create_owner_app(), base_url=DEFAULT_ORIGIN) as client:
        response = client.request(
            method, path, json={}, headers={"Origin": DEFAULT_ORIGIN}
        )
    assert response.status_code == 403
    assert response.json() == GUEST_ERROR


def test_strategy_queue_budget_is_429(repo, monkeypatch):
    import dragon_radar.strategies.repository as persistence

    seed(repo)
    monkeypatch.setattr(persistence, "MAX_PENDING", 1)
    with route_client(repo) as client:
        assert submit(client).status_code == 202
        exhausted = submit(client, key="extra")
        assert exhausted.status_code == 429
        assert exhausted.json()["code"] == "RATE_LIMITED"


@pytest.mark.parametrize("review", ["accepted", "edited"])
def test_ai_confirmation_uses_real_helper_in_creation_transaction(
    repo, monkeypatch, review
):
    from test_strategy_ai import TASK_ID, helper_setup

    service, _, task = helper_setup(human_review_status=review)
    original = repo.create_custom_in_transaction
    observed = []

    def create(connection, **kwargs):
        assert connection.in_transaction()
        assert service.tasks._task_row.call_args.args[0] is connection
        assert service.publications.get_ai_snapshot.call_args.args[0] is connection
        assert kwargs["kind"] == "ai_generated"
        observed.append(connection)
        return original(connection, **kwargs)

    monkeypatch.setattr(repo, "create_custom_in_transaction", create)
    body = {
        "task_id": str(TASK_ID),
        "reviewed_revision": 2,
        "human_confirmed": True,
        "idempotency_key": "confirmed",
    }
    with route_client(repo, ai=service) as client:
        response = client.post("/api/strategies/custom", json=body)
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["strategy_type"] == "ai_generated"
        assert data["visibility"] == "private" and data["enabled"] is False
        assert data["name"] == "Volume threshold"
        assert len(observed) == 1
        assert (
            client.post("/api/strategies/custom", json=body).json() == response.json()
        )
        assert (
            client.post(
                "/api/strategies/custom",
                json={
                    **body,
                    "name": "Unreviewed override",
                },
            ).status_code
            == 400
        )
        service.tasks._record.return_value = task.model_copy(
            update={"human_review_status": "rejected"}
        )
        rejected = client.post("/api/strategies/custom", json=body)
        assert rejected.status_code == 409
        assert rejected.json()["code"] == "REVIEW_REQUIRED"
    assert repo.list_strategies(owner=owner())["total"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"reviewed_revision": 1},
        {"human_confirmed": False},
        {"reviewed_revision": True},
        {"human_confirmed": "true"},
    ],
)
def test_ai_confirmation_rejects_stale_or_missing_confirmation(repo, changes):
    from test_strategy_ai import TASK_ID, helper_setup

    service, _, _ = helper_setup()
    with route_client(repo, ai=service) as client:
        response = client.post(
            "/api/strategies/custom",
            json={
                "task_id": str(TASK_ID),
                "reviewed_revision": 2,
                "human_confirmed": True,
                "idempotency_key": "confirmed",
                **changes,
            },
        )
    assert response.status_code in (400, 409), response.text
    assert repo.list_strategies(owner=owner())["total"] == 0


def test_ai_submission_is_distinct_draft_and_budget_429(repo):
    from unittest.mock import Mock

    from test_strategy_ai import helper_setup

    from dragon_radar.ai.repository import AITaskRateLimited

    service, _, task = helper_setup()
    service.submit = Mock(
        return_value=task.model_copy(
            update={
                "status": "pending",
                "verification_status": "pending",
                "human_review_status": "unreviewed",
                "content_draft": None,
            }
        )
    )
    body = {
        **SELECTION,
        "description": "Volume threshold",
        "as_of": inputs().identity.cutoff.isoformat(),
        "version": "v1",
        "idempotency_key": "ai",
    }
    with route_client(repo, ai=service) as client:
        response = client.post("/api/strategies/ai-create", json=body)
        assert response.status_code == 202, response.text
        data = response.json()
        assert data["kind"] == "strategy_create"
        assert data["strategy_id"] is None
        assert data["requires_human_confirmation"] is True
        assert data["content_draft"] is None
        assert service.submit.call_args.kwargs["task_type"] == "strategy_create"
        assert service.submit.call_args.kwargs["task_input"] == {
            "date": DATE,
            "description": "Volume threshold",
        }
        service.submit.side_effect = AITaskRateLimited()
        assert client.post("/api/strategies/ai-create", json=body).status_code == 429
    assert repo.list_strategies(owner=owner())["total"] == 0


def test_custom_nonempty_results_search_fraction_and_failed_state(repo):
    from decimal import Decimal

    from test_strategy_inputs import changed

    from dragon_radar.strategies.worker import evaluate_run

    raw = inputs()
    raw = changed(
        raw,
        security_states=tuple(
            changed(s, code="000001", name="Archived name") for s in raw.security_states
        ),
        candles=(
            *raw.candles[:-1],
            changed(raw.candles[-1], close=Decimal("11"), high=Decimal("11.1")),
        ),
    )
    repo.ingest_inputs((raw,), key="archive")
    with route_client(repo) as client:
        created = client.post(
            "/api/strategies/custom",
            json={
                **MANUAL,
                "factor_conditions_json": [
                    {"factor": "close", "op": ">", "value": "0"}
                ],
            },
        ).json()["data"]
        sid = created["strategy_id"]
        enabled = client.put(
            f"/api/strategies/{sid}/config",
            json={
                "expected_revision": 1,
                "enabled": True,
                "factor_conditions_json": created["factor_conditions_json"],
                "idempotency_key": "enable",
            },
        )
        assert enabled.status_code == 200, enabled.text
        command = {**SELECTION, "strategy_revision": 2, "idempotency_key": "custom-run"}
        response = client.post(f"/api/strategies/{sid}/run", json=command)
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        claim = repo.claim(worker_id="route-test")
        run, bundles = repo.load_claim(run_id, claim["lease_token"])
        assert repo.complete(run_id, claim["lease_token"], evaluate_run(run, bundles))
        params = {**SELECTION, "run_id": run_id}
        response = client.get(f"/api/strategies/{sid}/results", params=params)
        data = response.json()["data"]
        assert data["total"] == 1
        row = data["results"][0]
        assert row["change_pct"] == "0.1"
        assert row["name"] == "Archived name"
        assert row["score"] is None and row["score_status"] == "not_applicable"
        assert row["volume_ratio"] == "1"
        assert response.json()["coverage"] == {
            "expected": 1,
            "valid": 1,
            "missing": 0,
            "excluded": 0,
        }
        for q, count in [("Archived", 1), ("000001", 1), ("absent", 0), ("%", 0)]:
            filtered = client.get(
                f"/api/strategies/{sid}/results", params={**params, "q": q}
            )
            assert filtered.status_code == 200, filtered.text
            assert filtered.json()["data"]["total"] == count
        listing = client.get("/api/strategies", params={**SELECTION, "q": "Volume"})
        metadata = listing.json()["data"]["strategies"][0]["run"]
        assert metadata["hit_count"] == 1
        assert metadata["duration_ms"] == 0 and metadata["finished_at"]
        failed = client.post(
            f"/api/strategies/{sid}/run",
            json={
                **command,
                "idempotency_key": "failed",
            },
        ).json()["run_id"]
        lease = repo.claim(worker_id="route-test")
        repo.fail(failed, lease["lease_token"], "evaluation_failed")
        result = client.get(
            f"/api/strategies/{sid}/results", params={**SELECTION, "run_id": failed}
        ).json()["data"]
        assert result["status"] == "failed" and result["results"] is None
        assert result["failure_reason"] == "evaluation_failed"
    with route_client(repo, private=False) as client:
        for path in (
            f"/api/strategies/{sid}/results",
            "/api/stock/000001/factor-detail",
        ):
            response = client.get(path, params=params)
            assert response.status_code == 404
            assert response.json() == {
                "code": "NOT_FOUND",
                "message": "Resource not found",
            }


@pytest.mark.parametrize("value", [123, {}, [], None, True])
def test_invalid_uuid_command_is_400_not_storage_error(repo, value):
    with route_client(repo) as client:
        response = client.post(
            "/api/strategies/builtin_05/run",
            json={
                **SELECTION,
                "snapshot_id": value,
                "strategy_revision": 1,
                "idempotency_key": "invalid",
            },
        )
    assert response.status_code == 400, response.text


def test_read_revoked_publication_returns_object_404(repo):
    from dragon_radar.storage.repository import Forbidden

    def revoked(key):
        raise Forbidden("private publication source")

    with route_client(repo, private=False) as client:
        client.app.state.repository.get_snapshot = revoked
        response = client.get(
            "/api/strategies/builtin_05/results",
            params={
                **SELECTION,
                "run_id": str(uuid4()),
            },
        )
    assert response.status_code == 404, response.text


def test_ai_confirmation_transaction_rolls_back_after_definition_insert(
    repo, monkeypatch
):
    from sqlalchemy.exc import SQLAlchemyError
    from test_strategy_ai import TASK_ID, helper_setup

    ai, _, _ = helper_setup()
    original = repo.create_custom_in_transaction

    def fail_after_insert(connection, **kwargs):
        original(connection, **kwargs)
        raise SQLAlchemyError("private storage detail")

    monkeypatch.setattr(repo, "create_custom_in_transaction", fail_after_insert)
    with route_client(repo, ai=ai) as client:
        response = client.post(
            "/api/strategies/custom",
            json={
                "task_id": str(TASK_ID),
                "reviewed_revision": 2,
                "human_confirmed": True,
                "idempotency_key": "rollback",
            },
        )
    assert response.status_code == 503
    assert "private storage detail" not in response.text
    assert repo.list_strategies(owner=owner())["total"] == 0


def test_batch_invalid_member_never_partially_enqueues(repo):
    from sqlalchemy import func, select

    from dragon_radar.strategies.tables import strategy_runs

    seed(repo)
    with route_client(repo) as client:
        response = client.post(
            "/api/strategies/reload-all",
            json={
                **SELECTION,
                "strategy_revisions": [
                    {"strategy_id": "builtin_05", "revision": 1},
                    {"strategy_id": "missing", "revision": 1},
                ],
                "idempotency_key": "atomic",
            },
        )
    assert response.status_code == 404
    with repo.database.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(strategy_runs)) == 0


def test_get_endpoints_never_issue_writes(repo):
    from sqlalchemy import event
    from test_strategy_inputs import changed

    from dragon_radar.strategies.worker import evaluate_run

    repo.seed_builtins()
    raw = inputs()
    raw = changed(
        raw,
        security_states=tuple(changed(s, code="000001") for s in raw.security_states),
    )
    archive = repo.ingest_inputs((raw,), key="archive")
    job = repo.enqueue(
        "ST05",
        owner=owner(),
        revision=1,
        archive_id=archive,
        key="public",
        published=True,
    )
    lease = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(job["run_id"], lease["lease_token"])
    repo.complete(job["run_id"], lease["lease_token"], evaluate_run(run, bundles))
    statements = []

    def capture(conn, cursor, statement, params, context, many):
        statements.append(statement.lstrip().split()[0].upper())

    event.listen(repo.database.engine, "before_cursor_execute", capture)
    try:
        with route_client(repo, private=False) as client:
            for path, params in [
                ("/api/strategies", SELECTION),
                ("/api/strategies/builtin_05/config", {"revision": 1}),
                (
                    "/api/strategies/builtin_05/results",
                    {**SELECTION, "run_id": job["run_id"]},
                ),
                (
                    "/api/stock/000001/factor-detail",
                    {**SELECTION, "run_id": job["run_id"]},
                ),
            ]:
                response = client.get(path, params=params)
                assert response.status_code == 200, response.text
    finally:
        event.remove(repo.database.engine, "before_cursor_execute", capture)
    assert statements and set(statements) == {"SELECT"}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {**MANUAL, "enabled": True},
        {**MANUAL, "factor_conditions_json": []},
        {**MANUAL, "period": "all"},
        {**MANUAL, "asset_type": "fund"},
        {**MANUAL, "factor_conditions_json": {"combinator": "OR", "conditions": []}},
        {**MANUAL, "idempotency_key": ""},
        {**MANUAL, "idempotency_key": 1},
        {**MANUAL, "name": " "},
    ],
)
def test_invalid_custom_commands_are_400_without_partial_definition(repo, body):
    with route_client(repo) as client:
        response = client.post("/api/strategies/custom", json=body)
    assert response.status_code == 400, response.text
    assert repo.list_strategies(owner=owner())["total"] == 0


@pytest.mark.parametrize(
    "query",
    [
        {"page": "0"},
        {"size": "51"},
        {"density": "invented"},
        {"q": "x" * 101},
        {"run_id": ""},
        {"unexpected": "value"},
    ],
)
def test_invalid_result_queries_fail_before_storage(repo, query):
    with route_client(repo, private=False) as client:
        response = client.get(
            "/api/strategies/builtin_05/results",
            params={
                **SELECTION,
                "run_id": str(uuid4()),
                **query,
            },
        )
    assert response.status_code == 400, response.text


def completed_display_run(repo):
    from test_strategy_inputs import changed

    from dragon_radar.strategies.worker import evaluate_run

    repo.seed_builtins()
    raw = inputs()
    raw = changed(
        raw,
        security_states=tuple(changed(s, code="000001") for s in raw.security_states),
    )
    archive = repo.ingest_inputs((raw,), key="display-archive")
    job = repo.enqueue(
        "ST05",
        owner=owner(),
        revision=1,
        archive_id=archive,
        key="display-run",
        published=True,
    )
    lease = repo.claim(worker_id="display")
    run, bundles = repo.load_claim(job["run_id"], lease["lease_token"])
    repo.complete(job["run_id"], lease["lease_token"], evaluate_run(run, bundles))
    return raw, archive, job


def test_factor_display_projects_same_run_archive_without_computing(repo, monkeypatch):
    from decimal import Decimal

    from test_strategy_inputs import changed

    import dragon_radar.strategies.engine as engine
    import dragon_radar.strategies.inputs as input_module

    raw, _, job = completed_display_run(repo)
    later = changed(
        raw,
        candles=tuple(
            changed(b, open=Decimal("20"), close=Decimal("20"), high=Decimal("21"))
            for b in raw.candles
        ),
    )
    repo.ingest_inputs((later,), key="later-archive")

    def forbidden(*args, **kwargs):
        raise AssertionError("GET must not resolve latest or recompute")

    monkeypatch.setattr(repo, "_resolve_archive", forbidden)
    monkeypatch.setattr(engine, "factor_snapshot", forbidden)
    monkeypatch.setattr(engine, "evaluate_pool", forbidden)
    monkeypatch.setattr(input_module, "assemble_inputs", forbidden)
    with route_client(repo, private=False) as client:
        response = client.get(
            "/api/stock/000001/factor-detail",
            params={**SELECTION, "run_id": job["run_id"]},
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    display = data["display"]
    assert display["version"] == "strategy-display-v1"
    assert display["radar"] == {
        "status": "available",
        "axes": [
            {"factor": "turnover", "unit": "fraction", "min": "0", "max": "1"},
            {"factor": "rsi14", "unit": "points", "min": "0", "max": "100"},
            {"factor": "drawdown60", "unit": "fraction", "min": "0", "max": "1"},
        ],
    }
    trend = display["trend"]
    assert trend["status"] == "available"
    assert trend["run_id"] == job["run_id"]
    assert trend["publication_id"] == PUB and trend["security_id"] == "s1"
    assert trend["price_basis"] == "raw" and trend["currency"] == "CNY"
    assert trend["cutoff"].replace("Z", "+00:00") == raw.identity.cutoff.isoformat()
    assert trend["candles"] == [
        {"end_at": b.end_at.isoformat(), "close": format(b.close, "f")}
        for b in raw.candles
    ]
    assert response.json()["as_of"] and "quality_flags" in response.json()


@pytest.mark.parametrize(
    "damage",
    [
        "empty",
        "single",
        "gap",
        "duplicate",
        "reversed",
        "foreign",
        "currency",
        "future",
        "naive",
        "missing_close",
        "zero",
        "nan",
        "incomplete",
        "version",
        "identity",
        "late_cutoff",
        "manifest",
    ],
)
def test_factor_trend_invalid_archive_degrades_without_losing_factors(repo, damage):
    from copy import deepcopy

    from sqlalchemy import select, update

    from dragon_radar.strategies.tables import strategy_input_archives as archives

    _, archive_id, job = completed_display_run(repo)
    with repo.database.engine.begin() as conn:
        bundles = deepcopy(
            conn.scalar(
                select(archives.c.bundles).where(archives.c.archive_id == archive_id)
            )
        )
        bundle = bundles[0]
        bars = bundle["candles"]
        if damage == "empty":
            bundle["candles"] = []
        elif damage == "single":
            bundle["candles"] = bars[-1:]
        elif damage == "gap":
            bundle["candles"] = bars[:10] + bars[11:]
        elif damage == "duplicate":
            bundle["candles"] = bars + bars[-1:]
        elif damage == "reversed":
            bundle["candles"] = list(reversed(bars))
        elif damage == "foreign":
            bars[0]["security_id"] = "foreign"
        elif damage == "currency":
            bars[0]["currency"] = "USD"
        elif damage == "future":
            bars[-1]["available_at"] = "2026-11-26T07:00:00Z"
        elif damage == "naive":
            bars[0]["end_at"] = bars[0]["end_at"].replace("Z", "")
        elif damage == "missing_close":
            bars[0]["close"] = None
        elif damage == "zero":
            bars[0]["close"] = "0"
        elif damage == "nan":
            bars[0]["close"] = "NaN"
        elif damage == "incomplete":
            bars[0]["completed"] = False
        elif damage == "version":
            bundle["schema_version"] = "strategy-inputs-v99"
        elif damage == "identity":
            bundle["identity"]["publication_id"] = str(uuid4())
        elif damage == "late_cutoff":
            bundle["identity"]["cutoff"] = "2026-11-26T07:00:00Z"
        elif damage == "manifest":
            for manifest in bundle["datasets"]:
                if manifest["kind"] == "candles":
                    manifest["complete"] = False
        conn.execute(
            update(archives)
            .where(archives.c.archive_id == archive_id)
            .values(bundles=bundles)
        )
    with route_client(repo, private=False) as client:
        response = client.get(
            "/api/stock/000001/factor-detail",
            params={**SELECTION, "run_id": job["run_id"]},
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["factors"]
    assert data["display"]["radar"]["status"] == "available"
    assert data["display"]["trend"]["status"] == "input_unavailable"
    assert data["display"]["trend"]["reason"]


@pytest.mark.parametrize("damage", ["missing", "duplicate", "outside", "nan"])
def test_factor_radar_requires_unique_available_bounded_observations(repo, damage):
    from copy import deepcopy

    from sqlalchemy import select, update

    from dragon_radar.strategies.tables import strategy_results as outcomes

    _, _, job = completed_display_run(repo)
    with repo.database.engine.begin() as conn:
        row = deepcopy(
            conn.scalar(
                select(outcomes.c.payload).where(outcomes.c.run_id == job["run_id"])
            )
        )
        observations = row["factor_snapshot"]["observations"]
        rsi = next(o for o in observations if o["factor"] == "rsi14")
        if damage == "missing":
            rsi.update(value=None, missing_reason="not_archived")
        elif damage == "duplicate":
            observations.append(deepcopy(rsi))
        else:
            rsi["value"] = "101" if damage == "outside" else "NaN"
        conn.execute(
            update(outcomes)
            .where(outcomes.c.run_id == job["run_id"])
            .values(payload=row)
        )
    with route_client(repo, private=False) as client:
        response = client.get(
            "/api/stock/000001/factor-detail",
            params={**SELECTION, "run_id": job["run_id"]},
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["factors"]
    assert data["display"]["radar"]["status"] == "input_unavailable"
    assert data["display"]["trend"]["status"] == "available"


@pytest.mark.parametrize("batch", [False, True])
def test_publish_builtin_is_explicit_and_part_of_idempotency(repo, batch):
    from sqlalchemy import select

    from dragon_radar.strategies.tables import strategy_runs

    seed(repo)
    path = "/api/strategies/reload-all" if batch else "/api/strategies/builtin_05/run"
    body = {
        **SELECTION,
        "idempotency_key": "publish",
        **(
            {"strategy_revisions": [{"strategy_id": "builtin_05", "revision": 1}]}
            if batch
            else {"strategy_revision": 1}
        ),
    }
    with route_client(repo) as client:
        first = client.post(path, json=body)
        assert first.status_code == 202, first.text
        assert client.post(path, json={**body, "publish_builtin": False}).json() == (
            first.json()
        )
        conflict = client.post(path, json={**body, "publish_builtin": True})
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        published = client.post(
            path,
            json={
                **body,
                "idempotency_key": "explicit",
                "publish_builtin": True,
            },
        )
        assert published.status_code == 202, published.text
    with repo.database.engine.connect() as conn:
        assert sorted(conn.scalars(select(strategy_runs.c.published))) == [False, True]


@pytest.mark.parametrize("batch", [False, True])
def test_run_replay_keeps_original_archive_when_new_input_arrives(repo, batch):
    from datetime import timedelta
    from decimal import Decimal

    from test_strategy_inputs import changed

    seed(repo)
    path = "/api/strategies/reload-all" if batch else "/api/strategies/builtin_05/run"
    body = {
        **SELECTION,
        "idempotency_key": "frozen",
        **(
            {"strategy_revisions": [{"strategy_id": "builtin_05", "revision": 1}]}
            if batch
            else {"strategy_revision": 1}
        ),
    }
    with route_client(repo) as client:
        first = client.post(path, json=body)
        assert first.status_code == 202, first.text
        raw = inputs()
        repo.test_state.now += timedelta(seconds=1)
        repo.ingest_inputs(
            (
                changed(
                    raw,
                    candles=tuple(
                        changed(b, volume=Decimal("200")) for b in raw.candles
                    ),
                ),
            ),
            key="new-input",
        )
        replay = client.post(path, json=body)
        assert replay.status_code == 202, replay.text
        assert replay.json() == first.json()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("value", ["true", 1, None, [], {}])
def test_publish_builtin_requires_boolean(repo, batch, value):
    seed(repo)
    path = "/api/strategies/reload-all" if batch else "/api/strategies/builtin_05/run"
    with route_client(repo) as client:
        response = client.post(
            path,
            json={
                **SELECTION,
                "idempotency_key": "invalid",
                "publish_builtin": value,
                **(
                    {
                        "strategy_revisions": [
                            {"strategy_id": "builtin_05", "revision": 1}
                        ]
                    }
                    if batch
                    else {"strategy_revision": 1}
                ),
            },
        )
    assert response.status_code == 400


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("ai_generated", [False, True])
def test_private_strategy_cannot_be_published_or_partially_enqueued(
    repo, batch, ai_generated
):
    from sqlalchemy import func, select
    from test_strategy_ai import TASK_ID, helper_setup

    from dragon_radar.strategies.tables import strategy_runs

    seed(repo)
    ai, _, _ = helper_setup()
    with route_client(repo, ai=ai) as client:
        creation = (
            {
                "task_id": str(TASK_ID),
                "reviewed_revision": 2,
                "human_confirmed": True,
                "idempotency_key": "ai-create",
            }
            if ai_generated
            else MANUAL
        )
        created = client.post("/api/strategies/custom", json=creation)
        assert created.status_code == 201, created.text
        data = created.json()["data"]
        sid = data["strategy_id"]
        enabled = client.put(
            f"/api/strategies/{sid}/config",
            json={
                "expected_revision": 1,
                "enabled": True,
                "factor_conditions_json": data["factor_conditions_json"],
                "idempotency_key": "enable",
            },
        )
        assert enabled.status_code == 200, enabled.text
        response = client.post(
            "/api/strategies/reload-all" if batch else f"/api/strategies/{sid}/run",
            json={
                **SELECTION,
                "idempotency_key": "denied",
                "publish_builtin": True,
                **(
                    {
                        "strategy_revisions": [
                            {"strategy_id": "builtin_05", "revision": 1},
                            {"strategy_id": sid, "revision": 2},
                        ]
                    }
                    if batch
                    else {"strategy_revision": 2}
                ),
            },
        )
    assert response.status_code == 403, response.text
    with repo.database.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_runs)) == 0


def test_factor_trend_late_cutoff_is_unavailable_even_with_matching_identity(repo):
    from datetime import timedelta

    from test_strategy_inputs import changed

    from dragon_radar.strategies.worker import evaluate_run

    repo.seed_builtins()
    raw = inputs()
    cutoff = raw.identity.cutoff + timedelta(days=1)
    repo.test_state.now = cutoff
    raw = changed(
        raw,
        clock=cutoff,
        identity=changed(raw.identity, cutoff=cutoff),
        security_states=tuple(changed(s, code="000001") for s in raw.security_states),
    )
    archive = repo.ingest_inputs((raw,), key="late")
    job = repo.enqueue(
        "ST05",
        owner=owner(),
        revision=1,
        archive_id=archive,
        key="late-run",
        published=True,
    )
    lease = repo.claim(worker_id="late")
    run, bundles = repo.load_claim(job["run_id"], lease["lease_token"])
    repo.complete(job["run_id"], lease["lease_token"], evaluate_run(run, bundles))
    with route_client(repo, private=False) as client:
        response = client.get(
            "/api/stock/000001/factor-detail",
            params={**SELECTION, "run_id": job["run_id"]},
        )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["display"]["trend"]["status"] == "input_unavailable"
