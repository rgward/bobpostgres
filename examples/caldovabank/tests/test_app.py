import pytest
from fastapi.testclient import TestClient

from app.auth import mutation_operator, operator
from app.main import app, store as store_dependency


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setenv("APP_ACCESS_MODE", "ip-restricted")
    app.dependency_overrides[store_dependency] = lambda: store
    with TestClient(app, base_url="https://test") as client:
        yield client
    app.dependency_overrides.clear()


def test_ip_restricted_routes_without_separate_login(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/login").status_code == 404
    assert client.get("/").status_code == 200
    for path in ("/dashboard", "/api/status"):
        assert client.get(path).status_code == 200
    assert client.post("/api/runs", json={}).status_code == 403


def test_app_run_cancel_reset_scope_and_real_ui(client):
    app.dependency_overrides[operator] = lambda: "op"
    app.dependency_overrides[mutation_operator] = lambda: "op"
    html = client.get("/dashboard").text
    assert '/static/theme.js' in html and "Committed transactions / sec" in html
    assert "Caldova Bank" in html and "persistent SQL connections" in html
    assert "metrics-sidebar" in html and "business-canvas" in html
    assert '<input id="clients"' not in html
    assert "2.62" not in html and "cdn" not in html.lower()
    assert client.get("/api/status").json()["phase"] == "idle"
    run = client.post("/api/runs", json={}).json()
    assert client.post("/api/runs", json={}).status_code == 409
    assert client.post("/api/maintenance", json={
        "operation": "reset", "confirmation": "other/database",
    }).status_code == 409
    assert client.post("/api/maintenance", json={
        "operation": "reset", "confirmation": "caldovabank-rg/caldova_bank",
    }).status_code == 409
    assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 200
    status = client.get("/api/status").json()
    assert status["cancel"] is True
    assert status["phase"] != "completed"
    assert client.get("/api/runs/not-a-uuid").status_code == 400
    assert client.post("/api/runs", json={"clients": "64"}).status_code == 422


def test_stock_reinitialization_requires_scope_and_accepts_video_account_count(client):
    app.dependency_overrides[mutation_operator] = lambda: "op"
    body = {"operation": "reinitialize", "rows": 1600000000,
            "confirmation": "other/database"}
    assert client.post("/api/maintenance", json=body).status_code == 409
    body["confirmation"] = "caldovabank-rg/caldova_bank"
    body["rows"] = 2147500000
    assert client.post("/api/maintenance", json=body).status_code == 409
    body["rows"] = 1600000000
    response = client.post("/api/maintenance", json=body)
    assert response.status_code == 202
    assert response.json()["rows"] == 1600000000
    assert client.post("/api/runs", json={"warmup": 0}).status_code == 409
