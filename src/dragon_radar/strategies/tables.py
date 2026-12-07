"""Isolated strategy tables and exact PostgreSQL trigger migration handoff."""

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()
document = JSON().with_variant(JSONB(), "postgresql")

strategy_definitions = Table(
    "strategy_definitions",
    metadata,
    Column("strategy_id", String(200), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column("owner_id", String(200), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("name", Text, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("config", document, nullable=False),
    Column("config_hash", String(64), nullable=False),
    Column("rule_version", String(200), nullable=False),
    Column("compute_version", String(200), nullable=False),
    Column("origin", document),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("revision > 0", name="strategy_revision_positive"),
    CheckConstraint(
        "kind IN ('builtin','custom','ai_generated')", name="strategy_definition_kind"
    ),
    CheckConstraint(
        "(kind = 'builtin' AND owner_id = '') OR "
        "(kind <> 'builtin' AND owner_id <> '')",
        name="strategy_definition_privacy",
    ),
)
strategy_input_archives = Table(
    "strategy_input_archives",
    metadata,
    Column("archive_id", String(64), primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column("publication_id", String(200), nullable=False),
    Column("identity", document, nullable=False),
    Column("bundles", document, nullable=False),
    Column("grants", document, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
strategy_runs = Table(
    "strategy_runs",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("strategy_id", String(200), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("owner_id", String(200), nullable=False),
    Column("published", Boolean, nullable=False),
    Column(
        "archive_id",
        String(64),
        ForeignKey("strategy_input_archives.archive_id"),
        nullable=False,
    ),
    Column("batch_id", String(36)),
    Column("publication_id", String(200), nullable=False),
    Column("identity", document, nullable=False),
    Column("config", document, nullable=False),
    Column("kind", String(20), nullable=False),
    Column("expected_count", Integer, nullable=False),
    Column("state", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("deadline_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("lease_token", String(36)),
    Column("lease_until", DateTime(timezone=True)),
    Column("worker_id", String(200)),
    Column("attempts", Integer, nullable=False),
    Column("failure_reason", String(50)),
    ForeignKeyConstraint(
        ["strategy_id", "revision"],
        ["strategy_definitions.strategy_id", "strategy_definitions.revision"],
    ),
    UniqueConstraint("run_id", "strategy_id", "revision"),
    CheckConstraint(
        "state IN ('pending','running','succeeded','failed')", name="strategy_run_state"
    ),
    CheckConstraint(
        "NOT published OR kind = 'builtin'", name="strategy_run_public_builtin"
    ),
    CheckConstraint(
        "expected_count > 0 AND expected_count <= 5000", name="strategy_run_pool_bound"
    ),
    CheckConstraint("attempts >= 0 AND attempts <= 3", name="strategy_run_attempts"),
    CheckConstraint(
        "(state = 'running' AND lease_token IS NOT NULL AND lease_until IS NOT NULL)"
        " OR (state <> 'running' AND lease_token IS NULL AND lease_until IS NULL)",
        name="strategy_run_lease_state",
    ),
    Index("strategy_run_queue", "state", "created_at", "run_id"),
    Index("strategy_run_read", "strategy_id", "publication_id", "created_at"),
)
strategy_results = Table(
    "strategy_results",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("security_id", String(200), primary_key=True),
    Column("strategy_id", String(200), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("status", String(30), nullable=False),
    Column("payload", document, nullable=False),
    ForeignKeyConstraint(
        ["run_id", "strategy_id", "revision"],
        ["strategy_runs.run_id", "strategy_runs.strategy_id", "strategy_runs.revision"],
    ),
    UniqueConstraint("run_id", "ordinal"),
    CheckConstraint(
        "status IN ('hit','miss','input_unavailable','not_applicable')",
        name="strategy_result_status",
    ),
    CheckConstraint("ordinal >= 0", name="strategy_result_ordinal"),
)
strategy_commands = Table(
    "strategy_commands",
    metadata,
    Column("principal", String(200), primary_key=True),
    Column("idempotency_key", String(200), primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column("response", document, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

TABLES = tuple(metadata.sorted_tables)


def register_tables(target):
    return tuple(
        target.tables[t.name] if t.name in target.tables else t.to_metadata(target)
        for t in TABLES
    )


POSTGRES_DDL = (
    """CREATE FUNCTION strategy_reject_mutation() RETURNS trigger
       LANGUAGE plpgsql AS $$ BEGIN
       RAISE EXCEPTION 'immutable strategy archive';
       END $$""",
    *(
        f"CREATE TRIGGER {name}_immutable BEFORE UPDATE OR DELETE ON {name} "
        "FOR EACH ROW EXECUTE FUNCTION strategy_reject_mutation()"
        for name in (
            "strategy_definitions",
            "strategy_input_archives",
            "strategy_results",
            "strategy_commands",
        )
    ),
    *(
        f"CREATE TRIGGER {item.name}_no_truncate BEFORE TRUNCATE ON {item.name} "
        "FOR EACH STATEMENT EXECUTE FUNCTION strategy_reject_mutation()"
        for item in TABLES
    ),
    """CREATE FUNCTION strategy_guard_run() RETURNS trigger LANGUAGE plpgsql AS $$
       BEGIN
         IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'immutable strategy run'; END IF;
         IF (to_jsonb(NEW) - ARRAY['state','started_at','finished_at','lease_token',
             'lease_until','worker_id','attempts','failure_reason']) IS DISTINCT FROM
            (to_jsonb(OLD) - ARRAY['state','started_at','finished_at','lease_token',
             'lease_until','worker_id','attempts','failure_reason']) THEN
           RAISE EXCEPTION 'immutable strategy run identity';
         END IF;
         IF OLD.state IN ('succeeded','failed') THEN
           RAISE EXCEPTION 'terminal strategy run';
         END IF;
         IF NEW.state = 'succeeded' AND OLD.state <> 'running' THEN
           RAISE EXCEPTION 'strategy completion requires running lease';
         END IF;
         IF NEW.attempts < OLD.attempts OR NEW.attempts > OLD.attempts + 1 THEN
           RAISE EXCEPTION 'invalid strategy attempt';
         END IF;
         RETURN NEW;
       END $$""",
    """CREATE TRIGGER strategy_runs_guard BEFORE UPDATE OR DELETE ON strategy_runs
       FOR EACH ROW EXECUTE FUNCTION strategy_guard_run()""",
    """CREATE FUNCTION strategy_check_complete() RETURNS trigger
       LANGUAGE plpgsql AS $$
       DECLARE current_state text; expected integer; actual integer;
       BEGIN
         SELECT state, expected_count INTO current_state, expected
           FROM strategy_runs WHERE run_id = NEW.run_id;
         SELECT count(*) INTO actual FROM strategy_results WHERE run_id = NEW.run_id;
         IF (current_state = 'succeeded' AND actual <> expected)
            OR (current_state <> 'succeeded' AND actual <> 0) THEN
           RAISE EXCEPTION 'incomplete strategy result publication';
         END IF;
         RETURN NEW;
       END $$""",
    """CREATE CONSTRAINT TRIGGER strategy_runs_complete
       AFTER INSERT OR UPDATE ON strategy_runs DEFERRABLE INITIALLY DEFERRED
       FOR EACH ROW EXECUTE FUNCTION strategy_check_complete()""",
    """CREATE CONSTRAINT TRIGGER strategy_results_complete
       AFTER INSERT ON strategy_results DEFERRABLE INITIALLY DEFERRED
       FOR EACH ROW EXECUTE FUNCTION strategy_check_complete()""",
)
POSTGRES_DROP_DDL = (
    "DROP TRIGGER strategy_results_complete ON strategy_results",
    "DROP TRIGGER strategy_runs_complete ON strategy_runs",
    "DROP TRIGGER strategy_runs_guard ON strategy_runs",
    *(f"DROP TRIGGER {item.name}_no_truncate ON {item.name}" for item in TABLES),
    *(
        f"DROP TRIGGER {name}_immutable ON {name}"
        for name in (
            "strategy_definitions",
            "strategy_input_archives",
            "strategy_results",
            "strategy_commands",
        )
    ),
    "DROP FUNCTION strategy_check_complete()",
    "DROP FUNCTION strategy_guard_run()",
    "DROP FUNCTION strategy_reject_mutation()",
)
