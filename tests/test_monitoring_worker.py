from datetime import timedelta

import pytest
from sqlalchemy import select
from test_monitoring_models import batch, grant
from test_monitoring_repository import read
from test_monitoring_repository import repo as repo

from dragon_radar.storage.repository import Conflict, Forbidden


def scheduler(repo):
    from dragon_radar.monitoring.worker import MonitoringScheduler

    return MonitoringScheduler(repo)


def test_intervals_lease_and_no_duplicate_claim(repo):
    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    lease = schedule.claim("worker-1")
    assert lease is not None
    assert schedule.claim("worker-2") is None
    schedule.complete(lease, batch(published=True))
    assert schedule.claim("worker-2") is None
    repo.test_state.now += timedelta(seconds=29)
    assert schedule.claim("worker-2") is None
    repo.test_state.now += timedelta(seconds=1)
    assert schedule.claim("worker-2") is not None


def test_overseas_interval_and_configuration_idempotency(repo):
    from dragon_radar.monitoring.tables import monitoring_schedules

    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="overseas")
    schedule.configure(source_id="licensed", kind="overseas")
    with repo.database.engine.connect() as connection:
        rows = connection.execute(select(monitoring_schedules)).mappings().all()
    assert len(rows) == 1
    assert rows[0]["interval_seconds"] == 300


def test_expired_lease_cannot_publish_or_release_replacement(repo):
    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    stale = schedule.claim("worker-1")
    repo.test_state.now += timedelta(seconds=21)
    replacement = schedule.claim("worker-2")
    assert replacement.token != stale.token
    with pytest.raises(Conflict):
        schedule.complete(stale, batch(published=True))
    with pytest.raises(Conflict):
        schedule.fail(stale, "adapter_failed")
    assert read(repo, publisher="cls")["data"] is None
    schedule.complete(replacement, batch(published=True))


def test_failure_backoff_is_bounded_and_configuration_does_not_reset(repo):
    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    delays = []
    for _ in range(15):
        lease = schedule.claim("worker")
        due = schedule.fail(lease, "adapter_unavailable")
        delays.append((due - repo.test_state.now).total_seconds())
        schedule.configure(source_id="licensed", kind="flash")
        assert schedule.claim("worker") is None
        repo.test_state.now = due
    assert delays[:3] == [30, 60, 120]
    assert max(delays) <= 3600


@pytest.mark.parametrize("elapsed", [20, 21])
def test_expired_attempt_records_backoff_once_without_publishing(repo, elapsed):
    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    for failures in range(1, 4):
        lease = schedule.claim("worker")
        repo.test_state.now += timedelta(seconds=elapsed)
        with pytest.raises(Conflict, match="lease lost or expired"):
            schedule.complete(lease, batch(published=True))
        with pytest.raises(Conflict, match="lease lost or expired"):
            schedule.defer(lease, repo.test_state.now + timedelta(minutes=1))
        due = schedule.fail(lease, "adapter_failed")
        assert due == repo.test_state.now + timedelta(seconds=30 * 2 ** (failures - 1))
        with pytest.raises(Conflict, match="lease lost or expired"):
            schedule.fail(lease, "adapter_failed")
        assert schedule.claim("next-worker") is None
        assert read(repo, publisher="cls")["data"] is None
        repo.test_state.now = due
    assert schedule.claim("next-worker") is not None


@pytest.mark.parametrize("late_result", ["batch", "exception"])
def test_worker_timeout_persists_backoff(repo, late_result):
    from dragon_radar.monitoring.repository import stored_utc
    from dragon_radar.monitoring.tables import monitoring_schedules
    from dragon_radar.monitoring.worker import MonitoringWorker

    scheduler(repo).configure(source_id="licensed", kind="flash")

    class Adapter:
        def fetch(self, **kwargs):
            repo.test_state.now = kwargs["deadline"]
            if late_result == "exception":
                raise TimeoutError("Adapter deadline")
            return batch(published=True)

    worker = MonitoringWorker(
        repo, {("licensed", "flash"): Adapter()}, worker_id="worker"
    )
    assert worker.run_once() == "adapter_failed"
    assert worker.run_once() is None
    assert read(repo, publisher="cls")["data"] is None
    with repo.database.engine.connect() as connection:
        row = connection.execute(select(monitoring_schedules)).mappings().one()
    assert row["failures"] == 1
    assert row["last_error"] == "adapter_failed"
    assert stored_utc(row["next_due"]) == repo.test_state.now + timedelta(seconds=30)
    assert row["lease_token"] is row["lease_until"] is row["worker_id"] is None


@pytest.mark.parametrize("replacement_finished", [False, True])
def test_expired_failure_never_changes_replacement_state(repo, replacement_finished):
    from dragon_radar.monitoring.tables import monitoring_schedules

    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    stale = schedule.claim("worker")
    repo.test_state.now += timedelta(seconds=20)
    # Even reuse of the worker ID must not defeat token fencing.
    replacement = schedule.claim("worker")
    if replacement_finished:
        schedule.complete(replacement, batch(published=True))
    with repo.database.engine.connect() as connection:
        before = connection.execute(select(monitoring_schedules)).mappings().one()
    with pytest.raises(Conflict, match="lease lost or expired"):
        schedule.fail(stale, "adapter_failed")
    with repo.database.engine.connect() as connection:
        assert (
            connection.execute(select(monitoring_schedules)).mappings().one() == before
        )


def test_revocation_between_fetch_and_publish(repo):
    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    lease = schedule.claim("worker")
    repo.test_state.grant = grant(approved=False)
    with pytest.raises(Forbidden):
        schedule.complete(lease, batch(published=True))
    repo.test_state.grant = grant()
    assert read(repo, publisher="cls")["data"] is None


def test_worker_adapter_injection_and_missing_adapter_fail_closed(repo):
    from dragon_radar.monitoring.worker import MonitoringWorker

    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="flash")
    worker = MonitoringWorker(repo, {}, worker_id="w")
    assert worker.run_once() == "adapter_unavailable"
    repo.test_state.now += timedelta(seconds=30)

    class Adapter:
        calls = 0

        def fetch(self, *, source_id, kind, cutoff, deadline):
            self.calls += 1
            assert source_id == "licensed"
            assert kind == "flash"
            assert deadline > repo.test_state.now
            return batch(published=True)

    adapter = Adapter()
    worker = MonitoringWorker(repo, {("licensed", "flash"): adapter}, worker_id="w")
    assert worker.run_once() == "succeeded"
    assert worker.run_once() is None
    assert adapter.calls == 1


def test_trading_schedule_breaks_holidays_and_missing_calendar(repo):
    from dragon_radar.monitoring.worker import MonitoringWorker, TradingSchedule

    schedule = scheduler(repo)
    schedule.configure(source_id="licensed", kind="events")

    class Adapter:
        def fetch(self, **kw):
            pytest.fail("Closed session must not call adapter")

    adapters = {("licensed", "events"): Adapter()}
    worker = MonitoringWorker(repo, adapters, worker_id="w")
    assert worker.run_once() == "trading_calendar_unavailable"
    repo.test_state.now += timedelta(seconds=60)
    opening = repo.test_state.now + timedelta(hours=2)
    calendar = TradingSchedule(windows=((opening, opening + timedelta(hours=1)),))
    worker = MonitoringWorker(
        repo,
        adapters,
        worker_id="w",
        trading_schedule=calendar,
    )
    assert worker.run_once() == "outside_trading_session"
    assert worker.run_once() is None


def test_wrong_adapter_source_does_not_archive(repo):
    from dragon_radar.monitoring.worker import MonitoringWorker

    scheduler(repo).configure(source_id="licensed", kind="flash")

    class Adapter:
        def fetch(self, **kw):
            return batch(source_id="wrong", grant=grant(source_id="wrong"))

    worker = MonitoringWorker(
        repo,
        {("licensed", "flash"): Adapter()},
        worker_id="w",
    )
    assert worker.run_once() == "adapter_failed"
    assert read(repo, publisher="cls")["data"] is None
