"""Standalone native test transported to an existing worker; no application run API."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid
from app.environment import current


def command(binary, clients, threads, duration, progress=15):
    if (type(clients) is not int or not 1 <= clients <= 128
            or type(threads) is not int or not 1 <= threads <= min(64, clients)
            or clients % threads or type(duration) is not int or not 1 <= duration <= 600
            or type(progress) is not int or not 1 <= progress <= 600):
        raise ValueError("Invalid direct benchmark clients/jobs/duration/progress")
    return [str(binary), f"-c{clients}", f"-j{threads}", f"-T{duration}",
            f"-P{progress}", "--no-vacuum"]


def headroom(connection, clients):
    maximum, superuser, reserved, existing = connection.execute(
        "SELECT current_setting('max_connections')::int,"
        "current_setting('superuser_reserved_connections')::int,"
        "current_setting('reserved_connections')::int,(SELECT count(*) FROM pg_stat_activity)"
    ).fetchone()
    available = maximum - superuser - reserved - existing
    if available < clients + 8:
        raise RuntimeError("Insufficient connection headroom for clients plus eight spare")
    return {"maximum": maximum, "superuser_reserved": superuser, "reserved": reserved,
            "existing": existing, "available": available, "clients": clients, "required_spare": 8}


def control_ok(value, run_id):
    if (not value or value.get("id") != run_id or value.get("cancel")
            or not 0 <= time.time() - value.get("heartbeat", 0) < 20):
        raise RuntimeError("Direct test cancelled or controller heartbeat lost")
    return value


def main(request):
    from app.environment import ENVIRONMENTS
    scope = ENVIRONMENTS[request["environment"]]
    config = json.loads(Path("/etc/caldovabank/config.json").read_text())
    if (config.get("BANK_ENVIRONMENT", "centralus") != scope.region
            or config.get("TARGET") != request["target"]
            or config.get("BLOB_URL", "").rstrip("/") != scope.blob_url
            or config.get("VAULT_URL", "").rstrip("/") != scope.vault_url
            or config.get("COMPARISON_TOPOLOGY") != "multi-zone-ha"):
        raise RuntimeError("Selected worker/environment is not the approved HA deployment")
    os.environ.update({key: str(value) for key, value in config.items()})
    from app import database, discovery, pgbench
    from app.store import Store
    store = Store()
    if request["target"] == "horizon":
        os.environ["DB_HOST"] = store.read("bootstrap/network.json")["host"]
    args = command(pgbench.BINARY, request["clients"], request["threads"], request["duration"],
                   request.get("progress", 15))

    def inspect():
        inventory = database.inventory(store.credential, discovery.hardware(store, request["target"]))
        if inventory["server_version_num"] != 170011 or inventory["scale"] != current().scale:
            raise RuntimeError(f"Direct test requires PostgreSQL17.11 and initialized scale{current().scale}")
        with database.connect(store.credential) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout='10s'")
            capacity = headroom(connection, request["clients"])
        return {"inventory": inventory, "headroom": capacity}

    if request["operation"] == "check":
        return {"phase": "checked", **inspect(), "command": args}
    run_id = str(uuid.UUID(request["id"]))
    prefix = f"direct-tests/{run_id}/"
    result = {"phase": "failed", "terminal": False, "native_exited": False, "verified": False,
              "target": request["target"], "id": run_id, "command": args}
    stop, finished = threading.Event(), threading.Event()
    watcher = None
    native_called = False
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as raw:
        try:
            for name in ("active.json", "maintenance.json"):
                lease = store.container.get_blob_client(name).get_blob_properties().lease
                if lease.status != "locked" or lease.duration != "infinite":
                    raise RuntimeError("Both original infinite benchmark exclusions are required")
            before_check = inspect()
            before = database.history_count(store.credential)
            store.write(prefix + request["target"] + "-ready.json", before_check)
            deadline = time.monotonic() + 300
            while True:
                control = control_ok(store.read(prefix + "control.json"), run_id)
                start_at = control.get("start_at")
                if start_at and time.time() >= start_at:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Paired native start gate timed out")
                time.sleep(.2)

            def watch():
                while not finished.wait(1):
                    try:
                        control_ok(store.read(prefix + "control.json"), run_id)
                    except Exception as exc:
                        result["watchdog_error"] = type(exc).__name__
                        stop.set()
                        return

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            info = database.connection_info(store.credential)
            result["launch_at"] = time.time()
            native_called = True
            code, text, expired = pgbench.native_process(
                info, args, stop, request["duration"] + 60, raw.write, options=None)
            result.update(native_exited=True, exit_code=code, expired=expired,
                          cancelled=stop.is_set(), raw=f"{prefix}{request['target']}.log")
            if code or expired or stop.is_set():
                raise RuntimeError("Native direct test failed, timed out or was cancelled")
            summary = pgbench.summary(text)
            after = database.history_count(store.credential)
            post = inspect()
            if (stop.is_set() or summary["errors"] or summary["unknown"]
                    or after - before != summary["transactions"]):
                raise RuntimeError("Direct native commits do not match exclusive history delta")
            result.update(phase="completed", verified=True, result=summary,
                          history_before=before, history_after=after, post=post)
        except Exception as exc:
            result.update(error=type(exc).__name__, verified=False, phase="failed")
            if type(exc) in (RuntimeError, ValueError, TimeoutError):
                result["detail"] = str(exc)
        finally:
            finished.set()
            if watcher:
                watcher.join()
            if not native_called:
                result["native_exited"] = True
            raw.seek(0)
            store.container.get_blob_client(prefix + request["target"] + ".log").upload_blob(
                raw.read(), overwrite=True)
            result.update(terminal=True, finished_at=time.time())
            store.write(prefix + request["target"] + "-result.json", result)
    return result
