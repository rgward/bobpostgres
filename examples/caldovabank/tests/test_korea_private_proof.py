import copy
import json
import time
from unittest.mock import MagicMock

import pytest

from tools import korea_private_proof as proof


@pytest.fixture
def restore_target(monkeypatch):
    for name in ("TARGET", "SUBSCRIPTION", "GROUP", "CLUSTER", "PREFIX", "CLUSTER_ID",
                 "PROOF", "OWNER", "ACTUAL", "DEPLOYMENT"):
        monkeypatch.setattr(proof, name, getattr(proof, name))


def changes():
    return [{"resourceId": name, "changeType": "Create"} for name in (
        proof.PREFIX, proof.CLUSTER_ID, proof.CLUSTER_ID + "/pools/benchmark")]


def test_preview_only_allows_the_empty_new_allocation():
    proof.check_changes(changes())
    proof.check_changes(changes() + [{
        "resourceId": proof.PREFIX + "/providers/Microsoft.Resources/deployments/caldova-krc-pl-allocation",
        "changeType": "Create",
    }])


@pytest.mark.parametrize("kind", ["Modify", "Delete", "Deploy", "NoChange"])
def test_missing_or_changed_new_resource_blocks_validation(kind):
    values = changes()
    values[1]["changeType"] = kind
    with pytest.raises(RuntimeError):
        proof.check_changes(values)


@pytest.mark.parametrize("resource", [
    proof.CLUSTER_ID.replace("caldovabank-krc-pl-rg", "caldovabank-krc-rg"),
    proof.CLUSTER_ID + "/authentications/passwordMethod",
    proof.CLUSTER_ID + "/pools/DefaultPool",
    proof.PREFIX + "/providers/Microsoft.Network/privateEndpoints/unobserved",
])
def test_preview_blocks_old_korea_and_unapproved_later_stages(resource):
    with pytest.raises(RuntimeError):
        proof.check_changes(changes() + [{"resourceId": resource, "changeType": "Create"}])


def test_preview_rejects_empty_duplicates_and_foreign_subscriptions():
    for values in ([], None, changes() + [changes()[0]], [{
        "resourceId": proof.CLUSTER_ID.replace(proof.SUBSCRIPTION, "other"),
        "changeType": "Ignore",
    }]):
        with pytest.raises(RuntimeError):
            proof.check_changes(values)


def test_group_exists_blocks_before_build_or_provider_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(proof, "OWNER", tmp_path / "owner.json")
    cli = MagicMock(return_value=True)
    monkeypatch.setattr(proof.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="already exists"):
        proof.validate()
    assert cli.call_count == 1


def test_validation_never_provisions_and_persists_exact_fingerprints(tmp_path, monkeypatch):
    monkeypatch.setattr(proof, "OWNER", tmp_path / "owner.json")
    calls = []

    def cli(args):
        calls.append(args)
        if args[:2] == ["group", "exists"]:
            return False
        if args[:3] == ["deployment", "sub", "list"]:
            return []
        if "what-if" in args:
            return {"changes": copy.deepcopy(changes())}
        return {"error": None}

    monkeypatch.setattr(proof.japan, "cli", cli)
    monkeypatch.setattr(proof, "fingerprints", lambda: {"controller": "source-hash"})
    monkeypatch.setattr(proof, "PROOF", tmp_path / "validation.json")
    proof.validate()
    value = json.loads(proof.PROOF.read_text())
    assert value["scope"] == proof.PREFIX
    assert value["fingerprints"] == {"controller": "source-hash"}
    assert value["publicAccess"] == "Disabled"
    assert value["privateLink"] == "not deployed or proven"
    assert all(not {"create", "delete", "update", "set"} & set(args) for args in calls)
    assert all("--subscription" in args or args[:2] == ["bicep", "build"] for args in calls)


def test_provision_requires_explicit_approval_before_azure(monkeypatch):
    operator = MagicMock()
    monkeypatch.setattr(proof.japan, "operator", operator)
    monkeypatch.setattr("sys.argv", ["private-proof", "provision"])
    with pytest.raises(ValueError, match="approval"):
        proof.main()
    operator.assert_not_called()


@pytest.mark.parametrize("mutation", ["stale", "source", "scope"])
def test_provision_requires_fresh_exact_source_proof(tmp_path, monkeypatch, mutation):
    document = {"scope": proof.PREFIX, "at": time.time(),
                "fingerprints": {"source": "hash"}, "changes": changes()}
    if mutation == "stale":
        document["at"] -= 3601
    elif mutation == "source":
        document["fingerprints"] = {"source": "old"}
    else:
        document["scope"] = document["scope"].replace("-pl-rg", "-rg")
    monkeypatch.setattr(proof, "PROOF", tmp_path / "proof.json")
    proof.PROOF.write_text(json.dumps(document))
    monkeypatch.setattr(proof, "fingerprints", lambda: {"source": "hash"})
    with pytest.raises(RuntimeError, match="Fresh"):
        proof.require_proof()


def test_original_submission_is_saved_before_create_and_failure_cannot_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(proof, "OWNER", tmp_path / "owner.json")
    monkeypatch.setattr(proof, "require_proof", lambda: {"fingerprints": {"source": "hash"}})
    calls = []

    def cli(args):
        calls.append(args)
        if args[:2] == ["group", "exists"]:
            return False
        if args[:3] == ["deployment", "sub", "list"]:
            return []
        assert json.loads(proof.OWNER.read_text())["deployment"] == proof.DEPLOYMENT
        raise RuntimeError("provider failed")

    monkeypatch.setattr(proof.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="provider failed"):
        proof.provision()
    with pytest.raises(RuntimeError, match="ownership exists"):
        proof.provision()
    assert sum(args[:3] == ["deployment", "sub", "create"] for args in calls) == 1


def allocation_values():
    return {
        "cluster": {"id": proof.CLUSTER_ID, "location": "koreacentral", "properties": {
            "state": "Ready", "provisioningState": "Succeeded", "postgreSqlVersion": "17",
            "network": {"publicAccess": "Disabled"},
            "readWritePool": {"designatedPoolResourceId": proof.CLUSTER_ID + "/pools/benchmark"}}},
        "pool": {"id": proof.CLUSTER_ID + "/pools/benchmark", "properties": {
            "provisioningState": "Succeeded", "state": "Ready", "nodeCount": 2,
            "computeModel": {"type": "Provisioned", "computeProcessor": "Intel",
                             "computeGeneration": 1, "vCores": 8},
            "highAvailability": {"mode": "ZoneRedundant"}}},
        "nodes": {"value": [{"properties": {"role": role, "availabilityZone": zone}}
                            for role, zone in (("ReadWrite", "2"), ("ReadOnly", "3"))]},
        "endpoints": {"value": [{"properties": {"scope": "Cluster", "role": "ReadWrite",
            "associatedResourceId": proof.CLUSTER_ID,
            "fullyQualifiedDomainName": "writer.rw.test.koreacentral.horizondb.azure.com"}}]},
        "privateLinkResources": {"value": [{"properties": {
            "groupId": proof.CLUSTER, "requiredMembers": [proof.CLUSTER],
            "requiredZoneNames": ["privatelink.horizondb.azure.com"]}}]},
    }


def test_actual_allocation_does_not_claim_private_or_sql_connectivity():
    result = proof.allocation_evidence(allocation_values())
    assert result["allocationVerified"] is True
    assert result["primaryZone"] == "2"
    assert result["privateLinkConnectivity"] == result["sqlConnectivity"] == "not tested"


@pytest.mark.parametrize("mutation", ["public", "cores", "zones", "group", "writer", "foreign"])
def test_actual_wrong_or_legacy_private_contract_blocks_next_stage(mutation):
    values = allocation_values()
    if mutation == "public":
        values["cluster"]["properties"]["network"]["publicAccess"] = "Enabled"
    elif mutation == "cores":
        values["pool"]["properties"]["computeModel"]["vCores"] = 16
    elif mutation == "zones":
        values["nodes"]["value"][1]["properties"]["availabilityZone"] = "2"
    elif mutation == "group":
        values["privateLinkResources"]["value"][0]["properties"]["groupId"] = "DefaultPool"
    elif mutation == "writer":
        values["endpoints"]["value"][0]["properties"]["role"] = "ReadOnly"
    else:
        values["cluster"]["id"] = proof.CLUSTER_ID + "-other"
    with pytest.raises(RuntimeError):
        proof.allocation_evidence(values)


def test_orcas_scope_has_separate_names_owner_and_explicit_parameters(restore_target):
    original = (proof.PREFIX, proof.OWNER, proof.PROOF, proof.ACTUAL)
    proof.select_target("orcas-pmteam")
    assert proof.SUBSCRIPTION == "5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30"
    assert proof.GROUP == "caldovabank-krc-orcas-pl-rg"
    assert proof.CLUSTER == "caldova-bank-krc-orcas-pl"
    assert all(value != old for value, old in zip(
        (proof.PREFIX, proof.OWNER, proof.PROOF, proof.ACTUAL), original))
    args = proof.arguments()
    assert args[args.index("--subscription") + 1] == proof.SUBSCRIPTION
    assert args[-1] == "target=orcas-pmteam"
    proof.check_changes(changes())
    with pytest.raises(RuntimeError):
        proof.check_changes(changes() + [{"resourceId": original[0], "changeType": "Create"}])
    proof.select_target("azure-sql")
    assert (proof.PREFIX, proof.OWNER, proof.PROOF, proof.ACTUAL) == original


def test_unknown_target_cannot_fall_back_to_an_existing_environment():
    with pytest.raises(ValueError):
        proof.select_target("orcas-typo")


def test_orcas_operator_check_uses_selected_subscription(monkeypatch, restore_target):
    operator, validate = MagicMock(), MagicMock()
    monkeypatch.setattr(proof.japan, "operator", operator)
    monkeypatch.setattr(proof, "validate", validate)
    monkeypatch.setattr("sys.argv", ["private-proof", "validate", "--target", "orcas-pmteam"])
    proof.main()
    assert operator.call_args.args[1].subscription == "5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30"
    validate.assert_called_once_with()


def test_orcas_requires_private_feature_before_allocation_checks(monkeypatch, restore_target, tmp_path):
    proof.select_target("orcas-pmteam")
    monkeypatch.setattr(proof, "OWNER", tmp_path / "owner.json")
    cli = MagicMock(return_value="Pending")
    monkeypatch.setattr(proof.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="Registered"):
        proof.require_absent()
    assert cli.call_count == 1
    assert cli.call_args.args[0][:2] == ["feature", "show"]
