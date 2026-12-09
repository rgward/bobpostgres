"""One owned first load of the isolated private PostgreSQL banking database."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import threading
import time
import uuid

from app import pgbench
from tools import bare_pgbench_client as client, bare_postgres_node as node

ROOT = Path("/opt/caldova-bare/postgres-data")
CA = Path("/opt/caldova-bare/postgres-ca.crt")
UNIT = "caldova-bare-postgres-initialize"
MARKER = "CALDOVA_BARE_POSTGRES_DATA="
BINARY_HASH = "ec15d6e5d2545d43df2d4f920d89e048112c349c9c5d54e71a8acd447a859f0e"
WORKLOAD_HASH = "e8a8baf859ececfc83141d1688a8f1ac6c254bec1718702c26769f80e13808db"


def save(name, value):
    target = ROOT / (name + ".json")
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(target)


def validate_request(value):
    expected = {"environment": "koreacentral", "host": node.HOST, "address": node.FRONTEND,
                "database": node.DATABASE, "user": "caldova", "scale": 13333,
                "binarySha256": BINARY_HASH, "workloadSha256": WORKLOAD_HASH}
    if (set(value) != set(expected) | {"runId", "credential"}
            or any(value.get(key) != item for key, item in expected.items())
            or type(value.get("scale")) is not int
            or str(uuid.UUID(value["runId"])) != value["runId"]
            or not isinstance(value["credential"], str) or not value["credential"]):
        raise ValueError("First load must match the exact approved isolated PostgreSQL scope and native release")


def idle_other_units(exclude=UNIT):
    units = subprocess.check_output(
        ["systemctl", "list-units", "--all", "--type=service", "--plain", "--no-legend", "caldova-bare-*"],
        text=True, timeout=15)
    for line in units.splitlines():
        name = line.split()[0]
        if name == exclude + ".service":
            continue
        observed = subprocess.check_output(
            ["systemctl", "show", name, "--property=ActiveState,MainPID"], text=True, timeout=15)
        properties = dict(item.split("=", 1) for item in observed.splitlines() if "=" in item)
        if properties.get("ActiveState") not in ("inactive", "failed") or properties.get("MainPID") != "0":
            raise RuntimeError("Another owned native-client unit is active; no concurrent database load")


def generation_progress(line):
    match = re.search(r"(\d+) of (\d+) tuples \((\d+)%\)(?: of pgbench_accounts)? done", line)
    return ({"generatedAccounts": int(match[1]), "generationTarget": int(match[2]),
             "generationPercent": int(match[3])} if match else {})


def connection_info(password):
    if not CA.is_file():
        raise RuntimeError("Original private PostgreSQL CA is required")
    return {"host": node.HOST, "port": 5432, "dbname": node.DATABASE, "user": "caldova",
            "password": password, "sslmode": "verify-full", "sslrootcert": str(CA)}


def verify_writer(connection):
    with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
        peer, source = network.getpeername()[0], network.getsockname()[0]
    row = connection.execute(
        "SELECT current_setting('server_version_num')::int,pg_is_in_recovery(),"
        "current_setting('fsync'),current_setting('full_page_writes'),"
        "current_setting('synchronous_commit'),current_database(),current_user").fetchone()
    if (row != (170011, False, "on", "on", "on", node.DATABASE, "caldova")
            or not connection.pgconn.ssl_in_use or peer != node.FRONTEND or source != node.CLIENT):
        raise RuntimeError("Exact private full-TLS PostgreSQL writer/identity/durability not verified")
    return {"peerAddress": peer, "sourceAddress": source, "sslmode": "verify-full",
            "certificateVerified": True, "serverVersionNum": 170011}


def native_inventory():
    native = client.inventory()
    if native["binarySha256"] != BINARY_HASH or native["workloadSha256"] != WORKLOAD_HASH:
        raise RuntimeError("Original native binary and stock workload are required")
    return {key: native[key] for key in ("pgbenchVersion", "binarySha256", "workloadSha256", "cpus", "memoryGiB")}


def status():
    result = ROOT / "initialize-result.json"
    owner = ROOT / "initialize-owner.json"
    value = json.loads((result if result.exists() else owner).read_text()) if (
        result.exists() or owner.exists()) else {"state": "NotStarted"}
    if "startedAt" in value:
        value["elapsedSeconds"] = time.time() - value["startedAt"]
    observed = subprocess.check_output(
        ["systemctl", "show", UNIT, "--property=ActiveState,SubState,ExecMainStatus,MainPID"],
        text=True, timeout=15)
    properties = dict(item.split("=", 1) for item in observed.splitlines() if "=" in item)
    value["systemd"] = properties
    value["nativePids"] = []
    pid = int(properties.get("MainPID", "0"))
    children = Path(f"/proc/{pid}/task/{pid}/children")
    if pid and children.exists():
        for child in children.read_text().split():
            command = Path(f"/proc/{child}/comm")
            try:
                running = command.read_text().strip()
            except FileNotFoundError:
                continue
            if running == "pgbench":
                value["nativePids"].append(int(child))
    if value.get("state") == "Running" and properties.get("ActiveState") not in ("active", "activating"):
        value.update(state="Unknown", errorReason="Original owner has no terminal result and its unit is not active")
    return value


def initialize(request):
    import psycopg

    validate_request(request)
    os.umask(0o077)
    if (ROOT / "initialize-owner.json").exists() or (ROOT / "initialize-result.json").exists():
        raise RuntimeError("Original PostgreSQL first load exists; inspect it, never replay")
    state = {key: value for key, value in request.items() if key != "credential"}
    state.update(state="Running", startedAt=time.time(), phase="Preflight", benchmarkRun=False)
    with (ROOT / "initialize-owner.json").open("x") as stream:
        stream.write(json.dumps(state, indent=2))
    stop = threading.Event()

    def interrupted(_signal, _frame):
        stop.set()
        raise RuntimeError("Owned PostgreSQL first load interrupted; no replay")

    previous = signal.signal(signal.SIGTERM, interrupted)
    password = None
    try:
        idle_other_units()
        native = native_inventory()
        addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(
            node.HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)})
        if addresses != [node.FRONTEND]:
            raise RuntimeError("PostgreSQL DNS must resolve only to the approved private load balancer")
        password = client.decrypt(request["credential"])
        info = connection_info(password)
        with psycopg.connect(**info, connect_timeout=15, autocommit=True) as connection:
            identity = verify_writer(connection)
            if not connection.execute("SELECT pg_try_advisory_lock(746331333)").fetchone()[0]:
                raise RuntimeError("Another owned database operation is active")
            if connection.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')").fetchone()[0] != 0:
                raise RuntimeError("Only the approved empty database may receive the first load")
            state.update(phase="NativeInitialization", **identity, expectedAccounts=1333300000,
                         nativeInventory=native)
            save("initialize-owner", state)
            started = time.monotonic()
            with (ROOT / "initialize.log").open("x") as log:
                def receive(line):
                    log.write(line + "\n")
                    log.flush()
                    state.update(recentNativeOutput=line[-1000:], nativeElapsedSeconds=time.monotonic() - started)
                    state.update(generation_progress(line))
                    save("initialize-owner", state)

                code, _, expired = pgbench.native_process(
                    info, [str(client.ROOT / "pgbench"), "--initialize", "--init-steps=dtgvp",
                           "--fillfactor=100", "--quiet", "--scale=13333"],
                    stop, 21600, receive, "-c statement_timeout=21600000 -c lock_timeout=10000")
            state.update(nativeExit=code, nativeTimedOut=expired, nativeElapsedSeconds=time.monotonic() - started)
            if code != 0 or expired or stop.is_set():
                raise RuntimeError("Owned native PostgreSQL initialization did not complete successfully; no replay")
            state.update(phase="DataVerification", nativeCompletedAt=time.time())
            save("initialize-owner", state)
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            connection.execute("SET LOCAL statement_timeout='2h'")
            connection.execute("SET LOCAL lock_timeout='10s'")
            client.verify_counts(connection, state, lambda value: save("initialize-owner", value))
            connection.execute("ROLLBACK")
        state.update(state="Succeeded", phase="Complete", completedAt=time.time())
        save("initialize-result", state)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, psycopg.Error) as error:
        state.update(state="Failed", failedAt=time.time(), errorType=type(error).__name__,
                     sqlstate=getattr(error, "sqlstate", None),
                     errorReason=str(error) if isinstance(error, RuntimeError) else None)
        save("initialize-result", state)
        raise RuntimeError(f"Owned PostgreSQL first load failed: {type(error).__name__}; inspect retained state") from None
    finally:
        signal.signal(signal.SIGTERM, previous)
        password = None
        (ROOT / "initialize-request.json").unlink(missing_ok=True)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("initialize", "status"))
    args = parser.parse_args()
    value = initialize(json.loads(input())) if args.phase == "initialize" else status()
    print(MARKER + json.dumps(value), flush=True)


if __name__ == "__main__":
    main()
