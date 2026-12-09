import json
import time

import pytest

from tools import japan_foundation, korea_foundation as foundation


def test_korea_foundation_parameters_preserve_sizes_and_exact_scope(monkeypatch):
    monkeypatch.setattr(foundation.japan, "cli", lambda args: [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA approved"])
    values = japan_foundation.parameters(
        foundation.CONFIG, {"workers.zip": "hash"}, foundation.SCOPE)["parameters"]
    expected = {
        "location": "koreacentral", "bankEnvironment": "koreacentral",
        "storageName": "cdbkrcbobward", "credentialsVaultName": "cdb-krc2-bobward",
        "credentialsVaultResourceGroup": "caldovabank-krc-rg", "clusterName": "caldova-bank-krc",
        "appServiceSku": "P1v3", "vmZone": "1", "dataDiskGiB": 1024,
        "dataDiskIops": 10000, "dataDiskMBps": 600, "deployDashboard": False,
    }
    for name, value in expected.items():
        assert values[name]["value"] == value


def test_korea_vault_assignment_names_are_previewable_without_changing_central():
    main = (foundation.ROOT / "infra/main.bicep").read_text()
    vault = (foundation.ROOT / "infra/vault-access.bicep").read_text()
    assert "assignmentKeys: [for i in range(0, 3): bankEnvironment == 'centralus'" in main
    assert "? identities[i].properties.principalId" in main
    assert ": identities[i].id]" in main
    assert "param assignmentKeys string[] = principalIds" in vault
    assert "guid(vault.id, assignmentKeys[i], secretRole)" in vault


@pytest.mark.parametrize("resource", ["foreign-vault", "caldova-database"])
def test_korea_foundation_refuses_existing_or_foreign_resources(monkeypatch, resource):
    def cli(args):
        if args[:2] == ["group", "show"]:
            return {"location": "koreacentral", "tags": {"environment": "koreacentral"}}
        return [{"id": foundation.SCOPE.resource_prefix + "/providers/other/" + resource}]
    monkeypatch.setattr(foundation.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="refuse replay"):
        foundation.require_unattempted()


@pytest.mark.parametrize("age,hashes", [(86401, {"a": "b"}), (0, {})])
def test_korea_foundation_invalid_proof_cannot_mutate(tmp_path, monkeypatch, age, hashes):
    path = tmp_path / "proof.json"
    path.write_text(json.dumps({"scope": foundation.SCOPE.resource_prefix,
                               "at": time.time() - age, "fingerprints": hashes}))
    monkeypatch.setattr(foundation, "PROOF", path)
    monkeypatch.setattr(japan_foundation, "verify_build", lambda: {})
    monkeypatch.setattr(foundation, "fingerprints", lambda: {"a": "b"})
    monkeypatch.setattr(foundation, "require_unattempted",
                        lambda: pytest.fail("Reached mutation after stale proof"))
    with pytest.raises(RuntimeError, match="stale"):
        foundation.provision()
