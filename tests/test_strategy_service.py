import importlib
import importlib.util

import pytest
from test_strategy_repository import PUB, inputs, owner, seed  # noqa: F401
from test_strategy_repository import repo as repo


def service(repo):
    name = "dragon_radar.strategies.service"
    assert importlib.util.find_spec(name), "HTTP-ready strategy service required"
    return importlib.import_module(name).StrategyService(repo)


def test_service_archive_resolution_and_public_id_mapping(repo):
    archive = seed(repo)
    svc = service(repo)
    assert svc.resolve_archive(snapshot_id=PUB, date="2026-11-25") == archive
    assert svc.canonical_id("builtin_05") == "ST05"
    assert svc.public_id("ST05") == "builtin_05"
    assert svc.get_config("builtin_05", revision=1)["strategy_id"] == "ST05"
    with pytest.raises(ValueError):
        svc.resolve_archive(snapshot_id=PUB, date="2026-11-24")


def test_service_only_submits_and_never_computes(repo):
    archive = seed(repo)
    svc = service(repo)
    run = svc.enqueue(
        "builtin_05", owner=owner(), revision=1, archive_id=archive, key="run"
    )
    assert run["state"] == "pending"
    assert (
        svc.get_results(
            "builtin_05", run_id=run["run_id"], publication_id=PUB, owner=owner()
        )["results"]
        is None
    )


def test_archived_code_resolution_exact_not_prefix(repo):
    from test_strategy_inputs import changed

    raw = inputs()
    state = changed(raw.security_states[0], code="600001")
    repo.seed_builtins()
    archive = repo.ingest_inputs((changed(raw, security_states=(state,)),), key="codes")
    run = repo.enqueue("ST05", owner=owner(), revision=1, archive_id=archive, key="run")
    assert (
        service(repo).resolve_security(
            code="600001", run_id=run["run_id"], publication_id=PUB, owner=owner()
        )
        == "s1"
    )
    with pytest.raises(ValueError):
        service(repo).resolve_security(
            code="600", run_id=run["run_id"], publication_id=PUB, owner=owner()
        )


def test_asset_period_are_revision_frozen_and_scope_checked(repo):
    seed(repo)
    svc = service(repo)
    config = svc.get_config("ST05", revision=1)
    assert config["config"]["asset_type"] == "stock"
    assert config["config"]["period"] == "day"
    with pytest.raises(ValueError, match="scope"):
        svc.update_config(
            "ST01",
            owner=owner(),
            expected_revision=1,
            config={
                "enabled": True,
                "parameters": {},
                "asset_type": "etf",
                "period": "day",
            },
            key="unsupported",
        )
    updated = svc.update_config(
        "ST05",
        owner=owner(),
        expected_revision=1,
        config={
            "enabled": True,
            "parameters": {},
            "asset_type": "etf",
            "period": "day",
        },
        key="etf",
    )
    assert updated["config"]["asset_type"] == "etf"
    retained = svc.update_config(
        "ST05",
        owner=owner(),
        expected_revision=2,
        config={"enabled": True, "parameters": {}},
        key="retain-scope",
    )
    assert retained["config"]["asset_type"] == "etf"
    with pytest.raises(ValueError, match="archive"):
        svc.enqueue(
            "ST05",
            owner=owner(),
            revision=2,
            archive_id=svc.resolve_archive(snapshot_id=PUB, date="2026-11-25"),
            key="wrong-scope",
        )


def test_snapshot_command_replay_keeps_original_archive_after_new_ingestion(repo):
    from datetime import timedelta

    from test_strategy_inputs import changed

    seed(repo)
    svc = service(repo)
    kwargs = dict(
        owner=owner(),
        revision=1,
        snapshot_id=PUB,
        date="2026-11-25",
        key="snapshot-run",
    )
    first = svc.enqueue_snapshot("builtin_05", **kwargs)
    repo.test_state.now += timedelta(seconds=1)
    raw = inputs()
    newer = changed(
        raw, candles=(*raw.candles[:-1], changed(raw.candles[-1], volume="200"))
    )
    repo.ingest_inputs((newer,), key="newer-archive")
    assert svc.enqueue_snapshot("builtin_05", **kwargs) == first
    from dragon_radar.storage.repository import Conflict

    with pytest.raises(Conflict):
        svc.enqueue_snapshot("builtin_06", **kwargs)


def test_archived_code_uses_latest_cutoff_visible_directory_revision(repo):
    from datetime import timedelta

    from test_strategy_inputs import changed

    raw = inputs()
    old = changed(raw.security_states[0], code="600001")
    corrected = changed(
        old, code="600002", available_at=old.available_at + timedelta(hours=1)
    )
    repo.seed_builtins()
    archive = repo.ingest_inputs(
        (changed(raw, security_states=(old, corrected)),), key="corrected-directory"
    )
    run = repo.enqueue("ST05", owner=owner(), revision=1, archive_id=archive, key="run")
    kwargs = dict(run_id=run["run_id"], publication_id=PUB, owner=owner())
    assert service(repo).resolve_security(code="600002", **kwargs) == "s1"
    with pytest.raises(ValueError):
        service(repo).resolve_security(code="600001", **kwargs)


@pytest.mark.parametrize("period", ["day", "minute"])
@pytest.mark.parametrize("asset_type", ["stock", "etf"])
def test_snapshot_selects_matching_scope_not_latest_archive(repo, period, asset_type):
    from datetime import timedelta

    from sqlalchemy import select
    from test_strategy_repository import scoped_inputs

    from dragon_radar.strategies.tables import strategy_runs

    repo.seed_builtins()
    svc = service(repo)
    definition = svc.update_config(
        "ST05",
        owner=owner(),
        expected_revision=1,
        config={
            "enabled": True,
            "parameters": {},
            "period": period,
            "asset_type": asset_type,
        },
        key="scope",
    )
    target = scoped_inputs(period=period, asset_type=asset_type)
    archive = repo.ingest_inputs((target,), key="target")
    for other_period, other_asset in (
        (period, "etf" if asset_type == "stock" else "stock"),
        ("minute" if period == "day" else "day", asset_type),
    ):
        repo.test_state.now += timedelta(seconds=1)
        repo.ingest_inputs(
            (scoped_inputs(period=other_period, asset_type=other_asset),),
            key=f"{other_period}-{other_asset}",
        )
    submission = svc.enqueue_snapshot(
        "builtin_05",
        owner=owner(),
        revision=definition["revision"],
        snapshot_id=PUB,
        date="2026-11-25",
        key="snapshot",
    )
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(strategy_runs.c.archive_id)) == archive
    claim = repo.claim(worker_id="scope")
    run, selected = repo.load_claim(submission["run_id"], claim["lease_token"])
    assert run["config"]["period"] == period
    assert run["config"]["asset_type"] == asset_type
    assert selected[0].calendar == target.calendar
    assert selected[0].candles == target.candles


def test_mixed_snapshot_batch_freezes_each_scope_and_replay_archive(repo):
    from datetime import timedelta

    from sqlalchemy import select
    from test_strategy_inputs import changed
    from test_strategy_repository import scoped_inputs

    from dragon_radar.strategies.tables import strategy_runs

    repo.seed_builtins()
    svc = service(repo)
    scopes = (
        ("ST05", "day", "stock"),
        ("ST09", "minute", "stock"),
        ("ST10", "day", "etf"),
        ("ST11", "minute", "etf"),
    )
    selections, expected, originals = [], {}, {}
    for sid, period, asset_type in scopes:
        definition = svc.update_config(
            sid,
            owner=owner(),
            expected_revision=1,
            config={
                "enabled": True,
                "parameters": {},
                "period": period,
                "asset_type": asset_type,
            },
            key=f"config-{sid}",
        )
        selections.append({"strategy_id": sid, "revision": definition["revision"]})
        raw = scoped_inputs(period=period, asset_type=asset_type)
        originals[sid] = raw
        expected[sid] = repo.ingest_inputs((raw,), key=f"archive-{sid}")
        repo.test_state.now += timedelta(seconds=1)
    kwargs = dict(
        owner=owner(),
        selections=selections,
        snapshot_id=PUB,
        date="2026-11-25",
        key="mixed-batch",
    )
    first = svc.enqueue_batch_snapshot(**kwargs)
    assert len(first["runs"]) == 4

    def archived_ids():
        with repo.database.engine.begin() as conn:
            return dict(
                conn.execute(
                    select(strategy_runs.c.strategy_id, strategy_runs.c.archive_id)
                ).all()
            )

    assert archived_ids() == expected
    for sid, _, _ in scopes:
        raw = originals[sid]
        repo.ingest_inputs(
            (
                changed(
                    raw,
                    candles=(
                        *raw.candles[:-1],
                        changed(raw.candles[-1], volume="123456"),
                    ),
                ),
            ),
            key=f"new-{sid}",
        )
        svc.update_config(
            sid,
            owner=owner(),
            expected_revision=2,
            config={"enabled": False, "parameters": {}},
            key=f"disable-{sid}",
        )
    assert svc.enqueue_batch_snapshot(**kwargs) == first
    assert archived_ids() == expected
    for _ in scopes:
        claim = repo.claim(worker_id="scope")
        run, selected = repo.load_claim(claim["run_id"], claim["lease_token"])
        assert selected[0].candles == originals[run["strategy_id"]].candles
        assert run["revision"] == 2 and run["config"]["enabled"]
        repo.fail(claim["run_id"], claim["lease_token"], "evaluation_failed")


def test_snapshot_batch_missing_scope_is_atomic(repo):
    from sqlalchemy import func, select

    from dragon_radar.storage.repository import NotFound
    from dragon_radar.strategies.tables import strategy_commands, strategy_runs

    seed(repo)
    svc = service(repo)
    svc.update_config(
        "ST09",
        owner=owner(),
        expected_revision=1,
        config={
            "enabled": True,
            "parameters": {},
            "period": "minute",
            "asset_type": "stock",
        },
        key="minute",
    )
    with pytest.raises((NotFound, ValueError)):
        svc.enqueue_batch_snapshot(
            owner=owner(),
            selections=[
                {"strategy_id": "ST05", "revision": 1},
                {"strategy_id": "ST09", "revision": 2},
            ],
            snapshot_id=PUB,
            date="2026-11-25",
            key="missing-scope",
        )
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_runs)) == 0
        assert (
            conn.scalar(
                select(func.count())
                .select_from(strategy_commands)
                .where(strategy_commands.c.idempotency_key == "missing-scope")
            )
            == 0
        )


@pytest.mark.parametrize("batch", [False, True])
def test_snapshot_replay_reauthorizes_original_archive_after_relicensing(repo, batch):
    from datetime import timedelta

    from test_strategy_inputs import changed
    from test_strategy_repository import revoke, scoped_inputs

    from dragon_radar.storage.repository import Forbidden

    repo.seed_builtins()
    svc = service(repo)
    svc.update_config(
        "ST09",
        owner=owner(),
        expected_revision=1,
        config={
            "enabled": True,
            "parameters": {},
            "period": "minute",
            "asset_type": "stock",
        },
        key="minute",
    )
    originals = [scoped_inputs(period=period) for period in ("day", "minute")]
    for index, raw in enumerate(originals):
        repo.ingest_inputs((raw,), key=f"original-{index}")
    kwargs = dict(owner=owner(), snapshot_id=PUB, date="2026-11-25", key="frozen")

    def submit(**values):
        if batch:
            return svc.enqueue_batch_snapshot(
                selections=[
                    {"strategy_id": "ST05", "revision": 1},
                    {"strategy_id": "ST09", "revision": 2},
                ],
                **values,
            )
        return svc.enqueue_snapshot("ST05", revision=1, **values)

    first = submit(**kwargs)
    assert submit(**kwargs) == first
    revoke(repo, reference="replacement")
    repo.test_state.now += timedelta(seconds=1)
    for index, raw in enumerate(originals):
        replacement = changed(
            raw,
            grants=tuple(changed(g, grant_id="replacement") for g in raw.grants),
        )
        repo.ingest_inputs((replacement,), key=f"replacement-{index}")
    assert submit(**{**kwargs, "key": "fresh"}) != first
    with pytest.raises(Forbidden, match="license changed"):
        submit(**kwargs)


def test_snapshot_matches_date_before_archive_recency(repo):
    from datetime import timedelta

    from sqlalchemy import select
    from test_strategy_inputs import changed

    from dragon_radar.strategies.tables import strategy_runs

    target = seed(repo)
    raw = inputs()
    older_day = changed(
        raw,
        calendar=changed(
            raw.calendar,
            trade_date=raw.calendar.trade_date - timedelta(days=1),
            end_times=raw.calendar.end_times[:-1],
            auction_times=(),
        ),
        candles=raw.candles[:-1],
    )
    repo.test_state.now += timedelta(seconds=1)
    repo.ingest_inputs((older_day,), key="different-date")
    service(repo).enqueue_snapshot(
        "ST05",
        owner=owner(),
        revision=1,
        snapshot_id=PUB,
        date="2026-11-25",
        key="target-date",
    )
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(strategy_runs.c.archive_id)) == target
