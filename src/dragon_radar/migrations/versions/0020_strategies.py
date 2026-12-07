"""Persist immutable strategy definitions, inputs, jobs and complete results."""

from alembic import op

from dragon_radar.strategies.tables import POSTGRES_DDL, TABLES

revision = "0020_strategies"
down_revision = "0019_monitoring_flow"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for table in TABLES:
        table.create(connection)
    for statement in POSTGRES_DDL:
        op.execute(statement)
    # 0010 imports the current mapping on fresh databases; deployed databases
    # retain the earlier CHECK. Replace the named constraint on both paths.
    op.drop_constraint("ai_tasks_task_type_check", "ai_tasks", type_="check")
    op.create_check_constraint(
        "ai_tasks_task_type_check",
        "ai_tasks",
        "task_type IN ('summarize', 'topic_suggest', 'explain_stock', "
        "'daily_review', 'strategy_create')",
    )


def downgrade():
    raise RuntimeError("Strategy definitions and result evidence cannot be downgraded")
