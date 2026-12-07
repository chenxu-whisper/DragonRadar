"""Real PostgreSQL, pairing, application mounts, workers and AI confirmation.

Run only after the parent grants the exclusive PostgreSQL test slot. SQLite
route tests do not stand in for this module's transaction/authorization proof.
"""

from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_reset_ai_tasks
from factories import NOW, batch, grant
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_strategy_ai import StrategyTestProvider
from test_strategy_inputs import bundle, changed

from dragon_radar.http.app import create_workbench_app
from dragon_radar.http.public_app import create_public_app
from dragon_radar.owner.app import create_owner_app
from dragon_radar.owner.repository import OwnerRepository
from dragon_radar.owner.security import CSRF_COOKIE, SESSION_COOKIE, OwnerContext
from dragon_radar.publication.models import PublicationCommand
from dragon_radar.publication.repository import PublicationRepository
from dragon_radar.publication.service import PublicationService
from dragon_radar.strategies.repository import StrategyRepository
from dragon_radar.strategies.service import StrategyService
from dragon_radar.strategies.tables import strategy_definitions, strategy_runs
from dragon_radar.strategies.worker import StrategyWorker

ORIGIN = "https://localhost:8030"
CONDITIONS = [{"factor": "close", "op": ">", "value": "0"}]
ai_setup = test_reset_ai_tasks.ai_setup


@contextmanager
def paired(app, owners):
    """Use the actual one-time pairing endpoint, cookies and CSRF gate."""
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(
            "/api/owner/v1/pair",
            json={"code": owners.issue_pairing(ORIGIN)},
            headers={"Origin": ORIGIN, "X-Dragon-Owner-Pair": "1"},
        )
        assert response.status_code == 200, response.text
        client.headers.update(
            {
                "Origin": ORIGIN,
                "X-CSRF-Token": client.cookies[CSRF_COOKIE],
            }
        )
        yield client


def input_archive(publication):
    raw = bundle(pool_security_ids=("s1",))
    offset = timedelta(days=(publication.trade_date - raw.calendar.trade_date).days)
    cutoff = raw.identity.cutoff + offset
    identity = changed(
        raw.identity,
        publication_id=str(publication.id),
        market_snapshot_id=str(publication.market_snapshot_id),
        topic_snapshot_id=str(publication.topic_snapshot_id),
        cutoff=cutoff,
    )
    calendar = changed(
        raw.calendar,
        trade_date=publication.trade_date,
        end_times=tuple(t + offset for t in raw.calendar.end_times),
        auction_times=tuple(t + offset for t in raw.calendar.auction_times),
    )
    bars = tuple(
        changed(
            bar,
            source_id="synthetic",
            source_version="s1",
            available_at=bar.available_at + offset,
            end_at=bar.end_at + offset,
            trade_date=bar.trade_date + offset,
        )
        for bar in raw.candles
    )
    states = tuple(
        changed(
            state,
            code="000001",
            name="Archived route stock",
            source_id="synthetic",
            source_version="s1",
            effective_from=state.effective_from + offset,
            available_at=state.available_at + offset,
        )
        for state in raw.security_states
    )
    manifests = tuple(
        changed(
            item,
            source_id="synthetic",
            source_version="s1",
            available_at=cutoff,
            publication_id=str(publication.id),
            market_snapshot_id=str(publication.market_snapshot_id),
            topic_snapshot_id=str(publication.topic_snapshot_id),
        )
        for item in raw.datasets
    )
    permissions = tuple(
        changed(
            permission,
            source_id="synthetic",
            grant_id="synthetic-test-only",
        )
        for permission in raw.grants
    )
    return changed(
        raw,
        identity=identity,
        clock=NOW,
        calendar=calendar,
        candles=bars,
        security_states=states,
        datasets=manifests,
        grants=permissions,
    )


@pytest.fixture
def route_pg(database, repository):
    allowed = grant(sharing=True)
    repository.register_source(allowed)
    market = repository.publish(
        repository.import_batch(
            batch(grant=allowed),
            key="route-market",
        ).id
    )
    publication = PublicationService(database, repository, clock=lambda: NOW).publish(
        PublicationCommand(
            trade_date=market.trade_date,
            market_snapshot_id=market.id,
            disabled_domains=("topic", "news", "regulation", "role"),
        ),
        key="route-publication",
    )
    publications = PublicationRepository(database, repository, clock=lambda: NOW)
    owners = OwnerRepository(database, clock=lambda: NOW)
    owners.initialize()
    strategies = StrategyRepository(
        database,
        owner_repository=owners,
        market_repository=repository,
        clock=lambda: NOW,
    )
    strategies.seed_builtins()
    archive = strategies.ingest_inputs(
        (input_archive(publication),), key="route-inputs"
    )
    service = StrategyService(strategies)
    app = create_owner_app(
        repository=repository,
        publication_repository=publications,
        owner_repository=owners,
        strategy_service=service,
    )
    return SimpleNamespace(
        database=database,
        market=repository,
        publications=publications,
        publication=publication,
        owners=owners,
        strategies=strategies,
        service=service,
        archive=archive,
        app=app,
        selection={
            "date": publication.trade_date.isoformat(),
            "snapshot_id": str(publication.id),
        },
    )


def owner_context(setup, client):
    token, csrf = client.cookies[SESSION_COOKIE], client.cookies[CSRF_COOKIE]
    with setup.database.engine.begin() as connection:
        identity = setup.owners.authorize_connection(connection, token, csrf)
    return OwnerContext(identity, token, csrf, ORIGIN)


def test_pg_paired_owner_manual_revision_run_worker_results_and_batch(route_pg):
    setup = route_pg
    with paired(setup.app, setup.owners) as client:
        created = client.post(
            "/api/strategies/custom",
            json={
                "name": "Route conditions",
                "asset_type": "stock",
                "factor_conditions_json": CONDITIONS,
                "idempotency_key": "custom",
            },
        )
        assert created.status_code == 201, created.text
        strategy = created.json()["data"]["strategy_id"]
        path = f"/api/strategies/{strategy}"
        first = client.get(path + "/config", params={"revision": 1})
        assert first.status_code == 200
        edit = {
            "expected_revision": 1,
            "enabled": True,
            "factor_conditions_json": CONDITIONS,
            "idempotency_key": "enable",
        }
        updated = client.put(path + "/config", json=edit)
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["revision"] == 2
        assert client.put(path + "/config", json=edit).json() == updated.json()
        assert (
            client.get(path + "/config", params={"revision": 1}).json() == first.json()
        )
        command = {**setup.selection, "strategy_revision": 2, "idempotency_key": "run"}
        response = client.post(path + "/run", json=command)
        assert response.status_code == 202, response.text
        run = response.json()
        assert run["market_snapshot_id"] == str(setup.publication.market_snapshot_id)
        assert client.post(path + "/run", json=command).json() == run
        params = {**setup.selection, "run_id": run["run_id"], "density": "detailed"}
        pending = client.get(path + "/results", params=params)
        assert pending.status_code == 200, pending.text
        assert pending.json()["data"]["results"] is None
        completed = StrategyWorker(setup.strategies, worker_id="route-pg").run_once()
        assert completed["state"] == "succeeded"
        response = client.get(path + "/results", params=params)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["total"] == 1
        assert data["results"][0]["name"] == "Archived route stock"
        assert data["results"][0]["score"] is None
        assert Decimal(data["results"][0]["change_pct"]) == 0
        factor = client.get(
            "/api/stock/000001/factor-detail",
            params={
                **setup.selection,
                "run_id": run["run_id"],
                "strategy_id": strategy,
            },
        )
        assert factor.status_code == 200, factor.text
        assert factor.json()["data"]["strategy_revision"] == 2
        assert factor.json()["data"]["factors"]
        display = factor.json()["data"]["display"]
        assert display["version"] == "strategy-display-v1"
        assert display["radar"]["status"] == "available"
        assert len(display["radar"]["axes"]) == 3
        assert display["trend"]["status"] == "available"
        assert display["trend"]["run_id"] == run["run_id"]
        assert display["trend"]["publication_id"] == setup.selection["snapshot_id"]
        assert display["trend"]["security_id"] == "s1"
        assert display["trend"]["price_basis"] == "raw"
        assert display["trend"]["currency"] == "CNY"
        assert display["trend"]["candles"] == [
            {"end_at": b.end_at.isoformat(), "close": format(b.close, "f")}
            for b in input_archive(setup.publication).candles
        ]
        denied = client.post(
            "/api/strategies/reload-all",
            json={
                **setup.selection,
                "strategy_revisions": [
                    {"strategy_id": "builtin_05", "revision": 1},
                    {"strategy_id": strategy, "revision": 2},
                ],
                "publish_builtin": True,
                "idempotency_key": "no-private-publish",
            },
        )
        assert denied.status_code == 403, denied.text
        batch_response = client.post(
            "/api/strategies/reload-all",
            json={
                **setup.selection,
                "strategy_revisions": [
                    {"strategy_id": strategy, "revision": 2},
                    {"strategy_id": "builtin_05", "revision": 1},
                ],
                "idempotency_key": "batch",
            },
        )
        assert batch_response.status_code == 202, batch_response.text
        assert batch_response.json()["total"] == 2
        listing = client.get(
            "/api/strategies", params={**setup.selection, "q": "Route"}
        )
        assert listing.status_code == 200
        assert listing.json()["data"]["total"] == 1
        with setup.database.engine.connect() as connection:
            assert (
                connection.scalar(select(func.count()).select_from(strategy_runs)) == 3
            )


@pytest.mark.parametrize("factory", [create_workbench_app, create_public_app])
def test_pg_public_actual_mounts_enforce_object_privacy_and_no_write(route_pg, factory):
    setup = route_pg
    with paired(setup.app, setup.owners) as client:
        created = client.post(
            "/api/strategies/custom",
            json={
                "name": "Hidden definition",
                "asset_type": "stock",
                "factor_conditions_json": CONDITIONS,
                "idempotency_key": "hidden",
            },
        ).json()["data"]
        private_response = client.post(
            "/api/strategies/builtin_05/run",
            json={
                **setup.selection,
                "strategy_revision": 1,
                "idempotency_key": "private",
            },
        )
        assert private_response.status_code == 202, private_response.text
        private = private_response.json()
        public_command = {
            **setup.selection,
            "strategy_revision": 1,
            "idempotency_key": "public",
            "publish_builtin": True,
        }
        public_response = client.post(
            "/api/strategies/builtin_06/run", json=public_command
        )
        assert public_response.status_code == 202, public_response.text
        published = public_response.json()
        conflict = client.post(
            "/api/strategies/builtin_06/run",
            json={
                **public_command,
                "publish_builtin": False,
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        worker = StrategyWorker(setup.strategies, worker_id="public-route-pg")
        assert worker.run_once()["state"] == "succeeded"
        assert worker.run_once()["state"] == "succeeded"
    app = factory(repository=setup.publications, strategy_service=setup.service)
    with TestClient(app) as guest:
        response = guest.get("/api/strategies", params=setup.selection)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["total"] == 31
        assert all(
            row["strategy_type"] == "builtin"
            for row in response.json()["data"]["strategies"]
        )
        assert (
            guest.get(
                f"/api/strategies/{created['strategy_id']}/config",
                params={"revision": 1},
            ).status_code
            == 404
        )
        hidden = {**setup.selection, "run_id": private["run_id"]}
        unknown = {**setup.selection, "run_id": str(uuid4())}
        for path in (
            "/api/strategies/builtin_05/results",
            "/api/stock/000001/factor-detail",
        ):
            a, b = guest.get(path, params=hidden), guest.get(path, params=unknown)
            assert a.status_code == b.status_code == 404
            assert a.json() == b.json()
        visible = guest.get(
            "/api/strategies/builtin_06/results",
            params={
                **setup.selection,
                "run_id": published["run_id"],
            },
        )
        assert visible.status_code == 200, visible.text
        assert visible.json()["data"]["status"] == "succeeded"
        detail = guest.get(
            "/api/stock/000001/factor-detail",
            params={
                **setup.selection,
                "run_id": published["run_id"],
            },
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["data"]["display"]["trend"]["status"] == "available"
        for method, path in [
            ("POST", "/api/strategies/custom"),
            ("POST", "/api/strategies/ai-create"),
            ("POST", "/api/strategies/reload-all"),
            ("POST", "/api/strategies/builtin_05/run"),
            ("PUT", "/api/strategies/builtin_05/config"),
        ]:
            assert guest.request(method, path, json={}).status_code == 403
        setup.market.revoke_source("synthetic")
        assert (
            guest.get(
                "/api/strategies/builtin_06/results",
                params={
                    **setup.selection,
                    "run_id": published["run_id"],
                },
            ).status_code
            == 404
        )
        assert (
            guest.get(
                "/api/stock/000001/factor-detail",
                params={
                    **setup.selection,
                    "run_id": published["run_id"],
                },
            ).status_code
            == 404
        )


def test_pg_owner_gate_csrf_origin_and_live_logout(route_pg):
    setup = route_pg
    body = {
        "name": "Denied",
        "asset_type": "stock",
        "factor_conditions_json": CONDITIONS,
        "idempotency_key": "denied",
    }
    with paired(setup.app, setup.owners) as client:
        for headers in [
            {"X-CSRF-Token": "wrong"},
            {"Origin": "https://other.invalid"},
        ]:
            assert (
                client.post(
                    "/api/strategies/custom", json=body, headers=headers
                ).status_code
                == 403
            )
        setup.owners.logout(client.cookies[SESSION_COOKIE])
        assert client.post("/api/strategies/custom", json=body).status_code in (
            401,
            403,
        )
    with setup.database.engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count())
                .select_from(strategy_definitions)
                .where(strategy_definitions.c.kind != "builtin")
            )
            == 0
        )


@pytest.mark.parametrize("decision", ["accept", "edit"])
def test_pg_ai_http_submit_poll_review_confirm_private_disabled(
    ai_setup,
    repository,
    decision,
):
    from test_strategy_ai import output

    from dragon_radar.ai.worker import AIWorker

    tasks, ai, owners, _, publication = ai_setup
    strategies = StrategyRepository(
        tasks.database,
        owner_repository=owners,
        market_repository=repository,
        clock=lambda: NOW,
    )
    app = create_owner_app(
        repository=repository,
        ai_service=ai,
        owner_repository=owners,
        strategy_service=StrategyService(strategies),
    )
    with paired(app, owners) as client:
        request = {
            "date": publication.trade_date.isoformat(),
            "snapshot_id": str(publication.id),
            "as_of": publication.published_at.isoformat(),
            "version": f"v{publication.version}",
            "description": "Volume ratio at least 1.5",
            "idempotency_key": "ai-route",
        }
        submitted = client.post("/api/strategies/ai-create", json=request)
        assert submitted.status_code == 202, submitted.text
        task_id = submitted.json()["task_id"]
        assert submitted.json()["kind"] == "strategy_create"
        assert submitted.json()["strategy_id"] is None
        assert (
            client.post("/api/strategies/ai-create", json=request).json()
            == submitted.json()
        )
        assert AIWorker(
            tasks, StrategyTestProvider(), worker_id="ai-route-pg"
        ).run_once()
        current = client.get(f"/api/ai/task/{task_id}").json()
        revision = current["revision"]
        confirmation = {
            "task_id": task_id,
            "reviewed_revision": revision,
            "human_confirmed": True,
            "idempotency_key": "confirm",
        }
        unreviewed = client.post("/api/strategies/custom", json=confirmation)
        assert unreviewed.status_code == 409
        assert unreviewed.json()["code"] == "REVIEW_REQUIRED"
        review = {
            "decision": decision,
            "revision": revision,
            "idempotency_key": "review",
        }
        if decision == "edit":
            task = tasks.get(client.cookies[SESSION_COOKIE], task_id)
            review["edited_content"] = output(
                task.model_dump(mode="json")["input_manifest"]
            )
        reviewed = client.post(f"/api/ai/task/{task_id}/review", json=review)
        assert reviewed.status_code == 200, reviewed.text
        confirmation["reviewed_revision"] = reviewed.json()["revision"]
        confirmed = client.post("/api/strategies/custom", json=confirmation)
        assert confirmed.status_code == 201, confirmed.text
        definition = confirmed.json()["data"]
        assert definition["strategy_type"] == "ai_generated"
        assert definition["visibility"] == "private" and definition["enabled"] is False
        assert (
            client.post("/api/strategies/custom", json=confirmation).json()
            == confirmed.json()
        )
        assert (
            client.post(
                "/api/strategies/custom",
                json={
                    **confirmation,
                    "factor_conditions_json": CONDITIONS,
                },
            ).status_code
            == 400
        )
        repository.revoke_source("synthetic")
        assert client.post(
            "/api/strategies/custom",
            json={
                **confirmation,
                "idempotency_key": "revoked",
            },
        ).status_code in (403, 404)
    with tasks.database.engine.connect() as connection:
        assert (
            connection.scalar(select(func.count()).select_from(strategy_definitions))
            == 1
        )


@pytest.mark.parametrize("batch_command", [False, True])
def test_pg_replay_and_display_keep_frozen_archive(route_pg, batch_command):
    setup = route_pg
    path = (
        "/api/strategies/reload-all"
        if batch_command
        else "/api/strategies/builtin_05/run"
    )
    body = {
        **setup.selection,
        "publish_builtin": True,
        "idempotency_key": "frozen",
        **(
            {"strategy_revisions": [{"strategy_id": "builtin_05", "revision": 1}]}
            if batch_command
            else {"strategy_revision": 1}
        ),
    }
    with paired(setup.app, setup.owners) as client:
        first = client.post(path, json=body)
        assert first.status_code == 202, first.text
        data = first.json()
        run_id = data["runs"][0]["run_id"] if batch_command else data["run_id"]
        raw = input_archive(setup.publication)
        later = changed(
            raw,
            candles=tuple(
                changed(b, close=Decimal("20"), open=Decimal("20"), high=Decimal("21"))
                for b in raw.candles
            ),
        )
        setup.strategies.clock = lambda: NOW + timedelta(seconds=1)
        setup.strategies.ingest_inputs((later,), key="later")
        replay = client.post(path, json=body)
        assert replay.status_code == 202, replay.text
        assert replay.json() == data
        completed = StrategyWorker(setup.strategies, worker_id="frozen-pg").run_once()
        assert completed["state"] == "succeeded"
        detail = client.get(
            "/api/stock/000001/factor-detail",
            params={
                **setup.selection,
                "run_id": run_id,
            },
        )
        assert detail.status_code == 200, detail.text
        trend = detail.json()["data"]["display"]["trend"]
        assert trend["status"] == "available"
        assert trend["candles"] == [
            {"end_at": b.end_at.isoformat(), "close": format(b.close, "f")}
            for b in raw.candles
        ]
    with setup.database.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_runs)) == 1
        assert conn.scalar(select(strategy_runs.c.archive_id)) == setup.archive
