import sys
import threading
import time
import types
from unittest.mock import MagicMock

import pytest

from app.protocol import start, state_name
from app.worker import Worker


@pytest.mark.parametrize("warmup", [False, True])
def test_run_preparation_uses_only_validated_profile_without_population_scans(monkeypatch, warmup):
    from app import database
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = (
        16000, database.digest(database.ROOT / "workloads/seed.sql"),
        database.digest(database.ROOT / "workloads/schema.sql"),
    )
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    guard = MagicMock()
    database.prepare_run(None, warmup, guard)
    statements = [str(call.args[0]) for call in connection.execute.call_args_list]
    assert statements == [
        "SET LOCAL statement_timeout='30s'",
        "SELECT scale,seed_hash,schema_hash FROM benchmark_profile",
    ]
    assert not any("count(" in statement.lower() or "pgbench_" in statement for statement in statements)
    guard.check.assert_called_once()


@pytest.mark.parametrize("profile", [
    None, (0, "seed", "schema"), (True, "seed", "schema"), (16001, "seed", "schema"),
    (16000, "wrong-seed", "wrong-schema"),
])
def test_run_preparation_rejects_missing_or_unapproved_profile(monkeypatch, profile):
    from app import database
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = profile
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    with pytest.raises(ValueError, match="initialized|profile"):
        database.prepare_run(None, False, MagicMock())


@pytest.mark.parametrize("target", ["selfhost", "horizon"])
def test_cancel_interrupts_preparation_query_before_worker_acknowledges(store, monkeypatch, target):
    from app import database
    from app.protocol import cancel, reconcile
    manifest = start(store, {}, "op")
    if target == "horizon":
        store.write("bootstrap/network.json", {"host": "private.example"})
    worker = Worker(store, target)
    entered, interrupted, finished = threading.Event(), threading.Event(), threading.Event()
    connection = MagicMock()
    connection.__enter__.return_value = connection

    def execute(statement):
        if str(statement).startswith("SELECT "):
            entered.set()
            assert interrupted.wait(3), "Cancellation never reached the blocked SQL"
            assert store.read(state_name(manifest["id"], target))["phase"] == "preparing"
            raise database.psycopg.errors.QueryCanceled("cancelled")
        return types.SimpleNamespace(fetchone=lambda: (16000,))

    connection.execute.side_effect = execute
    connection.cancel_safe.side_effect = lambda **kwargs: interrupted.set()
    connection.__exit__.side_effect = lambda *args: finished.set()
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    monkeypatch.setattr(worker, "inventory", lambda *args: pytest.fail("Native setup continued"))
    thread = threading.Thread(target=worker.run, args=(manifest,))
    thread.start()
    try:
        assert entered.wait(2)
        cancel(store, manifest["id"], "op")
        started = time.monotonic()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert time.monotonic() - started < 2
        assert interrupted.is_set() and finished.is_set()
        state = store.read(state_name(manifest["id"], target))
        assert state["phase"] == "cancelled" and state["result"] is None
        assert "error" not in state
        other = "horizon" if target == "selfhost" else "selfhost"
        assert reconcile(store)["phase"] != "cancelled"
        store.write(state_name(manifest["id"], other), {"phase": "cancelled"})
        assert reconcile(store)["phase"] == "cancelled"
        assert not store.locks
    finally:
        interrupted.set()
        thread.join(timeout=3)


@pytest.mark.parametrize("operation", ["history", "inventory"])
def test_cancel_interrupts_other_run_sql(store, monkeypatch, operation):
    from app import database
    from app.protocol import cancel
    from app.worker import RunControl
    manifest = start(store, {}, "op")
    worker = Worker(store, "selfhost")
    entered = threading.Event()
    interrupted = threading.Event()
    connection = MagicMock()
    connection.__enter__.return_value = connection

    def execute(statement):
        if str(statement).startswith("SET "):
            return
        entered.set()
        assert interrupted.wait(3)
        raise database.psycopg.errors.QueryCanceled("cancelled")

    connection.execute.side_effect = execute
    connection.cancel_safe.side_effect = lambda **kwargs: interrupted.set()
    monkeypatch.setattr(database, "connect", lambda *args: connection)

    def request_cancel():
        if entered.wait(2):
            cancel(store, manifest["id"], "op")

    requester = threading.Thread(target=request_cancel)
    requester.start()
    try:
        with store.locked(state_name(manifest["id"], "selfhost")) as guard:
            with RunControl(worker, manifest["id"], guard) as control:
                with pytest.raises(database.RunCancelled):
                    if operation == "history":
                        database.history_count(None, control)
                    else:
                        database.inventory(None, {}, control)
        assert interrupted.is_set()
        assert connection.__exit__.called
    finally:
        interrupted.set()
        requester.join(timeout=3)


def test_cancel_stops_native_process_without_progress_and_preserves_raw_output(store, monkeypatch):
    from app import database
    from app.protocol import cancel
    from app.worker import RunControl
    manifest = start(store, {}, "op")
    worker = Worker(store, "selfhost")
    entered = threading.Event()
    monkeypatch.setattr(database, "connection_info", lambda *args: {})
    monkeypatch.setattr(database, "history_count", lambda *args: pytest.fail("Verified cancelled run"))

    def native(*args):
        stop = args[6]
        entered.set()
        assert stop.wait(3), "Native watchdog was not signalled without progress"
        return {"transactions": 0, "elapsed": 1, "unknown": 1,
                "native_error": "terminated", "native_output": "partial native evidence"}

    monkeypatch.setattr("app.worker.banking_run", native)
    path = state_name(manifest["id"], "selfhost")

    def request_cancel():
        if entered.wait(2):
            cancel(store, manifest["id"], "op")

    requester = threading.Thread(target=request_cancel)
    requester.start()
    try:
        with store.locked(path) as guard, RunControl(worker, manifest["id"], guard) as control:
            with pytest.raises(database.RunCancelled):
                worker.execute(manifest, manifest["id"], 300, guard, {
                    "inventory": store.read("health/selfhost.json"), "history_baseline": 0,
                }, path, control)
        raw = store.read(f"runs/{manifest['id']}/selfhost/{manifest['id']}-raw.json")
        assert raw["pgbench_output"] == "partial native evidence"
        assert raw["backend_summary"]["unknown"] == 1
    finally:
        requester.join(timeout=3)


def test_cancellation_monitor_failure_is_not_a_cancel_acknowledgment(store, monkeypatch):
    from app.worker import RunControl
    manifest = start(store, {}, "op")
    worker = Worker(store, "selfhost")
    monkeypatch.setattr(worker, "is_cancelled", MagicMock(side_effect=OSError("storage unavailable")))
    with store.locked(state_name(manifest["id"], "selfhost")) as guard:
        with RunControl(worker, manifest["id"], guard) as control:
            assert control.stop.wait(2)
            with pytest.raises(RuntimeError, match="monitor failed"):
                control.check()


def test_unrequested_query_cancellation_is_still_an_error(monkeypatch):
    from app import database
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.side_effect = database.psycopg.errors.QueryCanceled("statement timeout")
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    with pytest.raises(database.psycopg.errors.QueryCanceled):
        database.history_count(None)


@pytest.mark.parametrize("fail_seed", [False, True])
def test_seed_executes_complete_sql_with_comment_semicolon_atomically(monkeypatch, fail_seed):
    from app import database
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.side_effect = [
        ("caldova_bank",), (0,), (10000000,),
    ]
    cursor = MagicMock()
    cursor.__enter__.return_value = cursor
    factory = MagicMock(return_value=cursor)
    monkeypatch.setattr(database, "connect", lambda credential: connection)
    monkeypatch.setattr(database.psycopg, "ClientCursor", factory)
    guard = MagicMock()
    script = (database.ROOT / "workloads/seed.sql").read_text()
    assert "; branch/teller filler" in script
    if fail_seed:
        cursor.execute.side_effect = RuntimeError("seed statement failed")
        with pytest.raises(RuntimeError, match="seed statement failed"):
            database.maintenance(None, "seed", 10000000, guard)
        assert connection.__exit__.call_args.args[0] is RuntimeError
        assert not any("INSERT INTO benchmark_profile" in str(call.args[0])
                       for call in connection.execute.call_args_list)
        guard.check.assert_not_called()
    else:
        database.maintenance(None, "seed", 10000000, guard)
        assert connection.__exit__.call_args.args == (None, None, None)
        guard.check.assert_called()
    factory.assert_called_once_with(connection)
    cursor.execute.assert_called_once_with(script, {"scale": 100})


def test_restarted_worker_never_replays_committed_phase(store, monkeypatch):
    monkeypatch.setenv("TARGET", "selfhost")
    run = start(store, {}, "op")
    path = state_name(run["id"], "selfhost")
    store.write(path, {"phase": "running", "heartbeat": 1, "pid": 123})
    worker = Worker(store, "selfhost")
    worker.run(run)
    assert store.read(path)["phase"] == "failed"
    assert "not replayed" in store.read(path)["error"]


def test_completed_maintenance_is_not_replayed(store, monkeypatch):
    store.write("maintenance.json", {"id": "cmd", "operation": "seed", "rows": 10, "done": False})
    for target in ("selfhost", "horizon"):
        store.write(f"maintenance/cmd/{target}.json", {"phase": "completed"})
    monkeypatch.setattr("app.database.maintenance", lambda *args: pytest.fail("replayed"))
    Worker(store, "selfhost").maintain()
    assert store.read("maintenance.json")["success"]


def test_interrupted_maintenance_fails_instead_of_replaying(store, monkeypatch):
    store.write("maintenance.json", {"id": "cmd", "operation": "seed", "rows": 10, "done": False})
    store.write("maintenance/cmd/selfhost.json", {"phase": "working"})
    monkeypatch.setattr("app.database.maintenance", lambda *args: pytest.fail("replayed"))
    Worker(store, "selfhost").maintain()
    assert store.read("maintenance/cmd/selfhost.json")["phase"] == "failed"


def test_minor_package_selection_is_not_latest(monkeypatch):
    # pwd is Linux-only. This import adapter exists only in the Windows unit test.
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    from app.bootstrap import exact_package
    listing = "postgresql-client-17 | 17.8-1.pgdg24.04+1 | repo\npostgresql-client-17 | 17.6-1.pgdg24.04+1 | repo"
    assert exact_package(170006, listing) == "17.6-1.pgdg24.04+1"
    with pytest.raises(ValueError):
        exact_package(170007, listing)


def test_execute_uses_direct_sql_and_verifies_persisted_history(store, monkeypatch):
    run = start(store, {}, "op")
    calls = []
    worker = Worker(store, "selfhost")
    inv = store.read("health/selfhost.json")
    monkeypatch.setattr(worker, "inventory", lambda *args: inv)
    monkeypatch.setattr("app.database.connection_info", lambda *args: {})
    monkeypatch.setattr("app.database.history_count", lambda *args: 1700)

    def generate(info, run_id, scale, concurrency, threads, duration, stop, publish, warmup, seed):
        calls.append((run_id, concurrency))
        assert scale == 16000 and threads == 64 and info == {}
        assert store.read(state_name(run["id"], "selfhost"))["current"] == {}
        return {"transactions": 1200, "elapsed": 3, "unknown": 0, "errors": 0}
    monkeypatch.setattr("app.worker.banking_run", generate)
    path = state_name(run["id"], "selfhost")
    with store.locked(path) as guard:
        state = {"inventory": inv, "history_baseline": 500}
        result = worker.execute(run, run["id"], 1, guard, state, path)
    assert result["verified"]
    assert calls[0] == (run["id"], 64)
    assert result["history_count"] == 1200
    assert state["verification"]["history_before"] == 500
    assert state["verification"]["history_after"] == 1700
    assert state["history_baseline"] == 1700
    assert store.read(f"runs/{run['id']}/selfhost/{run['id']}-raw.json")["backend_summary"]["transactions"] == 1200


def test_private_host_gate_blocks_before_fetching_any_secret(monkeypatch):
    from app.database import connection_info
    monkeypatch.setenv("TARGET", "horizon")
    monkeypatch.setenv("DB_HOST", "untrusted.example")
    monkeypatch.setattr("app.database.socket.getaddrinfo", lambda *a, **k: [
        (2, 1, 6, "", ("203.0.113.40", 5432))
    ])
    with pytest.raises(RuntimeError, match="approved private subnet"):
        connection_info(None)


@pytest.mark.parametrize("warmup_seconds", [0, 30])
def test_optional_warmup_never_executes_zero_duration_and_keeps_measurement(store, monkeypatch, warmup_seconds):
    manifest = start(store, {"warmup": warmup_seconds}, "op")
    worker = Worker(store, "selfhost")
    inventory = store.read("health/selfhost.json")
    peer = state_name(manifest["id"], "horizon")
    store.write(peer, {"phase": "ready", "inventory": store.read("health/horizon.json")})
    monkeypatch.setattr("app.database.prepare_run", lambda *args: None)
    monkeypatch.setattr("app.database.history_count", lambda *args: 0)
    monkeypatch.setattr(worker, "inventory", lambda *args: inventory)
    monkeypatch.setattr(worker, "wait_until", lambda *args: True)
    calls = []

    def reconcile():
        active = store.read("active.json")
        active.update(warmup_at=1, measure_at=2)
        store.write("active.json", active)

    def execute(m, run_id, duration, *args):
        assert duration > 0
        calls.append((run_id, duration))
        return {"verified": True}

    monkeypatch.setattr(worker, "reconcile", reconcile)
    monkeypatch.setattr(worker, "execute", execute)
    worker.run(manifest)
    expected = [(manifest["id"], 300)]
    if warmup_seconds:
        expected.insert(0, (manifest["warmup_id"], warmup_seconds))
    assert calls == expected
    state = store.read(state_name(manifest["id"], "selfhost"))
    assert state["phase"] == "completed"
    assert state["warmup_skipped"] is (warmup_seconds == 0)
    assert state["result"]["verified"]


@pytest.mark.parametrize("after", [499, 1699, 1701])
def test_stock_history_interference_or_loss_invalidates_result(store, monkeypatch, after):
    manifest = start(store, {}, "op")
    worker = Worker(store, "selfhost")
    inv = store.read("health/selfhost.json")
    monkeypatch.setattr(worker, "inventory", lambda *args: inv)
    monkeypatch.setattr("app.database.connection_info", lambda *args: {})
    monkeypatch.setattr("app.database.history_count", lambda *args: after)
    monkeypatch.setattr("app.worker.banking_run", lambda *args: {
        "transactions": 1200, "elapsed": 3, "unknown": 0, "errors": 0,
    })
    path = state_name(manifest["id"], "selfhost")
    with store.locked(path) as guard, pytest.raises(ValueError, match="shrank|History count"):
        worker.execute(manifest, manifest["id"], 1, guard,
                       {"inventory": inv, "history_baseline": 500}, path)


@pytest.mark.parametrize("failure", [None, "native", "count"])
def test_stock_reinitialization_invalidates_old_profile_and_requires_exact_counts(monkeypatch, failure):
    from app import database
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.side_effect = [
        ("caldova_bank",), ("170011",),
        (1599999999 if failure == "count" else 1600000000,), (16000,), (160000,), (0,),
    ]
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    monkeypatch.setattr(database, "connection_info", lambda *args: {"dbname": "caldova_bank"})
    monkeypatch.setattr("app.pgbench.inspect_binary", lambda version: {})
    initializer = MagicMock(return_value={"native_exit_code": 0})
    if failure == "native":
        initializer.side_effect = RuntimeError("native init failed")
    monkeypatch.setattr("app.pgbench.initialize", initializer)
    guard = MagicMock()
    if failure:
        with pytest.raises((ValueError, RuntimeError)):
            database.maintenance(None, "reinitialize", 1600000000, guard)
    else:
        result = database.maintenance(None, "reinitialize", 1600000000, guard)
        assert result["native_exit_code"] == 0
    statements = [call.args[0] for call in connection.execute.call_args_list]
    assert "DELETE FROM benchmark_profile" in statements
    inserted = any(isinstance(statement, str) and statement.startswith("INSERT INTO benchmark_profile")
                   for statement in statements)
    assert inserted is (failure is None)
    assert initializer.call_args.args[1] == 16000
