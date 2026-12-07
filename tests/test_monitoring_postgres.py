"""Real PG tests use the existing per-test disposable-schema fixture."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
import test_monitoring_repository as archive_cases
import test_monitoring_worker as worker_cases
from sqlalchemy import func, select
from test_monitoring_models import NOW, batch, event, flash, grant

from dragon_radar.monitoring.repository import MonitoringRepository
from dragon_radar.monitoring.tables import (
    metadata,
    monitoring_batches,
    monitoring_records,
    monitoring_schedules,
)
from dragon_radar.monitoring.worker import MonitoringScheduler
from dragon_radar.storage.database import Database
from dragon_radar.storage.models import source_grants
from dragon_radar.storage.repository import Conflict, Forbidden, Repository


@pytest.fixture
def pg_repo(database_url):
    database = Database(database_url)
    source_grants.create(database.engine)
    metadata.create_all(database.engine)
    state = SimpleNamespace(now=NOW)
    market = Repository(database, clock=lambda: state.now)
    market.register_source(grant())
    repository = MonitoringRepository(
        database,
        market,
        clock=lambda: state.now,
    )
    repository.test_state = state
    try:
        yield repository
    finally:
        database.close()


def test_pg_create_precision_and_revocation(pg_repo):
    pg_repo.ingest(
        batch(
            (event(value="12345678901234567890.123456789012345678"),),
            kind="events",
            published=True,
        ),
        key="one",
    )
    with pg_repo.database.engine.connect() as connection:
        value = connection.scalar(select(monitoring_records.c.numeric_value))
    assert str(value) == "12345678901234567890.123456789012345678"
    pg_repo.market.revoke_source("licensed")
    with pytest.raises(Forbidden):
        pg_repo.read_archive(kind="events", source_id="licensed", as_of=NOW)


def test_pg_concurrent_idempotency_is_single_archive(pg_repo):
    barrier = Barrier(2)

    def ingest():
        barrier.wait(timeout=5)
        return pg_repo.ingest(batch(published=True), key="concurrent")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ingest(), range(2)))
    assert results[0] == results[1]
    with pg_repo.database.engine.connect() as connection:
        assert (
            connection.scalar(select(func.count()).select_from(monitoring_batches)) == 1
        )
        assert (
            connection.scalar(select(func.count()).select_from(monitoring_records)) == 1
        )


def test_pg_competing_workers_claim_one_schedule(pg_repo):
    schedule = MonitoringScheduler(pg_repo)
    schedule.configure(source_id="licensed", kind="flash")
    barrier = Barrier(2)

    def claim(worker):
        barrier.wait(timeout=5)
        return schedule.claim(worker)

    with ThreadPoolExecutor(max_workers=2) as pool:
        leases = list(pool.map(claim, ("worker-1", "worker-2")))
    claimed = [lease for lease in leases if lease is not None]
    assert len(claimed) == 1
    schedule.complete(claimed[0], batch(published=True))
    assert schedule.claim("worker-3") is None


def test_pg_failed_revision_transaction_leaves_no_partial_archive(pg_repo):
    pg_repo.ingest(batch(published=True), key="one")
    with pytest.raises(Conflict):
        pg_repo.ingest(
            batch((flash(title="Conflict"),), batch_id="bad", published=True),
            key="bad",
        )
    with pg_repo.database.engine.connect() as connection:
        assert (
            connection.scalar(select(func.count()).select_from(monitoring_batches)) == 1
        )
    pg_repo.test_state.now += timedelta(seconds=21)
    assert (
        pg_repo.read_archive(
            kind="flash",
            source_id="licensed",
            as_of=pg_repo.test_state.now,
            publisher="cls",
        )["data"]["items"][0]["title"]
        == "Licensed headline"
    )


@pytest.mark.parametrize(
    "scenario",
    [
        archive_cases.test_missing_archive_and_idempotency,
        archive_cases.test_future_cutoff_and_ingestion_watermark,
        archive_cases.test_revisions_and_pinned_pagination,
        archive_cases.test_event_stats_use_full_denominator_and_identical_filters,
        archive_cases.test_revision_clock_cannot_move_backwards,
        archive_cases.test_private_unpublished_and_public_streams_are_isolated,
        archive_cases.test_equal_cutoff_archives_have_monotonic_order,
        archive_cases.test_flash_timeline_is_bounded_to_24h_with_history_preserved,
        archive_cases.test_event_revision_moves_counters_and_filters_together,
        archive_cases.test_popularity_snapshot_does_not_merge_previous_ranks,
        archive_cases.test_overseas_closed_markets_are_archived_without_outage_flag,
        worker_cases.test_expired_lease_cannot_publish_or_release_replacement,
        worker_cases.test_failure_backoff_is_bounded_and_configuration_does_not_reset,
    ],
)
def test_pg_archive_and_worker_contracts(pg_repo, scenario):
    scenario(pg_repo)


@pytest.mark.parametrize("replay_key", ["carried", "new-key"])
@pytest.mark.parametrize("dependency", ["content_license", "embedded_grant"])
def test_pg_replay_rechecks_carried_dependencies(pg_repo, replay_key, dependency):
    archive_cases.test_replay_rechecks_carried_archive_dependencies(
        pg_repo, replay_key, dependency
    )


@pytest.mark.parametrize("replay_key", ["carried", "new-key"])
def test_pg_replay_checks_pinned_dependencies(pg_repo, replay_key):
    archive_cases.test_replay_authorizes_pinned_dependencies_not_latest_records(
        pg_repo, replay_key
    )


@pytest.mark.parametrize("elapsed", [20, 21])
def test_pg_expired_attempt_backoff(pg_repo, elapsed):
    worker_cases.test_expired_attempt_records_backoff_once_without_publishing(
        pg_repo, elapsed
    )


@pytest.mark.parametrize("late_result", ["batch", "exception"])
def test_pg_worker_timeout_backoff(pg_repo, late_result):
    worker_cases.test_worker_timeout_persists_backoff(pg_repo, late_result)


@pytest.mark.parametrize("replacement_finished", [False, True])
def test_pg_expired_failure_fenced_by_replacement(pg_repo, replacement_finished):
    worker_cases.test_expired_failure_never_changes_replacement_state(
        pg_repo, replacement_finished
    )


def test_pg_expired_failure_racing_replacement_preserves_winner(pg_repo):
    schedule = MonitoringScheduler(pg_repo)
    schedule.configure(source_id="licensed", kind="flash")
    stale = schedule.claim("worker")
    pg_repo.test_state.now += timedelta(seconds=20)
    barrier = Barrier(2)

    def fail():
        barrier.wait(timeout=5)
        try:
            return schedule.fail(stale, "adapter_failed")
        except Conflict:
            return None

    def claim():
        barrier.wait(timeout=5)
        return schedule.claim("replacement")

    with ThreadPoolExecutor(max_workers=2) as pool:
        failure = pool.submit(fail)
        replacement = pool.submit(claim)
        due, lease = failure.result(timeout=10), replacement.result(timeout=10)
    with pg_repo.database.engine.connect() as connection:
        row = connection.execute(select(monitoring_schedules)).mappings().one()
    if due is not None:
        assert lease is None
        assert row["failures"] == 1
        assert row["next_due"] == due
        assert row["lease_token"] is None
        assert schedule.claim("next-worker") is None
    else:
        assert lease is not None
        assert row["failures"] == 0
        assert row["lease_token"] == lease.token
        schedule.complete(lease, batch(published=True))


def test_pg_conflicting_concurrent_payloads_do_not_partial_publish(pg_repo):
    barrier = Barrier(2)

    def ingest(title):
        barrier.wait(timeout=5)
        try:
            pg_repo.ingest(
                batch((flash(title=title),), published=True),
                key="same",
            )
            return "accepted"
        except Conflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(ingest, ("A", "B")))
    assert sorted(outcomes) == ["accepted", "conflict"]
    with pg_repo.database.engine.connect() as connection:
        assert (
            connection.scalar(select(func.count()).select_from(monitoring_batches)) == 1
        )
