from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import MetaData, create_engine, select
from sqlalchemy.pool import StaticPool
from test_monitoring_models import NOW, batch, event, flash, grant

from dragon_radar.storage.repository import Conflict, Forbidden


@pytest.fixture
def repo():
    from dragon_radar.monitoring.repository import MonitoringRepository
    from dragon_radar.monitoring.tables import metadata

    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    metadata.create_all(engine)
    state = SimpleNamespace(now=NOW, grant=grant())

    class Market:
        def _source(self, connection, source_id):
            if source_id != state.grant.source_id:
                raise Forbidden("Source unavailable")
            return state.grant

        @staticmethod
        def _lock(connection, key):
            pass

    result = MonitoringRepository(
        SimpleNamespace(engine=engine),
        Market(),
        clock=lambda: state.now,
    )
    result.test_state = state
    yield result
    engine.dispose()


def read(repo, kind="flash", **kw):
    return repo.read_archive(
        kind=kind, source_id="licensed", as_of=repo.test_state.now, **kw
    )


def test_tables_explicit_registration():
    from dragon_radar.monitoring.tables import TABLES, register_tables
    from dragon_radar.storage.models import metadata as shared

    target = MetaData()
    assert len(register_tables(target)) == 5
    assert len(register_tables(target)) == 5
    assert {table.name for table in TABLES} == set(target.tables)
    # Parent may concurrently register, so do not assert its contents are absent.
    assert target is not shared


def test_missing_archive_and_idempotency(repo):
    assert read(repo)["data"] is None
    source = batch(published=True)
    assert repo.ingest(source, key="one") == repo.ingest(source, key="one")
    assert (
        read(repo, publisher="cls")["data"]["items"][0]["title"] == "Licensed headline"
    )
    with pytest.raises(Conflict):
        repo.ingest(batch((flash(title="changed"),), published=True), key="one")
    with pytest.raises(Conflict):
        repo.ingest(
            batch((flash(title="changed"),), batch_id="other", published=True),
            key="other",
        )


def test_current_and_embedded_rights_on_read_and_replay(repo):
    source = batch(published=True)
    repo.ingest(source, key="one")
    repo.test_state.grant = grant(approved=False)
    with pytest.raises(Forbidden):
        read(repo, publisher="cls")
    with pytest.raises(Forbidden):
        repo.ingest(source, key="one")
    repo.test_state.grant = grant()
    with pytest.raises(Forbidden):
        repo.ingest(batch(grant=grant(local_storage=False)), key="bad")


def test_private_and_unshared_archives_never_public(repo):
    repo.ingest(batch(published=True, grant=grant(sharing=False)), key="unshared")
    with pytest.raises(Forbidden):
        read(repo, publisher="cls")
    # Supplying an owner ID is not an authorization credential.
    with pytest.raises(TypeError):
        read(repo, owner_id="owner-1")


def test_future_cutoff_and_ingestion_watermark(repo):
    with pytest.raises(ValueError):
        repo.ingest(batch(cutoff=NOW + timedelta(seconds=1)), key="future")
    with pytest.raises(ValueError):
        repo.read_archive(
            kind="flash", source_id="licensed", as_of=NOW + timedelta(days=1)
        )
    repo.test_state.now = NOW + timedelta(hours=1)
    repo.ingest(batch(published=True), key="late")
    assert (
        repo.read_archive(
            kind="flash", source_id="licensed", as_of=NOW, publisher="cls"
        )["data"]
        is None
    )


def test_revisions_and_pinned_pagination(repo):
    first = batch(
        (flash(), flash(record_id="second", title="Second")),
        published=True,
    )
    repo.ingest(first, key="one")
    before = read(repo, publisher="cls", page_size=1)
    repo.test_state.now += timedelta(seconds=30)
    second = flash(
        revision=2,
        title="Correction",
        fetched_at=NOW + timedelta(seconds=10),
        first_available_at=NOW + timedelta(seconds=20),
    )
    repo.ingest(
        batch(
            (second,), batch_id="batch-2", cutoff=repo.test_state.now, published=True
        ),
        key="two",
    )
    assert any(
        row["title"] == "Correction"
        for row in read(repo, publisher="cls")["data"]["items"]
    )
    old = read(
        repo,
        publisher="cls",
        batch_id=before["data"]["batch_id"],
        page_size=1,
        page=2,
    )
    assert old["data"]["total"] == 2
    assert old["data"]["items"][0]["title"] != "Correction"
    historical = repo.read_archive(
        kind="flash", source_id="licensed", as_of=NOW, publisher="cls"
    )
    assert all(row["revision"] == 1 for row in historical["data"]["items"])


def test_event_stats_use_full_denominator_and_identical_filters(repo):
    from dragon_radar.monitoring.models import EventFilters

    rows = tuple(event(f"e-{i}", event_type="seal") for i in range(3)) + (
        event("sell", event_type="rapid_fall", direction="sell", security_id="S2"),
    )
    repo.ingest(batch(rows, kind="events", published=True), key="events")
    full = read(repo, "events", page_size=1)["data"]
    assert len(full["items"]) == 1
    assert full["stats"] == {"total": 4, "buy": 3, "sell": 1, "seal_break": 3}
    filtered = read(
        repo,
        "events",
        filters=EventFilters(security_id="S1"),
        page=2,
        page_size=1,
    )["data"]
    assert filtered["total"] == 3
    assert filtered["stats"] == {"total": 3, "buy": 3, "sell": 0, "seal_break": 3}
    assert filtered["items"][0]["evidence_kind"] == "calculated_observation"
    empty = read(repo, "events", filters=EventFilters(security_id="missing"))["data"]
    assert empty["stats"] == {"total": 0, "buy": 0, "sell": 0, "seal_break": 0}


def test_get_does_not_call_materializer(repo, monkeypatch):
    import dragon_radar.monitoring.repository as module

    repo.ingest(batch(published=True), key="one")
    monkeypatch.setattr(
        module,
        "materialize_views",
        lambda *a, **k: pytest.fail("Read attempted calculation"),
    )
    assert read(repo, publisher="cls")["data"]["total"] == 1


def test_revision_clock_cannot_move_backwards(repo):
    repo.ingest(batch(published=True), key="one")
    repo.test_state.now += timedelta(seconds=30)
    with pytest.raises(Conflict):
        repo.ingest(
            batch(
                (flash(revision=2, first_available_at=NOW - timedelta(seconds=9)),),
                published=True,
                batch_id="two",
                cutoff=repo.test_state.now,
            ),
            key="two",
        )


def test_private_unpublished_and_public_streams_are_isolated(repo):
    repo.ingest(batch(owner_id="private"), key="private")
    repo.ingest(batch(batch_id="public", published=True, records=()), key="public")
    assert read(repo, publisher="cls")["data"]["items"] == []


def test_financial_column_is_numeric_and_payload_preserves_decimal(repo):
    from sqlalchemy import Numeric

    from dragon_radar.monitoring.tables import monitoring_records

    repo.ingest(batch((event(),), kind="events", published=True), key="one")
    assert isinstance(monitoring_records.c.numeric_value.type, Numeric)
    with repo.database.engine.connect() as connection:
        payload = connection.scalar(select(monitoring_records.c.payload))
    assert payload["value"] == "0.05"


def test_original_text_is_denied_without_live_content_authorizer(repo):
    with pytest.raises(Forbidden):
        repo.ingest(
            batch(
                (flash(content="Original", content_license="text-license"),),
                published=True,
            ),
            key="full-text",
        )


def test_content_license_revoked_after_ingest(repo):
    approved = True
    repo.content_authorizer = lambda *args, **kwargs: approved
    repo.ingest(
        batch(
            (flash(content="Original", content_license="text-license"),), published=True
        ),
        key="full-text",
    )
    assert read(repo, publisher="cls")["data"]["items"][0]["content"] == "Original"
    approved = False
    with pytest.raises(Forbidden):
        read(repo, publisher="cls")


def test_expired_embedded_grant_cannot_be_re_materialized(repo):
    repo.ingest(
        batch(grant=grant(expires_at=NOW + timedelta(seconds=1)), published=True),
        key="old",
    )
    repo.test_state.now += timedelta(seconds=30)
    with pytest.raises(Forbidden):
        repo.ingest(
            batch((), batch_id="next", cutoff=repo.test_state.now, published=True),
            key="next",
        )


@pytest.mark.parametrize("replay_key", ["carried", "new-key"])
@pytest.mark.parametrize("dependency", ["content_license", "embedded_grant"])
def test_replay_rechecks_carried_archive_dependencies(repo, replay_key, dependency):
    from dragon_radar.monitoring.tables import monitoring_commands

    approved = True
    checks = []

    def authorize_content(connection, **kwargs):
        assert connection.in_transaction()
        assert kwargs["storage"] is True
        checks.append(kwargs["reference"])
        return approved

    repo.content_authorizer = authorize_content
    original = batch(
        (flash(content="Original", content_license="text-license"),)
        if dependency == "content_license"
        else (flash(),),
        grant=grant(expires_at=NOW + timedelta(seconds=10)),
        published=True,
    )
    repo.ingest(original, key="original")
    carried = batch((), batch_id="carried", published=True)
    archive_id = repo.ingest(carried, key="carried")
    assert repo.ingest(carried, key=replay_key) == archive_id
    # Use a fresh key for the denied existing-archive replay.
    denied_key = replay_key if replay_key == "carried" else "denied-key"
    with repo.database.engine.connect() as connection:
        before = connection.execute(select(monitoring_commands)).mappings().all()
    checks.clear()
    if dependency == "content_license":
        approved = False
        message = "Original news content license unavailable"
    else:
        repo.test_state.now += timedelta(seconds=10)
        message = "Monitoring source permission unavailable"
    with pytest.raises(Forbidden, match=message):
        repo.ingest(carried, key=denied_key)
    if dependency == "content_license":
        assert checks == ["text-license"]
    with repo.database.engine.connect() as connection:
        assert (
            connection.execute(select(monitoring_commands)).mappings().all() == before
        )


@pytest.mark.parametrize("replay_key", ["carried", "new-key"])
def test_replay_authorizes_pinned_dependencies_not_latest_records(repo, replay_key):
    approved = {"old-license", "new-license"}
    repo.content_authorizer = lambda connection, **kw: kw["reference"] in approved
    repo.ingest(
        batch(
            (flash(content="Original", content_license="old-license"),),
            published=True,
        ),
        key="original",
    )
    carried = batch((), batch_id="carried", published=True)
    repo.ingest(carried, key="carried")
    repo.ingest(
        batch(
            (flash(revision=2, content="Correction", content_license="new-license"),),
            batch_id="correction",
            published=True,
        ),
        key="correction",
    )
    approved.remove("old-license")
    with pytest.raises(Forbidden, match="Original news content license unavailable"):
        repo.ingest(carried, key=replay_key)


def test_equal_cutoff_archives_have_monotonic_order(repo):
    for revision in range(1, 12):
        repo.ingest(
            batch(
                (flash(revision=revision, title=f"Revision {revision}"),),
                batch_id=f"b{revision}",
                published=True,
            ),
            key=f"k{revision}",
        )
        assert read(repo, publisher="cls")["data"]["items"][0]["revision"] == revision


def test_owner_authorizes_again_inside_read_transaction(repo):
    from uuid import uuid4

    from dragon_radar.owner.errors import SessionUnauthorized
    from dragon_radar.owner.models import OwnerIdentity
    from dragon_radar.owner.security import OwnerContext

    identity = OwnerIdentity(
        owner_id=uuid4(),
        session_id=uuid4(),
        expires_at=NOW + timedelta(hours=1),
        origin="https://localhost:8443",
    )
    context = OwnerContext(identity, "token", None, identity.origin)

    class Owners:
        revoked = False

        def authorize_connection(self, connection, token, csrf):
            assert connection.in_transaction()
            assert token == "token"
            if self.revoked:
                raise SessionUnauthorized()
            return identity

    repo.owners = Owners()
    repo.ingest(batch(owner_id=str(identity.owner_id)), key="private")
    assert (
        read(repo, owner=context, public=False, publisher="cls")["data"]["total"] == 1
    )
    repo.owners.revoked = True
    with pytest.raises(SessionUnauthorized):
        read(repo, owner=context, public=False, publisher="cls")


def test_flash_timeline_is_bounded_to_24h_with_history_preserved(repo):
    old = flash(
        record_id="old",
        published_at=NOW - timedelta(days=2),
        fetched_at=NOW - timedelta(days=2),
        first_available_at=NOW - timedelta(days=2),
    )
    repo.ingest(batch((old, flash()), published=True), key="one")
    data = read(repo, publisher="cls")["data"]
    assert data["total"] == 1
    assert data["items"][0]["record_id"] == "article-1"


def test_event_revision_moves_counters_and_filters_together(repo):
    from dragon_radar.monitoring.models import EventFilters

    repo.ingest(batch((event(),), kind="events", published=True), key="one")
    repo.test_state.now += timedelta(seconds=30)
    repo.ingest(
        batch(
            (event(revision=2, direction="sell", event_type="rapid_fall"),),
            kind="events",
            cutoff=repo.test_state.now,
            batch_id="two",
            published=True,
        ),
        key="two",
    )
    view = read(repo, "events")["data"]
    assert view["stats"] == {"total": 1, "buy": 0, "sell": 1, "seal_break": 0}
    assert (
        read(repo, "events", filters=EventFilters(direction="buy"))["data"]["total"]
        == 0
    )


def test_latest_event_revision_does_not_resurrect_previous_day(repo):
    old = event(
        published_at=NOW - timedelta(days=1),
        fetched_at=NOW - timedelta(days=1),
        first_available_at=NOW - timedelta(days=1),
    )
    correction = event(revision=2)
    repo.ingest(
        batch((old, correction), kind="events", published=True),
        key="one",
    )
    assert read(repo, "events")["data"]["total"] == 1
    assert read(repo, "events")["data"]["items"][0]["revision"] == 2


def test_popularity_snapshot_does_not_merge_previous_ranks(repo):
    from dragon_radar.monitoring.models import PopularityRank

    base = flash().model_dump(
        exclude={"publisher", "title", "url", "content", "content_license"},
    )
    rows = tuple(
        PopularityRank(
            **{
                **base,
                "record_type": "popularity",
                "record_id": f"r{i}",
                "subject_id": f"S{i}",
                "ranking_id": "eastmoney",
                "rank": i,
                "heat": str(51 - i),
                "heat_unit": "provider-score",
            }
        )
        for i in range(1, 51)
    )
    repo.ingest(
        batch(rows, kind="popularity", ranking_id="eastmoney", published=True),
        key="one",
    )
    page = read(repo, "popularity", ranking_id="eastmoney", page_size=10, page=2)[
        "data"
    ]
    assert page["total"] == 50
    assert page["items"][0]["rank"] == 11
    assert page["items"][0]["heat"] == "40"
    repo.test_state.now += timedelta(seconds=300)
    repo.ingest(
        batch(
            (rows[0],),
            kind="popularity",
            ranking_id="eastmoney",
            batch_id="partial",
            published=True,
            complete=False,
            unavailable_reason="provider_partial",
            cutoff=repo.test_state.now,
        ),
        key="two",
    )
    assert read(repo, "popularity", ranking_id="eastmoney")["data"]["total"] == 1
    assert read(repo, "popularity", ranking_id="other")["data"] is None


def test_overseas_closed_markets_are_archived_without_outage_flag(repo):
    from test_monitoring_models import overseas

    from dragon_radar.monitoring.models import OVERSEAS_SERIES

    repo.ingest(
        batch(
            tuple(overseas(s) for s in OVERSEAS_SERIES), kind="overseas", published=True
        ),
        key="one",
    )
    result = read(repo, "overseas")
    assert result["quality_flags"] == []
    assert result["data"]["total"] == 5
    assert all(row["market_status"] == "closed" for row in result["data"]["items"])
