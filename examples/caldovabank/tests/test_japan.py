import json
import time

import pytest

from tools import japan


@pytest.mark.parametrize("change_type", ["Create", "NoChange", "Ignore"])
def test_japan_preview_accepts_only_isolated_scope(change_type):
    japan.check_changes([{
        "resourceId": japan.SCOPE.resource_prefix + "/providers/Microsoft.KeyVault/vaults/" + japan.SCOPE.vault_name,
        "changeType": change_type,
    }])


@pytest.mark.parametrize("resource_id,change_type", [
    ("/subscriptions/other/resourceGroups/caldovabank-jpe-rg", "Create"),
    (japan.SCOPE.resource_prefix.replace("caldovabank-jpe-rg", "caldovabank-rg"), "Create"),
    (japan.SCOPE.resource_prefix + "-other", "Create"),
    (japan.SCOPE.resource_prefix, "Modify"),
    (japan.SCOPE.resource_prefix, "Delete"),
    (japan.SCOPE.resource_prefix, "Unsupported"),
])
def test_japan_preview_refuses_existing_resource_changes_and_foreign_scope(resource_id, change_type):
    with pytest.raises(RuntimeError):
        japan.check_changes([{"resourceId": resource_id, "changeType": change_type}])


@pytest.mark.parametrize("age,hashes", [(0, {"source": "different"}), (86401, {"source": "expected"})])
def test_japan_bootstrap_requires_current_validation(tmp_path, monkeypatch, age, hashes):
    path = tmp_path / "proof.json"
    path.write_text(json.dumps({"scope": japan.SCOPE.resource_prefix,
                               "at": time.time() - age, "fingerprints": hashes}))
    monkeypatch.setattr(japan, "PROOF", path)
    monkeypatch.setattr(japan, "fingerprints", lambda: {"source": "expected"})
    with pytest.raises(RuntimeError, match="stale"):
        japan.require_proof()


def test_existing_japan_group_blocks_bootstrap_replay(monkeypatch):
    monkeypatch.setattr(japan, "require_proof", lambda: None)
    calls = []

    def cli(args):
        calls.append(args)
        assert args[:2] == ["group", "exists"]
        return True

    monkeypatch.setattr(japan, "cli", cli)
    with pytest.raises(RuntimeError, match="will not be replayed"):
        japan.provision_bootstrap()
    assert len(calls) == 1


def test_existing_japan_cluster_blocks_allocation_and_secret_changes(monkeypatch):
    monkeypatch.setattr(japan, "require_proof", lambda: None)

    def cli(args):
        if args[:2] == ["group", "show"]:
            return {"location": "japaneast", "tags": {"environment": "japaneast"}}
        assert args[:2] == ["resource", "list"]
        return [{"name": "caldova-bank-jpe"}]

    monkeypatch.setattr(japan, "cli", cli)
    monkeypatch.setattr(japan, "password_reference", lambda *args: pytest.fail("Touched credentials"))
    with pytest.raises(RuntimeError, match="never replay"):
        japan.allocate(japan.configuration())


def test_japan_allocation_uses_dedicated_new_api_template_and_secure_reference(monkeypatch):
    monkeypatch.setattr(japan, "require_proof", lambda: None)
    reference = {"reference": {"keyVault": {"id": "isolated-vault"},
                               "secretName": "horizon-db-password"}}
    monkeypatch.setattr(japan, "password_reference", lambda config: reference)
    deployments = []

    def cli(args):
        if args[:2] == ["group", "show"]:
            return {"location": "japaneast", "tags": {"environment": "japaneast"}}
        if args[:2] == ["resource", "list"]:
            return []
        assert args[:2] == ["deployment", "group"]
        assert args[args.index("--template-file") + 1] == str(
            japan.ROOT / "infra/japan-horizon.bicep")
        path = args[args.index("--parameters") + 1]
        parameters = json.loads(japan.Path(path[1:]).read_text())["parameters"]
        assert parameters["administratorPassword"] == reference
        deployments.append(args[2])
        if args[2] == "what-if":
            return {"changes": [{"resourceId": japan.SCOPE.resource_prefix,
                                 "changeType": "Create"}]}
        return {"properties": {"provisioningState": "Succeeded"}}

    monkeypatch.setattr(japan, "cli", cli)
    japan.allocate(japan.configuration())
    assert deployments == ["validate", "what-if", "create"]
    assert not (japan.ROOT / "dist/japan-horizon-parameters.local.json").exists()


def test_japan_template_uses_only_new_api_and_explicit_ha_contract():
    source = (japan.ROOT / "infra/japan-horizon.bicep").read_text()
    assert source.count("@2026-10-01-preview") == 4
    assert "2026-01-20-preview" not in source
    for expected in ("postgreSqlVersion: '17'", "computeProcessor: 'Intel'",
                     "computeGeneration: 1", "vCores: 8", "nodeCount: 2",
                     "mode: 'ZoneRedundant'", "name: 'passwordMethod'",
                     "publicAccess: 'Enabled'", "parameterGroupResourceId:",
                     "'default_pg17'",
                     "administratorLoginPassword: administratorPassword"):
        assert expected in source


def test_japan_runtime_reads_nodes_and_new_network_shape(store, monkeypatch):
    from app import discovery
    monkeypatch.setenv("BANK_ENVIRONMENT", "japaneast")
    monkeypatch.setenv("HORIZON_ID", "/bank")
    monkeypatch.setattr(discovery, "HA_ENABLED", True)
    store.write("bootstrap/capabilities.json", {"value": [{
        "location": "japaneast", "poolCapabilities": {"supportedProcessors": [{
            "name": "Intel", "supportedGenerations": [{
                "computeGeneration": 1, "supportedComputeModels": [{
                    "type": "Provisioned", "supportedComputeSizes": [{
                        "vCores": 8, "memoryPerVCoreInMb": 8192}]}]}]}]}}]})

    def arm_get(store, resource, version):
        assert version == "2026-10-01-preview"
        assert "/replicas" not in resource
        if resource.endswith("/nodes"):
            return {"value": [
                {"properties": {"role": "ReadWrite", "availabilityZone": "3"}},
                {"properties": {"role": "ReadOnly", "availabilityZone": "1"}}]}
        if resource.endswith("/DefaultPool"):
            return {"properties": {
                "state": "Ready", "provisioningState": "Succeeded", "nodeCount": 2,
                "highAvailability": {"mode": "ZoneRedundant"},
                "computeModel": {"type": "Provisioned", "computeProcessor": "Intel",
                                 "computeGeneration": 1, "vCores": 8}}}
        if resource.endswith("/firewallRules"):
            return {"value": [{"properties": {
                "startIpAddress": "0.0.0.0", "endIpAddress": "0.0.0.0"}}]}
        return {"location": "japaneast", "properties": {"network": {"publicAccess": "Enabled"}}}

    monkeypatch.setattr(discovery, "arm_get", arm_get)
    result = discovery.hardware(store, "horizon")
    assert result["cores"] == 8 and result["memory_gib"] == 64
    assert result["replicas"] == 1 and result["compute_ha"] is True
    assert result["ha"]["primary_zone"] == "3" and result["ha"]["standby_zone"] == "1"
    assert result["network"] == {"publicAccess": "Enabled", "azureServicesAllowed": True}


@pytest.mark.parametrize("state,mode,zone,role,count", [
    ("Updating", "ZoneRedundant", "2", "ReadOnly", 2),
    ("Ready", "AnyZone", "2", "ReadOnly", 2),
    ("Ready", "ZoneRedundant", "1", "ReadOnly", 2),
    ("Ready", "ZoneRedundant", "2", "Unassigned", 2),
    ("Ready", "ZoneRedundant", "2", "ReadOnly", 1),
])
def test_japan_nodes_do_not_invent_health_from_roles(state, mode, zone, role, count):
    from app.discovery import validate_horizon_nodes
    nodes = [{"properties": {"role": "ReadWrite", "availabilityZone": "1"}},
             {"properties": {"role": role, "availabilityZone": zone}}]
    pool = {"properties": {
        "state": state, "provisioningState": "Succeeded", "nodeCount": count,
        "highAvailability": {"mode": mode}}}
    with pytest.raises(RuntimeError, match="topology"):
        validate_horizon_nodes(nodes, pool, True, ("1", "2"))
