"""Transactional immutable archives, current grants and pure archived reads."""

from datetime import UTC, datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import and_, func, insert, or_, select, tuple_
from sqlalchemy.exc import IntegrityError

from dragon_radar.domain.models import SourceGrant, UTCDateTime
from dragon_radar.domain.quality import grant_allows_display, grant_allows_storage
from dragon_radar.monitoring.materialize import (
    EMPTY_STATS,
    digest,
    filter_key,
    materialize_views,
)
from dragon_radar.monitoring.models import EventFilters, Kind, MonitoringBatch
from dragon_radar.monitoring.tables import (
    monitoring_batches as batches,
)
from dragon_radar.monitoring.tables import (
    monitoring_commands as commands,
)
from dragon_radar.monitoring.tables import (
    monitoring_records as records,
)
from dragon_radar.monitoring.tables import (
    monitoring_views as views,
)
from dragon_radar.owner.security import OwnerContext
from dragon_radar.storage.repository import Conflict, Forbidden, Repository, _identifier

_time = TypeAdapter(UTCDateTime)
_kind = TypeAdapter(Kind)


def utc(value):
    return _time.validate_python(value)


def stored_utc(value):
    # SQLite unit tests return naive values; PostgreSQL returns aware timestamps.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def stream_identity(batch):
    return digest(
        [
            batch.source_id,
            batch.kind,
            batch.ranking_id,
            batch.owner_id,
            batch.published,
        ]
    )


def record_identity(row):
    return digest([getattr(row, "publisher", None), row.record_id])


class MonitoringRepository:
    def __init__(
        self,
        database,
        market_repository=None,
        *,
        clock=None,
        require_public_sharing=True,
        owner_repository=None,
        content_authorizer=None,
    ):
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.market = market_repository or Repository(database, clock=self.clock)
        self.require_public_sharing = require_public_sharing
        self.owners = owner_repository
        self.content_authorizer = content_authorizer

    def now(self):
        return utc(self.clock())

    def authorize(
        self, connection, source_id, embedded=(), *, storage=False, public=False
    ):
        current = self.market._source(connection, source_id)
        check = grant_allows_storage if storage else grant_allows_display
        for grant in (current, *embedded):
            grant = SourceGrant.model_validate(
                grant.model_dump() if isinstance(grant, SourceGrant) else grant
            )
            if not check(grant, source_id=source_id, now=self.now()):
                raise Forbidden("Monitoring source permission unavailable")
            if public and not grant.sharing:
                raise Forbidden("Monitoring source sharing unavailable")
        return current

    def authorize_content(self, connection, source_id, rows, *, storage, public=False):
        for row in rows:
            if row.get("record_type") != "flash" or row.get("content") is None:
                continue
            if (
                self.content_authorizer is None
                or self.content_authorizer(
                    connection,
                    source_id=source_id,
                    publisher=row["publisher"],
                    reference=row["content_license"],
                    now=self.now(),
                    storage=storage,
                    public=public,
                )
                is not True
            ):
                raise Forbidden("Original news content license unavailable")

    def ingest(self, batch: MonitoringBatch, *, key: str) -> str:
        batch = MonitoringBatch.model_validate(batch.model_dump())
        _identifier(key)
        try:
            with self.database.engine.begin() as connection:
                return self._ingest(connection, batch, key=key)
        except IntegrityError as exc:
            raise Conflict("Monitoring archive identity conflict") from exc

    def _ingest(self, connection, batch, *, key):
        now = self.now()
        if batch.cutoff > now:
            raise ValueError("Future cutoff is not ingestible")
        self.authorize(connection, batch.source_id, (batch.grant,), storage=True)
        self.market._lock(connection, f"monitoring:{batch.source_id}:{batch.kind}")
        payload = batch.model_dump(mode="json")
        self.authorize_content(
            connection,
            batch.source_id,
            payload["records"],
            storage=True,
        )
        payload_hash = digest(payload)
        command_where = (
            commands.c.source_id == batch.source_id,
            commands.c.kind == batch.kind,
            commands.c.idempotency_key == key,
        )
        command = (
            connection.execute(select(commands).where(*command_where))
            .mappings()
            .first()
        )
        if command:
            if command["payload_hash"] != payload_hash:
                raise Conflict("Idempotency key belongs to another payload")
            self._authorize_archive(connection, batch.source_id, command["archive_id"])
            return command["archive_id"]
        stream = stream_identity(batch)
        archive_id = digest([stream, batch.batch_id])
        existing = (
            connection.execute(
                select(batches).where(batches.c.archive_id == archive_id)
            )
            .mappings()
            .first()
        )
        if existing and existing["payload_hash"] != payload_hash:
            raise Conflict("Batch identity belongs to another payload")
        if existing:
            self._authorize_archive(connection, batch.source_id, archive_id)
        else:
            revision = (
                connection.scalar(
                    select(func.coalesce(func.max(batches.c.stream_revision), 0)).where(
                        batches.c.stream_key == stream
                    )
                )
                + 1
            )
            connection.execute(
                insert(batches).values(
                    archive_id=archive_id,
                    stream_key=stream,
                    batch_id=batch.batch_id,
                    stream_revision=revision,
                    source_id=batch.source_id,
                    kind=batch.kind,
                    ranking_id=batch.ranking_id,
                    owner_id=batch.owner_id,
                    published=batch.published,
                    cutoff=batch.cutoff,
                    ingested_at=now,
                    payload_hash=payload_hash,
                    payload=payload,
                )
            )
            for row in batch.records:
                self._store_record(connection, batch, row, stream, archive_id)
            archived_rows = self._archive_rows(connection, batch, stream)
            self.authorize(
                connection,
                batch.source_id,
                tuple(row["grant"] for row in archived_rows),
                storage=True,
            )
            self.authorize_content(
                connection,
                batch.source_id,
                (row["payload"] for row in archived_rows),
                storage=True,
            )
            for key_hash, view in materialize_views(batch.kind, archived_rows).items():
                connection.execute(
                    insert(views).values(
                        archive_id=archive_id,
                        filter_key=key_hash,
                        payload=view,
                    )
                )
        connection.execute(
            insert(commands).values(
                source_id=batch.source_id,
                kind=batch.kind,
                idempotency_key=key,
                payload_hash=payload_hash,
                archive_id=archive_id,
            )
        )
        return archive_id

    def _authorize_archive(self, connection, source_id, archive_id):
        # The unfiltered pinned view retains every dependency, including carried rows.
        view = connection.execute(
            select(views.c.payload).where(
                views.c.archive_id == archive_id,
                views.c.filter_key == filter_key(),
            )
        ).scalar_one()
        self.authorize(connection, source_id, view["grants"], storage=True)
        self.authorize_content(connection, source_id, view["items"], storage=True)

    def _store_record(self, connection, batch, row, stream, archive_id):
        identity = record_identity(row)
        payload = row.model_dump(mode="json")
        same_record = (
            records.c.stream_key == stream,
            records.c.record_key == identity,
        )
        existing = connection.execute(
            select(records.c.payload_hash)
            .where(
                *same_record,
                records.c.revision == row.revision,
            )
            .limit(1)
        ).scalar()
        if existing is not None:
            if existing != digest(payload):
                raise Conflict("Immutable monitoring revision conflict")
            return
        incompatible = connection.scalar(
            select(records.c.revision)
            .where(
                *same_record,
                or_(
                    and_(
                        records.c.revision < row.revision,
                        records.c.available_at > row.first_available_at,
                    ),
                    and_(
                        records.c.revision > row.revision,
                        records.c.available_at < row.first_available_at,
                    ),
                ),
            )
            .limit(1)
        )
        if incompatible is not None:
            raise Conflict("Revision availability cannot move backwards")
        numeric = next(
            (
                getattr(row, name)
                for name in ("price", "heat", "value")
                if hasattr(row, name)
            ),
            None,
        )
        connection.execute(
            insert(records).values(
                stream_key=stream,
                record_key=identity,
                revision=row.revision,
                archive_id=archive_id,
                available_at=row.first_available_at,
                published_at=row.published_at,
                numeric_value=numeric,
                payload_hash=digest(payload),
                payload=payload,
                grant=batch.grant.model_dump(mode="json"),
                source_version=batch.source_version,
                provenance=batch.provenance,
            )
        )

    def _archive_rows(self, connection, batch, stream):
        query = select(records).where(
            records.c.stream_key == stream,
            records.c.available_at <= batch.cutoff,
        )
        if batch.kind in ("popularity", "overseas"):
            selected = [(record_identity(row), row.revision) for row in batch.records]
            return (
                connection.execute(
                    query.where(
                        tuple_(records.c.record_key, records.c.revision).in_(selected),
                    )
                )
                .mappings()
                .all()
            )
        ranked = query.add_columns(
            func.row_number()
            .over(
                partition_by=records.c.record_key,
                order_by=records.c.revision.desc(),
            )
            .label("revision_rank")
        ).subquery()
        start = (
            batch.cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
            if batch.kind == "events"
            else batch.cutoff - timedelta(hours=24)
        )
        rows = (
            connection.execute(
                select(ranked)
                .where(
                    ranked.c.revision_rank == 1,
                    ranked.c.published_at >= start,
                )
                .limit(10001)
            )
            .mappings()
            .all()
        )
        if len(rows) > 10000:
            raise ValueError("Monitoring archive exceeds 10000 records")
        return rows

    def read_archive(
        self,
        *,
        kind,
        source_id,
        as_of,
        batch_id=None,
        page=1,
        page_size=50,
        filters=None,
        ranking_id=None,
        publisher=None,
        owner=None,
        public=None,
    ):
        kind = _kind.validate_python(kind)
        _identifier(source_id)
        as_of = utc(as_of)
        if as_of > self.now():
            raise ValueError("Future read cutoff")
        if type(page) is not int or not 1 <= page <= 100000:
            raise ValueError("Page must be 1..100000")
        if type(page_size) is not int or not 1 <= page_size <= 50:
            raise ValueError("Page size must be 1..50")
        filters = EventFilters.model_validate(
            filters.model_dump()
            if isinstance(filters, EventFilters)
            else (filters or {})
        )
        if kind != "events" and any(filters.model_dump().values()):
            raise ValueError("Event filters on non-event archive")
        if kind == "popularity" and not ranking_id:
            raise ValueError("Popularity requires ranking_id")
        if kind != "popularity" and ranking_id is not None:
            raise ValueError("Unexpected ranking_id")
        if publisher not in (None, "cls", "jin10") or (
            kind != "flash" and publisher is not None
        ):
            raise ValueError("Invalid publisher")
        if public is None:
            public = self.require_public_sharing or owner is None
        if not public and (not isinstance(owner, OwnerContext) or self.owners is None):
            raise Forbidden("Owner authorization required")
        with self.database.engine.begin() as connection:
            owner_id = None
            if not public:
                owner_id = str(owner.authorize(connection, self.owners).owner_id)
            self.authorize(connection, source_id, public=public)
            query = select(batches).where(
                batches.c.source_id == source_id,
                batches.c.kind == kind,
                batches.c.cutoff <= as_of,
                batches.c.ingested_at <= as_of,
            )
            if public:
                query = query.where(
                    batches.c.published.is_(True),
                    batches.c.owner_id.is_(None),
                )
            else:
                query = query.where(
                    or_(
                        batches.c.owner_id == owner_id,
                        batches.c.owner_id.is_(None),
                    )
                )
            if ranking_id is not None:
                query = query.where(batches.c.ranking_id == ranking_id)
            if batch_id is not None:
                query = query.where(batches.c.archive_id == batch_id)
            root = (
                connection.execute(
                    query.order_by(
                        batches.c.cutoff.desc(),
                        batches.c.ingested_at.desc(),
                        batches.c.stream_revision.desc(),
                        batches.c.archive_id.desc(),
                    ).limit(1)
                )
                .mappings()
                .first()
            )
            if root is None:
                return {"data": None, "quality_flags": ["input_unavailable"]}
            archived = root["payload"]
            self.authorize(connection, source_id, (archived["grant"],), public=public)
            view = connection.scalar(
                select(views.c.payload).where(
                    views.c.archive_id == root["archive_id"],
                    views.c.filter_key == filter_key(filters, publisher=publisher),
                )
            )
            if view is None:
                view = {
                    "items": [],
                    "total": 0,
                    "grants": [],
                    "stats": dict(EMPTY_STATS) if kind == "events" else None,
                }
            self.authorize(connection, source_id, view["grants"], public=public)
            self.authorize_content(
                connection,
                source_id,
                view["items"],
                storage=False,
                public=public,
            )
            start = (page - 1) * page_size
            return {
                "data": {
                    "batch_id": root["archive_id"],
                    "source_batch_id": root["batch_id"],
                    "source_id": source_id,
                    "kind": kind,
                    "cutoff": stored_utc(root["cutoff"]).isoformat(),
                    "ingested_at": stored_utc(root["ingested_at"]).isoformat(),
                    "complete": archived["complete"],
                    "unavailable_reason": archived["unavailable_reason"],
                    "page": page,
                    "page_size": page_size,
                    "total": view["total"],
                    "stats": view["stats"],
                    "items": view["items"][start : start + page_size],
                    "filters": filters.model_dump(),
                    "publisher": publisher,
                    "ranking_id": ranking_id,
                },
                "quality_flags": (
                    [] if archived["complete"] else [archived["unavailable_reason"]]
                ),
            }
