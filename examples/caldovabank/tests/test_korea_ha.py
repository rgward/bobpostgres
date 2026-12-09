import copy
import sys

import pytest

from tools import korea_ha


def test_japan_ha_has_isolated_ownership_and_uses_approved_live_zones(monkeypatch):
    from tools import korea_runtime
    for module, names in (
            (korea_ha, ("SCOPE", "STEM", "DEPLOYMENT", "ROUTING_DEPLOYMENT",
                        "PROOF", "PARAMETERS", "OWNER")),
            (korea_runtime, ("SCOPE", "STEM"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    korea_ha.select_environment("japaneast")
    assert korea_ha.SCOPE.zones == ("3", "1", "2")
    assert korea_ha.OWNER.name == "japan-ha-foundation-leases.local.json"
    assert korea_ha.DEPLOYMENT == "caldova-jpe-ha-foundation"
    assert all("caldovabank-jpe-rg" in resource for resource in korea_ha.expected_resources())

    def cli(args):
        result = resource_cli(args)
        result["location"] = "japaneast"
        if args[0] == "vm":
            result["zones"] = ["1" if "caldova-database-standby" in args else "2"]
        if args[0] == "disk":
            result["zones"] = ["1"]
        return result

    monkeypatch.setattr(korea_ha.japan, "cli", cli)
    assert korea_ha.verify_resources()["infrastructure_verified"] is True


def changes():
    return [{"resourceId": resource, "changeType": "Create"}
            for resource in sorted(korea_ha.expected_resources())]


def test_exact_korea_ha_creation_contract():
    assert len(korea_ha.expected_resources()) == 11
    korea_ha.check_changes(changes())
    korea_ha.check_changes(changes() + [{
        "resourceId": korea_ha.SCOPE.resource_prefix + "/providers/Microsoft.Network/networkSecurityGroups/caldova-db-nsg",
        "changeType": "NoChange",
    }])


@pytest.mark.parametrize("action", ["Modify", "Delete", "Deploy", "Unsupported"])
def test_non_creation_ha_preview_rejected(action):
    values = changes()
    values[0]["changeType"] = action
    with pytest.raises(RuntimeError):
        korea_ha.check_changes(values)


@pytest.mark.parametrize("mutation", ["foreign", "unexpected", "missing", "duplicate", "empty"])
def test_incomplete_or_unexpected_preview_rejected(mutation):
    values = copy.deepcopy(changes())
    if mutation == "foreign":
        values[0]["resourceId"] = values[0]["resourceId"].replace("caldovabank-krc-rg", "another-rg")
        values[0]["changeType"] = "Ignore"
    elif mutation == "unexpected":
        values[0]["resourceId"] += "-unexpected"
    elif mutation == "missing":
        values.pop()
    elif mutation == "duplicate":
        values.append(values[0])
    else:
        values = []
    with pytest.raises(RuntimeError):
        korea_ha.check_changes(values)


def test_provision_requires_approval_before_azure(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["korea-ha", "provision"])
    monkeypatch.setattr(korea_ha.japan, "operator",
                        lambda *_: pytest.fail("Approval must precede Azure queries"))
    with pytest.raises(ValueError, match="approval"):
        korea_ha.main()


def test_stale_ha_proof_blocks_before_azure(monkeypatch, tmp_path):
    proof = tmp_path / "proof.json"
    proof.write_text('{"scope":"foreign","at":0}')
    monkeypatch.setattr(korea_ha, "PROOF", proof)
    monkeypatch.setattr(korea_ha.japan_foundation, "verify_build", lambda: {})
    monkeypatch.setattr(korea_ha, "fingerprints", lambda: {})
    monkeypatch.setattr(korea_ha, "require_unattempted",
                        lambda: pytest.fail("Stale proof must block before Azure"))
    with pytest.raises(RuntimeError, match="stale"):
        korea_ha.provision()


def resource_cli(args):
    if args[0] == "vm":
        standby = "caldova-database-standby" in args
        return {"location": "koreacentral", "zones": ["2" if standby else "3"],
                "hardwareProfile": {"vmSize": korea_ha.SCOPE.database_sku if standby else "Standard_D2s_v5"},
                "storageProfile": {"diskControllerType": korea_ha.SCOPE.disk_controller if standby else "SCSI"},
                "provisioningState": "Succeeded"}
    if args[0] == "disk":
        return {"location": "koreacentral", "zones": ["2"], "sku": {"name": "PremiumV2_LRS"},
                "diskSizeGB": 1024, "diskIOPSReadWrite": 10000, "diskMBpsReadWrite": 600}
    return {"location": "koreacentral", "sku": {"name": "Standard"},
            "frontendIPConfigurations": [{"privateIPAddress": "10.42.1.10"}],
            "backendAddressPools": [{"loadBalancerBackendAddresses": [
                {"ipAddress": "10.42.1.4"}, {"ipAddress": "10.42.1.5"}]}]}


def test_actual_cli_casing_and_infrastructure_not_database_readiness(monkeypatch):
    monkeypatch.setattr(korea_ha.japan, "cli", resource_cli)
    result = korea_ha.verify_resources()
    assert result["infrastructure_verified"] is True
    assert result["database_ha_verified"] is False


def test_missing_live_backend_membership_blocks_success(monkeypatch):
    def cli(args):
        value = resource_cli(args)
        if args[0] == "network":
            value["backendAddressPools"][0]["loadBalancerBackendAddresses"] = []
        return value
    monkeypatch.setattr(korea_ha.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="load balancer"):
        korea_ha.verify_resources()


def test_routing_completion_is_limited_to_existing_korea_backend():
    value = {"resourceId": korea_ha.SCOPE.resource_prefix +
             "/providers/Microsoft.Network/loadBalancers/caldova-postgres-ha/backendAddressPools/databases",
             "changeType": "Modify"}
    korea_ha.check_routing_changes([value])
    for invalid in ([], [value, value], [dict(value, changeType="Delete")],
                    [dict(value, resourceId=value["resourceId"] + "-other")]):
        with pytest.raises(RuntimeError):
            korea_ha.check_routing_changes(invalid)


def test_backend_completion_precedes_actual_verification():
    import inspect
    source = inspect.getsource(korea_ha.provision)
    assert source.index("complete_routing()") < source.index("evidence = verify_resources()")
