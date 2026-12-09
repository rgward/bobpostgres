import json
import os
import subprocess
import sys
import types
from unittest.mock import MagicMock

import pytest

from app.environment import ENVIRONMENTS, current
from app.protocol import HA_ENABLED, ROOT


def test_existing_environment_is_unchanged_by_default(monkeypatch):
    monkeypatch.delenv("BANK_ENVIRONMENT", raising=False)
    scope = current()
    assert scope.region == "centralus"
    assert scope.resource_group == "caldovabank-rg"
    assert scope.cluster == "caldova-bank-database"
    assert scope.vault_name == "cdb-dcsdempcnmyig"
    assert scope.storage_name == "cdbdcsdempcnmyig"
    assert scope.zones == ("1", "2", "3")


@pytest.mark.parametrize("name", ["centralus", "japaneast", "koreacentral", "australiaeast"])
def test_selected_environment_cannot_address_other_environment_resources(monkeypatch, name):
    monkeypatch.setenv("BANK_ENVIRONMENT", name)
    scope = current()
    scope.check_resource(scope.resource_prefix + "/providers/Microsoft.HorizonDB/clusters/" + scope.cluster)
    other = ENVIRONMENTS["japaneast" if name == "centralus" else "centralus"]
    for prefix in (other.resource_prefix, scope.resource_prefix + "-other",
                   scope.resource_prefix.replace(scope.subscription, "another-subscription")):
        with pytest.raises(RuntimeError, match="outside"):
            scope.check_resource(prefix + "/providers/Microsoft.HorizonDB/clusters/example")


def test_unknown_environment_is_not_a_central_us_fallback(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "typo-japan")
    with pytest.raises(ValueError, match="Unknown"):
        current()


@pytest.mark.parametrize("name", ["centralus", "japaneast", "koreacentral", "australiaeast"])
def test_wrong_control_container_is_rejected_before_credential_access(monkeypatch, name):
    from app import store
    monkeypatch.setenv("BANK_ENVIRONMENT", name)
    other = ENVIRONMENTS["japaneast" if name == "centralus" else "centralus"]
    monkeypatch.setenv("BLOB_URL", other.blob_url)
    credential = MagicMock()
    monkeypatch.setattr(store, "DefaultAzureCredential", credential)
    with pytest.raises(RuntimeError, match="Control storage"):
        store.Store()
    credential.assert_not_called()


def test_japan_manifest_and_runtime_contract_agree():
    config = json.loads((ROOT / "environments/japaneast.json").read_text())
    scope = ENVIRONMENTS["japaneast"]
    assert config["subscriptionId"] == scope.subscription
    assert config["location"] == scope.region
    assert config["resourceGroup"] == scope.resource_group
    assert config["clusterName"] == scope.cluster
    assert config["vaultName"] == scope.vault_name
    assert config["storageName"] == scope.storage_name
    assert config["appServiceSku"] == "P1v3"
    assert config["scale"] == 16000
    assert scope.zones == (config["primaryZone"], config["standbyZone"], config["quorumZone"])
    assert scope.zones == ("3", "1", "2")


@pytest.mark.parametrize("environment,zones", [
    ("centralus", ["1", "2", "3"]), ("japaneast", ["3", "1", "2"]),
    ("koreacentral", ["1", "2", "3"])])
def test_ha_node_mapping_uses_the_selected_process_environment(environment, zones):
    result = subprocess.check_output([
        sys.executable, "-c",
        "import json; from app.ha import NODES; "
        "print(json.dumps([NODES[n]['zone'] for n in ('primary','standby','quorum')]))",
    ], cwd=ROOT, env={**os.environ, "BANK_ENVIRONMENT": environment}, text=True, timeout=30)
    assert json.loads(result) == zones


def test_japan_does_not_accept_central_us_maintenance_confirmation(store, monkeypatch):
    from app.main import Maintenance, maintenance
    monkeypatch.setenv("BANK_ENVIRONMENT", "japaneast")
    with pytest.raises(ValueError, match="scoped confirmation"):
        maintenance(Maintenance(operation="reset", rows=1600000000,
                                confirmation="caldovabank-rg/caldova_bank"), "op", store)
    command = maintenance(Maintenance(operation="reinitialize", rows=1600000000,
                                     confirmation="caldovabank-jpe-rg/caldova_bank"), "op", store)
    assert command["operation"] == "reinitialize"


def test_japan_vault_is_checked_before_secret_fetch(monkeypatch):
    from app import database
    monkeypatch.setenv("BANK_ENVIRONMENT", "japaneast")
    monkeypatch.setenv("TARGET", "selfhost")
    monkeypatch.setenv("DB_HOST", "database.caldova.internal")
    monkeypatch.setenv("VAULT_URL", ENVIRONMENTS["centralus"].vault_url)
    monkeypatch.setattr(database.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", ("10.42.1.10" if HA_ENABLED else "10.42.1.4", 5432)),
    ])
    vault = MagicMock()
    monkeypatch.setattr(database, "SecretClient", vault)
    with pytest.raises(RuntimeError, match="vault is outside"):
        database.connection_info(None)
    vault.assert_not_called()


def test_korea_private_connection_keeps_exact_host_and_verified_tls(monkeypatch):
    from app import database, discovery
    scope = ENVIRONMENTS["koreacentral"]
    monkeypatch.setenv("BANK_ENVIRONMENT", scope.region)
    monkeypatch.setenv("TARGET", "horizon")
    monkeypatch.setenv("DB_HOST", scope.horizon_public_host)
    monkeypatch.setenv("VAULT_URL", scope.vault_url)
    monkeypatch.setenv("DB_PASSWORD_SECRET", "horizon-db-password")
    monkeypatch.setattr(database.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", ("10.42.3.4", 5432)),
    ])
    monkeypatch.setattr(discovery, "observed_private_writer",
                        lambda store: {"addresses": ["10.42.3.4"]})
    vault = MagicMock()
    vault.return_value.get_secret.return_value.value = "test-only"
    monkeypatch.setattr(database, "SecretClient", vault)
    result = database.connection_info(None, admin=True)
    assert result["host"] == scope.horizon_public_host
    assert result["sslmode"] == "verify-full"
    assert result["dbname"] == "postgres"
    assert "hostaddr" not in result
    assert result["sslrootcert"] == "/etc/ssl/certs/ca-certificates.crt"


@pytest.mark.parametrize("host,addresses", [
    ("untrusted.example", ["20.214.144.167"]),
    ("rw.abe083572f11.koreacentral.horizondb.azure.com", ["20.214.144.167"]),
    ("rw.other.koreacentral.horizondb.azure.com", ["20.214.144.167"]),
    ("20.214.144.167", ["20.214.144.167"]),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", []),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", ["20.214.144.167"]),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", ["10.42.2.4"]),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", ["127.0.0.1"]),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", ["169.254.169.254"]),
    ("rw.bf62e08ac11c.koreacentral.horizondb.azure.com", ["20.214.144.167", "10.42.3.4"]),
])
def test_korea_private_route_rejects_unapproved_hosts_before_secrets(monkeypatch, host, addresses):
    from app import database
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    monkeypatch.setenv("TARGET", "horizon")
    monkeypatch.setenv("DB_HOST", host)
    monkeypatch.setattr(database.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", (address, 5432)) for address in addresses
    ])
    vault = MagicMock()
    monkeypatch.setattr(database, "SecretClient", vault)
    with pytest.raises(RuntimeError, match="approved"):
        database.connection_info(None)
    vault.assert_not_called()


def test_public_horizon_routes_are_explicitly_approved_and_pinned():
    assert ENVIRONMENTS["centralus"].horizon_public_host is None
    assert ENVIRONMENTS["australiaeast"].horizon_public_host is None
    assert ENVIRONMENTS["japaneast"].horizon_public_host == "rw.e713ef825b69.japaneast.horizondb.azure.com"


def test_japan_public_route_requires_exact_observed_host_and_tls(monkeypatch):
    from app import database
    scope = ENVIRONMENTS["japaneast"]
    monkeypatch.setenv("BANK_ENVIRONMENT", scope.region)
    monkeypatch.setenv("TARGET", "horizon")
    monkeypatch.setenv("DB_HOST", scope.horizon_public_host)
    monkeypatch.setenv("VAULT_URL", scope.vault_url)
    monkeypatch.setenv("DB_PASSWORD_SECRET", "horizon-db-password")
    monkeypatch.setattr(database.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", ("20.214.144.167", 5432)),
    ])
    vault = MagicMock()
    vault.return_value.get_secret.return_value.value = "test-only"
    monkeypatch.setattr(database, "SecretClient", vault)
    info = database.connection_info(None, admin=True)
    assert info["host"] == scope.horizon_public_host
    assert info["sslmode"] == "verify-full"
    monkeypatch.setenv("DB_HOST", ENVIRONMENTS["koreacentral"].horizon_public_host)
    vault.reset_mock()
    with pytest.raises(RuntimeError, match="approved azure-services"):
        database.connection_info(None, admin=True)
    vault.assert_not_called()


def test_korea_readiness_requires_private_proof_without_relaxing_vm_route(store, monkeypatch):
    from app.protocol import validate_pair
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    inventories = {target: store.read(f"health/{target}.json") for target in ("selfhost", "horizon")}
    for value in inventories.values():
        value.update(scale=13333, dataset_rows=1333300000,
                     worker_sku="Standard_E8s_v6", worker_memory_gib=64)
    horizon = inventories["horizon"]
    horizon.update(network_private=True, database_route="private-link", database_addresses=["10.42.3.4"],
                   database_host=ENVIRONMENTS["koreacentral"].horizon_public_host, tls_verified=True)
    horizon["network"]["privateEndpoint"] = {"verified": True, "addresses": ["10.42.3.4"]}
    assert not validate_pair(inventories)
    for field, value in (("tls_verified", False), ("database_host", "untrusted.example"),
                         ("network_private", False), ("database_route", "azure-services")):
        altered = {**inventories, "horizon": {**horizon, field: value}}
        assert any("private-link" in error for error in validate_pair(altered))
    for addresses in ([], ["10.42.3.5"], ["10.42.3.4", "20.214.144.167"]):
        altered = {**inventories, "horizon": {**horizon, "database_addresses": addresses}}
        assert any("approved private writer" in error for error in validate_pair(altered))
    inventories["selfhost"]["network_private"] = False
    assert any("selfhost: private" in error for error in validate_pair(inventories))


@pytest.mark.parametrize("environment", ["centralus", "japaneast"])
def test_database_bootstrap_checks_arm_resource_id_not_imds_fields(store, monkeypatch, environment):
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    from app import bootstrap, discovery
    monkeypatch.setenv("BANK_ENVIRONMENT", environment)
    scope = ENVIRONMENTS[environment]
    vm_id = scope.resource_prefix + "/providers/Microsoft.Compute/virtualMachines/caldova-database"
    monkeypatch.setenv("DATABASE_VM_ID", vm_id)
    monkeypatch.setattr("app.protocol.HA_ENABLED", False)
    monkeypatch.setattr(bootstrap.Path, "read_text", lambda path: (
        "GenuineIntel" if path.name == "cpuinfo" else "MemTotal: 67108864 kB"))
    monkeypatch.setattr(bootstrap.subprocess, "check_output", lambda *args, **kwargs: "{}")
    vm = {"id": vm_id, "location": scope.region, "properties": {
        "hardwareProfile": {"vmSize": "Standard_E8ds_v5"},
        "storageProfile": {"dataDisks": [{
            "lun": 0, "caching": "None", "managedDisk": {"id": "disk"}}]}}}

    def arm_get(store, resource_id, version):
        return vm if resource_id == vm_id else {
            "sku": {"name": "PremiumV2_LRS"}, "properties": {
                "diskSizeGB": 1024, "diskIOPSReadWrite": 10000, "diskMBpsReadWrite": 600}}

    monkeypatch.setattr(discovery, "arm_get", arm_get)
    bootstrap.database_report(store)
    assert store.read("health/database.json")["memory_gib"] == 64
    vm["id"] = vm_id.replace(scope.resource_group, "foreign-group")
    with pytest.raises(RuntimeError, match="Unexpected database VM"):
        bootstrap.database_report(store)
