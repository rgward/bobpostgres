import base64
import copy
import hashlib
import json
import sys
import time
import types
from unittest.mock import MagicMock

import psycopg
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import pytest

from tools import orcas_bare_benchmark as control, bare_pgbench_client as client


def changes():
    return [{"resourceId": resource, "changeType": "Create"}
            for resource in (control.VM, control.NIC, control.SUBNET)]


def test_native_client_preview_requires_only_three_creates():
    control.check_changes(changes())
    for changed in ([], changes()[:-1], changes() * 2,
                    [{"resourceId": control.link.CLUSTER_ID, "changeType": "Modify"}],
                    [{"resourceId": control.VM.replace(control.link.GROUP, "caldovabank-krc-rg"),
                      "changeType": "Ignore"}]):
        with pytest.raises(RuntimeError):
            control.check_changes(changed)
    for kind in ("Modify", "Delete", "Deploy"):
        changed = changes()
        changed[0]["changeType"] = kind
        with pytest.raises(RuntimeError):
            control.check_changes(changed)


@pytest.mark.parametrize("remaining", [7, 8])
def test_preflight_handles_actual_cli_numeric_strings_and_requires_eight_free_cores(
        monkeypatch, remaining):
    context = {"privateAddress": "10.74.1.4"}
    monkeypatch.setattr(control.route, "inspect", lambda public: context)
    nsg = {"properties": {"provisioningState": "Succeeded", "securityRules": [{"properties": {
        "direction": "Inbound", "access": "Deny", "sourceAddressPrefix": "*",
        "destinationPortRange": "*"}}]}}
    monkeypatch.setattr(control.link, "get", MagicMock(side_effect=[
        {"properties": {"subnets": [{"properties": {"addressPrefix": "10.74.2.0/24"}}]}},
        {"properties": {"provisioningState": "Succeeded"}}, nsg]))
    monkeypatch.setattr(control.japan, "cli", MagicMock(side_effect=[
        [{"name": {"value": name}, "limit": str(remaining + 10), "currentValue": "10"}
         for name in ("cores", "standardEsv6Family")],
        [{"name": "Standard_E8s_v6", "restrictions": [], "locationInfo": [{"zones": ["3"]}]}]]))
    if remaining < 8:
        with pytest.raises(RuntimeError, match="quota"):
            control.baseline()
    else:
        assert control.baseline() == context


def test_existing_client_owner_prevents_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("client-owner", {"scope": control.link.PREFIX})
    cli = MagicMock()
    monkeypatch.setattr(control.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="never replay"):
        control.require_unattempted()
    cli.assert_not_called()


def test_stale_compiled_template_blocks_before_provision(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "baseline", lambda: {})
    monkeypatch.setattr(control, "body", lambda: {"properties": {
        "template": {"changed": True}, "parameters": {"sshPublicKey": {"value": "public"}}}})
    control.save("client-validation", {
        "scope": control.link.PREFIX, "fingerprints": {}, "context": {}, "at": time.time(),
        "templateFingerprint": "not-current", "publicKeySha256": hashlib.sha256(b"public").hexdigest()})
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="compiled"):
        control.provision(arm)
    arm.deployment.assert_not_called()
    assert not control.path("client-owner").exists()


def test_secure_transport_encrypts_password_before_any_remote_argv_or_script(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    control.save("client-verified", {"scope": control.link.PREFIX,
                                   "report": {"transportPublicKey": public}})
    monkeypatch.setattr(control.route, "inspect", lambda public: {})
    monkeypatch.setattr(control.secure, "password", lambda: "unit-test-only-secret")
    report = {"database": "caldova_bare", "created": True, "peerAddress": "10.74.1.4",
              "sourceAddress": "10.74.3.4", "sslmode": "verify-full", "certificateVerified": True,
              "serverVersionNum": 170011, "datasetInitialized": False, "benchmarkRun": False}
    sent = []

    def command(arm, stage, script):
        assert stage == "database"
        assert "unit-test-only-secret" not in script
        encrypted = base64.b64decode(script.split("\n")[2])
        assert key.decrypt(encrypted, padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)) == b"unit-test-only-secret"
        sent.append(script)
        return report

    monkeypatch.setattr(control, "command", command)
    control.create_database(MagicMock())
    assert len(sent) == 1
    assert "unit-test-only-secret" not in control.path("database-verified").read_text()


def test_command_owner_is_written_before_cloud_submission_and_prevents_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control.secure, "password", lambda: "unit-test-only-secret")
    arm = MagicMock()

    def request(method, url, payload):
        assert control.path("inventory-owner").exists()
        return {"value": [{"message": control.MARKER + json.dumps({"cpus": 8})}]}, {}

    arm.request.side_effect = request
    assert control.command(arm, "inventory", "read-only-script") == {"cpus": 8}
    with pytest.raises(FileExistsError):
        control.command(arm, "inventory", "read-only-script")
    arm.request.assert_called_once()


def test_command_rejects_missing_result_and_secret_output(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control.secure, "password", lambda: "unit-test-only-secret")
    arm = MagicMock()
    arm.request.return_value = ({"value": [{"message": "unit-test-only-secret"}]}, {})
    with pytest.raises(RuntimeError, match="credential"):
        control.command(arm, "secret-test", "read-only")
    assert not control.path("secret-test-result").exists()
    arm.request.return_value = ({"value": [{"message": "no complete marker"}]}, {})
    with pytest.raises(RuntimeError, match="complete"):
        control.command(arm, "missing-test", "read-only")


def test_worker_uses_distinct_database_and_verified_private_writer():
    assert client.DATABASE == "caldova_bare"
    assert client.HOST == control.link.HOST
    assert client.EXPECTED == "10.74.1.4"


def test_package_selector_is_shared_with_existing_bootstrap(monkeypatch):
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    from app.bootstrap import exact_package
    assert exact_package is client.exact_package
    assert exact_package(170011, "postgresql-client-17 | 17.11-1.pgdg24.04+2 | stable") == "17.11-1.pgdg24.04+2"
    with pytest.raises(ValueError):
        exact_package(170011, "postgresql-client-17 | 17.12-1.pgdg24.04+2 | stable")


@pytest.mark.parametrize("identity", [{"type": "SystemAssigned"}, {"type": "None"},
                                    {"type": "SystemAssigned, UserAssigned",
                                     "userAssignedIdentities": {"tenant-policy": {}}}])
def test_observe_preserves_platform_identities_without_using_or_modifying_them(
        monkeypatch, tmp_path, identity):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("client-owner", {"scope": control.link.PREFIX, "state": "Succeeded", "osDiskTagged": True})
    vm = {"zones": ["3"], "identity": identity, "properties": {
        "provisioningState": "Succeeded", "hardwareProfile": {"vmSize": "Standard_E8s_v6"},
        "storageProfile": {"osDisk": {"managedDisk": {
            "id": control.link.PREFIX + "/providers/Microsoft.Compute/disks/owned"}}}}}
    nic = {"properties": {"ipConfigurations": [{"properties": {
        "privateIPAddress": "10.74.3.4", "subnet": {"id": control.SUBNET}}}]}}
    monkeypatch.setattr(control.link, "get", MagicMock(side_effect=[vm, nic]))
    (tmp_path / "workloads").mkdir()
    (tmp_path / "workloads" / "tpcb-like.sql").write_text("stock\n")
    report = {"cpus": 8, "memoryGiB": 63, "host": control.link.HOST,
              "resolvedAddresses": ["10.74.1.4"], "workloadSha256": hashlib.sha256(b"stock\n").hexdigest(),
              "pgbenchVersion": "pgbench (PostgreSQL) 17.11"}
    command = MagicMock(return_value=report)
    monkeypatch.setattr(control, "command", command)
    arm = MagicMock()
    control.observe(arm)
    command.assert_called_once()
    arm.request.assert_not_called()


@pytest.mark.parametrize("already_ready", [False, True])
def test_dependency_repair_requires_inspected_pre_native_failure(monkeypatch, tmp_path, already_ready):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/bare_pgbench_client.py").write_text("approved client source")
    control.save("client-owner", {"scope": control.link.PREFIX, "state": "Succeeded"})
    marker = {"readyExists": already_ready, "nativeExists": False, "transportKeyExists": False}
    control.save("diagnose-result", {"scope": control.link.PREFIX, "result": {"value": [{
        "message": "Unknown error executing apt-key\n" + control.MARKER + json.dumps(marker)}]}})
    monkeypatch.setattr(control.route, "inspect", lambda public: {})
    command = MagicMock(return_value={"cpus": 8})
    monkeypatch.setattr(control, "command", command)
    monkeypatch.setattr(control, "verify_inventory", lambda report: None)
    if already_ready:
        with pytest.raises(RuntimeError, match="pre-native"):
            control.repair_client(MagicMock())
        command.assert_not_called()
    else:
        control.repair_client(MagicMock())
        script = command.call_args.args[2]
        assert "test ! -e /opt/caldova-bare/transport.pem" in script
        assert "chmod 0644" in script


def test_initial_load_is_separate_owned_bounded_private_operation(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/bare_pgbench_client.py").write_text("approved client")
    control.save("database-verified", {"scope": control.link.PREFIX, "report": {
        "database": "caldova_bare", "datasetInitialized": False}})
    monkeypatch.setattr(control.route, "inspect", lambda public: {})
    monkeypatch.setattr(control, "encrypted_credential", lambda: "ciphertext-only")
    report = {"database": "caldova_bare", "scale": 13333, "expectedAccounts": 1333300000,
              "state": "Running", "peerAddress": "10.74.1.4", "sourceAddress": "10.74.3.4",
              "nativePid": 123, "systemd": "ActiveState=active"}
    command = MagicMock(return_value=report)
    monkeypatch.setattr(control, "command", command)
    control.initialize(MagicMock())
    script = command.call_args.args[2]
    assert command.call_args.args[1] == "initialize-launch"
    assert "test ! -e /opt/caldova-bare/initialize-owner.json" in script
    assert "--property=RuntimeMaxSec=32400" in script
    assert "ciphertext-only" in script
    assert "PGPASSWORD" not in script
    assert json.loads(control.path("initialize-status").read_text())["report"] == report


def test_initial_load_status_never_claims_a_dead_unit_is_running(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("initialize-launch-owner", {"scope": control.link.PREFIX, "vm": control.VM})
    monkeypatch.setattr(control, "command", lambda *args: {
        "state": "Running", "systemd": "ActiveState=failed"})
    with pytest.raises(RuntimeError, match="failed"):
        control.status(MagicMock())


def test_initial_load_worker_never_replays_even_after_partial_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    (tmp_path / "ready.json").write_text("{}")
    (tmp_path / "initialize-owner.json").write_text('{"state":"Failed"}')
    decrypt = MagicMock()
    monkeypatch.setattr(client, "decrypt", decrypt)
    with pytest.raises(RuntimeError, match="never replay"):
        client.initialize("ciphertext")
    decrypt.assert_not_called()


def test_exact_verification_counts_preserve_progress_and_validate_keys():
    connection = MagicMock()
    connection.execute.return_value.fetchone.side_effect = [
        (value,) for value in (13333, 133330, 0, 1333300000, 300000000000)]
    connection.execute.return_value.fetchall.return_value = [
        (table, True, True) for table in sorted(("pgbench_accounts", "pgbench_branches", "pgbench_tellers"))]
    progress = []
    state = {}
    client.verify_counts(connection, state, lambda value: progress.append(copy.deepcopy(value)))
    assert state["counts"] == client.EXPECTED_COUNTS
    assert len(progress) == 8
    assert progress[-2]["currentTable"] == "pgbench_accounts"
    assert progress[-2]["counts"] == {"pgbench_branches": 13333, "pgbench_tellers": 133330, "pgbench_history": 0}
    assert "currentTable" not in state
    assert state["primaryKeysVerified"] is True
    assert state["databaseBytes"] == 300000000000


@pytest.mark.parametrize("count,indexes", [
    (13332, []), (13333, [("pgbench_accounts", False, True)]),
])
def test_wrong_counts_or_invalid_primary_keys_never_pass(count, indexes):
    connection = MagicMock()
    connection.execute.return_value.fetchone.side_effect = [(value,) for value in (count, 133330, 0, 1333300000)]
    connection.execute.return_value.fetchall.return_value = indexes
    with pytest.raises(RuntimeError):
        client.verify_counts(connection, {}, lambda state: None)


def verification_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    original = {"state": "Failed", "database": "caldova_bare", "scale": 13333,
                "errorType": "QueryCanceled", "sqlstate": "57014"}
    (tmp_path / "initialize-result.json").write_text(json.dumps(original))
    (tmp_path / "initialize.log").write_text(
        "done in 1396.43 s (drop tables 0.00 s, create tables 0.10 s, "
        "client-side generate 923.62 s, vacuum 4.00 s, primary keys 468.71 s).\n")
    (tmp_path / "verify-request.enc").write_text("ciphertext")
    ca = tmp_path / "ca.pem"
    ca.write_text("test-only")
    monkeypatch.setattr(client.ssl, "get_default_verify_paths", lambda: types.SimpleNamespace(cafile=str(ca)))
    monkeypatch.setattr(client.subprocess, "check_output", lambda *args, **kwargs: "failed\n")
    monkeypatch.setattr(client, "inventory", lambda: {})
    monkeypatch.setattr(client, "decrypt", lambda value: "unit-test-only-secret")
    monkeypatch.setattr(client.os, "dup", lambda value: value)
    sock = MagicMock()
    sock.getpeername.return_value = ("10.74.1.4", 5432)
    sock.getsockname.return_value = ("10.74.3.4", 1234)
    factory = MagicMock()
    factory.return_value.__enter__.return_value = sock
    monkeypatch.setattr(client.socket, "socket", factory)
    connection = MagicMock()
    connection.pgconn.ssl_in_use = True
    connection.pgconn.socket = 123
    queries = []

    def execute(query):
        queries.append(query)
        result = MagicMock()
        if "pg_try_advisory_lock" in query:
            result.fetchone.return_value = (True,)
        elif "server_version_num" in query:
            result.fetchone.return_value = (170011, False, "on", "caldova_bare", "caldovaadmin")
        elif query.startswith("SELECT count(*) FROM "):
            result.fetchone.return_value = (client.EXPECTED_COUNTS[query.split()[-1]],)
        elif "FROM pg_index" in query:
            result.fetchall.return_value = [(table, True, True) for table in sorted(
                ("pgbench_accounts", "pgbench_branches", "pgbench_tellers"))]
        elif "pg_database_size" in query:
            result.fetchone.return_value = (300000000000,)
        return result

    connection.execute.side_effect = execute
    connect = MagicMock()
    connect.return_value.__enter__.return_value = connection
    monkeypatch.setattr(psycopg, "connect", connect)
    return original, connection, queries, connect


def test_recovery_executes_only_readonly_queries_and_preserves_original_failure(monkeypatch, tmp_path, capsys):
    original, _, queries, connect = verification_worker(monkeypatch, tmp_path)
    client.verify_loaded_data("ciphertext")
    report = json.loads((tmp_path / "verify-result.json").read_text())
    assert report["state"] == "Succeeded"
    assert report["counts"] == client.EXPECTED_COUNTS
    assert report["statementTimeout"] == "2h"
    assert report["transactionReadOnly"] is True
    assert "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY" in queries
    assert "SET LOCAL statement_timeout='2h'" in queries
    assert queries[-1] == "ROLLBACK"
    assert all(query.startswith(("SELECT ", "SET LOCAL ", "BEGIN ", "ROLLBACK")) for query in queries)
    assert connect.call_args.kwargs["sslmode"] == "verify-full"
    assert connect.call_args.kwargs["host"] == control.link.HOST
    assert json.loads((tmp_path / "initialize-result.json").read_text()) == original
    assert not (tmp_path / "verify-request.enc").exists()
    assert "unit-test-only-secret" not in capsys.readouterr().out
    assert "unit-test-only-secret" not in (tmp_path / "verify-result.json").read_text()


def test_recovery_timeout_retains_partial_counts_and_explicit_reason(monkeypatch, tmp_path):
    _, connection, _, _ = verification_worker(monkeypatch, tmp_path)
    execute = connection.execute.side_effect

    def cancel_account_count(query):
        if query == "SELECT count(*) FROM pgbench_accounts":
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
        return execute(query)

    connection.execute.side_effect = cancel_account_count
    with pytest.raises(RuntimeError, match="verification failed"):
        client.verify_loaded_data("ciphertext")
    report = json.loads((tmp_path / "verify-result.json").read_text())
    assert report["state"] == "Failed"
    assert report["currentTable"] == "pgbench_accounts"
    assert report["counts"] == {"pgbench_branches": 13333, "pgbench_tellers": 133330, "pgbench_history": 0}
    assert report["errorReason"] == "statement_timeout"
    assert report["sqlstate"] == "57014"


def test_recovery_cannot_replay_or_hide_original_failure(monkeypatch, tmp_path):
    original, _, _, connect = verification_worker(monkeypatch, tmp_path)
    (tmp_path / "verify-owner.json").write_text('{"state":"Running"}')
    with pytest.raises(RuntimeError, match="never replay"):
        client.verify_loaded_data("ciphertext")
    connect.assert_not_called()
    assert json.loads((tmp_path / "initialize-result.json").read_text()) == original


def test_dataset_readiness_requires_completed_verification(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    (tmp_path / "initialize-result.json").write_text('{"state":"Failed"}')
    assert not client.dataset_verified()
    (tmp_path / "verify-result.json").write_text('{"state":"Running"}')
    assert not client.dataset_verified()
    (tmp_path / "verify-result.json").write_text('{"state":"Succeeded"}')
    assert client.dataset_verified()


def test_controller_recovery_is_a_new_bounded_verification_only_job(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/bare_pgbench_client.py").write_text("approved client")
    control.save("initialize-launch-owner", {"scope": control.link.PREFIX, "vm": control.VM})
    monkeypatch.setattr(control.route, "inspect", lambda public: {})
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "encrypted_credential", lambda: "ciphertext")
    original = {"state": "Failed", "database": "caldova_bare", "scale": 13333,
                "errorType": "QueryCanceled", "sqlstate": "57014", "systemd": "ActiveState=failed",
                "recentNativeOutput": "done in 1396.43 s (drop tables 0.00 s, "
                "create tables 0.10 s, primary keys 468.71 s).\n"}
    report = {"state": "Running", "phase": "DataVerification", "database": "caldova_bare",
              "statementTimeout": "2h", "transactionReadOnly": True, "benchmarkRun": False,
              "peerAddress": "10.74.1.4", "sourceAddress": "10.74.3.4", "systemd": "ActiveState=active"}
    command = MagicMock(side_effect=[original, report])
    monkeypatch.setattr(control, "command", command)
    control.verify_data(MagicMock())
    script = command.call_args.args[2]
    assert command.call_args.args[1] == "verify-launch"
    assert "test ! -e /opt/caldova-bare/verify-owner.json" in script
    assert "--property=RuntimeMaxSec=10800" in script
    assert "client.py verify-data" in script
    assert "client.py initialize" not in script


def benchmark_worker(monkeypatch, tmp_path, capacity=72, delta=1234, native_exit=0):
    from app import pgbench

    original, connection, queries, connect = verification_worker(monkeypatch, tmp_path)
    (tmp_path / "verify-result.json").write_text(json.dumps({
        "state": "Succeeded", "counts": client.EXPECTED_COUNTS, "primaryKeysVerified": True}))
    report = {
        "binarySha256": "ec15d6e5d2545d43df2d4f920d89e048112c349c9c5d54e71a8acd447a859f0e",
        "workloadSha256": "e8a8baf859ececfc83141d1688a8f1ac6c254bec1718702c26769f80e13808db"}
    monkeypatch.setattr(client, "inventory", lambda: report)
    execute = connection.execute.side_effect
    counts = iter((0, delta))

    def sql(query):
        if "max_connections" in query:
            row = (capacity + 20, 3, 2, 15)
        elif "datconnlimit" in query:
            row = (-1, -1, 1, 1)
        elif "server_version_num" in query:
            row = (170011, False, "on", "on", "caldova_bare", "caldovaadmin")
        elif query == "SELECT count(*) FROM pgbench_history":
            row = (next(counts),)
        else:
            return execute(query)
        queries.append(query)
        result = MagicMock()
        result.fetchone.return_value = row
        return result

    connection.execute.side_effect = sql
    text = (
        "number of transactions actually processed: 1234\n"
        "number of failed transactions: 0 (0.000%)\n"
        "latency average = 10.1 ms\ninitial connection time = 20.0 ms\n"
        "tps = 4.113333 (without initial connection time)\n")

    def native(info, args, stop, timeout, receive, options):
        assert info["sslmode"] == "verify-full"
        assert args == [str(tmp_path / "pgbench"), "-c64", "-j64", "-T300", "-P15", "--no-vacuum"]
        assert options is None and timeout == 360
        receive(text.rstrip())
        return native_exit, text, False

    native_mock = MagicMock(side_effect=native)
    monkeypatch.setattr(pgbench, "native_process", native_mock)
    return original, connection, queries, connect, native_mock


def test_bare_run_uses_stock_command_and_reconciles_exact_history(monkeypatch, tmp_path, capsys):
    original, _, queries, _, native = benchmark_worker(monkeypatch, tmp_path)
    run_id = "cc40a02c-20ba-46e1-b625-573eed0796f1"
    client.benchmark("ciphertext", run_id)
    state = json.loads((tmp_path / f"benchmark-{run_id}-result.json").read_text())
    assert state["state"] == "Succeeded"
    assert state["historyDelta"] == state["summary"]["transactions"] == 1234
    assert state["availableConnections"] == 72
    assert state["nativeExit"] == 0
    assert native.call_count == 1
    assert "SELECT count(*) FROM pgbench_accounts" not in queries
    assert all(query.startswith(("SELECT ", "SET ")) for query in queries)
    assert json.loads((tmp_path / "initialize-result.json").read_text()) == original
    assert "unit-test-only-secret" not in capsys.readouterr().out
    assert "unit-test-only-secret" not in (tmp_path / f"benchmark-{run_id}-result.json").read_text()


@pytest.mark.parametrize("capacity,delta,native_exit", [(71, 1234, 0), (72, 1233, 0), (72, 1234, 1)])
def test_bare_run_rejects_capacity_history_and_native_failures(
        monkeypatch, tmp_path, capacity, delta, native_exit):
    _, _, _, _, native = benchmark_worker(monkeypatch, tmp_path, capacity, delta, native_exit)
    run_id = "cc40a02c-20ba-46e1-b625-573eed0796f1"
    with pytest.raises(RuntimeError, match="Owned benchmark failed"):
        client.benchmark("ciphertext", run_id)
    state = json.loads((tmp_path / f"benchmark-{run_id}-result.json").read_text())
    assert state["state"] == "Failed"
    assert state["errorReason"]
    assert native.call_count == (0 if capacity < 72 else 1)


def test_bare_run_cannot_replay_or_use_unverified_dataset(monkeypatch, tmp_path):
    _, _, _, _, native = benchmark_worker(monkeypatch, tmp_path)
    run_id = "cc40a02c-20ba-46e1-b625-573eed0796f1"
    (tmp_path / f"benchmark-{run_id}-owner.json").write_text("{}")
    with pytest.raises(RuntimeError, match="never replay"):
        client.benchmark("ciphertext", run_id)
    (tmp_path / f"benchmark-{run_id}-owner.json").unlink()
    (tmp_path / "verify-result.json").write_text('{"state":"Running"}')
    with pytest.raises(RuntimeError, match="Completed exact"):
        client.benchmark("ciphertext", run_id)
    native.assert_not_called()


def test_bare_controller_runs_only_owned_uuid_and_preserves_samples(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    for name in ("tools/bare_pgbench_client.py", "app/__init__.py",
                 "app/pgbench.py", "app/native_packages.py"):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.write_text("# test")
    control.save("data-verified", {"scope": control.link.PREFIX})
    monkeypatch.setattr(control, "status", lambda arm: None)
    monkeypatch.setattr(control, "benchmark_readiness", lambda: {"healthy": True})
    monkeypatch.setattr(control, "encrypted_credential", lambda: "ciphertext")
    run_id = "cc40a02c-20ba-46e1-b625-573eed0796f1"
    report = {"state": "Succeeded", "runId": run_id, "nativeExit": 0,
              "nativeExpired": False, "nativeStopped": False, "historyDelta": 1234,
              "summary": {"transactions": 1234, "errors": 0},
              "peerAddress": "10.74.1.4", "sourceAddress": "10.74.3.4"}
    command = MagicMock(return_value=report)
    monkeypatch.setattr(control, "command", command)
    control.run_benchmark(MagicMock(), run_id)
    script = command.call_args.args[2]
    assert "--property=RuntimeMaxSec=900" in script
    assert "client.py benchmark --run-id " + run_id in script
    assert "client.py initialize" not in script
    assert control.path("run-" + run_id + "-verified").exists()
    control.save("run-" + run_id + "-launch-owner", {"scope": control.link.PREFIX})
    with pytest.raises(RuntimeError, match="never replay"):
        control.run_benchmark(MagicMock(), run_id)
