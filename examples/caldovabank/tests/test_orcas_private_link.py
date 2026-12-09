import copy
import json
import time
from unittest.mock import MagicMock

import pytest

from tools import orcas_private_link as link, private_link_probe as client


def changes(stage):
    return [{"resourceId": resource, "changeType": "Create"}
            for resource in link.expected_creates(stage)]


@pytest.mark.parametrize("stage", ["network", "probe"])
def test_preview_requires_exact_isolated_creates(stage):
    link.check_changes(changes(stage), stage)
    for kind in ("Modify", "Delete", "Deploy", "NoChange", "Ignore"):
        preview = changes(stage)
        preview[0]["changeType"] = kind
        with pytest.raises(RuntimeError):
            link.check_changes(preview, stage)
    for preview in (None, [], changes(stage)[:-1], changes(stage) + [changes(stage)[0]]):
        with pytest.raises(RuntimeError):
            link.check_changes(preview, stage)


@pytest.mark.parametrize("resource", [
    link.CLUSTER_ID, link.CLUSTER_ID + "/authentications/passwordMethod",
    link.NETWORK + "virtualNetworks/not-approved",
    link.CLIENT.replace(link.GROUP, "RSETLEM-HDB-BENCHMARK-DEMO-KC"),
    link.CLIENT.replace(link.SUBSCRIPTION, "other-subscription"),
])
def test_preview_rejects_unapproved_resources(resource):
    with pytest.raises(RuntimeError):
        link.check_changes(changes("network") + [{"resourceId": resource, "changeType": "Create"}],
                           "network")


def endpoint_values():
    nic_id = link.NETWORK + "networkInterfaces/writer-nic"
    endpoint = {"id": link.ENDPOINT, "properties": {
        "provisioningState": "Succeeded", "subnet": {"id": link.VNET + "/subnets/endpoints"},
        "networkInterfaces": [{"id": nic_id}], "privateLinkServiceConnections": [{
            "properties": {"privateLinkServiceId": link.CLUSTER_ID, "groupIds": [link.CLUSTER],
                           "privateLinkServiceConnectionState": {"status": "Approved"}}}]}}
    nics = [{"id": nic_id, "properties": {"provisioningState": "Succeeded", "ipConfigurations": [{
        "properties": {"privateIPAddress": "10.74.1.4", "privateLinkConnectionProperties": {
            "groupId": link.CLUSTER, "requiredMemberName": link.CLUSTER,
            "fqdns": [link.GENERATED_HOST]}}}]}}]
    return endpoint, nics


def test_exact_writer_nic_is_required():
    endpoint, nics = endpoint_values()
    assert link.verify_endpoint(endpoint, nics) == "10.74.1.4"
    for name in ("groupId", "requiredMemberName", "fqdns"):
        changed = copy.deepcopy(nics)
        changed[0]["properties"]["ipConfigurations"][0]["properties"][
            "privateLinkConnectionProperties"][name] = [] if name == "fqdns" else "benchmark"
        with pytest.raises(RuntimeError):
            link.verify_endpoint(endpoint, changed)
    for address in ("4.230.137.101", "10.42.3.4", "10.74.2.4"):
        changed = copy.deepcopy(nics)
        changed[0]["properties"]["ipConfigurations"][0]["properties"]["privateIPAddress"] = address
        with pytest.raises(RuntimeError):
            link.verify_endpoint(endpoint, changed)
    with pytest.raises(RuntimeError):
        link.verify_endpoint(endpoint, [])


@pytest.mark.parametrize("mutation", ["state", "subnet", "cluster", "approval", "group"])
def test_endpoint_scope_and_approval_are_mandatory(mutation):
    endpoint, nics = endpoint_values()
    properties = endpoint["properties"]
    connection = properties["privateLinkServiceConnections"][0]["properties"]
    if mutation == "state":
        properties["provisioningState"] = "Failed"
    elif mutation == "subnet":
        properties["subnet"]["id"] = link.VNET + "/subnets/probe"
    elif mutation == "cluster":
        connection["privateLinkServiceId"] = link.CLUSTER_ID + "-other"
    elif mutation == "approval":
        connection["privateLinkServiceConnectionState"]["status"] = "Pending"
    else:
        connection["groupIds"] = ["benchmark"]
    with pytest.raises(RuntimeError):
        link.verify_endpoint(endpoint, nics)


def report():
    return {"host": link.HOST, "resolvedAddresses": ["10.74.1.4"], "peerAddress": "10.74.1.4",
            "sourceAddress": "10.74.2.4", "tlsVersion": "TLSv1.3", "cipher": "TLS_AES_256_GCM_SHA384",
            "certificateVerified": True, "postgresSslRequestAccepted": True,
            "sqlConnectivity": "not tested"}


def test_verified_report_requires_one_exact_complete_proof():
    content = client.MARKER + json.dumps(report())
    assert link.verify_report(content, "10.74.1.4") == report()
    for text in ("", "noise", content + "\n" + content):
        with pytest.raises(RuntimeError):
            link.verify_report(text, "10.74.1.4")
    for key, value in (("host", "foreign"), ("resolvedAddresses", ["10.74.1.5"]),
                       ("peerAddress", "4.230.137.101"), ("sourceAddress", "10.42.2.4"),
                       ("certificateVerified", False), ("postgresSslRequestAccepted", False),
                       ("tlsVersion", "TLSv1"), ("sqlConnectivity", "verified")):
        changed = {**report(), key: value}
        with pytest.raises(RuntimeError):
            link.verify_report(client.MARKER + json.dumps(changed), "10.74.1.4")


def test_dns_mismatch_blocks_before_connect(monkeypatch):
    monkeypatch.setattr(client.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("4.230.137.101", 5432))])
    connect = MagicMock()
    monkeypatch.setattr(client.socket, "create_connection", connect)
    with pytest.raises(RuntimeError, match="DNS mismatch"):
        client.probe(link.HOST, "10.74.1.4")
    connect.assert_not_called()


def test_client_verifies_tls_hostname_and_does_not_send_sql(monkeypatch):
    monkeypatch.setattr(client.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("10.74.1.4", 5432))])
    connection = MagicMock()
    connection.getpeername.return_value = ("10.74.1.4", 5432)
    connection.getsockname.return_value = ("10.74.2.4", 12345)
    connection.recv.return_value = b"S"
    connect = MagicMock()
    connect.return_value.__enter__.return_value = connection
    monkeypatch.setattr(client.socket, "create_connection", connect)
    context = MagicMock()
    secured = context.wrap_socket.return_value.__enter__.return_value
    secured.getpeername.return_value = ("10.74.1.4", 5432)
    secured.version.return_value = "TLSv1.3"
    secured.cipher.return_value = ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)
    monkeypatch.setattr(client.ssl, "create_default_context", lambda: context)
    assert client.probe(link.HOST, "10.74.1.4") == report()
    context.wrap_socket.assert_called_once_with(connection, server_hostname=link.HOST)
    connection.sendall.assert_called_once_with(b"\x00\x00\x00\x08\x04\xd2\x16\x2f")
    secured.sendall.assert_not_called()


def test_approval_and_original_ownership_block_before_create(monkeypatch, tmp_path):
    operator = MagicMock()
    monkeypatch.setattr(link.japan, "operator", operator)
    monkeypatch.setattr("sys.argv", ["orcas-private", "provision", "network"])
    with pytest.raises(ValueError, match="approval"):
        link.main()
    operator.assert_not_called()
    monkeypatch.setattr(link, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    link.save("network", "owner", {"scope": link.PREFIX})
    cli = MagicMock()
    monkeypatch.setattr(link.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="ownership"):
        link.require_unattempted("network")
    cli.assert_not_called()


@pytest.mark.parametrize("mutation", ["stale", "source", "scope", "context"])
def test_source_scope_freshness_and_live_address_are_bound(monkeypatch, tmp_path, mutation):
    monkeypatch.setattr(link, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    value = {"scope": link.PREFIX, "at": time.time(), "fingerprints": {"source": "hash"},
             "context": {"writerAddress": "10.74.1.4"}, "changes": changes("probe")}
    if mutation == "stale":
        value["at"] -= 3601
    elif mutation == "source":
        value["fingerprints"] = {}
    elif mutation == "scope":
        value["scope"] = "other"
    else:
        value["context"]["writerAddress"] = "10.74.1.5"
    link.save("probe", "validation", value)
    monkeypatch.setattr(link, "fingerprints", lambda: {"source": "hash"})
    monkeypatch.setattr(link, "context", lambda stage: {"writerAddress": "10.74.1.4"})
    with pytest.raises(RuntimeError):
        link.require_proof("probe")


def test_owner_is_persisted_before_submission_and_failure_blocks_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(link, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(link, "require_proof", lambda stage: {
        "fingerprints": {"source": "hash"}, "context": {}})
    calls = []

    def cli(args):
        calls.append(args)
        if args[:3] == ["deployment", "group", "list"]:
            return []
        assert link.path("network", "owner").exists()
        raise RuntimeError("Simulated uncertain create")

    monkeypatch.setattr(link.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="uncertain"):
        link.provision("network")
    assert sum("create" in args for args in calls) == 1
    with pytest.raises(RuntimeError, match="ownership"):
        link.provision("network")
    assert sum("create" in args for args in calls) == 1
