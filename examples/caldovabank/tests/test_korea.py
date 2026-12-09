import json
import time

import pytest

from tools import korea


def test_australia_allocation_selects_isolated_proof_and_bootstrap(monkeypatch):
    for name in ("SCOPE", "PROOF", "STEM", "CODE"):
        monkeypatch.setattr(korea, name, getattr(korea, name))
    korea.select_environment("australiaeast")
    assert korea.SCOPE.resource_group == "caldovabank-aue-rg"
    assert korea.PROOF.name == "australia-bootstrap-validation.json"
    assert korea.CODE == "aue"
    assert "environment=australiaeast" in korea.bootstrap_args()
    assert korea.API == "2026-10-01-preview"
    with pytest.raises(ValueError):
        korea.select_environment("centralus")
    with pytest.raises(RuntimeError, match="outside"):
        korea.japan.check_changes([{
            "resourceId": "/subscriptions/" + korea.SCOPE.subscription
            + "/resourceGroups/caldovabank-krc-rg",
            "changeType": "Create"}], korea.SCOPE)


@pytest.mark.parametrize("scope", ["caldovabank-rg", "caldovabank-jpe-rg", "caldovabank-krc-rg-other"])
def test_korea_preview_rejects_other_groups(scope):
    with pytest.raises(RuntimeError, match="outside"):
        korea.japan.check_changes([{
            "resourceId": korea.SCOPE.resource_prefix.replace("caldovabank-krc-rg", scope),
            "changeType": "Create"}], korea.SCOPE)


@pytest.mark.parametrize("change", ["Modify", "Delete", "Unsupported"])
def test_korea_preview_is_creation_only(change):
    with pytest.raises(RuntimeError, match="must not modify"):
        korea.japan.check_changes([{
            "resourceId": korea.SCOPE.resource_prefix, "changeType": change}], korea.SCOPE)


def test_korea_bootstrap_will_not_replay_existing_group(monkeypatch):
    monkeypatch.setattr(korea, "require_proof", lambda: None)
    monkeypatch.setattr(korea.japan, "cli", lambda args: True)
    with pytest.raises(RuntimeError, match="replay"):
        korea.bootstrap()


@pytest.mark.parametrize("age,hashes", [(86401, {"a": "b"}), (0, {})])
def test_korea_stale_validation_blocks_mutations(tmp_path, monkeypatch, age, hashes):
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({"scope": korea.SCOPE.resource_prefix, "at": time.time() - age,
                                "fingerprints": hashes}))
    monkeypatch.setattr(korea, "PROOF", proof)
    monkeypatch.setattr(korea, "fingerprints", lambda: {"a": "b"})
    with pytest.raises(RuntimeError, match="stale"):
        korea.require_proof()


@pytest.mark.parametrize("existing,attempted", [(True, False), (False, True)])
def test_korea_allocation_never_replays_or_touches_secrets(monkeypatch, existing, attempted):
    monkeypatch.setattr(korea, "require_proof", lambda: None)

    def cli(args):
        if args[:2] == ["group", "show"]:
            return {"location": "koreacentral", "tags": {"environment": "koreacentral"}}
        if args[:2] == ["resource", "list"]:
            return [{"name": korea.SCOPE.cluster}] if existing else []
        return [{"name": "caldova-bank-krc-allocation"}] if attempted else []

    monkeypatch.setattr(korea.japan, "cli", cli)
    monkeypatch.setattr(korea.japan, "password_reference",
                        lambda *args: pytest.fail("Touched credentials on replay"))
    with pytest.raises(RuntimeError, match="never replay"):
        korea.allocate({})


@pytest.mark.parametrize("state,reader_zone,valid", [
    ("Ready", "1", True), ("Provisioning", "1", False), ("Ready", "3", False)])
def test_korea_proof_requires_actual_ready_cross_zone_nodes(
        tmp_path, monkeypatch, state, reader_zone, valid):
    monkeypatch.setattr(korea, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    responses = {
        "": {"id": "korea", "location": "koreacentral", "properties": {
            "provisioningState": "Succeeded", "postgreSqlVersion": "17",
            "network": {"publicAccess": "Enabled"}}},
        "/pools/DefaultPool": {"properties": {
            "state": state, "provisioningState": "Succeeded", "nodeCount": 2,
            "highAvailability": {"mode": "ZoneRedundant"},
            "computeModel": {"type": "Provisioned", "computeProcessor": "Intel",
                             "computeGeneration": 1, "vCores": 8}}},
        "/pools/DefaultPool/nodes": {"value": [
            {"properties": {"role": "ReadWrite", "availabilityZone": "3"}},
            {"properties": {"role": "ReadOnly", "availabilityZone": reader_zone}}]},
        "/authentications/passwordMethod": {"properties": {"state": "Enabled"}},
        "/pools/DefaultPool/firewallRules": {"value": [{"properties": {
            "startIpAddress": "0.0.0.0", "endIpAddress": "0.0.0.0"}}]},
        "/endpoints": {"value": [{"properties": {
            "scope": "Cluster", "role": "ReadWrite",
            "fullyQualifiedDomainName": "korea.example.horizondb.azure.com"}}]},
    }

    def cli(args):
        url = args[args.index("--url") + 1]
        assert url.endswith("?api-version=2026-10-01-preview")
        suffix = url.split("/clusters/" + korea.SCOPE.cluster)[1].split("?")[0]
        return responses[suffix]

    monkeypatch.setattr(korea.japan, "cli", cli)
    if valid:
        korea.observe()
        proof = json.loads((tmp_path / ".azure/korea-allocation-proof.json").read_text())
        assert proof["sqlConnectivity"] == "not verified"
        assert proof["poolState"] == "Ready"
    else:
        with pytest.raises(RuntimeError, match="not verified"):
            korea.observe()
        assert not (tmp_path / ".azure/korea-allocation-proof.json").exists()
