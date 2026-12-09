"""Scoped native PostgreSQL stock benchmark; no initialization or reset."""
import argparse
import json
import os
import signal
import statistics
import subprocess
import threading
import time
import uuid

from app import pgbench
from tools import bare_postgres_data as data

MARKER = "CALDOVA_BARE_POSTGRES_RUN="


def directory(run_id):
    canonical = str(uuid.UUID(run_id))
    if canonical != run_id:
        raise ValueError("A canonical new run UUID is required")
    return data.ROOT / "runs" / canonical


def unit(run_id):
    directory(run_id)
    return "caldova-bare-postgres-run-" + run_id


def validate_request(value):
    settings = {"clients": 64, "threads": 64, "duration": 300}
    if (any(type(value.get(key)) is not int or value[key] != expected for key, expected in settings.items())
            or not all(key in value for key in settings)):
        raise ValueError("Only the specifically approved64clients/64jobs/300seconds run is supported")
    data.validate_request({key: item for key, item in value.items() if key not in settings})


def dataset_ready():
    proof = json.loads((data.ROOT / "initialize-result.json").read_text())
    if (proof.get("state") != "Succeeded" or proof.get("nativeExit") != 0
            or proof.get("counts") != data.client.EXPECTED_COUNTS or proof.get("primaryKeysVerified") is not True):
        raise RuntimeError("Exact original PostgreSQL dataset/count/index proof is required")


def inspect(connection):
    identity = data.verify_writer(connection)
    connection.execute("SET statement_timeout='60s'")
    connection.execute("SET lock_timeout='10s'")
    if not connection.execute("SELECT pg_try_advisory_lock(746331333)").fetchone()[0]:
        raise RuntimeError("Another owned database operation is active")
    keys = connection.execute(
        "SELECT c.relname,i.indisvalid,i.indisready FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND i.indisprimary "
        "ORDER BY c.relname").fetchall()
    if keys != [(name, True, True) for name in sorted(
            ("pgbench_accounts", "pgbench_branches", "pgbench_tellers"))]:
        raise RuntimeError("Three valid stock primary keys are required")
    maximum, superuser, reserved, used = connection.execute(
        "SELECT current_setting('max_connections')::int,current_setting('superuser_reserved_connections')::int,"
        "current_setting('reserved_connections')::int,(SELECT count(*) FROM pg_stat_activity)").fetchone()
    available = maximum - superuser - reserved - used
    limits = connection.execute(
        "SELECT d.datconnlimit,r.rolconnlimit,"
        "(SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()),"
        "(SELECT count(*) FROM pg_stat_activity WHERE usename=current_user) "
        "FROM pg_database d,pg_roles r WHERE d.datname=current_database() AND r.rolname=current_user").fetchone()
    if available < 72 or any(limit >= 0 and limit - count < 72
                             for limit, count in zip(limits[:2], limits[2:])):
        raise RuntimeError("Live global/database/role capacity must cover64clients plus8spare")
    return {**identity, "availableConnections": available, "databaseRoleLimits": list(limits)}


def preflight(request):
    import psycopg

    validate_request(request)
    dataset_ready()
    data.idle_other_units(exclude=unit(request["runId"]))
    native = data.native_inventory()
    info = data.connection_info(data.client.decrypt(request["credential"]))
    with psycopg.connect(**info, connect_timeout=15, autocommit=True) as connection:
        report = inspect(connection)
    return {"state": "Ready", "clients": 64, "threads": 64, "duration": 300,
            "database": data.node.DATABASE, "nativeInventory": native, **report}


def save(run_id, name, value):
    target = directory(run_id) / (name + ".json")
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(target)


def status(run_id):
    root = directory(run_id)
    target = root / ("result.json" if (root / "result.json").exists() else "owner.json")
    report = json.loads(target.read_text())
    properties = subprocess.check_output(
        ["systemctl", "show", unit(run_id), "--property=ActiveState,SubState,ExecMainStatus,MainPID"],
        text=True, timeout=15)
    report["systemd"] = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
    if report["state"] == "Running" and report["systemd"].get("ActiveState") not in ("active", "activating"):
        report.update(state="Unknown", errorReason="Original unit stopped without a terminal result")
    return report


def benchmark(request):
    import psycopg

    validate_request(request)
    run_id = request["runId"]
    root = directory(run_id)
    state = {key: value for key, value in request.items() if key != "credential"}
    state.update(state="Running", startedAt=time.time(), arguments=["-c64", "-j64", "-T300", "-P15", "--no-vacuum"])
    if (root / "result.json").exists():
        raise RuntimeError("Original run result exists; never replay")
    with (root / "owner.json").open("x") as stream:
        stream.write(json.dumps(state))
    stop = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    samples = []
    try:
        dataset_ready()
        data.idle_other_units(exclude=unit(run_id))
        state["nativeInventory"] = data.native_inventory()
        info = data.connection_info(data.client.decrypt(request["credential"]))
        with psycopg.connect(**info, connect_timeout=15, autocommit=True) as connection:
            state.update(inspect(connection))
            state["historyBefore"] = connection.execute("SELECT count(*) FROM pgbench_history").fetchone()[0]
            state["nativeLaunchedAt"] = time.time()
            save(run_id, "owner", state)
            with (root / "native.log").open("x") as log:
                def receive(line):
                    log.write(line + "\n")
                    log.flush()
                    sample = pgbench.progress(line)
                    if sample is not None:
                        samples.append(sample)
                        state["latestInterval"] = sample
                        save(run_id, "owner", state)

                code, text, expired = pgbench.native_process(
                    info, [str(data.client.ROOT / "pgbench"), *state["arguments"]],
                    stop, 360, receive, None)
            state.update(nativeExit=code, nativeExpired=expired, nativeStopped=stop.is_set(),
                         nativeCompletedAt=time.time())
            save(run_id, "owner", state)
            if code or expired or stop.is_set():
                raise RuntimeError("Owned native benchmark failed/canceled/timed out")
            summary = pgbench.summary(text)
            if not 295 <= summary["benchmark_elapsed"] <= 310:
                raise RuntimeError("Native elapsed time does not substantiate the requested300second run")
            after = connection.execute("SELECT count(*) FROM pgbench_history").fetchone()[0]
            state.update(summary=summary, historyAfter=after, historyDelta=after - state["historyBefore"])
            if summary["errors"] or summary["unknown"] or state["historyDelta"] != summary["transactions"]:
                raise RuntimeError("Native errors/unknown or history reconciliation mismatch")
        if not samples:
            raise RuntimeError("Actual native15second interval evidence is required")
        values = [sample["tps"] for sample in samples]
        save(run_id, "intervals", {"samples": samples})
        state["intervalStatistics"] = {"samples": len(values), "minimum": min(values), "maximum": max(values),
                                       "mean": statistics.mean(values), "intervalSeconds": 15}
        state.update(state="Succeeded", completedAt=time.time())
        save(run_id, "result", state)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, psycopg.Error) as error:
        state.update(state="Failed", failedAt=time.time(), errorType=type(error).__name__,
                     sqlstate=getattr(error, "sqlstate", None),
                     errorReason=str(error) if isinstance(error, (RuntimeError, ValueError)) else None)
        save(run_id, "result", state)
        raise RuntimeError(f"Owned PostgreSQL benchmark failed: {type(error).__name__}; inspect retained result") from None
    finally:
        signal.signal(signal.SIGTERM, previous)
        (root / "request.json").unlink(missing_ok=True)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("preflight", "benchmark", "status"))
    parser.add_argument("--run-id")
    args = parser.parse_args()
    os.umask(0o077)
    if args.phase == "status":
        if not args.run_id:
            raise ValueError("Original run UUID required")
        report = status(args.run_id)
    else:
        request = json.loads(input())
        report = preflight(request) if args.phase == "preflight" else benchmark(request)
    print(MARKER + json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
