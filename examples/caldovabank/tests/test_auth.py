import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app, store as store_dependency


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setenv("APP_ACCESS_MODE", "ip-restricted")
    monkeypatch.setenv("APP_ORIGIN", "https://test")
    app.dependency_overrides[store_dependency] = lambda: store
    with TestClient(app, base_url="https://test") as result:
        yield result
    app.dependency_overrides.clear()


def test_dashboard_has_no_login_cookie_ticket_or_session(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.url.path == "/dashboard"
    assert "IP-RESTRICTED DEMO" in response.text
    assert "set-cookie" not in response.headers
    assert client.get("/api/status").status_code == 200
    for path in ("/login", "/api/session", "/auth/logout", "/auth/redeem"):
        assert client.get(path).status_code == 404
    assert client.post("/auth/redeem", json={"ticket": "unused"}).status_code == 404


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "https://evil", "X-Caldova-Control": "1"},
    {"Origin": "null", "X-Caldova-Control": "1"},
    {"Origin": "https://test"},
    {"Origin": "https://test", "X-Caldova-Control": "wrong"},
    {"Origin": "https://test", "X-Caldova-Control": "1", "Sec-Fetch-Site": "cross-site"},
])
def test_cross_site_and_simple_form_requests_cannot_start_run(client, headers):
    assert client.post("/api/runs", json={}, headers=headers).status_code == 403
    assert client.get("/api/status").json()["phase"] == "idle"


def test_same_origin_control_request_can_start_and_cancel(client):
    headers = {"Origin": "https://test", "X-Caldova-Control": "1"}
    response = client.post("/api/runs", json={}, headers=headers)
    assert response.status_code == 202
    assert client.post(f"/api/runs/{response.json()['id']}/cancel", headers=headers).status_code == 200


@pytest.mark.parametrize("mode", ["", "public", "ticket"])
def test_missing_restricted_deployment_configuration_fails_closed(client, monkeypatch, mode):
    monkeypatch.setenv("APP_ACCESS_MODE", mode)
    headers = {
        "Origin": "https://test", "X-Caldova-Control": "1",
        "X-Forwarded-For": "66.169.187.67",
        "X-MS-CLIENT-PRINCIPAL-ID": "forged", "Authorization": "Bearer forged",
    }
    for path in ("/", "/dashboard", "/healthz", "/api/status", "/static/dashboard.js"):
        assert client.get(path, headers=headers).status_code == 503
    assert client.post("/api/runs", json={}, headers=headers).status_code == 503


def test_missing_origin_configuration_blocks_mutations(client, monkeypatch):
    monkeypatch.delenv("APP_ORIGIN")
    assert client.post("/api/runs", json={}, headers={
        "Origin": "https://test", "X-Caldova-Control": "1",
    }).status_code == 403


OPERATOR = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def entra(client, monkeypatch):
    monkeypatch.setenv("APP_ACCESS_MODE", "entra")
    monkeypatch.setenv("APP_ALLOWED_OBJECT_ID", OPERATOR)
    monkeypatch.setenv("APP_TENANT_ID", TENANT)
    monkeypatch.setenv("WEBSITE_AUTH_ENABLED", "true")
    return client


def principal_headers(oid=OPERATOR, tenant=TENANT):
    return {
        "X-MS-CLIENT-PRINCIPAL-ID": oid,
        "X-MS-CLIENT-PRINCIPAL-IDP": "aad",
        "X-MS-CLIENT-PRINCIPAL": base64.b64encode(json.dumps({
            "auth_typ": "aad",
            "claims": [{"typ": "oid", "val": oid}, {"typ": "tid", "val": tenant}],
        }).encode()).decode(),
    }


def test_entra_operator_can_view_and_control_with_existing_csrf_guards(entra):
    headers = principal_headers()
    response = entra.get("/dashboard", headers=headers)
    assert response.status_code == 200
    assert "ENTRA-PROTECTED DEMO" in response.text
    assert entra.get("/api/status", headers=headers).status_code == 200
    assert entra.post("/api/runs", headers=headers, json={}).status_code == 403
    headers.update({"Origin": "https://test", "X-Caldova-Control": "1"})
    assert entra.post("/api/runs", headers=headers, json={}).status_code == 202


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer untrusted"},
    {"X-MS-CLIENT-PRINCIPAL-ID": OPERATOR, "X-MS-CLIENT-PRINCIPAL-IDP": "aad"},
    principal_headers(oid=TENANT),
    principal_headers(tenant=OPERATOR),
    {**principal_headers(), "X-MS-CLIENT-PRINCIPAL": "not-base64"},
    {**principal_headers(), "X-MS-CLIENT-PRINCIPAL-IDP": "github"},
])
def test_entra_rejects_anonymous_invalid_and_other_identities(entra, headers):
    for path in ("/dashboard", "/api/status", "/healthz", "/static/dashboard.js"):
        assert entra.get(path, headers=headers).status_code == 403
    headers = {**headers, "Origin": "https://test", "X-Caldova-Control": "1"}
    assert entra.post("/api/runs", headers=headers, json={}).status_code == 403


@pytest.mark.parametrize("principal", [
    [], None, {"auth_typ": "github"}, {"auth_typ": "aad", "claims": None},
    {"auth_typ": "aad", "claims": [None]},
    {"auth_typ": "aad", "claims": [{"typ": "oid", "val": OPERATOR}]},
    {"auth_typ": "aad", "claims": [
        {"typ": "oid", "val": OPERATOR}, {"typ": "tid", "val": TENANT},
        {"typ": "tid", "val": OPERATOR},
    ]},
])
def test_entra_rejects_malformed_or_conflicting_claims(entra, principal):
    headers = principal_headers()
    headers["X-MS-CLIENT-PRINCIPAL"] = base64.b64encode(json.dumps(principal).encode()).decode()
    assert entra.get("/api/status", headers=headers).status_code == 403


@pytest.mark.parametrize("name,value", [
    ("APP_ALLOWED_OBJECT_ID", ""), ("APP_TENANT_ID", "invalid"),
    ("WEBSITE_AUTH_ENABLED", ""), ("WEBSITE_AUTH_ENABLED", "false"),
])
def test_entra_requires_explicit_platform_and_operator_configuration(entra, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert entra.get("/api/status", headers=principal_headers()).status_code == 503


def test_entra_supports_easyauth_claim_names(entra):
    headers = principal_headers()
    headers["X-MS-CLIENT-PRINCIPAL"] = base64.b64encode(json.dumps({
        "auth_typ": "aad", "claims": [
            {"typ": "http://schemas.microsoft.com/identity/claims/objectidentifier", "val": OPERATOR},
            {"typ": "http://schemas.microsoft.com/identity/claims/tenantid", "val": TENANT},
        ],
    }).encode()).decode()
    assert entra.get("/api/status", headers=headers).status_code == 200


def test_public_access_is_limited_to_explicitly_approved_orcas_demo(client, monkeypatch):
    monkeypatch.setenv("APP_ACCESS_MODE", "public-demo")
    assert client.get("/dashboard").status_code == 503
    monkeypatch.setenv("BANK_ENVIRONMENT", "orcas-pmteam")
    assert client.get("/dashboard").status_code == 200
    assert "PUBLIC DEMO" in client.get("/dashboard").text
    assert client.get("/api/status").status_code == 200
    assert client.post("/api/runs", json={}).status_code == 403
    assert client.post("/api/runs", json={}, headers={
        "Origin": "https://evil", "X-Caldova-Control": "1",
    }).status_code == 403
