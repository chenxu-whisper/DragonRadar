"""Persistence contracts; SQLite is not evidence for PostgreSQL concurrency."""

import importlib
import importlib.util
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Uuid,
    create_engine,
    insert,
    select,
    update,
)
from sqlalchemy.pool import StaticPool
from test_strategy_inputs import NOW, bundle, changed, identity

from dragon_radar.domain.models import SourceGrant
from dragon_radar.owner.security import OwnerContext
from dragon_radar.storage.repository import Conflict, Forbidden, NotFound

PUB = "11111111-1111-4111-8111-111111111111"
MARKET = "22222222-2222-4222-8222-222222222222"
TOPIC = "33333333-3333-4333-8333-333333333333"


def api():
    name = "dragon_radar.strategies.repository"
    assert importlib.util.find_spec(name), "strategy persistence must be implemented"
    return importlib.import_module(name)


def inputs(**changes):
    ident = identity(
        publication_id=PUB, market_snapshot_id=MARKET, topic_snapshot_id=TOPIC
    )
    raw = bundle(identity=ident, pool_security_ids=("s1",))
    manifests = tuple(
        changed(
            m, publication_id=PUB, market_snapshot_id=MARKET, topic_snapshot_id=TOPIC
        )
        for m in raw.datasets
    )
    return changed(raw, datasets=manifests, **changes)


def make_repo(engine):
    module = api()
    from dragon_radar.strategies.tables import metadata

    shared = MetaData()
    sources = Table(
        "source_grants",
        shared,
        Column("source_id", String, primary_key=True),
        Column("grant", JSON, nullable=False),
        Column("updated_at", DateTime(timezone=True)),
    )
    pubs = Table(
        "publications",
        shared,
        Column("id", Uuid, primary_key=True),
        Column("status", String),
        Column("market_snapshot_id", Uuid),
        Column("topic_snapshot_id", Uuid),
        Column("published_at", DateTime(timezone=True)),
    )
    dependencies = Table(
        "source_dependencies",
        shared,
        Column("id", Uuid, primary_key=True),
        Column("source_id", String),
        Column("publication_id", Uuid),
        Column("archive_type", String),
        Column("archive_id", Uuid),
        Column("derived_type", String),
        Column("derived_id", Uuid),
        Column("dependency_sequence", Integer),
    )
    withdrawals = Table(
        "withdrawal_records",
        shared,
        Column("id", Uuid, primary_key=True),
        Column("source_id", String),
        Column("action", String),
        Column("scope", String),
        Column("sequence", Integer),
        Column("details", JSON),
    )
    Table(
        "withdrawal_dependencies",
        shared,
        Column("id", Uuid, primary_key=True),
        Column("withdrawal_id", Uuid),
        Column("source_dependency_id", Uuid),
        Column("archive_type", String),
        Column("archive_id", Uuid),
    )
    shared.create_all(engine)
    metadata.create_all(engine)
    grant = SourceGrant(
        source_id="licensed",
        approved=True,
        reference="grant",
        local_storage=True,
        local_display=True,
        sharing=True,
        starts_at=NOW - timedelta(days=1000),
        expires_at=NOW + timedelta(days=1000),
    )
    with engine.begin() as conn:
        conn.execute(
            insert(sources).values(
                source_id="licensed", grant=grant.model_dump(mode="json")
            )
        )
        conn.execute(
            insert(pubs).values(
                id=UUID(PUB),
                status="published",
                market_snapshot_id=UUID(MARKET),
                topic_snapshot_id=UUID(TOPIC),
                published_at=NOW,
            )
        )
        conn.execute(
            insert(dependencies).values(
                id=uuid4(),
                source_id="licensed",
                publication_id=UUID(PUB),
                archive_type="market_import_batch",
                archive_id=uuid4(),
                derived_type="market",
                derived_id=UUID(PUB),
                dependency_sequence=1,
            )
        )
    state = SimpleNamespace(now=NOW, revoked=set())

    class Owners:
        def authorize_connection(self, conn, token, csrf):
            if token in state.revoked:
                raise Forbidden("Owner revoked")
            return SimpleNamespace(owner_id=token, origin="https://localhost:8443")

    repo = module.StrategyRepository(
        SimpleNamespace(engine=engine),
        clock=lambda: state.now,
        owner_repository=Owners(),
    )
    repo.test_state, repo.test_sources, repo.test_pubs = state, sources, pubs
    repo.test_dependencies, repo.test_withdrawals = dependencies, withdrawals
    return repo


@pytest.fixture
def repo():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    result = make_repo(engine)
    yield result
    engine.dispose()


def owner(token="owner"):
    return OwnerContext(
        SimpleNamespace(owner_id=token), token, "csrf", "https://localhost:8443"
    )


def seed(repo):
    repo.seed_builtins()
    return repo.ingest_inputs((inputs(),), key="archive")


def enqueue(repo, **changes):
    archive = seed(repo)
    return repo.enqueue(
        "ST05", owner=owner(), revision=1, archive_id=archive, key="run", **changes
    )


def revoke(repo, **values):
    with repo.database.engine.begin() as conn:
        grant = conn.scalar(select(repo.test_sources.c.grant))
        conn.execute(update(repo.test_sources).values(grant={**grant, **values}))


def test_tables_and_builtin_seed(repo):
    from dragon_radar.strategies.tables import POSTGRES_DDL, TABLES, register_tables

    assert len(TABLES) == 5
    for table in TABLES:
        assert any(f"BEFORE TRUNCATE ON {table.name}" in ddl for ddl in POSTGRES_DDL)
    target = MetaData()
    assert len(register_tables(target)) == len(register_tables(target)) == 5
    assert repo.seed_builtins() == 31
    assert repo.seed_builtins() == 0
    public = repo.list_strategies()
    assert public["total"] == 31
    assert [x["strategy_id"] for x in public["items"]] == [
        f"ST{i:02d}" for i in range(1, 32)
    ]


def test_revision_and_command_conflicts(repo):
    seed(repo)
    old = repo.get_config("ST05", revision=1)
    config = {"enabled": False, "parameters": {"breakout_window": 30}}
    result = repo.update_config(
        "ST05", owner=owner(), expected_revision=1, config=config, key="edit"
    )
    assert result["revision"] == 2
    assert repo.get_config("ST05", revision=1) == old
    assert (
        repo.update_config(
            "ST05", owner=owner(), expected_revision=1, config=config, key="edit"
        )
        == result
    )
    with pytest.raises(Conflict):
        repo.update_config(
            "ST05", owner=owner(), expected_revision=1, config=config, key="another"
        )
    with pytest.raises(Conflict):
        repo.update_config(
            "ST05",
            owner=owner(),
            expected_revision=1,
            config={"enabled": True, "parameters": {}},
            key="edit",
        )


def test_custom_owner_isolation_before_list_count(repo):
    repo.seed_builtins()
    conditions = {
        "combinator": "AND",
        "conditions": [
            {"factor": "close", "operator": "gt", "value": "3", "unit": "currency"}
        ],
    }
    created = repo.create_custom(
        owner=owner(), name="Private", conditions=conditions, key="custom"
    )
    assert created["enabled"] is False
    assert created["kind"] == "custom"
    assert repo.list_strategies()["total"] == 31
    assert repo.list_strategies(owner=owner("other"))["total"] == 31
    assert repo.list_strategies(owner=owner())["total"] == 32
    for context in (None, owner("other")):
        with pytest.raises(NotFound):
            repo.get_config(created["strategy_id"], revision=1, owner=context)
    with pytest.raises(Forbidden):
        repo.create_custom(owner="owner", name="Bad", conditions=conditions, key="bad")


def test_archive_never_trusts_asserted_grants(repo):
    forged = inputs(grants=(changed(inputs().grants[0], grant_id="invented"),))
    with pytest.raises(Forbidden):
        repo.ingest_inputs((forged,), key="forged")
    revoke(repo, local_storage=False)
    with pytest.raises(Forbidden):
        repo.ingest_inputs((inputs(),), key="denied")


def test_archive_identity_and_full_pool(repo):
    raw = inputs()
    with pytest.raises(ValueError, match="pool"):
        repo.ingest_inputs((changed(raw, pool_security_ids=("s1", "s2")),), key="gap")
    bad = changed(raw.datasets[0], market_snapshot_id="wrong")
    with pytest.raises(ValueError, match="identity"):
        repo.ingest_inputs(
            (changed(raw, datasets=(bad, *raw.datasets[1:])),), key="wrong"
        )
    wrong = changed(raw, identity=changed(raw.identity, topic_snapshot_id=MARKET))
    with pytest.raises((NotFound, ValueError)):
        repo.ingest_inputs((wrong,), key="wrong-pub")


def test_enqueue_is_idempotent_freezes_config_and_is_private(repo):
    submitted = enqueue(repo)
    assert submitted["state"] == "pending"
    assert enqueue(repo) == submitted
    archive = repo.ingest_inputs((inputs(),), key="archive")
    with pytest.raises(Conflict):
        repo.enqueue("ST06", owner=owner(), revision=1, archive_id=archive, key="run")
    with pytest.raises(NotFound):
        repo.get_results("ST05", run_id=submitted["run_id"], publication_id=PUB)
    result = repo.get_results(
        "ST05", run_id=submitted["run_id"], publication_id=PUB, owner=owner()
    )
    assert result["results"] is None and result["total"] is None
    repo.update_config(
        "ST05",
        owner=owner(),
        expected_revision=1,
        config={"enabled": False, "parameters": {}},
        key="disable",
    )
    claim = repo.claim(worker_id="worker")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    assert run["revision"] == 1
    assert run["config"]["enabled"] is True
    assert bundles[0].identity.config_hash == run["identity"]["config_hash"]
    assert bundles[0].identity.definition_revision == 1


def test_command_and_read_recheck_current_grants(repo):
    submitted = enqueue(repo, published=True)
    revoke(repo, approved=False)
    with pytest.raises(Forbidden):
        enqueue(repo, published=True)
    with pytest.raises(NotFound):
        repo.get_results(
            "ST05", run_id=submitted["run_id"], publication_id=PUB, owner=owner()
        )


def test_batch_has_frozen_membership_and_atomic_validation(repo):
    archive = seed(repo)
    selections = [
        {"strategy_id": "ST05", "revision": 1},
        {"strategy_id": "ST06", "revision": 1},
    ]
    result = repo.enqueue_batch(
        owner=owner(), selections=selections, archive_id=archive, key="batch"
    )
    assert len(result["runs"]) == 2
    assert (
        repo.enqueue_batch(
            owner=owner(), selections=selections, archive_id=archive, key="batch"
        )
        == result
    )
    with pytest.raises(Conflict):
        repo.enqueue_batch(
            owner=owner(), selections=selections[:1], archive_id=archive, key="batch"
        )
    with pytest.raises(ValueError):
        repo.enqueue_batch(
            owner=owner(),
            selections=selections * 30,
            archive_id=archive,
            key="too-many",
        )


def test_queue_quota_is_atomic_and_replays_do_not_consume_capacity(repo):
    from sqlalchemy import func

    from dragon_radar.strategies.repository import StrategyQuotaExceeded
    from dragon_radar.strategies.tables import strategy_runs

    archive = seed(repo)
    selections = [{"strategy_id": f"ST{i:02d}", "revision": 1} for i in range(1, 32)]
    for key in ("first", "second"):
        repo.enqueue_batch(
            owner=owner(), selections=selections, archive_id=archive, key=key
        )
    assert (
        len(
            repo.enqueue_batch(
                owner=owner(), selections=selections, archive_id=archive, key="first"
            )["runs"]
        )
        == 31
    )
    with pytest.raises(StrategyQuotaExceeded):
        repo.enqueue_batch(
            owner=owner(), selections=selections[:3], archive_id=archive, key="overflow"
        )
    with repo.database.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(strategy_runs)) == 62


def test_custom_connection_creation_rolls_back_with_parent_transaction(repo):
    conditions = {
        "combinator": "AND",
        "conditions": [
            {"factor": "close", "operator": "gt", "value": "3", "unit": "currency"}
        ],
    }
    with pytest.raises(RuntimeError), repo.database.engine.begin() as conn:
        repo.create_custom_in_transaction(
            conn,
            owner=owner(),
            name="AI draft",
            conditions=conditions,
            key="ai",
            kind="ai_generated",
            confirmation={"task_id": "task", "revision": 1},
        )
        raise RuntimeError("parent confirmation failed")
    assert repo.list_strategies(owner=owner())["total"] == 0
    with repo.database.engine.begin() as conn:
        result = repo.create_custom_in_transaction(
            conn,
            owner=owner(),
            name="AI draft",
            conditions=conditions,
            key="ai",
            kind="ai_generated",
            confirmation={"task_id": "task", "revision": 1},
        )
    assert result["kind"] == "ai_generated" and result["enabled"] is False
    assert repo.list_strategies()["total"] == 0


def test_result_payload_is_validated_not_just_security_count(repo):
    from dragon_radar.strategies.engine import evaluate_pool

    enqueue(repo)
    claim = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    result = evaluate_pool("ST05", bundles, run["config"]["parameters"])[0]
    bad = result.model_dump(mode="json")
    bad["score"] = "100"
    with pytest.raises(ValueError):
        repo.complete(claim["run_id"], claim["lease_token"], (bad,))


def test_ingestion_rejects_unbound_role_rule_and_extra_security(repo):
    from dragon_radar.strategies.models import RoleCandidate

    raw = inputs()
    role = RoleCandidate(
        source_id="licensed",
        source_version="v1",
        available_at=NOW,
        publication_id=PUB,
        market_snapshot_id=MARKET,
        topic_snapshot_id=TOPIC,
        role_rule_version="wrong",
        security_id="s1",
        role="emotion",
        eligible=True,
    )
    with pytest.raises(ValueError, match="role"):
        repo.ingest_inputs((changed(raw, roles=(role,)),), key="wrong-role")
    foreign = changed(raw.candles[0], security_id="unarchived")
    with pytest.raises(ValueError, match="security"):
        repo.ingest_inputs(
            (changed(raw, candles=(foreign, *raw.candles[1:])),), key="foreign"
        )


def test_publication_dependency_not_in_asserted_manifest_is_authorized(repo):
    with repo.database.engine.begin() as conn:
        conn.execute(
            insert(repo.test_dependencies).values(
                id=uuid4(),
                source_id="unlicensed",
                publication_id=UUID(PUB),
                archive_type="topic_import_batch",
                archive_id=uuid4(),
                derived_type="topic",
                derived_id=UUID(PUB),
                dependency_sequence=2,
            )
        )
    with pytest.raises(Forbidden):
        repo.ingest_inputs((inputs(),), key="missing-dependency-grant")


def test_withdrawal_blocks_old_archive_even_when_grant_booleans_true(repo):
    submission = enqueue(repo)
    with repo.database.engine.begin() as conn:
        conn.execute(
            insert(repo.test_withdrawals).values(
                id=uuid4(),
                source_id="licensed",
                scope="display",
                action="blocked",
                sequence=1,
                details={},
            )
        )
    with pytest.raises(Forbidden):
        repo.ingest_inputs((inputs(),), key="archive")
    with pytest.raises(NotFound):
        repo.get_results(
            "ST05", run_id=submission["run_id"], publication_id=PUB, owner=owner()
        )


def test_ai_confirmation_same_transaction_and_replay_reauthorization(repo, monkeypatch):
    from dragon_radar.strategies import ai

    service = object()
    seen = []
    conditions = {
        "conditions": [
            {"factor": "close", "operator": "gt", "value": "3", "unit": "currency"}
        ]
    }

    def confirm(svc, conn, token, task_id, **kwargs):
        assert svc is service and conn.in_transaction() and token == "owner"
        assert kwargs == {"reviewed_revision": 2, "human_confirmed": True}
        seen.append(task_id)
        return {
            "name": "Accepted",
            "asset_type": "etf",
            "factor_conditions_json": conditions,
        }

    monkeypatch.setattr(ai, "confirmed_strategy_definition", confirm)
    kwargs = dict(
        owner=owner(),
        ai_service=service,
        task_id="task",
        reviewed_revision=2,
        human_confirmed=True,
        key="confirm",
    )
    result = repo.create_from_ai(**kwargs)
    assert result["kind"] == "ai_generated" and result["enabled"] is False
    assert result["origin"] == {"task_id": "task", "revision": 2}
    assert result["config"]["asset_type"] == "etf"
    assert repo.create_from_ai(**kwargs) == result and len(seen) == 2
    repo.test_state.revoked.add("owner")
    with pytest.raises(Forbidden):
        repo.create_from_ai(**kwargs)
    assert len(seen) == 2


def test_cross_exchange_pool_and_unknown_security_never_reduce_denominator(repo):
    first = changed(inputs(), pool_security_ids=("s1", "s2"))
    second = changed(
        first,
        security_id="s2",
        calendar=changed(first.calendar, exchange="XSHE"),
        security_states=(
            changed(first.security_states[0], security_id="s2", exchange="XSHE"),
        ),
        candles=tuple(changed(b, security_id="s2") for b in first.candles),
    )
    repo.seed_builtins()
    archive = repo.ingest_inputs((first, second), key="cross-exchange")
    repo.enqueue("ST05", owner=owner(), revision=1, archive_id=archive, key="run")
    claim = repo.claim(worker_id="test")
    _, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    assert len(bundles) == 2
    assert bundles[0].grants == bundles[1].grants
    repo.fail(claim["run_id"], claim["lease_token"], "evaluation_failed")
    unknown = changed(second, security_states=())
    archive = repo.ingest_inputs((first, unknown), key="unknown")
    repo.enqueue(
        "ST05", owner=owner(), revision=1, archive_id=archive, key="unknown-run"
    )
    claim = repo.claim(worker_id="test")
    run, bundles = repo.load_claim(claim["run_id"], claim["lease_token"])
    assert run["expected_count"] == len(bundles) == 2


def scoped_inputs(*, period="day", asset_type="stock"):
    raw = inputs()
    candles = raw.candles
    calendar = raw.calendar
    if period == "minute":
        ends = tuple(
            NOW - timedelta(minutes=len(candles) - i - 1) for i in range(len(candles))
        )
        calendar = changed(calendar, timeframe="minute", end_times=ends)
        candles = tuple(
            changed(
                b,
                timeframe="minute",
                batch_id="minute-batch",
                end_at=end,
                available_at=end,
                trade_date=calendar.trade_date,
            )
            for b, end in zip(candles, ends, strict=True)
        )
    return changed(
        raw,
        calendar=calendar,
        candles=tuple(
            changed(
                b,
                price_unit="currency_per_fund_unit"
                if asset_type == "etf"
                else "currency_per_share",
                volume_unit="fund_unit" if asset_type == "etf" else "share",
            )
            for b in candles
        ),
        security_states=tuple(
            changed(s, security_type=asset_type) for s in raw.security_states
        ),
    )


@pytest.mark.parametrize("strategy_id", ["ST26", "ST30"])
@pytest.mark.parametrize(
    "directory", ["incomplete", "ambiguous", "wrong-pool", "known"]
)
def test_scope_only_excludes_trusted_complete_non_target_members(
    repo, directory, strategy_id
):
    from decimal import Decimal

    from test_strategy_engine import flow, hit_fixture, valuation

    from dragon_radar.strategies.worker import evaluate_run

    bundles = []
    for sid in ("s1", "s2", "s3"):
        raw = scoped_inputs(asset_type="etf" if sid == "s2" else "stock")
        if strategy_id == "ST26":
            raw = changed(
                raw,
                candles=tuple(
                    changed(
                        b,
                        price_unit=raw.candles[0].price_unit,
                        volume_unit=raw.candles[0].volume_unit,
                    )
                    for b in hit_fixture("ST26").candles
                ),
            )
        states = tuple(changed(s, security_id=sid) for s in raw.security_states)
        datasets = raw.datasets
        if sid == "s2":
            if directory == "incomplete":
                datasets = tuple(
                    changed(m, complete=False) if m.kind == "security" else m
                    for m in datasets
                )
            elif directory == "ambiguous":
                states = (*states, changed(states[0], security_type="stock"))
            elif directory == "wrong-pool":
                states = (changed(states[0], pool_version="other-pool"),)
        bundles.append(
            changed(
                raw,
                security_id=sid,
                pool_security_ids=("s1", "s2", "s3"),
                security_states=states,
                datasets=datasets,
                candles=tuple(changed(b, security_id=sid) for b in raw.candles),
                valuations=(valuation(security_id=sid),),
                flows=(flow(security_id=sid),),
            )
        )
    repo.seed_builtins()
    archive = repo.ingest_inputs(bundles, key="directory")
    submission = repo.enqueue(
        strategy_id, owner=owner(), revision=1, archive_id=archive, key="directory-run"
    )
    claim = repo.claim(worker_id="test")
    run, selected = repo.load_claim(submission["run_id"], claim["lease_token"])
    expected = ["s1", "s3"] if directory == "known" else ["s1", "s2", "s3"]
    assert [b.security_id for b in selected] == expected
    assert run["expected_count"] == len(expected)
    assert all(b.pool_security_ids == tuple(expected) for b in selected)
    results = evaluate_run(run, selected)
    if directory == "known":
        assert all(r["status"] == "hit" and Decimal(r["score"]) == 50 for r in results)
    else:
        assert all(r["score"] is None for r in results)
        assert all(r["status"] == "input_unavailable" for r in results)
    assert repo.complete(submission["run_id"], claim["lease_token"], results)
    archived = repo.get_results(
        strategy_id, run_id=submission["run_id"], publication_id=PUB, owner=owner()
    )
    assert archived["coverage"] == {
        "expected": len(expected),
        "hit": 2 if directory == "known" else 0,
        "miss": 0,
        "input_unavailable": 0 if directory == "known" else 3,
        "not_applicable": 0,
    }


def test_pg_claim_race_and_immutable_triggers(database_url):
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from dragon_radar.strategies.tables import POSTGRES_DDL, strategy_definitions

    engine = create_engine(database_url)
    repo = make_repo(engine)
    with engine.begin() as conn:
        for ddl in POSTGRES_DDL:
            conn.execute(text(ddl))
    submitted = enqueue(repo)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda name: repo.claim(worker_id=name), ("a", "b")))
    assert sum(c is not None for c in claims) == 1
    assert next(c for c in claims if c)["run_id"] == submitted["run_id"]
    with pytest.raises(DBAPIError), engine.begin() as conn:
        conn.execute(update(strategy_definitions).values(name="mutated"))
    from dragon_radar.strategies.tables import TABLES

    for table in TABLES:
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {table.name} CASCADE"))
    engine.dispose()


@pytest.mark.parametrize(
    "case",
    [
        "test_revision_and_command_conflicts",
        "test_custom_owner_isolation_before_list_count",
        "test_archive_never_trusts_asserted_grants",
        "test_enqueue_is_idempotent_freezes_config_and_is_private",
        "test_batch_has_frozen_membership_and_atomic_validation",
        "test_worker_materializes_complete_pool_with_real_engine",
        "test_expired_lease_is_reclaimed_and_stale_worker_fenced",
        "test_source_revocation_at_worker_and_completion",
        "test_completion_checks_authorization_and_no_partial_rows",
        "test_timeout_prevents_late_result_publication",
        "test_custom_conditions_execute_without_builtin_id_coercion",
        "test_custom_connection_creation_rolls_back_with_parent_transaction",
        "test_result_payload_is_validated_not_just_security_count",
        "test_publication_dependency_not_in_asserted_manifest_is_authorized",
        "test_withdrawal_blocks_old_archive_even_when_grant_booleans_true",
        "test_cross_exchange_pool_and_unknown_security_never_reduce_denominator",
        "test_materialized_display_filter_counts_and_list_metrics",
        "test_lease_expiring_during_result_insert_rolls_back",
        "test_license_expiring_during_final_insert_rolls_back",
        "test_three_expired_claims_end_without_partial_results",
        "test_queue_quota_is_atomic_and_replays_do_not_consume_capacity",
    ],
)
def test_pg_contracts(database_url, case):
    import test_strategy_worker
    from sqlalchemy import text

    from dragon_radar.strategies.tables import POSTGRES_DDL

    engine = create_engine(database_url)
    repo = make_repo(engine)
    with engine.begin() as conn:
        for ddl in POSTGRES_DDL:
            conn.execute(text(ddl))
    try:
        target = globals().get(case) or getattr(test_strategy_worker, case)
        target(repo)
    finally:
        engine.dispose()


def test_pg_competing_revision_edits_and_idempotent_commands(database_url):
    from concurrent.futures import ThreadPoolExecutor

    engine = create_engine(database_url)
    repo = make_repo(engine)
    archive = seed(repo)

    def edit(key):
        try:
            return repo.update_config(
                "ST05",
                owner=owner(),
                expected_revision=1,
                config={"enabled": True, "parameters": {}},
                key=key,
            )["revision"]
        except Conflict:
            return "conflict"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert set(pool.map(edit, ("first", "second"))) == {2, "conflict"}
            submissions = list(
                pool.map(
                    lambda _: repo.enqueue(
                        "ST05",
                        owner=owner(),
                        revision=2,
                        archive_id=archive,
                        key="same",
                    ),
                    range(2),
                )
            )
        assert submissions[0]["run_id"] == submissions[1]["run_id"]
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "case,kwargs",
    [
        *[
            (
                "test_scope_only_excludes_trusted_complete_non_target_members",
                {"directory": directory, "strategy_id": strategy_id},
            )
            for directory in ("incomplete", "ambiguous", "wrong-pool", "known")
            for strategy_id in ("ST26", "ST30")
        ],
        *[
            (
                "test_snapshot_selects_matching_scope_not_latest_archive",
                {"period": period, "asset_type": asset_type},
            )
            for period in ("day", "minute")
            for asset_type in ("stock", "etf")
        ],
        ("test_mixed_snapshot_batch_freezes_each_scope_and_replay_archive", {}),
        ("test_snapshot_batch_missing_scope_is_atomic", {}),
        *[
            (
                "test_snapshot_replay_reauthorizes_original_archive_after_relicensing",
                {"batch": batch},
            )
            for batch in (False, True)
        ],
        ("test_snapshot_matches_date_before_archive_recency", {}),
    ],
)
def test_pg_scope_event_regressions(database_url, case, kwargs):
    import test_strategy_service
    from sqlalchemy import text

    from dragon_radar.strategies.tables import POSTGRES_DDL

    engine = create_engine(database_url)
    repo = make_repo(engine)
    try:
        with engine.begin() as conn:
            for ddl in POSTGRES_DDL:
                conn.execute(text(ddl))
        target = globals().get(case) or getattr(test_strategy_service, case)
        target(repo, **kwargs)
    finally:
        engine.dispose()
