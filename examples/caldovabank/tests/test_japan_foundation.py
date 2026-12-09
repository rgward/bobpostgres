import json
import time

import pytest

from tools import japan_foundation as foundation


def test_foundation_parameters_are_explicitly_japan_and_performance_sized(monkeypatch):
    monkeypatch.setattr(foundation.japan, "cli", lambda args: ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA approved"])
    result = foundation.parameters(foundation.japan.configuration(), {"workers.zip": "archive"})["parameters"]
    assert result["bankEnvironment"]["value"] == "japaneast"
    assert result["location"]["value"] == "japaneast"
    assert result["vmZone"]["value"] == "3"
    assert result["credentialsVaultResourceGroup"]["value"] == "caldovabank-jpe-rg"
    assert result["credentialsVaultName"]["value"] == "cdb-jpe2-bobward"
    assert result["appServiceSku"]["value"] == "P1v3"
    assert result["dataDiskIops"]["value"] == 10000
    assert result["dataDiskMBps"]["value"] == 600
    assert result["deployDashboard"]["value"] is True


def test_benchmark_only_parameters_exclude_dashboard_without_changing_vm_profile(monkeypatch):
    monkeypatch.setattr(foundation.japan, "cli", lambda args: ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA approved"])
    config = {**foundation.japan.configuration(), "deployDashboard": False}
    result = foundation.parameters(config, {"workers.zip": "archive"})["parameters"]
    assert result["deployDashboard"]["value"] is False
    assert result["vmZone"]["value"] == "3"
    assert result["storageName"]["value"] == "cdbjpebobward"
    assert result["dataDiskIops"]["value"] == 10000


def test_headless_request_cannot_reuse_dashboard_validation(tmp_path, monkeypatch):
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({"scope": foundation.SCOPE.resource_prefix,
                                "at": time.time(), "deployDashboard": True,
                                "fingerprints": {"source": "same"}}))
    monkeypatch.setattr(foundation, "PROOF", proof)
    monkeypatch.setattr(foundation, "verify_build", lambda: {})
    monkeypatch.setattr(foundation, "fingerprints", lambda: {"source": "same"})
    monkeypatch.setattr(foundation, "require_empty_foundation",
                        lambda: pytest.fail("Reached provisioning with wrong dashboard scope"))
    with pytest.raises(RuntimeError, match="stale"):
        foundation.provision({**foundation.japan.configuration(), "deployDashboard": False})


@pytest.mark.parametrize("keys", [[], ["PRIVATE KEY"], ["ssh-ed25519 abc", "ssh-ed25519 def"]])
def test_foundation_rejects_invalid_or_ambiguous_public_key(monkeypatch, keys):
    monkeypatch.setattr(foundation.japan, "cli", lambda args: keys)
    with pytest.raises(RuntimeError, match="public key"):
        foundation.parameters(foundation.japan.configuration(), {"workers.zip": "archive"})


@pytest.mark.parametrize("resource_type", ["Microsoft.Compute/virtualMachines", "Microsoft.Web/sites",
                                         "Microsoft.Storage/storageAccounts"])
def test_foundation_refuses_replaying_existing_resources(monkeypatch, resource_type):
    monkeypatch.setattr(foundation.japan, "cli", lambda args: {
        "location": "japaneast", "tags": {"environment": "japaneast"}})
    monkeypatch.setattr(foundation, "resources", lambda: [{
        "id": foundation.SCOPE.resource_prefix + "/providers/" + resource_type + "/existing",
        "type": resource_type}])
    with pytest.raises(RuntimeError, match="inspect instead of replaying"):
        foundation.require_empty_foundation()


def test_foundation_refuses_replaying_even_failed_deployment(monkeypatch):
    monkeypatch.setattr(foundation, "resources", lambda: [])

    def cli(args):
        if args[:2] == ["group", "show"]:
            return {"location": "japaneast", "tags": {"environment": "japaneast"}}
        return [{"name": foundation.DEPLOYMENT, "properties": {"provisioningState": "Failed"}}]

    monkeypatch.setattr(foundation.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="already attempted"):
        foundation.require_empty_foundation()


@pytest.mark.parametrize("age,fingerprints", [(86401, {"source": "same"}), (0, {"source": "different"})])
def test_foundation_stale_proof_blocks_all_mutations(tmp_path, monkeypatch, age, fingerprints):
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({"scope": foundation.SCOPE.resource_prefix,
                                "at": time.time() - age, "fingerprints": fingerprints}))
    monkeypatch.setattr(foundation, "PROOF", proof)
    monkeypatch.setattr(foundation, "verify_build", lambda: {})
    monkeypatch.setattr(foundation, "fingerprints", lambda: {"source": "same"})
    monkeypatch.setattr(foundation, "require_empty_foundation",
                        lambda: pytest.fail("Reached provisioning without valid proof"))
    with pytest.raises(RuntimeError, match="stale"):
        foundation.provision(foundation.japan.configuration())


@pytest.mark.parametrize("cores,vendor,zone,status", [
    (4, "Intel", "3", "Succeeded"), (8, "AMD", "3", "Succeeded"),
    (8, "Intel", "2", "Succeeded"), (8, "Intel", "3", "Creating")])
def test_foundation_requires_actual_approved_primary(monkeypatch, cores, vendor, zone, status):
    def cli(args):
        url = args[args.index("--url") + 1]
        assert "api-version=2026-10-01-preview" in url
        if "/nodes?" in url:
            return {"value": [{"properties": {"role": "ReadWrite", "availabilityZone": zone,
                                              }},
                              {"properties": {"role": "ReadOnly", "availabilityZone": "1"}}]}
        if "/pools/DefaultPool?" in url:
            return {"properties": {
                "state": "Ready", "provisioningState": "Succeeded", "nodeCount": 2,
                "highAvailability": {"mode": "ZoneRedundant"},
                "computeModel": {"type": "Provisioned", "computeGeneration": 1,
                                 "vCores": cores, "computeProcessor": vendor}}}
        return {"id": "cluster", "location": "japaneast",
                "properties": {"provisioningState": status}}

    monkeypatch.setattr(foundation.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="(primary is not verified|topology is not verified)"):
        foundation.verify_primary()
