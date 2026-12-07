"""Durable source schedules and token-fenced collection, without import side effects."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Protocol
from uuid import uuid4

from pydantic import model_validator
from sqlalchemy import insert, or_, select, update

from dragon_radar.domain.models import FrozenModel, Identifier, UTCDateTime
from dragon_radar.monitoring.models import Kind, MonitoringBatch
from dragon_radar.monitoring.repository import _kind, stored_utc, utc
from dragon_radar.monitoring.tables import monitoring_schedules as schedules
from dragon_radar.storage.repository import Conflict, Forbidden, _identifier

INTERVALS = {"flash": 30, "overseas": 300, "events": 60, "popularity": 300}
LEASE_SECONDS = 20
MAX_BACKOFF_SECONDS = 3600


class LicensedAdapter(Protocol):
    def fetch(
        self,
        *,
        source_id: str,
        kind: Kind,
        cutoff: datetime,
        deadline: datetime,
    ) -> MonitoringBatch:
        """Honor deadline; cutoff is an upper horizon, not a fabricated receipt time."""
        ...


class Lease(FrozenModel):
    source_id: Identifier
    kind: Kind
    token: Identifier
    worker_id: Identifier
    deadline: UTCDateTime


class TradingSchedule(FrozenModel):
    """Explicit calendar windows; no weekday, holiday or lunch-break inference."""

    windows: tuple[tuple[UTCDateTime, UTCDateTime], ...]

    @model_validator(mode="after")
    def ordered(self):
        if any(start >= end for start, end in self.windows):
            raise ValueError("Invalid trading window")
        if any(
            self.windows[index - 1][1] > start
            for index, (start, _) in enumerate(self.windows)
            if index
        ):
            raise ValueError("Trading windows must be sorted and nonoverlapping")
        return self

    def next_scan(self, now):
        now = utc(now)
        for start, end in self.windows:
            if now < end:
                return max(start, now)
        return None


class MonitoringScheduler:
    def __init__(self, repository):
        self.repository = repository

    def configure(self, *, source_id, kind, enabled=True):
        _identifier(source_id)
        kind = _kind.validate_python(kind)
        if type(enabled) is not bool:
            raise ValueError("Enabled must be a boolean")
        repo = self.repository
        with repo.database.engine.begin() as connection:
            repo.authorize(connection, source_id, storage=True)
            repo.market._lock(connection, f"monitoring-schedule:{source_id}:{kind}")
            where = (schedules.c.source_id == source_id, schedules.c.kind == kind)
            existing = connection.execute(select(schedules).where(*where)).first()
            if existing:
                connection.execute(
                    update(schedules).where(*where).values(enabled=enabled)
                )
            else:
                connection.execute(
                    insert(schedules).values(
                        source_id=source_id,
                        kind=kind,
                        enabled=enabled,
                        next_due=repo.now(),
                        interval_seconds=INTERVALS[kind],
                        failures=0,
                    )
                )

    def claim(self, worker_id) -> Lease | None:
        _identifier(worker_id)
        repo = self.repository
        now = repo.now()
        with repo.database.engine.begin() as connection:
            due = (
                schedules.c.enabled.is_(True),
                schedules.c.next_due <= now,
                or_(schedules.c.lease_until.is_(None), schedules.c.lease_until <= now),
            )
            row = (
                connection.execute(
                    select(schedules)
                    .where(*due)
                    .order_by(
                        schedules.c.next_due, schedules.c.source_id, schedules.c.kind
                    )
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            token = str(uuid4())
            deadline = now + timedelta(seconds=LEASE_SECONDS)
            updated = connection.execute(
                update(schedules)
                .where(
                    schedules.c.source_id == row["source_id"],
                    schedules.c.kind == row["kind"],
                    *due,
                )
                .values(lease_token=token, lease_until=deadline, worker_id=worker_id)
            )
            if updated.rowcount != 1:
                return None
            return Lease(
                source_id=row["source_id"],
                kind=row["kind"],
                token=token,
                worker_id=worker_id,
                deadline=deadline,
            )

    def _locked(self, connection, lease, *, allow_expired=False):
        row = (
            connection.execute(
                select(schedules)
                .where(
                    schedules.c.source_id == lease.source_id,
                    schedules.c.kind == lease.kind,
                )
                .with_for_update()
            )
            .mappings()
            .one()
        )
        if (
            not row["enabled"]
            or row["lease_token"] != lease.token
            or row["worker_id"] != lease.worker_id
            or row["lease_until"] is None
            or (
                not allow_expired
                and stored_utc(row["lease_until"]) <= self.repository.now()
            )
        ):
            raise Conflict("Monitoring lease lost or expired")
        return row

    @staticmethod
    def _release(connection, lease, **values):
        connection.execute(
            update(schedules)
            .where(
                schedules.c.source_id == lease.source_id,
                schedules.c.kind == lease.kind,
                schedules.c.lease_token == lease.token,
            )
            .values(lease_token=None, lease_until=None, worker_id=None, **values)
        )

    def complete(self, lease: Lease, batch: MonitoringBatch):
        repo = self.repository
        batch = MonitoringBatch.model_validate(batch.model_dump())
        if (batch.source_id, batch.kind) != (lease.source_id, lease.kind):
            raise ValueError("Adapter returned another source or kind")
        with repo.database.engine.begin() as connection:
            # Source first, matching ingest/configure lock ordering.
            repo.authorize(connection, lease.source_id, (batch.grant,), storage=True)
            row = self._locked(connection, lease)
            archive_id = repo._ingest(connection, batch, key=f"lease:{lease.token}")
            self._locked(connection, lease)
            self._release(
                connection,
                lease,
                failures=0,
                last_error=None,
                next_due=repo.now() + timedelta(seconds=row["interval_seconds"]),
            )
            return archive_id

    def fail(self, lease, reason):
        allowed = {
            "adapter_unavailable",
            "adapter_failed",
            "source_forbidden",
            "trading_calendar_unavailable",
        }
        if reason not in allowed:
            raise ValueError("Unrecognized monitoring failure reason")
        repo = self.repository
        with repo.database.engine.begin() as connection:
            # Expiry forbids publishing, but the unreplaced token can record failure.
            row = self._locked(connection, lease, allow_expired=True)
            failures = min(row["failures"] + 1, 10)
            seconds = min(
                MAX_BACKOFF_SECONDS,
                row["interval_seconds"] * 2 ** min(failures - 1, 7),
            )
            due = repo.now() + timedelta(seconds=seconds)
            self._release(
                connection,
                lease,
                failures=failures,
                last_error=reason,
                next_due=due,
            )
            return due

    def defer(self, lease, until):
        until = utc(until)
        if until <= self.repository.now():
            raise ValueError("Deferred schedule must be in the future")
        with self.repository.database.engine.begin() as connection:
            self._locked(connection, lease)
            self._release(connection, lease, next_due=until, last_error=None)


class MonitoringWorker:
    def __init__(
        self,
        repository,
        adapters: Mapping[tuple[str, str], LicensedAdapter],
        *,
        worker_id,
        trading_schedule: TradingSchedule | None = None,
    ):
        _identifier(worker_id)
        self.repository = repository
        self.scheduler = MonitoringScheduler(repository)
        self.adapters = dict(adapters)
        self.worker_id = worker_id
        self.trading_schedule = trading_schedule

    def _fail(self, lease, reason):
        try:
            self.scheduler.fail(lease, reason)
        except Conflict:
            return "lease_lost"
        return reason

    def run_once(self):
        lease = self.scheduler.claim(self.worker_id)
        if lease is None:
            return None
        adapter = self.adapters.get((lease.source_id, lease.kind))
        if adapter is None:
            return self._fail(lease, "adapter_unavailable")
        if lease.kind == "events":
            next_scan = (
                self.trading_schedule.next_scan(self.repository.now())
                if self.trading_schedule
                else None
            )
            if next_scan is None:
                return self._fail(lease, "trading_calendar_unavailable")
            if next_scan > self.repository.now():
                self.scheduler.defer(lease, next_scan)
                return "outside_trading_session"
        try:
            with self.repository.database.engine.begin() as connection:
                self.repository.authorize(connection, lease.source_id, storage=True)
            batch = adapter.fetch(
                source_id=lease.source_id,
                kind=lease.kind,
                cutoff=lease.deadline,
                deadline=lease.deadline,
            )
            self.scheduler.complete(lease, batch)
        except Forbidden:
            return self._fail(lease, "source_forbidden")
        except Conflict:
            return self._fail(lease, "adapter_failed")
        except Exception:
            return self._fail(lease, "adapter_failed")
        return "succeeded"
