import importlib
import importlib.util
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_strategy_repository import (
    PUB,  # noqa: F401
    enqueue,
    inputs,
    owner,
    revoke,
    seed,
)
from test_strategy_repository import (
    repo as repo,
)

from dragon_radar.storage.repository import Conflict, Forbidden, NotFound


def worker(repo, **kwargs):
    name = "dragon_radar.strategies.worker"
    assert importlib.util.find_spec(name), "bounded strategy worker required"
    return importlib.import_module(name).StrategyWorker(
        repo, worker_id="test-worker", **kwargs
    )


def read(repo, submission, public=False):
    return repo.get_results(
        "ST05",
        run_id=submission["run_id"],
        publication_id=PUB,
        owner=None if public else owner(),
    )


def test_worker_materializes_complete_pool_with_real_engine(repo):
    submission = enqueue(repo, published=True)
    assert worker(repo).run_once()["state"] == "succeeded"
    result = read(repo, submission, public=True)
    assert result["results"] == [] and result["total"] == 0
    detail = repo.factor_detail(
        run_id=submission["run_id"], publication_id=PUB, security_id="s1"
    )
    assert detail["status"] == "miss"
    assert detail["score"] is None
    assert (
        repo.get_results(
            "ST05",
            run_id=submission["run_id"],
            publication_id=PUB,
            owner=owner("another"),
        )["state"]
        == "succeeded"
    )
    assert worker(repo).run_once() is None
    revoke(repo, sharing=False)
    with pytest.raises(NotFound):
        read(repo, submission, public=True)
    assert read(repo, submission)["state"] == "succeeded"


def test_expired_lease_is_reclaimed_and_stale_worker_fenced(repo):
    submission = enqueue(repo)
    first = repo.claim(worker_id="first", lease_seconds=1)
    assert repo.claim(worker_id="second") is None
    repo.test_state.now += timedelta(seconds=2)
    second = repo.claim(worker_id="second")
    assert first["run_id"] == second["run_id"] == submission["run_id"]
    assert first["lease_token"] != second["lease_token"]
    with pytest.raises(Conflict):
        repo.load_claim(first["run_id"], first["lease_token"])
    assert (
        repo.fail(first["run_id"], first["lease_token"], "evaluation_failed") is False
    )
    assert repo.fail(second["run_id"], second["lease_token"], "evaluation_failed")


def test_source_revocation_at_worker_and_completion(repo):
    submission = enqueue(repo)
    revoke(repo, approved=False)
    assert worker(repo).run_once()["state"] == "failed"
    from dragon_radar.strategies.tables import strategy_results, strategy_runs

    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_results)) == 0
        assert conn.scalar(select(strategy_runs.c.failure_reason)) == "source_forbidden"
    revoke(repo, approved=True)
    assert read(repo, submission)["state"] == "failed"


def test_completion_checks_authorization_and_no_partial_rows(repo):
    from dragon_radar.strategies.engine import evaluate_pool
    from dragon_radar.strategies.tables import strategy_results

    enqueue(repo)
    claim = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    results = evaluate_pool("ST05", bundles, run["config"]["parameters"])
    with pytest.raises(ValueError, match="partition"):
        repo.complete(claim["run_id"], claim["lease_token"], ())
    revoke(repo, local_storage=False)
    with pytest.raises(Forbidden):
        repo.complete(claim["run_id"], claim["lease_token"], results)
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_results)) == 0


def test_timeout_prevents_late_result_publication(repo):
    submission = enqueue(repo)
    repo.test_state.now += timedelta(minutes=16)
    assert worker(repo).run_once() is None
    result = read(repo, submission)
    assert result["state"] == "failed"
    assert result["failure_reason"] == "execution_timeout"
    assert result["results"] is None


def test_custom_conditions_execute_without_builtin_id_coercion(repo):
    archive = seed(repo)
    custom = repo.create_custom(
        owner=owner(),
        name="Custom",
        conditions={
            "combinator": "AND",
            "conditions": [
                {"factor": "close", "operator": "gt", "value": "3", "unit": "currency"}
            ],
        },
        key="custom",
    )
    active = repo.update_config(
        custom["strategy_id"],
        owner=owner(),
        expected_revision=1,
        config={**custom["config"], "enabled": True},
        key="enable",
    )
    run = repo.enqueue(
        active["strategy_id"],
        owner=owner(),
        revision=2,
        archive_id=archive,
        key="custom-run",
    )
    assert worker(repo).run_once()["state"] == "succeeded"
    result = repo.get_results(
        active["strategy_id"], run_id=run["run_id"], publication_id=PUB, owner=owner()
    )
    assert result["total"] == 1
    assert result["results"][0]["score"] is None
    assert result["results"][0]["strategy_id"] == custom["strategy_id"]
    assert result["results"][0]["evidence"]


def test_materialized_display_filter_counts_and_list_metrics(repo):
    from test_strategy_inputs import changed

    raw = inputs()
    raw = changed(
        raw,
        security_states=(
            changed(raw.security_states[0], code="600001", name="Archive name"),
        ),
    )
    repo.seed_builtins()
    archive = repo.ingest_inputs((raw,), key="display")
    custom = repo.create_custom(
        owner=owner(),
        name="Custom",
        conditions={
            "conditions": [
                {"factor": "close", "operator": "gt", "value": "3", "unit": "currency"}
            ]
        },
        key="custom",
    )
    active = repo.update_config(
        custom["strategy_id"],
        owner=owner(),
        expected_revision=1,
        config={**custom["config"], "enabled": True},
        key="enable",
    )
    run = repo.enqueue(
        active["strategy_id"],
        owner=owner(),
        revision=2,
        archive_id=archive,
        key="custom-run",
    )
    assert worker(repo).run_once()["state"] == "succeeded"
    query = dict(run_id=run["run_id"], publication_id=PUB, owner=owner())
    result = repo.get_results(active["strategy_id"], q="Archive", **query)
    assert result["total"] == 1
    row = result["results"][0]
    assert row["code"] == "600001" and row["name"] == "Archive name"
    assert row["amount"] == "100000000"
    assert row["change_pct"] == "0"
    assert row["factor_snapshot"]["identity"] == row["identity"]
    assert repo.get_results(active["strategy_id"], q="missing", **query)["total"] == 0
    assert repo.get_results(active["strategy_id"], q="%", **query)["total"] == 0
    listing = repo.list_strategies(owner=owner())
    assert listing["items"][0]["strategy_id"] == "ST01"
    latest = listing["items"][-1]["latest_run"]
    assert latest["hit_count"] == 1
    assert latest["duration_ms"] >= 0 and latest["finished_at"] is not None


def test_lease_expiring_during_result_insert_rolls_back(repo):
    from sqlalchemy import event

    from dragon_radar.strategies.engine import evaluate_pool
    from dragon_radar.strategies.tables import strategy_results

    enqueue(repo)
    claim = repo.claim(worker_id="test", lease_seconds=1)
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    results = evaluate_pool("ST05", bundles, run["config"]["parameters"])

    def advance(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO strategy_results"):
            repo.test_state.now += timedelta(seconds=2)

    event.listen(repo.database.engine, "after_cursor_execute", advance)
    try:
        with pytest.raises(Conflict):
            repo.complete(claim["run_id"], claim["lease_token"], results)
    finally:
        event.remove(repo.database.engine, "after_cursor_execute", advance)
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_results)) == 0


def test_missing_current_candle_does_not_display_previous_day_as_current():
    from test_strategy_inputs import NOW, changed

    from dragon_radar.strategies.worker import evaluate_run

    raw = inputs()
    raw = changed(
        raw,
        candles=(
            *raw.candles[:-1],
            changed(raw.candles[-1], available_at=NOW + timedelta(seconds=1)),
        ),
    )
    result = evaluate_run(
        {"kind": "builtin", "strategy_id": "ST05", "config": {"parameters": {}}}, (raw,)
    )[0]
    assert result["status"] == "input_unavailable"
    assert result["close"] is None and result["change_pct"] is None


@pytest.mark.parametrize("strategy_id", [f"ST{i:02d}" for i in range(1, 32)])
def test_worker_dispatches_every_builtin_to_typed_outcomes(strategy_id):
    from dragon_radar.strategies.worker import evaluate_run

    result = evaluate_run(
        {"kind": "builtin", "strategy_id": strategy_id, "config": {"parameters": {}}},
        (inputs(),),
    )[0]
    assert result["strategy_id"] == strategy_id
    assert result["status"] in {"hit", "miss", "input_unavailable", "not_applicable"}
    assert "not_implemented" not in str(result)
    assert result["security_id"] == "s1"
    assert result["factor_snapshot"]["identity"] == result["identity"]


def _slow_child(sender, run, bundles):
    import time

    time.sleep(60)


def test_worker_terminates_over_budget_process(monkeypatch):
    import multiprocessing

    from dragon_radar.strategies import worker as module

    before = {process.pid for process in multiprocessing.active_children()}
    monkeypatch.setattr(module, "_compute_child", _slow_child)
    assert module.StrategyWorker._compute({}, (), 0.05) is None
    assert {process.pid for process in multiprocessing.active_children()} == before


def test_three_expired_claims_end_without_partial_results(repo):
    submission = enqueue(repo)
    for _ in range(3):
        assert repo.claim(worker_id="dead", lease_seconds=1) is not None
        repo.test_state.now += timedelta(seconds=2)
    assert repo.claim(worker_id="fourth") is None
    assert read(repo, submission)["state"] == "failed"
    assert read(repo, submission)["results"] is None


def test_license_expiring_during_final_insert_rolls_back(repo):
    from sqlalchemy import event

    from dragon_radar.strategies.engine import evaluate_pool
    from dragon_radar.strategies.tables import strategy_results

    enqueue(repo)
    revoke(repo, expires_at=(repo.test_state.now + timedelta(seconds=1)).isoformat())
    claim = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    results = evaluate_pool("ST05", bundles, run["config"]["parameters"])

    def advance(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO strategy_results"):
            repo.test_state.now += timedelta(seconds=2)

    event.listen(repo.database.engine, "after_cursor_execute", advance)
    try:
        with pytest.raises(Forbidden):
            repo.complete(claim["run_id"], claim["lease_token"], results)
    finally:
        event.remove(repo.database.engine, "after_cursor_execute", advance)
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_results)) == 0


@pytest.mark.parametrize("reverse_events", [False, True])
def test_st22_latest_qualifying_event_sorts_first_with_all_evidence(reverse_events):
    from test_strategy_engine import event, hit_fixture
    from test_strategy_inputs import NOW, changed

    from dragon_radar.strategies.worker import evaluate_run

    raw = changed(hit_fixture("ST22"), pool_security_ids=("s1", "s2", "s3"))
    events = (
        event(
            event_id="old",
            event_type="contract",
            revision="old-revision",
            first_available_at=NOW - timedelta(hours=70),
        ),
        event(event_id="new", event_type="contract", revision="new-revision"),
        event(
            event_id="excluded",
            event_type="contract",
            direction="negative",
        ),
    )
    first = changed(raw, events=events[::-1] if reverse_events else events)
    second = changed(
        raw,
        security_id="s2",
        candles=tuple(changed(b, security_id="s2") for b in raw.candles),
        security_states=tuple(
            changed(s, security_id="s2") for s in raw.security_states
        ),
        events=(
            event(
                security_id="s2",
                event_type="contract",
                first_available_at=NOW - timedelta(hours=24),
            ),
        ),
    )
    third = changed(
        second,
        security_id="s3",
        candles=tuple(changed(b, security_id="s3") for b in second.candles),
        security_states=tuple(
            changed(s, security_id="s3") for s in second.security_states
        ),
        events=(event(security_id="s3", event_type="contract"),),
    )
    results = evaluate_run(
        {"kind": "builtin", "strategy_id": "ST22", "config": {"parameters": {}}},
        (third, second, first),
    )
    assert all(r["status"] == "hit" for r in results)
    assert [r["security_id"] for r in results] == ["s1", "s3", "s2"]
    evidence = results[0]["evidence"]
    assert [e["value"] for e in evidence if e["name"] == "event_id"] == ["new", "old"]
    assert [e["value"] for e in evidence if e["name"] == "event_revision"] == [
        "new-revision",
        "old-revision",
    ]
    assert [e["value"] for e in evidence if e["name"] == "event_first_available"] == [
        NOW.isoformat(),
        (NOW - timedelta(hours=70)).isoformat(),
    ]
