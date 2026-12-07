"""Persist licensed monitoring archives and explicit intraday flow semantics."""

import sqlalchemy as sa
from alembic import op

from dragon_radar.monitoring.tables import TABLES

revision = "0019_monitoring_flow"
down_revision = "0018_research_contract"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for table in TABLES:
        table.create(connection)
        if table.name == "monitoring_schedules":
            continue
        for name, event in (
            ("immutable_rows", "UPDATE OR DELETE"),
            ("immutable_truncate", "TRUNCATE"),
        ):
            op.execute(
                f"CREATE TRIGGER {name} BEFORE {event} ON {table.name} "
                "FOR EACH STATEMENT EXECUTE FUNCTION reject_immutable_mutation()"
            )

    table = "realtime_sector_flow_points"
    existing = {item["name"] for item in sa.inspect(connection).get_columns(table)}
    # 0011 imports the current table mapping on fresh installation. A deployed
    # 0018 database still has the old columns; support both shapes explicitly.
    for column in (
        sa.Column("currency", sa.Text()),
        sa.Column("basis", sa.Text(), nullable=False, server_default="unknown"),
        sa.Column("interval_start_at", sa.DateTime(timezone=True)),
        sa.Column("source_sequence", sa.BigInteger()),
        sa.Column("session_id", sa.Text()),
        sa.Column("counter_id", sa.Text()),
        sa.Column("continuity", sa.Text(), nullable=False, server_default="unknown"),
        sa.Column("interval_net_inflow", sa.Numeric()),
        sa.Column(
            "interval_unavailable_reason", sa.Text(), server_default="basis_unknown"
        ),
    ):
        if column.name not in existing:
            op.add_column(table, column)
    checks = {
        item["name"] for item in sa.inspect(connection).get_check_constraints(table)
    }
    for suffix, expression in (
        ("basis", "basis IN ('unknown', 'cumulative', 'interval')"),
        ("currency", "currency IS NULL OR currency ~ '^[A-Z]{3}$'"),
        ("continuity", "continuity IN ('unknown', 'contiguous', 'gap', 'reset')"),
        ("sequence", "source_sequence IS NULL OR source_sequence >= 0"),
        (
            "interval_order",
            "interval_start_at IS NULL OR interval_start_at < event_at",
        ),
        (
            "identity",
            "(session_id IS NULL OR session_id ~ "
            "'^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$') AND "
            "(counter_id IS NULL OR counter_id ~ "
            "'^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$')",
        ),
        (
            "interval_availability",
            "(interval_net_inflow IS NULL AND interval_unavailable_reason IS NOT NULL "
            "AND interval_unavailable_reason !~ '^[[:space:]]*$') OR "
            "(interval_net_inflow IS NOT NULL AND interval_unavailable_reason IS NULL "
            "AND interval_net_inflow > '-Infinity'::numeric "
            "AND interval_net_inflow < 'Infinity'::numeric "
            "AND net_inflow IS NOT NULL AND currency IS NOT NULL "
            "AND basis IN ('cumulative', 'interval') "
            "AND interval_start_at IS NOT NULL AND session_id IS NOT NULL "
            "AND continuity = 'contiguous')",
        ),
    ):
        name = f"realtime_sector_flow_{suffix}"
        if name not in checks:
            op.create_check_constraint(name, table, expression)


def downgrade():
    raise RuntimeError("Monitoring and realtime evidence cannot be downgraded")
