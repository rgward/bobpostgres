import json
from pathlib import Path

import pytest

from app import disks, protocol
from app.environment import ENVIRONMENTS
from tools import korea_ha, korea_ha_activate, korea_runtime, non_app_benchmark


@pytest.mark.parametrize("region", ["centralus", "japaneast", "australiaeast", "koreacentral"])
def test_approved_profiles_do_not_redirect_other_regions(region):
    scope = ENVIRONMENTS[region]
    if region == "koreacentral":
        assert (scope.scale, scope.database_sku, scope.worker_sku, scope.worker_memory_gib,
                scope.disk_controller) == (13333, "Standard_E8s_v6", "Standard_E8s_v6", 64, "NVMe")
    else:
        assert (scope.scale, scope.database_sku, scope.worker_sku, scope.worker_memory_gib,
                scope.disk_controller) == (16000, "Standard_E8ds_v5", "Standard_D8ds_v5", 32, "SCSI")


@pytest.mark.parametrize("region,path", [
    ("koreacentral", "/dev/disk/azure/data/by-lun/0"),
    ("japaneast", "/dev/disk/azure/scsi1/lun0"),
    ("centralus", "/dev/disk/azure/scsi1/lun0"),
])
def test_data_disk_uses_only_controller_specific_persistent_lun(monkeypatch, region, path):
    monkeypatch.setenv("BANK_ENVIRONMENT", region)
    monkeypatch.setattr(Path, "is_block_device", lambda self: True)
    calls = []

    def output(args, **kwargs):
        calls.append(args)
        return json.dumps({"blockdevices": [{"name": path, "type": "disk", "mountpoints": [None]}]})

    monkeypatch.setattr(disks.subprocess, "check_output", output)
    assert Path(disks.data_disk()) == Path(path)
    assert Path(calls[0][-1]) == Path(path)
    assert "mkfs" not in str(calls)


def test_missing_nvme_mapping_fails_without_guessing_device_or_using_scsi(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    monkeypatch.setattr(Path, "is_block_device", lambda self: False)
    monkeypatch.setattr(disks.subprocess, "check_output", lambda *a, **k: pytest.fail("Missing LUN"))
    with pytest.raises(RuntimeError, match="azure-vm-utils"):
        disks.data_disk()


@pytest.mark.parametrize("mutation", [
    {"type": "part"}, {"name": "/dev/unapproved"},
    {"mountpoints": ["/"]}, {"mountpoints": ["/mnt"]},
    {"children": [{"name": "/dev/os-partition", "type": "part", "mountpoints": ["/"]}]},
])
def test_lun_resolution_rejects_os_temp_partitions_and_unapproved_mounts(monkeypatch, mutation):
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    monkeypatch.setattr(Path, "is_block_device", lambda self: True)
    value = {"name": "/dev/disk/azure/data/by-lun/0", "type": "disk", "mountpoints": [None],
             **mutation}
    monkeypatch.setattr(disks.subprocess, "check_output",
                        lambda *a, **k: json.dumps({"blockdevices": [value]}))
    with pytest.raises(RuntimeError, match="unpartitioned data disk"):
        disks.data_disk()


@pytest.mark.parametrize("field,value", [
    ("scale", 16000), ("worker_sku", "Standard_D8ds_v5"), ("worker_memory_gib", 32),
])
def test_korea_readiness_rejects_previous_profile_even_when_both_workers_match(
        store, monkeypatch, field, value):
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    inventories = {target: store.read(f"health/{target}.json") for target in protocol.TARGETS}
    for inv in inventories.values():
        inv.update(scale=13333, dataset_rows=1333300000, worker_sku="Standard_E8s_v6",
                   worker_memory_gib=64)
    inventories["horizon"].update(
        network_private=True, database_route="private-link", tls_verified=True,
        database_addresses=["10.42.3.4"],
        database_host=ENVIRONMENTS["koreacentral"].horizon_public_host)
    inventories["horizon"]["network"]["privateEndpoint"] = {"verified": True, "addresses": ["10.42.3.4"]}
    assert not protocol.validate_pair(inventories)
    for inv in inventories.values():
        inv[field] = value
    assert any(field.split("_")[0] in error or "worker" in error
               for error in protocol.validate_pair(inventories))


@pytest.mark.parametrize("region,scale", [("koreacentral", 13333), ("japaneast", 16000)])
def test_direct_runner_checks_selected_scale_without_relaxing_version(monkeypatch, region, scale):
    monkeypatch.setenv("BANK_ENVIRONMENT", region)
    monkeypatch.setattr(protocol, "validate_pair", lambda values: [])
    values = {target: {"phase": "checked", "inventory": {
        "server_version_num": 170011, "scale": scale}} for target in protocol.TARGETS}
    non_app_benchmark.validate_checks(values)
    values["horizon"]["inventory"]["scale"] = 16000 if scale == 13333 else 13333
    with pytest.raises(RuntimeError, match="initialized scale"):
        non_app_benchmark.validate_checks(values)
    values["horizon"]["inventory"].update(scale=scale, server_version_num=170010)
    with pytest.raises(RuntimeError, match="PostgreSQL17.11"):
        non_app_benchmark.validate_checks(values)


def test_fresh_korea_ownership_cannot_reuse_retired_korea_files(monkeypatch):
    for module, names in (
        (korea_runtime, ("SCOPE", "STEM")),
        (korea_ha, ("SCOPE", "STEM", "DEPLOYMENT", "ROUTING_DEPLOYMENT", "PROOF", "PARAMETERS", "OWNER")),
        (korea_ha_activate, ("SCOPE", "STEM", "DEPLOYMENT", "PROOF", "PARAMETERS", "OWNER")),
    ):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    korea_ha_activate.select_environment("koreacentral")
    assert korea_ha.OWNER.name == "korea-v6-ha-foundation-leases.local.json"
    assert korea_ha_activate.OWNER.name == "korea-v6-ha-activation-leases.local.json"
    assert korea_runtime.STEM == "korea-v6"
