"""Exercise v2.1 additions on fresh and actual legacy-shaped PostgreSQL schemas."""

import runpy
from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from dragon_radar.storage.database import Database

FLOW_COLUMNS = (
    "currency",
    "basis",
    "interval_start_at",
    "source_sequence",
    "session_id",
    "counter_id",
    "continuity",
    "interval_net_inflow",
    "interval_unavailable_reason",
)
MONITORING_TABLES = {
    "monitoring_batches",
    "monitoring_records",
    "monitoring_views",
    "monitoring_commands",
    "monitoring_schedules",
}
STRATEGY_TABLES = {
    "strategy_definitions",
    "strategy_input_archives",
    "strategy_runs",
    "strategy_results",
    "strategy_commands",
}


def test_restore_metadata_includes_monitoring_contracts():
    verifier = runpy.run_path(
        str(Path(__file__).parents[1] / "scripts/verify_release_migrations.py")
    )
    metadata = verifier["_restore_schema_metadata"]()
    assert MONITORING_TABLES <= set(metadata.tables)
    assert metadata.tables["monitoring_records"].c.archive_id.foreign_keys


def test_restore_metadata_includes_strategy_contracts():
    verifier = runpy.run_path(
        str(Path(__file__).parents[1] / "scripts/verify_release_migrations.py")
    )
    metadata = verifier["_restore_schema_metadata"]()
    assert STRATEGY_TABLES <= set(metadata.tables)
    assert metadata.tables["strategy_results"].c.revision.foreign_keys


def assert_strategy_schema(connection):
    inspector = inspect(connection)
    assert STRATEGY_TABLES <= set(inspector.get_table_names())
    task_checks = inspector.get_check_constraints("ai_tasks")
    task_type_check = next(
        row for row in task_checks if row["name"] == "ai_tasks_task_type_check"
    )
    assert "strategy_create" in task_type_check["sqltext"]
    for table in STRATEGY_TABLES:
        triggers = (
            connection.execute(
                text(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid = "
                    "CAST(:table AS regclass) AND NOT tgisinternal"
                ),
                {"table": table},
            )
            .scalars()
            .all()
        )
        assert f"{table}_no_truncate" in triggers


def test_fresh_database_contains_strategy_archive_and_ai_type(database):
    with database.engine.connect() as connection:
        assert_strategy_schema(connection)
    for table in STRATEGY_TABLES:
        with database.engine.begin() as connection:
            with pytest.raises(DBAPIError, match="immutable strategy"):
                connection.execute(text(f"TRUNCATE {table} CASCADE"))


def test_upgrade_old_ai_task_check_allows_strategy_creation(database_url):
    database = Database(database_url)
    try:
        with database.engine.begin() as connection:
            upgrade(connection, "0019_monitoring_flow")
            connection.execute(
                text("ALTER TABLE ai_tasks DROP CONSTRAINT ai_tasks_task_type_check")
            )
            connection.execute(
                text(
                    "ALTER TABLE ai_tasks ADD CONSTRAINT ai_tasks_task_type_check "
                    "CHECK (task_type IN ('summarize', 'topic_suggest', "
                    "'explain_stock', 'daily_review'))"
                )
            )
            upgrade(connection, "head")
            assert_strategy_schema(connection)
    finally:
        database.close()


def upgrade(connection, revision):
    config = Config()
    config.set_main_option("script_location", "dragon_radar:migrations")
    config.attributes["connection"] = connection
    command.upgrade(config, revision)


def test_fresh_database_contains_monitoring_archive_and_flow_contract(database):
    with database.engine.connect() as connection:
        inspector = inspect(connection)
        assert MONITORING_TABLES <= set(inspector.get_table_names())
        assert set(FLOW_COLUMNS) <= {
            column["name"]
            for column in inspector.get_columns("realtime_sector_flow_points")
        }
        for table in MONITORING_TABLES - {"monitoring_schedules"}:
            triggers = (
                connection.execute(
                    text(
                        "SELECT tgname FROM pg_trigger WHERE tgrelid = "
                        "CAST(:table AS regclass) AND NOT tgisinternal"
                    ),
                    {"table": table},
                )
                .scalars()
                .all()
            )
            assert {"immutable_rows", "immutable_truncate"} <= set(triggers)
    for table in MONITORING_TABLES - {"monitoring_schedules"}:
        with database.engine.begin() as connection:
            with pytest.raises(DBAPIError, match="immutable"):
                connection.execute(text(f"TRUNCATE {table} CASCADE"))


def test_upgrade_legacy_flow_retains_unknowns_without_financial_backfill(database_url):
    from factories import grant
    from test_v21_fund_flow import T0, batch, point

    from dragon_radar.realtime.repository import RealtimeRepository
    from dragon_radar.storage.repository import Repository

    database = Database(database_url)
    try:
        with database.engine.begin() as connection:
            upgrade(connection, "0018_research_contract")
        Repository(database, clock=lambda: T0).register_source(
            grant(source_id="licensed-feed")
        )
        realtime = RealtimeRepository(database, clock=lambda: T0 + timedelta(hours=7))
        # Use real ingestion first, then remove the additive columns to model
        # the schema deployed before v2.1; old migrations import current tables.
        realtime.ingest_sector_flow_batch(batch([point()]), key="legacy-flow")
        with database.engine.begin() as connection:
            for column in FLOW_COLUMNS:
                connection.execute(
                    text(
                        "ALTER TABLE realtime_sector_flow_points "
                        f"DROP COLUMN {column} CASCADE"
                    )
                )
            upgrade(connection, "head")
            assert MONITORING_TABLES <= set(inspect(connection).get_table_names())
            result = (
                connection.execute(
                    text(
                        "SELECT net_inflow, currency, basis, continuity, "
                        "interval_net_inflow, interval_unavailable_reason "
                        "FROM realtime_sector_flow_points"
                    )
                )
                .mappings()
                .one()
            )
            assert str(result["net_inflow"]) == "100"
            assert result["currency"] is None
            assert result["basis"] == result["continuity"] == "unknown"
            assert result["interval_net_inflow"] is None
            assert result["interval_unavailable_reason"] == "basis_unknown"
    finally:
        database.close()
