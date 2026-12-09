import json

import pytest

from app.environment import ENVIRONMENTS
from tools import ha_activate, korea_runtime


def test_japan_runtime_selection_keeps_scope_and_proofs_isolated(monkeypatch):
    monkeypatch.setattr(korea_runtime, "SCOPE", korea_runtime.SCOPE)
    monkeypatch.setattr(korea_runtime, "STEM", korea_runtime.STEM)
    korea_runtime.select_environment("japaneast")
    assert korea_runtime.SCOPE.resource_group == "caldovabank-jpe-rg"
    assert korea_runtime.STEM == "japan"
    with pytest.raises(ValueError):
        korea_runtime.select_environment("australiaeast")


@pytest.mark.parametrize("scope", [None, ENVIRONMENTS["koreacentral"]])
def test_agent_refresh_preserves_central_defaults_and_accepts_explicit_korea(monkeypatch, tmp_path, scope):
    selected = scope or ENVIRONMENTS["centralus"]
    monkeypatch.setattr(ha_activate, "ROOT", tmp_path)
    (tmp_path / "infra").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "infra/loader.py").write_text("CONFIG='__CONFIG64__'")
    calls = []

    def cli(args):
        calls.append(args)
        script = (tmp_path / "dist/ha-refresh-horizon.local.sh").read_text()
        assert "systemctl stop caldova.service" in script
        return {"value": [{"message": "CALDOVA_HA_AGENT_COMPLETE"}]}

    monkeypatch.setattr(ha_activate, "cli", cli)
    config = {"BANK_ENVIRONMENT": selected.region, "BLOB_URL": selected.blob_url,
              "VAULT_URL": selected.vault_url}
    ha_activate.refresh_agent("horizon", config, "a" * 64, scope=scope)
    assert calls[0][calls[0].index("-g") + 1] == selected.resource_group
    assert not list((tmp_path / "dist").iterdir())


def test_agent_refresh_rejects_foreign_scope_before_remote_changes():
    central = ENVIRONMENTS["centralus"]
    with pytest.raises(RuntimeError, match="outside"):
        ha_activate.refresh_agent("horizon", {
            "BANK_ENVIRONMENT": central.region, "BLOB_URL": central.blob_url,
            "VAULT_URL": central.vault_url}, "a" * 64, scope=ENVIRONMENTS["koreacentral"])


@pytest.mark.parametrize("name,value", [
    ("active.json", {"phase": "running"}),
    ("maintenance.json", {"operation": "bootstrap", "done": False}),
    ("bootstrap/pin.json", {"server_version_num": 170011}),
    ("bootstrap/initialized-horizon.json", {"phase": "completed"}),
    ("bootstrap/horizon.json", {"phase": "failed"}),
])
def test_runtime_publication_refuses_initialized_or_active_agents(monkeypatch, name, value):
    values = {f"bootstrap/{node}.json": {"phase": "awaiting_explicit_bootstrap"}
              for node in ("database", "selfhost", "horizon")}
    monkeypatch.setattr(korea_runtime, "read", lambda _, key: values.get(key))
    korea_runtime.require_pending(None)
    values[name] = value
    with pytest.raises(RuntimeError, match="fresh|awaiting"):
        korea_runtime.require_pending(None)


@pytest.mark.parametrize("rules", [
    [], [{"properties": {"startIpAddress": "0.0.0.0", "endIpAddress": "255.255.255.255"}}],
])
def test_runtime_route_rejects_missing_or_broad_firewall(monkeypatch, rules):
    monkeypatch.setattr(korea_runtime.korea_foundation, "outputs", lambda: {})
    monkeypatch.setattr(korea_runtime.japan_foundation, "verify_primary", lambda _: {})
    monkeypatch.setattr(korea_runtime.japan, "cli", lambda args: (
        {"value": rules} if "firewallRules" in " ".join(args) else
        {"properties": {"network": {"publicAccess": "Enabled"}}}))
    with pytest.raises(RuntimeError, match="route is not verified"):
        korea_runtime.verify_route()


def test_probe_script_sets_environment_before_importing_runtime_and_keeps_read_only(monkeypatch, tmp_path):
    monkeypatch.setattr(korea_runtime, "ROOT", tmp_path)
    (tmp_path / "dist").mkdir()
    monkeypatch.setattr(korea_runtime, "verify_route", lambda: None)

    def cli(args):
        script = (tmp_path / f"dist/{korea_runtime.STEM}-public-probe.local.sh").read_text()
        assert script.index("os.environ.update") < script.index("from app.environment")
        assert "SET TRANSACTION READ ONLY" in script
        assert "database.connect(store.credential,admin=True)" in script
        assert "conn.pgconn.ssl_in_use" in script
        return {"value": [{"message": json.dumps({"proof": "read-only"})
                          + f"\nCALDOVA_{korea_runtime.STEM.upper()}_PUBLIC_TLS_SQL_VERIFIED"}]}

    monkeypatch.setattr(korea_runtime.japan, "cli", cli)
    korea_runtime.probe()
    assert not list((tmp_path / "dist").iterdir())
