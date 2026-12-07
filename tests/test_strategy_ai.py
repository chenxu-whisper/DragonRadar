"""Strategy-specific AI contracts; pure cases never acquire a database slot."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_reset_ai_tasks import ai_setup  # noqa: F401

from dragon_radar.ai.models import AI_INPUT_DOMAINS, AISubmission
from dragon_radar.ai.service import AIService
from dragon_radar.ai.verification import build_manifest_evidence, verify_output
from dragon_radar.storage.repository import Conflict, Forbidden, NotFound

NOW = datetime(2026, 11, 25, 10, tzinfo=UTC)
PUBLICATION_ID = uuid4()
MARKET_ID = uuid4()
BATCH_ID = uuid4()
OWNER_ID = uuid4()
TASK_ID = uuid4()


def definition():
    return {
        "name": "Volume threshold",
        "asset_type": "stock",
        "factor_conditions_json": {
            "combinator": "AND",
            "conditions": [
                {
                    "factor": "volume_ratio",
                    "operator": "ge",
                    "value": "1.5",
                    "unit": "ratio",
                }
            ],
        },
    }


def snapshot():
    from factories import batch, grant

    publication = SimpleNamespace(
        id=PUBLICATION_ID,
        published_at=NOW,
        version=1,
        trade_date=NOW.date(),
        market_snapshot_id=MARKET_ID,
    )
    return SimpleNamespace(
        publication=publication,
        trade_date=NOW.date(),
        batch_id=BATCH_ID,
        batch=batch(grant=grant(ai=True)),
        results=(
            SimpleNamespace(
                domain="market",
                status="ready",
                model_dump=lambda **kw: {"payload": {"overview": {"count": 2}}},
            ),
        ),
    )


def submission(**changes):
    return AISubmission(
        **{
            "task_type": "strategy_create",
            "snapshot_id": PUBLICATION_ID,
            "as_of": NOW,
            "version": "v1",
            "task_input": {
                "date": NOW.date().isoformat(),
                "description": "High volume",
            },
            **changes,
        }
    )


def manifest():
    publication = {
        "snapshot_id": str(PUBLICATION_ID),
        "as_of": NOW.isoformat(),
        "version": "v1",
        "trade_date": NOW.date().isoformat(),
    }
    selected = {
        "date": NOW.date().isoformat(),
        "description": "High volume",
        "rule_version": "strategy-research-v1",
        "source_binding": {
            "publication_id": str(PUBLICATION_ID),
            "market_snapshot_id": str(MARKET_ID),
            "batch_id": str(BATCH_ID),
            "source_id": "synthetic",
            "source_version": "s1",
            "grant_hash": "a" * 64,
        },
    }
    return {
        "task_type": "strategy_create",
        "publication": publication,
        "input": selected,
        "evidence": build_manifest_evidence("strategy_create", publication, selected),
    }


def output(context=None):
    context = context or manifest()
    return {
        "facts": [],
        "missing_evidence": [],
        "inferences": [{"kind": "strategy_proposal", "definition": definition()}],
        "citations": [
            dict(entry)
            for entry in context["evidence"]
            if entry["evidence_position"].startswith("/input/source_binding/")
        ],
    }


def test_strategy_is_distinct_task_with_market_ai_permission():
    assert submission().task_type == "strategy_create"
    assert AI_INPUT_DOMAINS["strategy_create"] == frozenset({"market"})
    assert AI_INPUT_DOMAINS["topic_suggest"] == frozenset({"news"})


def test_manifest_is_explicit_bounded_and_grant_bound():
    service = AIService(Mock(), Mock())
    value = service._task_manifest(snapshot(), submission())
    assert value["task_type"] == "strategy_create"
    assert "notes_context" not in value["input"]
    binding = value["input"]["source_binding"]
    assert binding["publication_id"] == str(PUBLICATION_ID)
    assert binding["market_snapshot_id"] == str(MARKET_ID)
    assert binding["batch_id"] == str(BATCH_ID)
    assert len(binding["grant_hash"]) == 64
    assert value["input"]["condition_schema"]["properties"]["conditions"]
    assert len(value["input"]["factor_catalog"]) == 11
    assert all("/description" not in e["evidence_position"] for e in value["evidence"])


@pytest.mark.parametrize(
    "task_input",
    [
        {"date": "2026-11-25", "description": ""},
        {"date": "2026-11-25", "description": " "},
        {"date": "2026-11-25", "description": "x" * 4001},
        {"date": "2026-11-25", "description": 123},
        {"date": "2026-11-25", "description": "a", "sql": "select 1"},
    ],
)
def test_invalid_strategy_request_is_rejected(task_input):
    with pytest.raises(ValueError):
        AIService(Mock(), Mock())._task_manifest(
            snapshot(), submission(task_input=task_input)
        )


def test_strategy_date_must_match_publication():
    with pytest.raises(Conflict):
        AIService(Mock(), Mock())._task_manifest(
            snapshot(),
            submission(task_input={"date": "2026-11-24", "description": "a"}),
        )


def test_valid_proposal_passes_independent_verifier():
    result = verify_output(manifest(), output())
    assert result.status == "passed", result.error_codes


@pytest.mark.parametrize(
    "patch",
    [
        {"factor": "eval(close)"},
        {"factor": "MACD"},
        {"operator": "SQL"},
        {"value": "SELECT * FROM prices"},
        {"value": "__import__('os').system('echo bad')"},
        {"value": 1.5},
        {"value": True},
        {"value": "NaN"},
        {"unit": "fraction"},
        {"sql": "select 1"},
        {"code": "return true"},
    ],
)
def test_bad_condition_is_rejected_not_silently_removed(patch):
    candidate = output()
    candidate["inferences"][0]["definition"]["factor_conditions_json"]["conditions"][
        0
    ].update(patch)
    result = verify_output(manifest(), candidate)
    assert result.status == "failed"
    assert "strategy_proposal_invalid" in result.error_codes


@pytest.mark.parametrize(
    "mutation", ["OR", "empty", "seventeen", "enable", "extra", "two"]
)
def test_proposal_never_expands_execution_surface(mutation):
    candidate = output()
    proposal = candidate["inferences"][0]["definition"]
    rules = proposal["factor_conditions_json"]
    if mutation == "OR":
        rules["combinator"] = "OR"
    elif mutation == "empty":
        rules["conditions"] = []
    elif mutation == "seventeen":
        rules["conditions"] *= 17
    elif mutation == "enable":
        proposal["enabled"] = True
    elif mutation == "extra":
        proposal["sql"] = "select 1"
    else:
        candidate["inferences"] *= 2
    assert verify_output(manifest(), candidate).status == "failed"


@pytest.mark.parametrize(
    "field",
    [
        "publication_id",
        "market_snapshot_id",
        "batch_id",
        "source_id",
        "source_version",
        "grant_hash",
    ],
)
def test_binding_citations_are_required_and_exact(field):
    candidate = output()
    candidate["citations"] = [
        e
        for e in candidate["citations"]
        if e["evidence_position"] != f"/input/source_binding/{field}"
    ]
    assert verify_output(manifest(), candidate).status == "failed"
    candidate = output()
    entry = next(
        e
        for e in candidate["citations"]
        if e["evidence_position"].endswith("/" + field)
    )
    entry["value"] = "forged"
    assert verify_output(manifest(), candidate).status == "failed"


def test_strategy_proposal_is_not_a_topic_suggestion():
    context = manifest()
    context["task_type"] = "topic_suggest"
    assert verify_output(context, output()).status == "failed"
    generic = {"facts": [], "inferences": [], "missing_evidence": [], "citations": []}
    assert verify_output(context, generic).status == "passed"
    assert verify_output(manifest(), generic).status == "failed"


def helper_setup(**changes):
    from dragon_radar.ai.models import AIDraft, AITaskRecord

    context = manifest()
    task = AITaskRecord(
        id=TASK_ID,
        owner_id=OWNER_ID,
        task_type="strategy_create",
        snapshot_id=PUBLICATION_ID,
        as_of=NOW,
        version="v1",
        input_manifest=context,
        status="succeeded",
        verification_status="passed",
        human_review_status="accepted",
        attempt_count=1,
        retrieval_version="r1",
        created_at=NOW,
        completed_at=NOW,
        content_draft=AIDraft(
            revision=2,
            source="provider",
            content=output(context),
            ai_generated=True,
            created_at=NOW,
        ),
    )
    if changes:
        task = task.model_copy(update=changes)
    tasks = Mock()
    tasks._authorize.return_value = SimpleNamespace(owner_id=OWNER_ID)
    tasks._record.return_value = task
    service = AIService(tasks, Mock())
    service.publications.get_ai_snapshot.return_value = snapshot()
    service._task_manifest = Mock(return_value=context)
    connection = Mock()
    connection.in_transaction.return_value = True
    return service, connection, task


def confirm(service, connection, **changes):
    from dragon_radar.strategies.ai import confirmed_strategy_definition

    return confirmed_strategy_definition(
        service,
        connection,
        "token",
        TASK_ID,
        **{"reviewed_revision": 2, "human_confirmed": True, **changes},
    )


def test_confirmation_uses_locked_authorized_current_definition():
    service, connection, task = helper_setup()
    assert confirm(service, connection) == definition()
    service.tasks._task_row.assert_called_once_with(
        connection,
        TASK_ID,
        owner_id=OWNER_ID,
        lock=True,
    )
    service.publications.get_ai_snapshot.assert_called_once_with(
        connection,
        task.snapshot_id,
        ai_domains=frozenset({"market"}),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "cancelled"},
        {"human_review_status": "unreviewed"},
        {"human_review_status": "rejected"},
        {"verification_status": "failed"},
        {"verification_status": "needs_human"},
        {"task_type": "topic_suggest"},
        {"content_draft": None},
    ],
)
def test_unconfirmed_or_wrong_task_cannot_become_definition(changes):
    service, connection, _ = helper_setup(**changes)
    with pytest.raises(Conflict):
        confirm(service, connection)


@pytest.mark.parametrize(
    "changes",
    [
        {"human_confirmed": False},
        {"human_confirmed": 1},
        {"reviewed_revision": 1},
        {"reviewed_revision": True},
    ],
)
def test_explicit_confirmation_and_revision_are_strict(changes):
    service, connection, _ = helper_setup()
    with pytest.raises((ValueError, Conflict)):
        confirm(service, connection, **changes)


def test_verified_human_edit_of_failed_task_is_manual_fallback():
    service, connection, task = helper_setup(
        status="failed", human_review_status="edited"
    )
    service.tasks._record.return_value = task.model_copy(
        update={
            "content_draft": task.content_draft.model_copy(
                update={
                    "source": "human_edit",
                    "ai_generated": False,
                }
            ),
        }
    )
    assert confirm(service, connection) == definition()


def test_confirmation_rechecks_revocation_and_manifest():
    service, connection, _ = helper_setup()
    service.publications.get_ai_snapshot.side_effect = Forbidden("revoked")
    with pytest.raises(Forbidden):
        confirm(service, connection)
    service.publications.get_ai_snapshot.side_effect = None
    service.publications.get_ai_snapshot.return_value = None
    with pytest.raises(NotFound):
        confirm(service, connection)
    service.publications.get_ai_snapshot.return_value = snapshot()
    service._task_manifest.return_value = {"tampered": True}
    with pytest.raises(Conflict):
        confirm(service, connection)


def test_confirmation_does_not_trust_passed_flag_for_modified_content():
    service, connection, task = helper_setup()
    candidate = output()
    candidate["inferences"][0]["definition"]["factor_conditions_json"]["conditions"][0][
        "factor"
    ] = "sql"
    service.tasks._record.return_value = task.model_copy(
        update={
            "content_draft": task.content_draft.model_copy(
                update={"content": candidate}
            ),
        }
    )
    with pytest.raises(Conflict):
        confirm(service, connection)


def test_sqlalchemy_task_check_admits_strategy_without_renaming_legacy_check():
    from sqlalchemy import CheckConstraint

    from dragon_radar.ai.tables import ai_tasks

    checks = [
        c
        for c in ai_tasks.constraints
        if isinstance(c, CheckConstraint) and "task_type IN" in str(c.sqltext)
    ]
    assert len(checks) == 1
    assert "'strategy_create'" in str(checks[0].sqltext)
    assert checks[0].name is None  # PG assigns legacy ai_tasks_task_type_check.


@pytest.mark.parametrize(
    "field,value",
    [
        ("factor", "turnover"),
        ("factor", "rsi14"),
        ("factor", "drawdown60"),
    ],
)
def test_factor_bounds_come_from_shared_condition_contract(field, value):
    candidate = output()
    condition = candidate["inferences"][0]["definition"]["factor_conditions_json"][
        "conditions"
    ][0]
    condition.update(
        {
            field: value,
            "value": "101",
            "unit": "points" if value == "rsi14" else "fraction",
        }
    )
    assert verify_output(manifest(), candidate).status == "failed"


@pytest.mark.parametrize(
    "change", ["source", "time", "position", "duplicate", "future"]
)
def test_strategy_evidence_cannot_be_relocated_or_forged(change):
    context, candidate = manifest(), output()
    if change == "source":
        candidate["citations"][0]["source_identity"] = "forged"
    elif change == "time":
        candidate["citations"][0]["available_at"] = "2000-01-01T00:00:00+00:00"
    elif change == "position":
        candidate["citations"][0]["evidence_position"] = "/input/description"
    elif change == "duplicate":
        candidate["citations"][0] = deepcopy(candidate["citations"][1])
    else:
        for entry in context["evidence"]:
            entry["available_at"] = (NOW + timedelta(days=1)).isoformat()
        candidate["citations"] = deepcopy(context["evidence"])
    assert verify_output(context, candidate).status == "failed"


def test_manifest_fingerprint_changes_with_archived_grant():
    from factories import grant

    service = AIService(Mock(), Mock())
    original = snapshot()
    changed = snapshot()
    changed.batch = original.batch.model_copy(
        update={
            "grant": grant(ai=True).model_copy(update={"reference": "new-approval"}),
        }
    )
    first = service._task_manifest(original, submission())
    second = service._task_manifest(changed, submission())
    assert (
        first["input"]["source_binding"]["grant_hash"]
        != second["input"]["source_binding"]["grant_hash"]
    )
    assert first["evidence"] != second["evidence"]


def test_confirmation_requires_transaction_and_rejects_fallback_template():
    service, connection, task = helper_setup()
    connection.in_transaction.return_value = False
    with pytest.raises(ValueError):
        confirm(service, connection)
    connection.in_transaction.return_value = True
    service.tasks._record.return_value = task.model_copy(
        update={
            "content_draft": task.content_draft.model_copy(
                update={
                    "source": "deterministic_template",
                    "ai_generated": False,
                }
            ),
        }
    )
    with pytest.raises(Conflict):
        confirm(service, connection)


def test_confirmation_never_looks_up_another_owners_task():
    service, connection, _ = helper_setup()
    service.tasks._task_row.side_effect = NotFound("private task")
    with pytest.raises(NotFound):
        confirm(service, connection)
    service.publications.get_ai_snapshot.assert_not_called()


def test_evidence_reader_rebuilds_strategy_input_instead_of_daily_review():
    from dragon_radar.ai.evidence import read_evidence

    service, connection, task = helper_setup()
    context = manifest()
    entry = context["evidence"][0]
    published = snapshot()
    published.published_at = NOW
    service.publications.get_ai_snapshot.return_value = published
    row = {
        "id": TASK_ID,
        "snapshot_id": PUBLICATION_ID,
        "as_of": NOW,
        "version": "v1",
        "human_review_status": "accepted",
        "input_manifest": context,
        "task_type": "strategy_create",
    }
    service.tasks._task_row.return_value = row
    service.tasks.database.engine.begin.return_value.__enter__ = Mock(
        return_value=connection
    )
    service.tasks.database.engine.begin.return_value.__exit__ = Mock(return_value=False)
    connection.execute.return_value.mappings.return_value.first.return_value = {
        "content": output(),
    }
    response = read_evidence(
        service, "token", TASK_ID, 2, PUBLICATION_ID, entry["evidence_id"]
    )
    assert response["value"] == entry["value"]
    assert response["locator"]["kind"] == "publication_field"
    submitted = service._task_manifest.call_args.args[1]
    assert dict(submitted.task_input) == {
        "date": "2026-11-25",
        "description": "High volume",
    }


class StrategyTestProvider:
    name = "strategy-test"
    model_version = "strategy-test-v1"
    prompt_version = "strategy-test-v1"

    def generate(self, task_type, context, limits):
        assert task_type == "strategy_create"
        assert limits.max_tokens > 0
        return {"content": output(context), "token_usage": 5, "cost": "0"}


def test_real_worker_spawn_dispatches_strategy_provider_and_verification():
    from dragon_radar.ai.worker import AIWorker

    service, _, task = helper_setup()
    tasks = service.tasks
    lease = SimpleNamespace(job=task)
    tasks.claim.return_value = lease
    tasks.load_input.return_value = manifest()
    tasks.renew.return_value = lease

    def succeed(active, result, **metadata):
        assert active is lease
        assert metadata["provider"] == "strategy-test"
        assert verify_output(manifest(), result.content).status == "passed"
        return task

    tasks.succeed.side_effect = succeed
    assert (
        AIWorker(tasks, StrategyTestProvider(), worker_id="strategy-worker").run_once()
        == task
    )
    tasks.succeed.assert_called_once()


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("provider_failed")])
def test_strategy_worker_reuses_retry_path(failure, monkeypatch):
    from dragon_radar.ai.worker import AIWorker

    service, _, task = helper_setup()
    tasks = service.tasks
    tasks.claim.return_value = SimpleNamespace(job=task)
    tasks.load_input.return_value = manifest()
    tasks.retry_or_fail.return_value = task
    worker = AIWorker(tasks, StrategyTestProvider(), worker_id="strategy-worker")
    monkeypatch.setattr(worker, "_invoke", Mock(side_effect=failure))
    assert worker.run_once() == task
    tasks.retry_or_fail.assert_called_once()
    tasks.succeed.assert_not_called()


def test_strategy_worker_discards_cancelled_or_expired_completion(monkeypatch):
    from dragon_radar.ai.models import AIProviderResult
    from dragon_radar.ai.worker import AIWorker

    service, _, task = helper_setup()
    tasks = service.tasks
    lease = SimpleNamespace(job=task)
    tasks.claim.return_value = lease
    tasks.load_input.return_value = manifest()
    tasks.succeed.side_effect = Conflict("cancelled or expired lease")
    worker = AIWorker(tasks, StrategyTestProvider(), worker_id="strategy-worker")
    monkeypatch.setattr(
        worker,
        "_invoke",
        lambda *args: (
            AIProviderResult(content=output(), token_usage=1, cost=Decimal("0")),
            lease,
        ),
    )
    assert worker.run_once() is None


@pytest.mark.parametrize(
    "revocation,code",
    [
        (Forbidden("revoked during provider call"), "input_forbidden"),
        (NotFound("publication removed"), "input_unavailable"),
    ],
)
def test_strategy_worker_reauthorizes_after_provider_returns(
    revocation,
    code,
    monkeypatch,
):
    from dragon_radar.ai.models import AIProviderResult
    from dragon_radar.ai.worker import AIWorker

    service, _, task = helper_setup()
    tasks = service.tasks
    lease = SimpleNamespace(job=task)
    tasks.claim.return_value = lease
    tasks.load_input.side_effect = [manifest(), revocation]
    tasks.fail.return_value = task
    worker = AIWorker(tasks, StrategyTestProvider(), worker_id="strategy-worker")
    monkeypatch.setattr(
        worker,
        "_invoke",
        lambda *args: (
            AIProviderResult(content=output(), token_usage=1, cost=Decimal("0")),
            lease,
        ),
    )
    assert worker.run_once() == task
    tasks.succeed.assert_not_called()
    tasks.fail.assert_called_once()
    assert tasks.fail.call_args.kwargs["code"] == code


@pytest.fixture
def atomic_completion():
    from unittest.mock import MagicMock

    from dragon_radar.ai.repository import AITaskRepository

    _, _, task = helper_setup()
    connection = MagicMock()
    database = SimpleNamespace(engine=MagicMock())
    database.engine.begin.return_value.__enter__.return_value = connection
    publications = Mock()
    publications.get_ai_snapshot.return_value = snapshot()
    repo = AITaskRepository(database, Mock(), publications, clock=lambda: NOW)
    row = {
        "id": task.id,
        "snapshot_id": task.snapshot_id,
        "task_type": "strategy_create",
        "input_manifest": manifest(),
        "human_review_status": "unreviewed",
        "selected_revision": None,
        "verification_status": "pending",
        "lease_expires_at": NOW + timedelta(seconds=30),
    }
    lease = SimpleNamespace(job=task)
    repo._active_lease = Mock(return_value=row)
    repo._ensure_template = Mock(side_effect=lambda conn, current, now: current)
    repo._next_revision = Mock(return_value=1)
    repo._record = Mock(return_value=task)
    connection.execute.return_value.scalar_one_or_none.return_value = "published"
    connection.execute.return_value.mappings.return_value.one.return_value = row
    return repo, connection, lease, row


def complete_strategy(repo, lease):
    from dragon_radar.ai.models import AIProviderResult

    return repo.succeed(
        lease,
        AIProviderResult(
            content=output(dict(lease.job.input_manifest)),
            token_usage=1,
            cost=Decimal("0"),
        ),
        provider="strategy-test",
        model_version="v1",
        prompt_version="v1",
        latency_ms=1,
        max_tokens=10,
        max_cost=Decimal("1"),
    )


@pytest.mark.parametrize("failure", [Forbidden("revoked"), NotFound("removed")])
def test_atomic_completion_reauthorizes_in_write_transaction(
    atomic_completion, failure
):
    repo, connection, lease, _ = atomic_completion
    repo.publications.get_ai_snapshot.side_effect = failure
    with pytest.raises(type(failure)):
        complete_strategy(repo, lease)
    repo.publications.get_ai_snapshot.assert_called_with(
        connection, lease.job.snapshot_id, ai_domains=frozenset({"market"})
    )
    assert not any(
        str(call.args[0]).startswith(("INSERT", "UPDATE"))
        for call in connection.execute.call_args_list
    )


def test_atomic_completion_requires_authorizer(atomic_completion):
    repo, _, lease, _ = atomic_completion
    repo.publications = None
    with pytest.raises(Forbidden):
        complete_strategy(repo, lease)


@pytest.mark.parametrize("status", [None, "revoked"])
def test_atomic_completion_rejects_unavailable_locked_publication(
    atomic_completion, status
):
    repo, connection, lease, _ = atomic_completion
    connection.execute.return_value.scalar_one_or_none.return_value = status
    with pytest.raises((Forbidden, NotFound)):
        complete_strategy(repo, lease)


def test_atomic_completion_locks_publication_until_commit(atomic_completion):
    from sqlalchemy.dialects import postgresql

    repo, connection, lease, _ = atomic_completion
    complete_strategy(repo, lease)
    statements = [
        str(call.args[0].compile(dialect=postgresql.dialect()))
        for call in connection.execute.call_args_list
    ]
    assert any("FROM publications" in sql and "FOR SHARE" in sql for sql in statements)
    assert repo.publications.get_ai_snapshot.call_count == 2


def test_atomic_completion_rechecks_expiry_after_writes(atomic_completion):
    repo, connection, lease, _ = atomic_completion
    repo.publications.get_ai_snapshot.side_effect = [snapshot(), Forbidden("expired")]
    with pytest.raises(Forbidden):
        complete_strategy(repo, lease)
    assert any(
        str(call.args[0]).startswith("INSERT INTO ai_task_drafts")
        for call in connection.execute.call_args_list
    )
    assert repo.database.engine.begin.return_value.__exit__.call_args.args[0] is (
        Forbidden
    )


def test_atomic_completion_rechecks_lease_after_writes(atomic_completion):
    repo, _, lease, row = atomic_completion
    repo._record.side_effect = lambda *args: (
        setattr(repo, "clock", lambda: row["lease_expires_at"]) or lease.job
    )
    with pytest.raises(Conflict):
        complete_strategy(repo, lease)


def test_atomic_completion_does_not_change_legacy_tasks(atomic_completion):
    repo, _, lease, row = atomic_completion
    row["task_type"] = "daily_review"
    repo.publications.get_ai_snapshot.side_effect = Forbidden("revoked")
    assert complete_strategy(repo, lease) == lease.job
    repo.publications.get_ai_snapshot.assert_not_called()


@pytest.mark.parametrize(
    "failure,code",
    [
        (Forbidden("revoked after precheck"), "input_forbidden"),
        (NotFound("removed after precheck"), "input_unavailable"),
    ],
)
def test_atomic_completion_worker_records_authorization_failure(
    atomic_completion, failure, code, monkeypatch
):
    from dragon_radar.ai.models import AIProviderResult
    from dragon_radar.ai.worker import AIWorker

    repo, _, lease, _ = atomic_completion
    repo.claim = Mock(return_value=lease)
    repo.fail = Mock(return_value=lease.job)
    repo.publications.get_ai_snapshot.side_effect = [
        snapshot(),
        snapshot(),
        failure,
    ]
    worker = AIWorker(repo, StrategyTestProvider(), worker_id="atomic-worker")
    monkeypatch.setattr(
        worker,
        "_invoke",
        lambda *args: (
            AIProviderResult(content=output(), token_usage=1, cost=Decimal("0")),
            lease,
        ),
    )
    assert worker.run_once() == lease.job
    repo.fail.assert_called_once()
    assert repo.fail.call_args.kwargs["code"] == code


@pytest.fixture
def atomic_pg_setup(database_url):
    # Use disposable model tables only: no migration runner or shared schema.
    from factories import NOW as PG_NOW
    from sqlalchemy import insert

    from dragon_radar.news.service import NewsService  # noqa: F401
    from dragon_radar.owner.models import owner_pairing_limits
    from dragon_radar.publication.service import PublicationService  # noqa: F401
    from dragon_radar.storage.database import Database
    from dragon_radar.storage.models import metadata
    from dragon_radar.storage.repository import Repository

    database = Database(database_url)
    try:
        metadata.create_all(database.engine)
        with database.engine.begin() as connection:
            connection.execute(insert(owner_pairing_limits).values(id=1, failures=0))
        yield ai_setup.__wrapped__(database, Repository(database, clock=lambda: PG_NOW))
    finally:
        database.close()


def assert_no_provider_draft(tasks, task):
    from sqlalchemy import select

    from dragon_radar.ai.tables import ai_task_drafts, ai_tasks

    with tasks.database.engine.connect() as connection:
        assert (
            connection.scalar(select(ai_tasks.c.status).where(ai_tasks.c.id == task.id))
            != "succeeded"
        )
        assert (
            connection.execute(
                select(ai_task_drafts.c.id).where(
                    ai_task_drafts.c.task_id == task.id,
                    ai_task_drafts.c.source == "provider",
                )
            ).first()
            is None
        )


@pytest.mark.parametrize("change", ["revoke", "expiry", "publication"])
def test_pg_atomic_gap_after_final_precheck(atomic_pg_setup, change, monkeypatch):
    from factories import grant
    from sqlalchemy import update

    from dragon_radar.ai.models import AIProviderResult
    from dragon_radar.ai.worker import AIWorker
    from dragon_radar.publication.tables import publications

    tasks, _, _, _, publication = atomic_pg_setup
    task = pg_submit(atomic_pg_setup)
    original_load = tasks.load_input
    loads = 0

    def load_then_change(lease):
        nonlocal loads
        context = original_load(lease)
        loads += 1
        if loads == 2:
            if change == "revoke":
                tasks.publications.market.register_source(grant(ai=False))
            elif change == "expiry":
                tasks.publications.clock = lambda: grant(ai=True).expires_at
            else:
                with tasks.database.engine.begin() as connection:
                    connection.execute(
                        update(publications)
                        .where(publications.c.id == publication.id)
                        .values(status="revoked")
                    )
        return context

    monkeypatch.setattr(tasks, "load_input", load_then_change)
    worker = AIWorker(tasks, StrategyTestProvider(), worker_id="atomic-worker")
    monkeypatch.setattr(
        worker,
        "_invoke",
        lambda lease, context: (
            AIProviderResult(content=output(context), token_usage=1, cost=Decimal("0")),
            lease,
        ),
    )
    completed = worker.run_once()
    assert loads == 2
    assert completed.status == "failed"
    assert completed.failure["code"] == "input_forbidden"
    assert_no_provider_draft(tasks, task)


@pytest.mark.parametrize("expires", ["grant", "lease"])
def test_pg_atomic_expiry_during_draft_write_rolls_back(
    atomic_pg_setup, expires, monkeypatch
):
    from factories import grant
    from sqlalchemy import event

    tasks, _, _, _, _ = atomic_pg_setup
    task = pg_submit(atomic_pg_setup)
    lease = tasks.claim("atomic-worker")
    written = []

    def advance_clock(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO ai_task_drafts"):
            written.append(True)
            if expires == "grant":
                monkeypatch.setattr(
                    tasks.publications, "clock", lambda: grant(ai=True).expires_at
                )
            else:
                monkeypatch.setattr(tasks, "clock", lambda: lease.expires_at)

    event.listen(tasks.database.engine, "after_cursor_execute", advance_clock)
    try:
        with pytest.raises(Forbidden if expires == "grant" else Conflict):
            complete_strategy(tasks, lease)
    finally:
        event.remove(tasks.database.engine, "after_cursor_execute", advance_clock)
    assert written
    assert_no_provider_draft(tasks, task)


@pytest.mark.parametrize("target", ["source", "publication"])
def test_pg_atomic_authorization_locks_held_through_commit(atomic_pg_setup, target):
    from sqlalchemy import event, select, text, update
    from sqlalchemy.exc import OperationalError

    from dragon_radar.ai.tables import ai_tasks
    from dragon_radar.publication.tables import publications
    from dragon_radar.storage.models import source_grants

    tasks, _, _, _, publication = atomic_pg_setup
    task = pg_submit(atomic_pg_setup)
    lease = tasks.claim("atomic-worker")
    change = (
        update(source_grants).values(updated_at=NOW)
        if target == "source"
        else update(publications)
        .where(publications.c.id == publication.id)
        .values(status="revoked")
    )
    blocked = []

    def try_change(connection):
        with tasks.database.engine.connect() as contender:
            transaction = contender.begin()
            try:
                contender.execute(text("SET LOCAL lock_timeout = '100ms'"))
                with pytest.raises(OperationalError) as caught:
                    contender.execute(change)
                assert caught.value.orig.sqlstate == "55P03"
                blocked.append(True)
            finally:
                transaction.rollback()

    event.listen(tasks.database.engine, "commit", try_change)
    try:
        assert complete_strategy(tasks, lease).status == "succeeded"
    finally:
        event.remove(tasks.database.engine, "commit", try_change)
    assert blocked == [True]
    with tasks.database.engine.begin() as connection:
        connection.execute(text("SET LOCAL lock_timeout = '1s'"))
        connection.execute(change)
        assert (
            connection.scalar(select(ai_tasks.c.status).where(ai_tasks.c.id == task.id))
            == "succeeded"
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "actual_submit_worker_review_and_confirm",
        "manual_edit_keeps_selection_after_late_output",
        "cancellation_rejects_late_worker",
        "revocation_blocks_confirmation_and_worker",
        "failed_provider_can_be_manually_repaired",
    ],
)
def test_pg_atomic_preserves_strategy_lifecycle(atomic_pg_setup, scenario):
    regression = globals()["test_pg_strategy_" + scenario]
    if scenario == "revocation_blocks_confirmation_and_worker":
        regression(atomic_pg_setup, atomic_pg_setup[0].publications.market)
    else:
        regression(atomic_pg_setup)


def pg_submit(ai_setup, key="strategy-task"):  # noqa: F811
    tasks, service, owners, session, publication = ai_setup
    task = service.submit(
        session.token,
        session.csrf,
        task_type="strategy_create",
        snapshot_id=publication.id,
        as_of=publication.published_at,
        version=f"v{publication.version}",
        task_input={
            "date": publication.trade_date.isoformat(),
            "description": "Volume ratio at least 1.5",
        },
        key=key,
    )
    return task


def pg_confirm(ai_setup, task_id, revision):  # noqa: F811
    from dragon_radar.strategies.ai import confirmed_strategy_definition

    tasks, service, _, session, _ = ai_setup
    with tasks.database.engine.begin() as connection:
        return confirmed_strategy_definition(
            service,
            connection,
            session.token,
            task_id,
            reviewed_revision=revision,
            human_confirmed=True,
        )


def test_pg_strategy_actual_submit_worker_review_and_confirm(ai_setup):  # noqa: F811
    from dragon_radar.ai.worker import AIWorker

    tasks, _, _, session, _ = ai_setup
    task = pg_submit(ai_setup)
    assert task.status == "pending"
    assert task.content_draft is None
    assert pg_submit(ai_setup).id == task.id
    completed = AIWorker(
        tasks,
        StrategyTestProvider(),
        worker_id="strategy-worker",
    ).run_once()
    assert completed.verification_status == "passed"
    assert completed.human_review_status == "unreviewed"
    revision = completed.content_draft.revision
    with pytest.raises(Conflict):
        pg_confirm(ai_setup, task.id, revision)
    receipt = tasks.review(
        session.token,
        session.csrf,
        task.id,
        decision="accept",
        revision=revision,
        key="accept-strategy",
    )
    assert receipt.verification_status == "passed"
    assert pg_confirm(ai_setup, task.id, revision) == definition()


def test_pg_strategy_manual_edit_keeps_selection_after_late_output(ai_setup):  # noqa: F811
    from dragon_radar.ai.models import AIProviderResult

    tasks, _, _, session, _ = ai_setup
    task = pg_submit(ai_setup)
    started = tasks.clock()
    lease = tasks.claim("strategy-worker", lease_for=timedelta(seconds=300))
    tasks.clock = lambda: started + timedelta(seconds=121)
    template = tasks.get(session.token, task.id).content_draft
    assert template.source == "deterministic_template"
    edited_content = output(task.model_dump(mode="json")["input_manifest"])
    receipt = tasks.review(
        session.token,
        session.csrf,
        task.id,
        decision="edit",
        revision=template.revision,
        edited_content=edited_content,
        key="edit-strategy",
    )
    assert receipt.verification_status == "passed"
    completed = tasks.succeed(
        lease,
        AIProviderResult(content=edited_content, token_usage=1, cost=Decimal("0")),
        provider="strategy-test",
        model_version="v1",
        prompt_version="v1",
        latency_ms=1,
        max_tokens=10,
        max_cost=Decimal("1"),
    )
    assert completed.content_draft.revision == receipt.revision
    assert completed.content_draft.source == "human_edit"
    assert pg_confirm(ai_setup, task.id, receipt.revision) == definition()
    with pytest.raises(Conflict):
        pg_confirm(ai_setup, task.id, template.revision)


def test_pg_strategy_cancellation_rejects_late_worker(ai_setup):  # noqa: F811
    from dragon_radar.ai.models import AIProviderResult

    tasks, _, _, session, _ = ai_setup
    task = pg_submit(ai_setup)
    lease = tasks.claim("strategy-worker")
    tasks.cancel(session.token, session.csrf, task.id, key="cancel-strategy")
    with pytest.raises(Conflict):
        tasks.succeed(
            lease,
            AIProviderResult(
                content=output(task.model_dump(mode="json")["input_manifest"]),
                token_usage=1,
                cost=Decimal("0"),
            ),
            provider="strategy-test",
            model_version="v1",
            prompt_version="v1",
            latency_ms=1,
            max_tokens=10,
            max_cost=Decimal("1"),
        )
    with pytest.raises(Conflict):
        pg_confirm(ai_setup, task.id, 1)


def test_pg_strategy_revocation_blocks_confirmation_and_worker(
    ai_setup,  # noqa: F811
    repository,
):
    from factories import grant

    from dragon_radar.ai.worker import AIWorker

    tasks, _, _, session, _ = ai_setup
    task = pg_submit(ai_setup)
    completed = AIWorker(
        tasks,
        StrategyTestProvider(),
        worker_id="strategy-worker",
    ).run_once()
    revision = completed.content_draft.revision
    tasks.review(
        session.token,
        session.csrf,
        task.id,
        decision="accept",
        revision=revision,
        key="accept-strategy",
    )
    next_task = pg_submit(ai_setup, key="next-strategy")
    repository.register_source(grant(ai=False))
    with pytest.raises(Forbidden):
        pg_confirm(ai_setup, task.id, revision)
    failed = AIWorker(
        tasks,
        StrategyTestProvider(),
        worker_id="strategy-worker",
    ).run_once()
    assert failed.id == next_task.id
    assert failed.status == "failed"
    assert failed.failure["code"] == "input_forbidden"


def test_pg_strategy_failed_provider_can_be_manually_repaired(ai_setup):  # noqa: F811
    tasks, _, _, session, _ = ai_setup
    task = pg_submit(ai_setup)
    started = tasks.clock()
    lease = tasks.claim("strategy-worker")
    tasks.fail(lease, code="provider_unavailable")
    tasks.clock = lambda: started + timedelta(seconds=121)
    template = tasks.get(session.token, task.id).content_draft
    content = output(task.model_dump(mode="json")["input_manifest"])
    invalid = deepcopy(content)
    condition = invalid["inferences"][0]["definition"]["factor_conditions_json"]
    condition["conditions"][0]["factor"] = "arbitrary_sql"
    receipt = tasks.review(
        session.token,
        session.csrf,
        task.id,
        decision="edit",
        revision=template.revision,
        edited_content=invalid,
        key="invalid-edit",
    )
    assert receipt.verification_status == "failed"
    with pytest.raises(Conflict):
        tasks.review(
            session.token,
            session.csrf,
            task.id,
            decision="accept",
            revision=receipt.revision,
            key="invalid-accept",
        )
    with pytest.raises(Conflict):
        pg_confirm(ai_setup, task.id, receipt.revision)
    repaired = tasks.review(
        session.token,
        session.csrf,
        task.id,
        decision="edit",
        revision=receipt.revision,
        edited_content=content,
        key="valid-edit",
    )
    assert repaired.verification_status == "passed"
    assert tasks.get(session.token, task.id).status == "failed"
    assert pg_confirm(ai_setup, task.id, repaired.revision) == definition()
