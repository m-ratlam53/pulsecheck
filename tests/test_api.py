import pytest

from app.config import settings
from app.worker import Result, record

SITE = {"name": "Example", "url": "https://example.com", "interval_seconds": 30}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_login(client, monkeypatch):
    monkeypatch.setattr(settings, "app_password", "s3cret:é")
    for path in ("/", "/docs", "/openapi.json", "/api/monitors"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"].startswith("Basic")
    assert client.get("/api/monitors", auth=("me", "wrong")).status_code == 401
    bad = {"Authorization": "Basic not-base64"}
    assert client.get("/api/monitors", headers=bad).status_code == 401
    good = (b"me", "s3cret:é".encode())
    assert client.get("/api/monitors", auth=good).status_code == 200
    assert client.get("/health").status_code == 200


def test_dashboard_is_served(client):
    assert "PulseCheck" in client.get("/").text


def test_create_list_delete(client):
    created = client.post("/api/monitors", json=SITE)
    assert created.status_code == 201
    assert created.json()["is_up"] is None

    assert [m["name"] for m in client.get("/api/monitors").json()] == ["Example"]

    path = f"/api/monitors/{created.json()['id']}"
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 404
    assert client.get("/api/monitors").json() == []


@pytest.mark.parametrize(
    "change", [{"url": "ftp://example.com"}, {"interval_seconds": 1}, {"name": ""}]
)
def test_rejects_invalid_input(client, change):
    assert client.post("/api/monitors", json=SITE | change).status_code == 422


def test_uptime_and_history(client, db):
    monitor_id = client.post("/api/monitors", json=SITE).json()["id"]
    for is_up in (True, True, True, False):
        record(db, monitor_id, Result(is_up=is_up, status_code=200 if is_up else 500))

    monitor = client.get("/api/monitors").json()[0]
    assert monitor["uptime_24h"] == 75.0
    assert monitor["is_up"] is False

    checks = client.get(f"/api/monitors/{monitor_id}/checks?limit=2").json()
    assert [c["is_up"] for c in checks] == [False, True]
