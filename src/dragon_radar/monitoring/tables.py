"""Isolated Core tables. Parent explicitly registers and migrates these."""

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()
document = JSON().with_variant(JSONB(), "postgresql")

monitoring_batches = Table(
    "monitoring_batches",
    metadata,
    Column("archive_id", String(64), primary_key=True),
    Column("stream_key", String(64), nullable=False),
    Column("stream_revision", Integer, nullable=False),
    Column("batch_id", Text, nullable=False),
    Column("source_id", Text, nullable=False),
    Column("kind", String(20), nullable=False),
    Column("ranking_id", Text),
    Column("owner_id", Text),
    Column("published", Boolean, nullable=False),
    Column("cutoff", DateTime(timezone=True), nullable=False),
    Column("ingested_at", DateTime(timezone=True), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("payload", document, nullable=False),
    UniqueConstraint("stream_key", "batch_id"),
    UniqueConstraint("stream_key", "stream_revision"),
    CheckConstraint("stream_revision > 0", name="monitoring_stream_revision"),
    CheckConstraint("cutoff <= ingested_at", name="monitoring_batch_clock"),
    CheckConstraint(
        "kind IN ('overseas','popularity','flash','events')",
        name="monitoring_batch_kind",
    ),
    CheckConstraint(
        "NOT (published AND owner_id IS NOT NULL)",
        name="monitoring_private",
    ),
    Index("monitoring_batch_read", "source_id", "kind", "cutoff", "ingested_at"),
)
monitoring_records = Table(
    "monitoring_records",
    metadata,
    Column("stream_key", String(64), primary_key=True),
    Column("record_key", String(64), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column(
        "archive_id",
        String(64),
        ForeignKey("monitoring_batches.archive_id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    Column("numeric_value", Numeric(56, 18)),
    Column("payload_hash", String(64), nullable=False),
    Column("payload", document, nullable=False),
    Column("grant", document, nullable=False),
    Column("source_version", Text, nullable=False),
    Column("provenance", String(20), nullable=False),
    CheckConstraint("revision > 0", name="monitoring_revision_positive"),
    Index("monitoring_record_pit", "stream_key", "available_at"),
)
monitoring_views = Table(
    "monitoring_views",
    metadata,
    Column(
        "archive_id",
        String(64),
        ForeignKey("monitoring_batches.archive_id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    Column("filter_key", String(64), primary_key=True),
    Column("payload", document, nullable=False),
)
monitoring_commands = Table(
    "monitoring_commands",
    metadata,
    Column("source_id", Text, primary_key=True),
    Column("kind", String(20), primary_key=True),
    Column("idempotency_key", Text, primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column(
        "archive_id",
        String(64),
        ForeignKey("monitoring_batches.archive_id", ondelete="RESTRICT"),
        nullable=False,
    ),
)
monitoring_schedules = Table(
    "monitoring_schedules",
    metadata,
    Column("source_id", Text, primary_key=True),
    Column("kind", String(20), primary_key=True),
    Column("enabled", Boolean, nullable=False),
    Column("next_due", DateTime(timezone=True), nullable=False),
    Column("interval_seconds", Integer, nullable=False),
    Column("lease_token", String(36)),
    Column("worker_id", Text),
    Column("lease_until", DateTime(timezone=True)),
    Column("failures", Integer, nullable=False),
    Column("last_error", String(50)),
    CheckConstraint("interval_seconds > 0", name="monitoring_interval_positive"),
    CheckConstraint("failures >= 0", name="monitoring_failures_nonnegative"),
    CheckConstraint(
        "kind IN ('overseas','popularity','flash','events')",
        name="monitoring_schedule_kind",
    ),
    Index("monitoring_schedule_due", "enabled", "next_due", "lease_until"),
)
TABLES = tuple(metadata.sorted_tables)


def register_tables(target: MetaData) -> tuple[Table, ...]:
    """Explicit registration only; does not create tables or migrate."""
    return tuple(
        target.tables[table.name]
        if table.name in target.tables
        else table.to_metadata(target)
        for table in TABLES
    )
