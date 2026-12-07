from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_monitoring_models import NOW, batch, grant
from test_monitoring_repository import repo as repo


def client(repo=None, **kwargs):
    from dragon_radar.monitoring.routes import install_monitoring_routes

    app = FastAPI()
    install_monitoring_routes(app, repository=repo, **kwargs)
    install_monitoring_routes(app, repository=repo, **kwargs)
    return TestClient(app)


PARAMS = {"source_id": "licensed", "as_of": NOW.isoformat(), "publisher": "cls"}


def test_routes_zero_calculation_and_precision(repo):
    repo.ingest(batch(published=True), key="one")
    response = client(repo).get("/api/news/flash", params=PARAMS)
    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["title"] == "Licensed headline"
    assert response.headers["cache-control"] == "no-store"


def test_missing_storage_invalid_query_and_read_only(repo):
    assert client().get("/api/news/flash", params=PARAMS).status_code == 503
    test = client(repo)
    assert (
        test.get("/api/news/flash", params={**PARAMS, "unknown": 1}).status_code == 400
    )
    assert (
        test.get("/api/news/flash", params={**PARAMS, "page_size": 51}).status_code
        == 400
    )
    assert test.post("/api/news/flash").status_code in (403, 405)
    assert (
        test.get(
            "/api/news/flash?source_id=licensed&source_id=other&as_of="
            + NOW.isoformat()
        ).status_code
        == 400
    )


def test_guest_cannot_disable_sharing(repo):
    repo.require_public_sharing = False
    repo.ingest(batch(published=True, grant=grant(sharing=False)), key="one")
    assert client(repo).get("/api/news/flash", params=PARAMS).status_code == 403


def test_owner_mount_requires_session(repo):
    assert (
        client(repo, owner=True).get("/api/news/flash", params=PARAMS).status_code
        == 403
    )
