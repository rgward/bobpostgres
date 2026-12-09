import copy
import json
import types
import uuid
from unittest.mock import MagicMock

import pytest

from tools import bare_postgres_data as data, orcas_bare_postgres as control

LOAD_ID = "6a0ad928-2a80-4d97-8171-9efb0bfb18de"


def request():
    return {"runId": LOAD_ID, "environment": "koreacentral", "host": data.node.HOST,
            "address": data.node.FRONTEND, "database": data.node.DATABASE, "user": "caldova",
            "scale": 13333, "binarySha256": data.BINARY_HASH, "workloadSha256": data.WORKLOAD_HASH,
            "credential": "encrypted-fixture"}


@pytest.mark.parametrize("key,value", [
    ("environment", "centralus"), ("host", "unapproved.internal"), ("address", "10.74.4.4"),
    ("database", "caldova_bank"), ("user", "postgres"), ("scale", 16000), ("scale", True),
    ("runId", "not-a-uuid"), ("binarySha256", "foreign"), ("workloadSha256", "foreign"),
    ("credential", ""),
])
def test_first_load_request_rejects_any_target_scale_release_or_ownership_drift(key, value):
    value_request = request()
    value_request[key] = value
    with pytest.raises(ValueError):
        data.validate_request(value_request)
    data.validate_request(request())


def test_actual_pg17_account_progress_format_is_parsed_without_changing_running_job():
    assert data.generation_progress(
        "657756500 of 1333300000 tuples (49%) of pgbench_accounts done (elapsed 430.02 s, remaining 441.65 s)") == {
            "generatedAccounts": 657756500, "generationTarget": 1333300000, "generationPercent": 49}
    assert data.generation_progress("creating primary keys...") == {}


@pytest.fixture
def prepared(monkeypatch, tmp_path):
    import psycopg

    monkeypatch.setattr(data, "ROOT", tmp_path)
    ca = tmp_path / "ca.crt"
    ca.write_text("public-fixture-ca")
    monkeypatch.setattr(data, "CA", ca)
    (tmp_path / "initialize-request.json").write_text(json.dumps(request()))
    monkeypatch.setattr(data, "idle_other_units", MagicMock())
    inventory = {"binarySha256": data.BINARY_HASH, "workloadSha256": data.WORKLOAD_HASH,
                 "pgbenchVersion": "pgbench (PostgreSQL) 17.11", "cpus": 8, "memoryGiB": 62.7}
    monkeypatch.setattr(data.client, "inventory", MagicMock(return_value=inventory))
    decrypt = MagicMock(return_value="private-fixture-password")
    monkeypatch.setattr(data.client, "decrypt", decrypt)
    monkeypatch.setattr(data.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, (data.node.FRONTEND, 5432))])
    monkeypatch.setattr(data.os, "dup", lambda value: value)
    network = MagicMock()
    network.getpeername.return_value = (data.node.FRONTEND, 5432)
    network.getsockname.return_value = (data.node.CLIENT, 12345)
    socket = MagicMock()
    socket.return_value.__enter__.return_value = network
    monkeypatch.setattr(data.socket, "socket", socket)
    connection = MagicMock()
    connection.pgconn.ssl_in_use = True
    connection.execute.return_value.fetchone.side_effect = [
        (170011, False, "on", "on", "on", data.node.DATABASE, "caldova"), (True,), (0,)]
    connect = MagicMock()
    connect.return_value.__enter__.return_value = connection
    monkeypatch.setattr(psycopg, "connect", connect)

    def counts(conn, state, progress):
        assert conn is connection
        state.update(counts=copy.deepcopy(data.client.EXPECTED_COUNTS), primaryKeysVerified=True)
        progress(state)

    verify = MagicMock(side_effect=counts)
    monkeypatch.setattr(data.client, "verify_counts", verify)
    native = MagicMock()
    monkeypatch.setattr(data.pgbench, "native_process", native)
    return types.SimpleNamespace(root=tmp_path, network=network, connection=connection,
                                 native=native, connect=connect, decrypt=decrypt, verify=verify)


@pytest.mark.parametrize("exit_code", [0, 2])
def test_first_load_is_exact_owned_stock_command_with_private_environment_and_preserved_failure(prepared, exit_code):
    def native(info, args, stop, timeout, receive, options):
        assert info["host"] == data.node.HOST
        assert info["dbname"] == data.node.DATABASE
        assert info["user"] == "caldova"
        assert info["sslmode"] == "verify-full"
        assert args == [str(data.client.ROOT / "pgbench"), "--initialize", "--init-steps=dtgvp",
                        "--fillfactor=100", "--quiet", "--scale=13333"]
        assert timeout == 21600
        assert options == "-c statement_timeout=21600000 -c lock_timeout=10000"
        assert not stop.is_set()
        receive("1333300000 of 1333300000 tuples (100%) done (elapsed 20.00 s, remaining 0.00 s)")
        return exit_code, "native summary", False

    prepared.native.side_effect = native
    if exit_code:
        with pytest.raises(RuntimeError, match="first load failed"):
            data.initialize(request())
        prepared.verify.assert_not_called()
    else:
        result = data.initialize(request())
        assert result["counts"]["pgbench_accounts"] == 1333300000
        assert result["generatedAccounts"] == 1333300000
        assert result["primaryKeysVerified"] is True
        assert result["benchmarkRun"] is False
        prepared.verify.assert_called_once()
        statements = [call.args[0] for call in prepared.connection.execute.call_args_list]
        assert "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY" in statements
        assert "SET LOCAL statement_timeout='2h'" in statements
    result_path = prepared.root / "initialize-result.json"
    result = json.loads(result_path.read_text())
    assert result["nativeExit"] == exit_code
    assert result["state"] == ("Failed" if exit_code else "Succeeded")
    assert not (prepared.root / "initialize-request.json").exists()
    assert all("private-fixture-password" not in file.read_text() for file in prepared.root.iterdir() if file.is_file())
    original = result_path.read_text()
    with pytest.raises(RuntimeError, match="never replay"):
        data.initialize(request())
    assert result_path.read_text() == original
    assert prepared.native.call_count == 1
    prepared.decrypt.assert_called_once_with("encrypted-fixture")


def test_wrong_private_route_cannot_launch_native_even_with_valid_credential(prepared):
    prepared.network.getpeername.return_value = ("10.74.1.4", 5432)
    with pytest.raises(RuntimeError, match="first load failed"):
        data.initialize(request())
    prepared.native.assert_not_called()
    assert json.loads((prepared.root / "initialize-result.json").read_text())["state"] == "Failed"


def test_status_never_calls_an_inactive_unfinished_load_successful(monkeypatch, tmp_path):
    monkeypatch.setattr(data, "ROOT", tmp_path)
    original = {"state": "Running", "runId": LOAD_ID}
    (tmp_path / "initialize-owner.json").write_text(json.dumps(original))
    monkeypatch.setattr(data.subprocess, "check_output", lambda *args, **kwargs: (
        "ActiveState=failed\nSubState=failed\nExecMainStatus=9\nMainPID=0\n"))
    result = data.status()
    assert result["state"] == "Unknown"
    assert result["nativePids"] == []
    assert json.loads((tmp_path / "initialize-owner.json").read_text()) == original


def test_controller_load_launch_is_isolated_from_horizon_files_and_unit(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("ready-empty", {"scope": control.link.PREFIX, "report": {
        "empty": True, "certificateVerified": True, "peerAddress": data.node.FRONTEND}})
    monkeypatch.setattr(control, "observe", MagicMock())
    inventory = MagicMock()
    monkeypatch.setattr(control.bare, "observe", inventory)
    inspect = MagicMock()
    monkeypatch.setattr(control.bare, "inspect_client", inspect)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "bundles", lambda: {"primary": {"db-password": "fixture-password"}})
    encrypt = MagicMock(return_value="encrypted-fixture")
    monkeypatch.setattr(control.bare, "encrypted_credential", encrypt)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(LOAD_ID))
    monkeypatch.setattr(control, "remote", MagicMock(return_value={"ha": {"healthy": True}}))
    monkeypatch.setattr(control, "source_script", lambda *args, **kwargs: "")
    report = {**{key: value for key, value in request().items() if key != "credential"},
              "state": "Running", "nativePids": [99], "peerAddress": data.node.FRONTEND,
              "sourceAddress": data.node.CLIENT, "certificateVerified": True,
              "systemd": {"ActiveState": "active", "MainPID": "98"}}
    command = MagicMock(return_value=report)
    monkeypatch.setattr(control.bare, "command", command)
    control.initialize_data(MagicMock())
    script = command.call_args.args[2]
    assert "--unit=caldova-bare-postgres-initialize" in script
    assert "--property=KillMode=control-group" in script
    assert "/opt/caldova-bare/postgres-data/initialize-request.json" in script
    assert "/opt/caldova-bare/initialize-owner.json" not in script
    assert "fixture-password" not in script
    encrypt.assert_called_once_with(password="fixture-password")
    inspect.assert_called_once_with()
    inventory.assert_not_called()
    assert "credential" not in json.loads(control.path("data-initialize-owner").read_text())["request"]
    with pytest.raises(RuntimeError, match="One specifically approved first load"):
        control.initialize_data(MagicMock())
    assert command.call_count == 1


def test_client_preflight_does_not_replay_inventory_or_patch_tags(monkeypatch, tmp_path):
    bare = control.bare
    monkeypatch.setattr(bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    owner = {"scope": control.link.PREFIX, "state": "Succeeded", "osDiskTagged": False}
    bare.save("client-owner", owner)
    original_inventory = {"scope": control.link.PREFIX, "retained": "original-one-time-command"}
    bare.save("inventory-owner", original_inventory)
    disk = control.link.PREFIX + "/providers/Microsoft.Compute/disks/owned-client-os"
    vm = {"zones": ["3"], "properties": {"provisioningState": "Succeeded",
          "hardwareProfile": {"vmSize": "Standard_E8s_v6"},
          "storageProfile": {"osDisk": {"managedDisk": {"id": disk}}}}}
    nic = {"properties": {"ipConfigurations": [{"properties": {
        "privateIPAddress": "10.74.3.4", "subnet": {"id": bare.SUBNET}}}]}}
    get = MagicMock(side_effect=[vm, nic])
    monkeypatch.setattr(bare.link, "get", get)
    command = MagicMock()
    monkeypatch.setattr(bare, "command", command)
    assert bare.inspect_client() == (owner, disk)
    assert get.call_count == 2
    command.assert_not_called()
    assert json.loads(bare.path("client-owner").read_text()) == owner
    assert json.loads(bare.path("inventory-owner").read_text()) == original_inventory


def test_controller_data_ready_requires_exact_counts_exit_and_post_load_ha(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("data-initialize-owner", {"scope": control.link.PREFIX, "request": {"runId": LOAD_ID}})
    report = {"runId": LOAD_ID, "state": "Succeeded", "nativeExit": 0, "nativeTimedOut": False,
              "counts": copy.deepcopy(control.EXPECTED_COUNTS), "primaryKeysVerified": True,
              "systemd": {"MainPID": "0", "ActiveState": "inactive"}}
    command = MagicMock(return_value=report)
    monkeypatch.setattr(control.bare, "command", command)
    remote = MagicMock(return_value={"ha": {"healthy": True}})
    monkeypatch.setattr(control, "remote", remote)
    control.data_status(MagicMock())
    assert control.path("data-ready").exists()
    assert remote.call_args.args[1:3] == ("primary", "health-after-data-initialize")
    control.data_status(MagicMock())
    assert remote.call_count == 1


def test_native_stage_progress_uses_only_existing_progress_views_not_extra_table_counts(monkeypatch):
    remote = MagicMock(return_value={"vacuum": [], "indexes": [{"phase": "building index: scanning table"}]})
    monkeypatch.setattr(control, "remote", remote)
    control.data_server_progress(MagicMock())
    script = remote.call_args.args[3]
    assert "pg_stat_progress_vacuum" in script
    assert "pg_stat_progress_create_index" in script
    assert "FROM pgbench_accounts" not in script
    assert "CREATE INDEX" not in script
    assert "VACUUM " not in script
