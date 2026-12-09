import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.auth import operator
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_banking_dashboard_restricted_template_and_real_metric_slots(monkeypatch):
    monkeypatch.setenv("APP_ACCESS_MODE", "ip-restricted")
    app.dependency_overrides[operator] = lambda: "ui-test"
    try:
        with TestClient(app, base_url="https://test") as client:
            response = client.get("/dashboard")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    html = response.text
    assert "Caldova Bank | Transaction Processing" in html
    assert "persistent SQL connections" in html
    assert html.count('class="step"') == 12
    assert html.count('class="step-icon"') == 12
    for action in ("Update account balance", "Read account balance", "Update teller total",
                   "Update branch total", "Insert transaction history", "Commit transaction"):
        assert html.count(f'title="{action}"') == 2
    assert html.count('id="chart"') == 1
    assert 'value="64" selected' in html
    assert 'id="skip-warmup" checked disabled' in html
    assert "warm-up skipped · 300s measured" in html
    assert 'id="logout"' not in html
    assert "IP-RESTRICTED DEMO" in html
    assert "Demo only: full_page_writes=off on both databases" in html
    assert "Not production-safe" in html
    assert 'src="/static/theme.js"' in html
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert 'class="card metrics metrics-sidebar"' in html
    assert "<details" not in html
    assert "Architecture" not in html
    assert "SELF-HOSTED POSTGRESQL" in html
    for target in ("selfhost", "horizon"):
        assert f'data-cores="{target}">Cores not observed' in html
    for word in ("Shipping", "parcels", "HTTP clients", "synthetic", "Illustrative metrics"):
        assert word not in html
    assert "native pgbench" in html
    assert "Average database transaction latency" in html
    for metric in ("tps", "total", "latency", "errors"):
        assert html.count(f'data-metric="{metric}">—') == 2
        assert re.search(
            rf'data-metric="{metric}">—</span></div><small class="improvement" '
            rf'data-improvement="{metric}" hidden></small>',
            html,
        )
    assert "HorizonDB gain" in html


def test_orcas_dashboard_displays_existing_scale_and_only_verified_client_limits(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "orcas-pmteam")
    monkeypatch.setenv("APP_ACCESS_MODE", "ip-restricted")
    with TestClient(app, base_url="https://test") as client:
        response = client.get("/dashboard")
    assert response.status_code == 200
    assert 'data-scale="13,333"' in response.text
    assert "scale 13,333" in response.text
    assert 'value="128"' not in response.text
    assert "scale 16,000" not in response.text


def test_product_palette_and_slow_pulse_accessible_motion():
    css = (ROOT / "app/static/theme.css").read_text(encoding="utf-8")
    components = css[css.index("* { box-sizing"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", components)
    assert "--cp-metrics: #174a78" in css
    assert "--cp-metrics-pg: #a9d7ff" in css
    assert "--cp-metrics-hz: #70f0a6" in css
    assert "animation: transaction-pulse 24s infinite" in css
    assert "animation-delay: 15s" in css
    assert "prefers-reduced-motion: reduce" in css
    assert "grid-template-columns: minmax(0, 2fr) minmax(0, 3fr)" in css
    assert "height: clamp(220px, 34vh, 400px)" in css
    assert "grid-template-columns: minmax(0, .9fr) minmax(0, 1.6fr) 100px" in css
    assert ".improvement, .improvement-heading { grid-column: 3; text-align: right; }" in css
