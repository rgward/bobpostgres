import copy
import json
from unittest.mock import MagicMock

import pytest

from app import database, discovery
from tools import korea_private as migration


def endpoint_documents():
    scope = migration.SCOPE
    nic_id = scope.resource_prefix + "/providers/Microsoft.Network/networkInterfaces/endpoint-nic"
    endpoint = {"id": migration.ENDPOINT, "properties": {
        "provisioningState": "Succeeded", "subnet": {"id": migration.SUBNET},
        "networkInterfaces": [{"id": nic_id}],
        "privateLinkServiceConnections": [{"properties": {
            "privateLinkServiceId": migration.CLUSTER, "groupIds": ["DefaultPool"],
            "privateLinkServiceConnectionState": {"status": "Approved"},
        }}],
    }}
    nic = {"id": nic_id, "properties": {"ipConfigurations": [{"properties": {
        "privateIPAddress": "10.42.3.4",
        "privateLinkConnectionProperties": {
            "groupId": "DefaultPool", "requiredMemberName": "rw",
            "fqdns": [scope.horizon_public_host],
        },
    }}]}}
    return endpoint, [nic]


def test_private_endpoint_is_bound_to_exact_cluster_subnet_writer_and_host():
    endpoint, nics = endpoint_documents()
    evidence = discovery.private_writer_endpoint(endpoint, nics, migration.SCOPE)
    assert evidence["addresses"] == ["10.42.3.4"]
    configuration = nics[0]["properties"]["ipConfigurations"][0]["properties"]
    configuration["privateLinkConnectionProperties"]["fqdns"] = [
        migration.SCOPE.horizon_public_host.replace(".horizondb.", ".privatelink.horizondb.") + "."
    ]
    assert discovery.private_writer_endpoint(endpoint, nics, migration.SCOPE) == evidence


@pytest.mark.parametrize("mutation", [
    "cluster", "subnet", "pending", "group", "reader", "hostname", "address", "nic", "duplicate",
])
def test_private_endpoint_rejects_unproven_binding(mutation):
    endpoint, nics = endpoint_documents()
    properties = endpoint["properties"]
    connection = properties["privateLinkServiceConnections"][0]["properties"]
    configuration = nics[0]["properties"]["ipConfigurations"][0]["properties"]
    if mutation == "cluster":
        connection["privateLinkServiceId"] += "-other"
    elif mutation == "subnet":
        properties["subnet"]["id"] = migration.VNET + "/subnets/workers"
    elif mutation == "pending":
        connection["privateLinkServiceConnectionState"]["status"] = "Pending"
    elif mutation == "group":
        connection["groupIds"] = ["caldova-bank-krc"]
    elif mutation == "reader":
        configuration["privateLinkConnectionProperties"]["requiredMemberName"] = "ro"
    elif mutation == "hostname":
        configuration["privateLinkConnectionProperties"]["fqdns"] = ["rw.other.horizondb.azure.com"]
    elif mutation == "address":
        configuration["privateIPAddress"] = "10.42.2.4"
    elif mutation == "nic":
        nics[0]["id"] += "-other"
    else:
        nics[0]["properties"]["ipConfigurations"].append(copy.deepcopy(
            nics[0]["properties"]["ipConfigurations"][0]))
    with pytest.raises(RuntimeError):
        discovery.private_writer_endpoint(endpoint, nics, migration.SCOPE)


def test_foreign_private_address_is_rejected_before_credentials(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", migration.SCOPE.region)
    monkeypatch.setenv("TARGET", "horizon")
    monkeypatch.setenv("DB_HOST", migration.SCOPE.horizon_public_host)
    monkeypatch.setattr(database.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", ("10.42.3.5", 5432))])
    monkeypatch.setattr(discovery, "observed_private_writer",
                        lambda store: {"addresses": ["10.42.3.4"]})
    vault = MagicMock()
    monkeypatch.setattr(database, "SecretClient", vault)
    with pytest.raises(RuntimeError, match="approved private writer"):
        database.connection_info(None)
    vault.assert_not_called()


@pytest.mark.parametrize("stage", ["endpoint", "route"])
def test_preview_only_allows_exact_new_resources(stage):
    changes = [{"resourceId": name, "changeType": "Create"}
               for name in migration.expected_creates(stage)]
    migration.check_changes(changes, stage)
    for kind in ("Modify", "Delete", "Deploy", "NoChange"):
        with pytest.raises(RuntimeError):
            migration.check_changes([{**changes[0], "changeType": kind}, *changes[1:]], stage)
    with pytest.raises(RuntimeError):
        migration.check_changes(changes + [changes[0]], stage)
    with pytest.raises(RuntimeError):
        migration.check_changes(changes + [{
            "resourceId": migration.CLUSTER.replace("caldovabank-krc-rg", "caldovabank-rg"),
            "changeType": "Ignore"}], stage)


def test_endpoint_is_staged_without_worker_dns_and_route_uses_observed_address(tmp_path, monkeypatch):
    (tmp_path / "dist").mkdir()
    monkeypatch.setattr(migration, "ROOT", tmp_path)
    migration.arguments("endpoint")
    values = json.loads((tmp_path / "dist/korea-private-endpoint.parameters.local.json").read_text())
    assert values["parameters"]["linkVnet"]["value"] is False
    assert values["parameters"]["groupId"]["value"] == "DefaultPool"
    with pytest.raises(RuntimeError, match="observed"):
        migration.arguments("route")
    migration.arguments("route", "10.42.3.4")
    route = json.loads((tmp_path / "dist/korea-private-route.parameters.local.json").read_text())
    assert route["parameters"]["writerAddress"]["value"] == "10.42.3.4"
    assert route["parameters"]["zoneName"]["value"] == migration.ZONE


def test_mutating_phases_require_explicit_approval_before_azure(monkeypatch):
    operator = MagicMock()
    monkeypatch.setattr(migration.japan, "operator", operator)
    for phase in ("endpoint", "cutover"):
        monkeypatch.setattr("sys.argv", ["korea_private", phase])
        with pytest.raises(ValueError, match="approval"):
            migration.main()
    operator.assert_not_called()


def test_original_lease_ids_are_persisted_before_acquisition_and_retained_on_failure(
        tmp_path, monkeypatch):
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(migration, "ROOT", tmp_path)
    owner_path = tmp_path / ".azure/korea-private-cutover-owner.local.json"
    acquired, released = [], []

    class Lease:
        def __init__(self, blob, lease_id):
            self.name, self.id = blob, lease_id

        def acquire(self, lease_duration):
            assert lease_duration == -1
            assert json.loads(owner_path.read_text())["leases"][self.name] == self.id
            acquired.append(self.id)

        def release(self):
            released.append(self.id)

    container = MagicMock()
    container.get_blob_client.side_effect = lambda name: name
    monkeypatch.setattr(migration, "BlobLeaseClient", Lease)
    monkeypatch.setattr(migration.non_app_benchmark, "ensure_idle", lambda container: None)
    with pytest.raises(RuntimeError, match="incomplete deployment"):
        with migration.exclusions(container, "cutover") as owner:
            owner["started"] = True
            raise RuntimeError("incomplete deployment")
    saved = json.loads(owner_path.read_text())
    assert set(saved["leases"].values()) == set(acquired)
    assert not released
    assert saved["started"] is True
    with pytest.raises(RuntimeError, match="ownership exists"):
        with migration.exclusions(container, "cutover"):
            pytest.fail("Must not reacquire or overwrite original ownership")


def test_snapshot_is_read_only_and_refresh_preserves_existing_ha_config(monkeypatch):
    bodies = []
    monkeypatch.setattr(migration, "invoke_worker",
                        lambda target, body: bodies.append((target, body)) or {})
    migration.snapshot("horizon")
    assert "SET TRANSACTION READ ONLY" in bodies[-1][1]
    assert "pgbench_history" in bodies[-1][1]
    assert "relfilenode" in bodies[-1][1]
    migration.refresh_worker("selfhost", "a" * 64)
    body = bodies[-1][1]
    assert "config.update(PACKAGE_SHA256=" in body
    assert "config.update(COMPARISON_TOPOLOGY" not in body
    assert "PACKAGE_BLOB=" in body
    assert "systemctl','stop','caldova.service" in body
    assert "systemctl','stop','patroni" not in body


def test_legacy_public_publisher_cannot_publish_new_private_runtime(monkeypatch):
    from tools import korea_runtime
    monkeypatch.setattr(korea_runtime, "SCOPE", migration.SCOPE)
    build = MagicMock()
    monkeypatch.setattr(korea_runtime.japan_foundation, "verify_build", build)
    with pytest.raises(RuntimeError, match="staged migration"):
        korea_runtime.publish()
    build.assert_not_called()


def test_exclusions_release_original_ids_only_after_verified_success(tmp_path, monkeypatch):
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(migration, "ROOT", tmp_path)
    container = MagicMock()
    container.get_blob_client.return_value.get_blob_properties.return_value.lease.status = "unlocked"
    leases = []

    def lease(blob, lease_id):
        value = MagicMock()
        value.id = lease_id
        leases.append(value)
        return value

    monkeypatch.setattr(migration, "BlobLeaseClient", lease)
    monkeypatch.setattr(migration.non_app_benchmark, "ensure_idle", lambda container: None)
    with migration.exclusions(container, "endpoint") as owner:
        owner["started"] = True
    assert len(leases) == 2
    for value in leases:
        value.acquire.assert_called_once_with(lease_duration=-1)
        value.release.assert_called_once_with()
    saved = json.loads((tmp_path / ".azure/korea-private-endpoint-owner.local.json").read_text())
    assert saved["released"] is True
    assert set(saved["leases"].values()) == {value.id for value in leases}
