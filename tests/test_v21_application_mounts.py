"""Exercise actual application routing, not an isolated monitoring router."""

from fastapi.testclient import TestClient

from dragon_radar.http.app import create_workbench_app
from dragon_radar.http.public_app import create_public_app
from dragon_radar.monitoring.routes import PATHS
from dragon_radar.owner.app import create_owner_app


class ArchiveSpy:
    def __init__(self):
        self.calls = []

    def read_archive(self, **kwargs):
        self.calls.append(kwargs)
        return {"data": {"items": []}, "quality_flags": []}


def test_public_and_workbench_mount_fixed_news_paths_before_article(monkeypatch):
    monkeypatch.delenv("DRAGON_DATABASE_URL", raising=False)
    for factory in (create_workbench_app, create_public_app):
        repository = ArchiveSpy()
        app = factory(monitoring_repository=repository)
        with TestClient(app) as client:
            for path, kind in PATHS.items():
                response = client.get(
                    path,
                    params={
                        "source_id": "licensed",
                        "as_of": "2026-11-25T00:00:00Z",
                        **({"publisher": "cls"} if kind == "flash" else {}),
                        **({"ranking_id": "active"} if kind == "popularity" else {}),
                    },
                )
                assert response.status_code == 200, response.text
                assert repository.calls[-1]["kind"] == kind
                assert repository.calls[-1]["public"] is True
                assert repository.calls[-1]["owner"] is None
                assert client.post(path).status_code == 403


def test_missing_monitoring_storage_returns_unavailable_not_article_error(monkeypatch):
    monkeypatch.delenv("DRAGON_DATABASE_URL", raising=False)
    for factory in (create_workbench_app, create_public_app):
        with TestClient(factory()) as client:
            for path in PATHS:
                response = client.get(path)
                assert response.status_code == 503
                assert response.json()["code"] == "STORAGE_UNAVAILABLE"


def test_owner_mounts_monitoring_and_ladder_behind_owner_gate(monkeypatch):
    monkeypatch.delenv("DRAGON_DATABASE_URL", raising=False)
    repository = ArchiveSpy()
    app = create_owner_app(monitoring_repository=repository)
    paths = {getattr(route, "path", None) for route in app.routes}
    assert set(PATHS) <= paths
    assert "/api/limit-up/ladder-summary" in paths
    assert "/api/market/fund-flow-intraday" in paths
    with TestClient(app, base_url="https://localhost:8030") as client:
        for path in PATHS:
            assert client.get(path).status_code in (401, 403, 503)
    assert not repository.calls


def test_real_owner_session_reads_local_archive_and_revocation_is_enforced(database):
    from test_monitoring_models import NOW, batch, grant

    from dragon_radar.monitoring.repository import MonitoringRepository
    from dragon_radar.monitoring.tables import metadata
    from dragon_radar.owner.repository import OwnerRepository
    from dragon_radar.storage.repository import Repository

    metadata.create_all(database.engine)
    market = Repository(database, clock=lambda: NOW)
    market.register_source(grant(sharing=False))
    owners = OwnerRepository(database, clock=lambda: NOW)
    owners.initialize()
    archive = MonitoringRepository(
        database,
        market,
        clock=lambda: NOW,
        owner_repository=owners,
        require_public_sharing=False,
    )
    archive.ingest(batch(grant=grant(sharing=False)), key="local-only")
    params = {
        "source_id": "licensed",
        "as_of": NOW.isoformat(),
        "publisher": "cls",
    }
    app = create_owner_app(
        repository=market,
        owner_repository=owners,
        monitoring_repository=archive,
    )
    origin = "https://localhost:8030"
    with TestClient(app, base_url=origin) as client:
        paired = client.post(
            "/api/owner/v1/pair",
            json={"code": owners.issue_pairing(origin)},
            headers={"Origin": origin, "X-Dragon-Owner-Pair": "1"},
        )
        assert paired.status_code == 200, paired.text
        response = client.get("/api/news/flash", params=params)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["items"][0]["title"] == "Licensed headline"
        with TestClient(
            create_public_app(
                repository=market,
                monitoring_repository=archive,
            )
        ) as public:
            assert public.get("/api/news/flash", params=params).status_code == 403
        market.revoke_source("licensed")
        assert client.get("/api/news/flash", params=params).status_code == 403
