import json
import sys

import pytest

from app.environment import ENVIRONMENTS
from app.ha import validate_empty_data
from tools import ha_activate, korea_ha_activate


def test_japan_activation_uses_separate_access_proof_and_original_lease_files(monkeypatch):
    from tools import korea_ha, korea_runtime
    for module, names in (
            (korea_ha_activate, ("SCOPE", "STEM", "DEPLOYMENT", "PARAMETERS", "PROOF", "OWNER")),
            (korea_ha, ("SCOPE", "STEM", "DEPLOYMENT", "ROUTING_DEPLOYMENT",
                        "PROOF", "PARAMETERS", "OWNER")),
            (korea_runtime, ("SCOPE", "STEM"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    korea_ha_activate.select_environment("japaneast")
    assert korea_ha_activate.SCOPE == ENVIRONMENTS["japaneast"]
    assert korea_ha_activate.OWNER.name == "japan-ha-activation-leases.local.json"
    assert korea_ha_activate.PROOF.name == "japan-ha-activation-validation.json"
    assert korea_ha_activate.DEPLOYMENT == "caldova-jpe-ha-access"
    korea_ha_activate.check_access_changes(access_changes())


def empty():
    return {"accounts": 0, "branches": 0, "tellers": 0, "history": 0,
            "sample": None, "scale": None, "version": "170011", "system_identifier": "123456789"}


def test_fresh_ha_baseline_requires_empty_tables_and_no_fake_profile():
    validate_empty_data(empty())
    for key, value in (("accounts", 1), ("branches", 16000), ("tellers", 1), ("history", 1),
                       ("scale", 16000), ("sample", "abc"), ("version", "170012"),
                       ("system_identifier", ""), ("accounts", False)):
        with pytest.raises(RuntimeError, match="exactly empty"):
            validate_empty_data(dict(empty(), **{key: value}))
    partial = empty()
    partial.pop("sample")
    with pytest.raises(RuntimeError):
        validate_empty_data(partial)


def access_changes():
    scope = korea_ha_activate.SCOPE
    prefix = scope.resource_prefix
    identities = [prefix + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/caldova-ha-" + node
                  for node in ("standby", "quorum")]
    storage = prefix + "/providers/Microsoft.Storage/storageAccounts/" + scope.storage_name
    scopes = [prefix + "/providers/Microsoft.KeyVault/vaults/" + scope.vault_name + "/secrets/ha-" + node
              for node in ("standby", "quorum")]
    scopes += [storage + "/blobServices/default/containers/packages"] * 2
    scopes += [storage + "/blobServices/default/containers/control", prefix]
    return [{"resourceId": resource, "changeType": "Create"} for resource in identities + [
        value + "/providers/Microsoft.Authorization/roleAssignments/" + str(i)
        for i, value in enumerate(scopes)]]


def test_exact_regional_ha_access_scopes_and_counts():
    values = access_changes()
    assert len(values) == 8
    korea_ha_activate.check_access_changes(values)
    for bad in (values[:-1], [*values, values[0]],
                [dict(values[0], changeType="Modify"), *values[1:]],
                [dict(values[0], resourceId=values[0]["resourceId"].replace("krc-rg", "wrong-rg")),
                 *values[1:]]):
        with pytest.raises(RuntimeError):
            korea_ha_activate.check_access_changes(bad)


def test_activation_requires_approval_before_querying_azure(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["korea-ha-activate", "activate"])
    monkeypatch.setattr(korea_ha_activate.japan, "operator", lambda *_: pytest.fail("Unapproved query"))
    with pytest.raises(ValueError, match="approval"):
        korea_ha_activate.main()


@pytest.mark.parametrize("scope", [None, ENVIRONMENTS["koreacentral"]])
def test_remote_ha_uses_selected_storage_and_sets_environment_before_module(monkeypatch, tmp_path, scope):
    import base64
    selected = scope or ENVIRONMENTS["centralus"]
    monkeypatch.setattr(ha_activate, "ROOT", tmp_path)
    (tmp_path / "dist").mkdir()
    calls = []

    def cli(args, timeout):
        calls.append(args)
        script = (tmp_path / "dist/ha-primary-quorum.local.sh").read_text()
        assert script.index("export BANK_ENVIRONMENT=" + selected.region) < script.index("-m app.ha_bootstrap")
        encoded = script.split('base64.b64decode("')[1].split('"')[0]
        assert json.loads(base64.b64decode(encoded))["blob_url"] == selected.blob_url
        return {"value": [{"message": "CALDOVA_HA_QUORUM_COMPLETE"}]}

    monkeypatch.setattr(ha_activate, "cli", cli)
    ha_activate.remote("primary", "fixture", "quorum", "a" * 64, install=True, scope=scope)
    assert calls[0][calls[0].index("-g") + 1] == selected.resource_group
    assert not list((tmp_path / "dist").iterdir())


def test_fresh_mode_cannot_be_used_in_legacy_default_environment():
    with pytest.raises(ValueError, match="Korea"):
        ha_activate.remote("primary", "fixture", "counts", "a" * 64, baseline_mode="fresh-empty")


def test_regional_reporter_exports_environment_before_importing_ha(monkeypatch, tmp_path):
    monkeypatch.setattr(ha_activate, "ROOT", tmp_path)
    (tmp_path / "dist").mkdir()

    def cli(args):
        script = (tmp_path / "dist/ha-reporter.local.sh").read_text()
        assert "'Environment=BANK_ENVIRONMENT=koreacentral'" in script
        assert args[args.index("-g") + 1] == "caldovabank-krc-rg"
        return {"value": [{"message": "CALDOVA_HA_REPORTER_COMPLETE"}]}

    monkeypatch.setattr(ha_activate, "cli", cli)
    ha_activate.configure_reporter("fixture", "a" * 64, scope=ENVIRONMENTS["koreacentral"])


def test_snapshot_preserves_null_empty_values_and_rejects_existing_data():
    assert korea_ha_activate.snapshot("CALDOVA_HA_COUNTS:" + json.dumps(empty())) == empty()
    with pytest.raises(RuntimeError):
        korea_ha_activate.snapshot("CALDOVA_HA_COUNTS:" + json.dumps(dict(empty(), history=1)))


def test_pre_quorum_recovery_requires_original_owned_unreleased_leases(monkeypatch, tmp_path):
    path = tmp_path / "owner.json"
    monkeypatch.setattr(korea_ha_activate, "OWNER", path)
    value = {"scope": korea_ha_activate.SCOPE.resource_prefix,
             "leases": {"maintenance.json": "12345678-1234-1234-1234-123456789001",
                        "active.json": "12345678-1234-1234-1234-123456789002"}}
    path.write_text(json.dumps(value))
    assert korea_ha_activate.original_owner() == value
    for bad in (dict(value, released=True), dict(value, scope="foreign"),
                dict(value, leases={"active.json": value["leases"]["active.json"]})):
        path.write_text(json.dumps(bad))
        with pytest.raises(RuntimeError):
            korea_ha_activate.original_owner()


@pytest.mark.parametrize("region,error", [("KoreaCentral", "SKU"), ("koreacentral", "SKU"),
                                         ("centralus", "outside")])
def test_worker_imds_region_comparison_is_case_insensitive_and_scope_bound(monkeypatch, region, error):
    import io
    from types import SimpleNamespace
    from app import database
    scope = ENVIRONMENTS["koreacentral"]
    monkeypatch.setenv("BANK_ENVIRONMENT", scope.region)
    value = {"location": region, "subscriptionId": scope.subscription,
             "resourceGroupName": scope.resource_group, "vmSize": "wrong-size"}
    monkeypatch.setattr(database.urllib.request, "build_opener", lambda *_: SimpleNamespace(
        open=lambda *a, **kw: io.StringIO(json.dumps(value))))
    with pytest.raises(RuntimeError, match=error):
        database.machine_inventory()
