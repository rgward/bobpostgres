import copy
import json
from unittest.mock import MagicMock

import pytest

from tools import bare_postgres_run as worker, orcas_bare_postgres as control

RUN_ID = "701cc461-ab25-4c75-9e45-9f244d643330"


def request():
    return {"runId": RUN_ID, "environment": "koreacentral", "host": worker.data.node.HOST,
            "address": worker.data.node.FRONTEND, "database": worker.data.node.DATABASE, "user": "caldova",
            "scale": 13333, "binarySha256": worker.data.BINARY_HASH, "workloadSha256": worker.data.WORKLOAD_HASH,
            "credential": "encrypted-fixture", "clients": 64, "threads": 64, "duration": 300}


@pytest.mark.parametrize("key,value", [
    ("clients", 128), ("threads", 32), ("duration", 60), ("clients", True), ("host", "foreign"),
])
def test_run_requires_exact_approved_parameters_and_target(key, value):
    changed = request()
    changed[key] = value
    with pytest.raises(ValueError):
        worker.validate_request(changed)
    worker.validate_request(request())


@pytest.mark.parametrize("available,limits,passes", [
    (72, (-1, -1, 0, 0), True), (71, (-1, -1, 0, 0), False),
    (100, (78, -1, 6, 0), True), (100, (77, -1, 6, 0), False),
    (100, (-1, 73, 0, 2), False),
])
def test_connection_headroom_enforces_exact_eight_spares_globally_and_per_database_role(
        monkeypatch, available, limits, passes):
    monkeypatch.setattr(worker.data, "verify_writer", lambda conn: {"certificateVerified": True})
    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [
        (name, True, True) for name in ("pgbench_accounts", "pgbench_branches", "pgbench_tellers")]
    connection.execute.return_value.fetchone.side_effect = [(True,), (180, 3, 0, 177 - available), limits]
    if passes:
        assert worker.inspect(connection)["availableConnections"] == available
    else:
        with pytest.raises(RuntimeError, match="64clients plus8spare"):
            worker.inspect(connection)


@pytest.mark.parametrize("native_exit,history_delta", [(0, 30000), (2, 30000), (0, 29999)])
def test_native_run_is_exact_stock_no_options_and_reconciles_every_commit(
        monkeypatch, tmp_path, native_exit, history_delta):
    import psycopg

    monkeypatch.setattr(worker.data, "ROOT", tmp_path)
    root = tmp_path / "runs" / RUN_ID
    root.mkdir(parents=True)
    (root / "request.json").write_text(json.dumps(request()))
    (tmp_path / "initialize-result.json").write_text(json.dumps({
        "state": "Succeeded", "nativeExit": 0, "counts": worker.data.client.EXPECTED_COUNTS,
        "primaryKeysVerified": True}))
    monkeypatch.setattr(worker.data, "idle_other_units", MagicMock())
    monkeypatch.setattr(worker.data, "native_inventory", lambda: {"binarySha256": worker.data.BINARY_HASH})
    monkeypatch.setattr(worker.data.client, "decrypt", lambda value: "private-fixture-password")
    monkeypatch.setattr(worker.data, "connection_info", lambda password: {
        "host": worker.data.node.HOST, "password": password, "sslmode": "verify-full"})
    monkeypatch.setattr(worker, "inspect", lambda connection: {
        "peerAddress": worker.data.node.FRONTEND, "sourceAddress": worker.data.node.CLIENT,
        "certificateVerified": True, "availableConnections": 100})
    connection = MagicMock()
    connection.execute.return_value.fetchone.side_effect = [(100,), (100 + history_delta,)]
    connect = MagicMock()
    connect.return_value.__enter__.return_value = connection
    monkeypatch.setattr(psycopg, "connect", connect)

    def native(info, args, stop, timeout, receive, options):
        assert args == [str(worker.data.client.ROOT / "pgbench"), "-c64", "-j64", "-T300", "-P15", "--no-vacuum"]
        assert options is None
        assert timeout == 360
        assert not stop.is_set()
        for index in range(20):
            receive(f"progress: {(index + 1) * 15}.0 s, {100 + index}.0 tps, lat 1.0 ms stddev 0.1")
        return native_exit, (
            "number of transactions actually processed: 30000\n"
            "number of failed transactions: 0\nlatency average = 1.0 ms\n"
            "initial connection time = 10.0 ms\ntps = 100.0 (without initial connection time)\n"), False

    process = MagicMock(side_effect=native)
    monkeypatch.setattr(worker.pgbench, "native_process", process)
    if native_exit or history_delta != 30000:
        with pytest.raises(RuntimeError, match="benchmark failed"):
            worker.benchmark(request())
        assert json.loads((root / "result.json").read_text())["state"] == "Failed"
    else:
        result = worker.benchmark(request())
        assert result["summary"]["transactions"] == result["historyDelta"] == 30000
        assert result["summary"]["errors"] == result["summary"]["unknown"] == 0
        assert result["intervalStatistics"] == {
            "samples": 20, "minimum": 100, "maximum": 119, "mean": 109.5, "intervalSeconds": 15}
        assert result["nativeExpired"] is False
        assert result["nativeStopped"] is False
        assert len(json.loads((root / "intervals.json").read_text())["samples"]) == 20
    assert not (root / "request.json").exists()
    assert "private-fixture-password" not in (root / "result.json").read_text()
    original = (root / "result.json").read_text()
    with pytest.raises(RuntimeError, match="never replay"):
        worker.benchmark(request())
    assert (root / "result.json").read_text() == original
    assert process.call_count == 1


def test_during_run_health_uses_only_patroni_rest_and_mtls_quorum_no_extra_sql(monkeypatch):
    remote = MagicMock(return_value={"ha": {"healthy": True}, "observedAt": 150})
    monkeypatch.setattr(control, "remote", remote)
    control.ha_snapshot(MagicMock(), "test-during")
    script = remote.call_args.args[3]
    assert "'synchronous'" in script
    assert "quorum_health" in script
    assert "node.health(" not in script
    assert "sql(" not in script
    assert "pg_stat_replication" not in script


def test_live_benchmark_check_only_verifies_no_native_unit_or_initialization(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("data-ready", {"scope": control.link.PREFIX,
                               "report": {"state": "Succeeded", "counts": control.EXPECTED_COUNTS},
                               "health": {"ha": {"healthy": True}}})
    observe = MagicMock()
    monkeypatch.setattr(control, "observe", observe)
    monkeypatch.setattr(control.bare, "inspect_client", MagicMock())
    monkeypatch.setattr(control, "ha_snapshot", MagicMock(return_value={"ha": {"healthy": True}}))
    monkeypatch.setattr(control, "benchmark_request", lambda run_id: request())
    monkeypatch.setattr(control, "source_script", lambda *args, **kwargs: "")
    monkeypatch.setattr(control, "bundles", lambda: {"primary": {"db-password": "fixture-password"}})
    command = MagicMock(return_value={"state": "Ready", "availableConnections": 72,
                                     "certificateVerified": True, "peerAddress": worker.data.node.FRONTEND})
    monkeypatch.setattr(control.bare, "command", command)
    report, _ = control.benchmark_check(MagicMock())
    assert report["state"] == "Ready"
    observe.assert_called_once()
    script = command.call_args.args[2]
    assert "preflight" in script
    assert "systemd-run" not in script
    assert "--initialize" not in script
    assert control.path("benchmark-readiness").exists()


def test_controller_requires_during_and_after_ha_terminal_exit_and_exact_history(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("benchmark-readiness", {"scope": control.link.PREFIX, "report": {"state": "Ready"}})
    monkeypatch.setattr(control, "benchmark_check", MagicMock(return_value=({}, {"ha": {"healthy": True}})))
    monkeypatch.setattr(control, "benchmark_request", lambda run_id: request())
    monkeypatch.setattr(control, "bundles", lambda: {"primary": {"db-password": "fixture-password"}})
    monkeypatch.setattr(control.time, "sleep", MagicMock())
    running = {"state": "Running", "runId": RUN_ID, "nativeLaunchedAt": 1}
    completed = {**running, "state": "Succeeded", "nativeCompletedAt": 301, "nativeExit": 0,
                 "nativeExpired": False, "nativeStopped": False, "historyDelta": 30000,
                 "summary": {"transactions": 30000, "errors": 0, "unknown": 0},
                 "peerAddress": worker.data.node.FRONTEND, "sourceAddress": worker.data.node.CLIENT,
                 "systemd": {"ActiveState": "inactive", "MainPID": "0"}}
    command = MagicMock(side_effect=[running, completed])
    monkeypatch.setattr(control.bare, "command", command)
    snapshot = MagicMock(side_effect=[
        {"ha": {"healthy": True}, "observedAt": 150}, {"ha": {"healthy": True}}])
    monkeypatch.setattr(control, "ha_snapshot", snapshot)
    control.run_benchmark(MagicMock(), RUN_ID)
    proof = json.loads(control.path("run-" + RUN_ID + "-verified").read_text())
    assert proof["report"] == completed
    assert [sample["phase"] for sample in proof["ha"]] == ["before", "during", "after"]
    assert snapshot.call_args.kwargs == {"sql": True}
    launch = command.call_args_list[0].args[2]
    assert "caldova-bare-postgres-run-" + RUN_ID in launch
    assert "--property=RuntimeMaxSec=900" in launch
    assert "--initialize" not in launch
    assert "fixture-password" not in launch
    before = copy.deepcopy(proof)
    with pytest.raises(FileExistsError):
        control.run_benchmark(MagicMock(), RUN_ID)
    assert json.loads(control.path("run-" + RUN_ID + "-verified").read_text()) == before
