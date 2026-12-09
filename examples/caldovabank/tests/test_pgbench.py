import io
import json
import os
import subprocess
import sys
import threading
import types
import uuid
from pathlib import Path

import pytest

from app import pgbench

SUMMARY = """number of transactions actually processed: 3000
number of failed transactions: 0 (0.000%)
latency average = 2.123 ms
initial connection time = 50.000 ms
tps = 200.000000 (without initial connection time)
"""
PROGRESS = "progress: 1.0 s, 200.0 tps, lat 2.1 ms stddev 1.0, 0 failed\n"
INFO = {"host": "private.example", "port": 5432, "dbname": "caldova_bank",
        "user": "demo", "password": "secret:with\\escaping",
        "sslmode": "verify-full", "sslrootcert": "/private/ca.pem"}


def test_stock_workload_has_no_verification_columns():
    from app.protocol import ROOT
    text = (ROOT / "workloads/tpcb-like.sql").read_text()
    assert text.count("UPDATE ") == 3 and "run_id" not in text and "warmup" not in text
    schema = (ROOT / "workloads/schema.sql").read_text()
    assert "run_id" not in schema and "warmup" not in schema


def test_progress_does_not_estimate_commit_totals_or_claim_p95():
    value = pgbench.progress(PROGRESS)
    assert value["tps"] == 200 and value["latency_ms"] == 2.1
    assert value["transactions"] is None and "p95_ms" not in value
    assert pgbench.progress("some other native output") is None


def test_summary_uses_native_tps_and_commits_and_excludes_connection_time():
    value = pgbench.summary(SUMMARY)
    assert value["transactions"] == 3000 and value["tps"] == 200
    assert value["elapsed"] == 15 and value["benchmark_elapsed"] == 15.05
    assert value["latency_ms"] == 2.123 and value["unknown"] == 0


@pytest.mark.parametrize("text", [
    "", SUMMARY.replace("number of failed transactions:", "missing:"),
    SUMMARY.replace("200.000000", "0.000000"),
    SUMMARY.replace("3000", "0"), SUMMARY.replace("2.123", "NaN"),
])
def test_incomplete_or_invalid_summary_is_not_success(text):
    with pytest.raises(ValueError):
        pgbench.summary(text)


class Process:
    def __init__(self, text, code=0):
        self.stdout = io.StringIO(text)
        self.code = code

    def poll(self):
        return self.code

    def wait(self, timeout):
        return self.code

    def terminate(self):
        self.code = -15

    def kill(self):
        self.code = -9


def test_native_process_uses_private_pgpass_no_vacuum_and_matched_jobs(monkeypatch):
    captured = {}
    def launch(args, **kwargs):
        captured.update(args=args, **kwargs)
        password_file = Path(kwargs["env"]["PGPASSFILE"])
        captured["password_file"] = password_file
        assert password_file.read_text().endswith("secret\\:with\\\\escaping\n")
        if os.name != "nt":
            assert password_file.stat().st_mode & 0o777 == 0o600
        return Process(PROGRESS+SUMMARY)
    monkeypatch.setattr(pgbench.subprocess, "Popen", launch)
    monkeypatch.setenv("PGPASSWORD", "must-not-inherit")
    samples = []
    result = pgbench.run(INFO, str(uuid.uuid4()), 16000, 64, 64, 15,
                         threading.Event(), samples.append, seed=123)
    assert "--jobs=64" in captured["args"] and "--client=64" in captured["args"]
    assert "--no-vacuum" in captured["args"] and "--max-tries=1" in captured["args"]
    assert "--no-password" not in captured["args"]
    assert "--random-seed=123" in captured["args"]
    assert "--scale=16000" in captured["args"] and "--builtin=tpcb-like" in captured["args"]
    assert not any(arg.startswith(("--file=", "--define=")) for arg in captured["args"])
    assert INFO["password"] not in " ".join(captured["args"])
    assert "PGPASSWORD" not in captured["env"]
    assert captured["env"]["PGSSLMODE"] == "verify-full"
    assert captured["stdin"] == subprocess.DEVNULL
    assert not captured["password_file"].exists()
    assert result["transactions"] == 3000 and result["driver"] == "pgbench"
    assert samples[0]["transactions"] is None and "native_output" in result


def test_nonzero_native_exit_never_becomes_verified_success(monkeypatch):
    monkeypatch.setattr(pgbench.subprocess, "Popen", lambda *a, **k: Process(SUMMARY, 2))
    result = pgbench.run(INFO, str(uuid.uuid4()), 100, 4, 4, 15,
                         threading.Event(), lambda value: None)
    assert result["unknown"] == 1 and "code 2" in result["native_error"]


def test_cancellation_watchdog_stops_owned_process_even_without_output(monkeypatch):
    terminated = threading.Event()
    class QuietOutput:
        def __iter__(self):
            assert terminated.wait(3)
            return iter(())

        def close(self):
            pass

    process = Process("")
    process.stdout = QuietOutput()
    process.code = None
    def terminate():
        process.code = -15
        terminated.set()
    process.terminate = terminate
    monkeypatch.setattr(pgbench.subprocess, "Popen", lambda *a, **k: process)
    stop = threading.Event()
    timer = threading.Timer(.2, stop.set)
    timer.start()
    try:
        result = pgbench.run(INFO, str(uuid.uuid4()), 100, 4, 4, 15, stop, lambda value: None)
    finally:
        timer.join()
    assert terminated.is_set() and result["unknown"] == 1
    assert result["native_exit_code"] == -15


def test_binary_version_and_hash_are_observed_not_assumed(monkeypatch, tmp_path):
    binary = tmp_path / "pgbench"
    binary.write_bytes(b"test-native-binary")
    monkeypatch.setattr(pgbench, "BINARY", binary)
    from app.protocol import ROOT
    def output(args, **kwargs):
        if "--version" in args:
            return "pgbench (PostgreSQL) 17.11 (test distribution)\n"
        return "-- tpcb-like: <builtin: TPC-B (sort of)>\n" + (ROOT / "workloads/tpcb-like.sql").read_text()
    monkeypatch.setattr(pgbench.subprocess, "check_output", output)
    monkeypatch.setattr(pgbench.ctypes, "CDLL", lambda name: types.SimpleNamespace(PQlibVersion=lambda: 170011))
    value = pgbench.inspect_binary(170011)
    assert len(value["pgbench_binary_hash"]) == 64
    with pytest.raises(ValueError, match="exactly match"):
        pgbench.inspect_binary(170010)


def test_native_initializer_uses_stock_logged_tables_and_is_scoped(monkeypatch):
    from unittest.mock import MagicMock
    captured = {}
    def launch(args, **kwargs):
        captured.update(args=args, env=kwargs["env"])
        return Process("done in 10 seconds\n")
    monkeypatch.setattr(pgbench.subprocess, "Popen", launch)
    result = pgbench.initialize(INFO, 16000, MagicMock(), lambda line: None)
    assert result["native_exit_code"] == 0
    assert "--init-steps=dtgvp" in captured["args"] and "--scale=16000" in captured["args"]
    assert "--fillfactor=100" in captured["args"]
    assert "--unlogged-tables" not in captured["args"]
    with pytest.raises(ValueError, match="scoped"):
        pgbench.initialize({**INFO, "dbname": "postgres"}, 16000, MagicMock(), lambda line: None)


def test_failed_initializer_is_explicit_and_never_replayed(monkeypatch):
    from unittest.mock import MagicMock
    monkeypatch.setattr(pgbench.subprocess, "Popen", lambda *args, **kwargs: Process("failure", 2))
    with pytest.raises(RuntimeError, match="not replayed"):
        pgbench.initialize(INFO, 16000, MagicMock(), lambda line: None)


def test_bootstrap_extracts_only_exact_pgbench_without_installing_another_server(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    from app import bootstrap
    monkeypatch.setattr(bootstrap, "find_library", lambda name: None)
    monkeypatch.setattr(pgbench, "BINARY", tmp_path / "native" / "pgbench")
    observed = []
    monkeypatch.setattr(pgbench, "inspect_binary", lambda version: observed.append(version))
    calls = []
    def command(args, **kwargs):
        calls.append(args)
        if args[:2] == ["apt-get", "download"]:
            assert args[2] == "postgresql-17=17.11-1.pgdg24.04+2"
            (Path(kwargs["cwd"]) / "exact.deb").write_bytes(b"package")
        if args[:2] == ["dpkg-deb", "--extract"]:
            binary = Path(args[3]) / "usr/lib/postgresql/17/bin/pgbench"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"native binary")
    monkeypatch.setattr(bootstrap, "command", command)
    bootstrap.prepare_pgbench({"major": 17, "package": "17.11-1.pgdg24.04+2",
                              "server_version_num": 170011})
    assert pgbench.BINARY.read_bytes() == b"native binary" and observed == [170011]
    assert ["apt-get", "install", "-y", "--no-install-recommends", "libpq5"] in calls
    assert not any("postgresql-" in " ".join(args) for args in calls
                   if args[:2] == ["apt-get", "install"])


def test_native_preparation_retry_preserves_completed_database_initialization(store, monkeypatch):
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    from app import bootstrap
    pin = {"server_version_num": 170011, "package": "17.11-1.pgdg24.04+2", "major": 17}
    store.write("bootstrap/selfhost.json", {"phase": "completed", "pin": pin})
    store.write("maintenance.json", {"operation": "seed", "done": True})
    monkeypatch.setattr(bootstrap, "Store", lambda: store)
    monkeypatch.setenv("KIND", "worker")
    monkeypatch.setenv("TARGET", "selfhost")
    monkeypatch.setattr(bootstrap, "Path", lambda path: types.SimpleNamespace(
        read_text=lambda: json.dumps({"KIND": "worker", "TARGET": "selfhost"})))
    monkeypatch.setattr(bootstrap, "configure_database", lambda *a: pytest.fail("database initialization replay"))
    monkeypatch.setattr(bootstrap, "SecretClient", lambda *a: pytest.fail("CA setup replay"))
    calls = []
    def prepare(value):
        assert value == pin
        calls.append(value)
        if len(calls) == 1:
            raise RuntimeError("native dependency missing")
    monkeypatch.setattr(bootstrap, "prepare_pgbench", prepare)
    with pytest.raises(SystemExit):
        bootstrap.main()
    assert store.read("bootstrap/selfhost.json")["phase"] == "failed"
    assert store.read("bootstrap/initialized-selfhost.json")["pin"] == pin
    monkeypatch.setattr(bootstrap.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=1, pw_gid=1), raising=False)
    for name in ("setgroups", "setgid", "setuid"):
        monkeypatch.setattr(bootstrap.os, name, lambda *a: None, raising=False)
    class ExecutedWorker(Exception):
        pass
    def execute(*args):
        raise ExecutedWorker()
    monkeypatch.setattr(bootstrap.os, "execv", execute)
    with pytest.raises(ExecutedWorker):
        bootstrap.main()
    assert len(calls) == 2
    assert store.read("bootstrap/selfhost.json")["phase"] == "completed"
