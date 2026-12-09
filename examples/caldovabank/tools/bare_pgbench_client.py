"""Private standalone native-client preparation; no dashboard, Blob or Key Vault."""
import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import uuid

from app.native_packages import exact_package

ROOT = Path("/opt/caldova-bare")
MARKER = "CALDOVA_BARE_CLIENT="
HOST = "rw.e29a367db587.koreacentral.horizondb.azure.com"
DATABASE = "caldova_bare"
EXPECTED = "10.74.1.4"
EXPECTED_COUNTS = {"pgbench_branches": 13333, "pgbench_tellers": 133330,
                   "pgbench_history": 0, "pgbench_accounts": 1333300000}
VERIFY_TIMEOUT = "2h"


def save_state(name, state):
    target = ROOT / name
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2))
    temporary.replace(target)


def dataset_verified():
    return any(json.loads(path.read_text()).get("state") == "Succeeded"
               for path in (ROOT / "verify-result.json", ROOT / "initialize-result.json")
               if path.exists())


def verify_counts(connection, state, progress):
    state["counts"] = {}
    for table, expected in EXPECTED_COUNTS.items():
        state.update(currentTable=table, tableStartedAt=time.time())
        progress(state)
        count = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        state["counts"][table] = count
        state["lastTableSeconds"] = time.time() - state["tableStartedAt"]
        progress(state)
        if count != expected:
            raise RuntimeError("Exact count differs from the approved scale; data remains unchanged")
    state.pop("currentTable")
    state.pop("tableStartedAt")
    indexes = connection.execute(
        "SELECT c.relname,i.indisvalid,i.indisready FROM pg_index i "
        "JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND i.indisprimary ORDER BY c.relname").fetchall()
    if indexes != [(table, True, True) for table in sorted(
            ("pgbench_accounts", "pgbench_branches", "pgbench_tellers"))]:
        raise RuntimeError("Three valid stock primary keys are required; no index repair is implicit")
    state["primaryKeysVerified"] = True
    state["databaseBytes"] = connection.execute("SELECT pg_database_size(current_database())").fetchone()[0]


def command(args, **kwargs):
    return subprocess.run(args, check=True, timeout=900, **kwargs)


def prepare():
    if (ROOT / "ready.json").exists():
        raise RuntimeError("Original native preparation already completed; inspect instead of replaying")
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    command(["apt-get", "update", "-q"])
    command(["apt-get", "install", "-y", "--no-install-recommends",
             "ca-certificates", "curl", "gnupg", "openssl", "python3-venv"])
    command(["curl", "--max-time", "90", "-fsSL",
             "https://www.postgresql.org/media/keys/ACCC4CF8.asc",
             "-o", "/usr/share/keyrings/pgdg.asc"])
    Path("/usr/share/keyrings/pgdg.asc").chmod(0o644)
    repository = Path("/etc/apt/sources.list.d/pgdg.list")
    repository.write_text(
        "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt noble-pgdg main\n")
    repository.chmod(0o644)
    command(["apt-get", "update", "-q"])
    listing = subprocess.check_output(["apt-cache", "madison", "postgresql-client-17"],
                                     text=True, timeout=30)
    package = exact_package(170011, listing)
    command(["apt-get", "install", "-y", "--no-install-recommends",
             "libpq5", f"postgresql-client-17={package}"])
    with tempfile.TemporaryDirectory(prefix="caldova-native-") as directory:
        command(["apt-get", "download", f"postgresql-17={package}"], cwd=directory)
        packages = list(Path(directory).glob("*.deb"))
        if len(packages) != 1:
            raise RuntimeError("Exactly one signed-repository native package required")
        command(["dpkg-deb", "--extract", str(packages[0]), directory + "/extracted"])
        shutil.copy2(Path(directory) / "extracted/usr/lib/postgresql/17/bin/pgbench", ROOT / "pgbench")
    command(["python3", "-m", "venv", str(ROOT / "venv")])
    command([str(ROOT / "venv/bin/python"), "-m", "pip", "install",
             "--only-binary=:all:", "--disable-pip-version-check", "psycopg[binary]==3.2.12"])
    command(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
             "-out", str(ROOT / "transport.pem")], stderr=subprocess.DEVNULL)
    (ROOT / "transport.pem").chmod(0o600)
    report = inventory()
    (ROOT / "ready.json").write_text(json.dumps(report, indent=2))
    print(MARKER + json.dumps(report), flush=True)


def inventory():
    version = subprocess.check_output([str(ROOT / "pgbench"), "--version"], text=True, timeout=10).strip()
    if not re.fullmatch(r"pgbench \(PostgreSQL\) 17\.11(?:\s.*)?", version):
        raise RuntimeError("Standalone client must be exactly pgbench17.11")
    memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) / 1048576
    if os.cpu_count() != 8 or not 60 <= memory <= 65:
        raise RuntimeError("Standalone worker must expose eight CPUs and approximately64GiB RAM")
    public = subprocess.check_output(
        ["openssl", "pkey", "-in", str(ROOT / "transport.pem"), "-pubout"], text=True, timeout=10)
    addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(
        HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)})
    if addresses != [EXPECTED]:
        raise RuntimeError("Canonical verified-TLS writer does not resolve to the private endpoint")
    script = subprocess.check_output([str(ROOT / "pgbench"), "--show-script=tpcb-like"],
                                     stderr=subprocess.STDOUT, text=True, timeout=10)
    script = script[script.index("\\set aid"):].replace("\r\n", "\n").rstrip() + "\n"
    initialized = dataset_verified()
    return {"pgbenchVersion": version, "binarySha256": hashlib.sha256((ROOT / "pgbench").read_bytes()).hexdigest(),
            "workloadSha256": hashlib.sha256(script.encode()).hexdigest(), "cpus": os.cpu_count(),
            "memoryGiB": memory, "resolvedAddresses": addresses, "host": HOST, "transportPublicKey": public,
            "database": DATABASE, "datasetInitialized": initialized, "benchmarkRun": False}


def decrypt(ciphertext):
    return subprocess.check_output([
        "openssl", "pkeyutl", "-decrypt", "-inkey", str(ROOT / "transport.pem"),
        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256",
    ], input=base64.b64decode(ciphertext, validate=True), timeout=10).decode()


def create_database(ciphertext):
    if not (ROOT / "ready.json").exists():
        raise RuntimeError("Native client preparation has not completed")
    import psycopg
    password = decrypt(ciphertext)
    addresses = {entry[4][0] for entry in socket.getaddrinfo(
        HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)}
    if addresses != {EXPECTED}:
        raise RuntimeError("SQL writer DNS no longer matches the private endpoint")
    root = ssl.get_default_verify_paths().cafile
    if not root or not Path(root).is_file():
        raise RuntimeError("System CA bundle required; no certificate-verification fallback")
    try:
        with psycopg.connect(host=HOST, port=5432, dbname="postgres", user="caldovaadmin",
                             password=password, sslmode="verify-full",
                             sslrootcert=root,
                             connect_timeout=15, autocommit=True) as connection:
            with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                peer, source = network.getpeername()[0], network.getsockname()[0]
            if (not connection.pgconn.ssl_in_use or peer != EXPECTED
                    or ipaddress.ip_address(source) not in ipaddress.ip_network("10.74.3.0/24")):
                raise RuntimeError("Actual SQL socket/TLS is not the approved private path")
            row = connection.execute(
                "SELECT current_setting('server_version_num')::int, pg_is_in_recovery()").fetchone()
            if row != (170011, False):
                raise RuntimeError("Database is not the exact PG17.11 writer")
            if connection.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DATABASE,)).fetchone():
                raise RuntimeError("Isolated benchmark database already exists; inspect, never replace")
            connection.execute("CREATE DATABASE caldova_bare")
    except psycopg.Error as error:
        raise RuntimeError(f"Private SQL operation failed: {type(error).__name__}; SQLSTATE={error.sqlstate}") from None
    finally:
        password = None
    report = {"database": DATABASE, "serverVersionNum": 170011, "peerAddress": peer,
              "sourceAddress": source, "sslmode": "verify-full", "certificateVerified": True,
              "created": True, "datasetInitialized": False, "benchmarkRun": False}
    print(MARKER + json.dumps(report), flush=True)


def initialization_status():
    result = ROOT / "initialize-result.json"
    owner = ROOT / "initialize-owner.json"
    state = json.loads(result.read_text()) if result.exists() else (
        json.loads(owner.read_text()) if owner.exists() else {"state": "NotStarted"})
    verification = ROOT / "verify-result.json"
    verification_owner = ROOT / "verify-owner.json"
    verifying = verification.exists() or verification_owner.exists()
    if verifying:
        original_state = state["state"]
        state = json.loads((verification if verification.exists() else verification_owner).read_text())
        state["initializationState"] = original_state
    log = ROOT / "initialize.log"
    if log.exists():
        state["recentNativeOutput"] = log.read_text()[-1600:]
    state["systemd"] = subprocess.run(
        ["systemctl", "show", "caldova-bare-verify" if verifying else "caldova-bare-initialize",
         "--property=ActiveState,SubState,ExecMainStatus"],
        capture_output=True, text=True, timeout=15, check=True).stdout.strip()
    return state


def initialize(ciphertext):
    import psycopg
    os.umask(0o077)
    if not (ROOT / "ready.json").exists():
        raise RuntimeError("Native client readiness required before initialization")
    owner_path = ROOT / "initialize-owner.json"
    if owner_path.exists() or (ROOT / "initialize-result.json").exists():
        raise RuntimeError("Original initialization exists; inspect, never replay")
    inventory()
    password = decrypt(ciphertext)
    root = ssl.get_default_verify_paths().cafile
    if not root or not Path(root).is_file():
        raise RuntimeError("System-root verified TLS required before initialization")
    started = time.time()
    state = {"state": "Running", "database": DATABASE, "scale": 13333,
             "expectedAccounts": 1333300000, "startedAt": started, "benchmarkRun": False}
    with owner_path.open("x") as stream:
        stream.write(json.dumps(state, indent=2))
    process = None

    def interrupted(_signal, _frame):
        raise RuntimeError("Owned initial load interrupted; no replay")

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        with psycopg.connect(host=HOST, port=5432, dbname=DATABASE, user="caldovaadmin",
                             password=password, sslmode="verify-full", sslrootcert=root,
                             connect_timeout=15, autocommit=True) as connection:
            with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                peer, source = network.getpeername()[0], network.getsockname()[0]
            if (not connection.pgconn.ssl_in_use or peer != EXPECTED or source != "10.74.3.4"):
                raise RuntimeError("Initial load is not on the approved fully verified private route")
            row = connection.execute(
                "SELECT current_setting('server_version_num')::int,pg_is_in_recovery(),"
                "current_setting('fsync'),current_setting('synchronous_commit')").fetchone()
            if row != (170011, False, "on", "on"):
                raise RuntimeError("Approved exact PG17.11 writer/durability not verified")
            if not connection.execute("SELECT pg_try_advisory_lock(746331333)").fetchone()[0]:
                raise RuntimeError("Another owned database operation is active")
            if connection.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')").fetchone()[0] != 0:
                raise RuntimeError("Initial load requires the approved empty isolated database")
            state.update(peerAddress=peer, sourceAddress=source, sslmode="verify-full",
                         certificateVerified=True, serverVersionNum=170011)
            owner_path.write_text(json.dumps(state, indent=2))
            with tempfile.TemporaryDirectory(prefix="caldova-bare-init-") as directory:
                pgpass = Path(directory) / "pgpass"
                pgpass.touch(mode=0o600)
                escaped = password.replace("\\", "\\\\").replace(":", "\\:")
                pgpass.write_text(f"{HOST}:5432:{DATABASE}:caldovaadmin:{escaped}\n")
                environment = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
                environment.update(PGHOST=HOST, PGPORT="5432", PGDATABASE=DATABASE, PGUSER="caldovaadmin",
                                   PGSSLMODE="verify-full", PGSSLROOTCERT=root, PGPASSFILE=str(pgpass),
                                   PGCONNECT_TIMEOUT="15", PGAPPNAME="caldova-bare-initialize",
                                   PGOPTIONS="-c statement_timeout=21600000 -c lock_timeout=10000", LC_ALL="C")
                with (ROOT / "initialize.log").open("x") as log:
                    process = subprocess.Popen(
                        [str(ROOT / "pgbench"), "--initialize", "--init-steps=dtgvp", "--fillfactor=100",
                         "--quiet", "--scale=13333"], env=environment, stdin=subprocess.DEVNULL,
                        stdout=log, stderr=subprocess.STDOUT)
                    state["nativePid"] = process.pid
                    owner_path.write_text(json.dumps(state, indent=2))
                    try:
                        code = process.wait(timeout=21600)
                    finally:
                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=10)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait(timeout=10)
                if code != 0:
                    raise RuntimeError("Owned native initialization failed; inspect retained log, no replay")
            state.update(nativeExit=0, nativeCompletedAt=time.time(), phase="DataVerification")
            save_state("initialize-owner.json", state)
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            connection.execute(f"SET LOCAL statement_timeout='{VERIFY_TIMEOUT}'")
            connection.execute("SET LOCAL lock_timeout='10s'")
            verify_counts(connection, state, lambda value: save_state("initialize-owner.json", value))
            connection.execute("ROLLBACK")
            state.update(state="Succeeded", completedAt=time.time())
    except (RuntimeError, OSError, subprocess.SubprocessError, psycopg.Error) as error:
        state.update(state="Failed", failedAt=time.time(), errorType=type(error).__name__,
                     sqlstate=getattr(error, "sqlstate", None))
        (ROOT / "initialize-result.json").write_text(json.dumps(state, indent=2))
        raise RuntimeError(f"Initial load failed: {type(error).__name__}; inspect owned result/log") from None
    finally:
        signal.signal(signal.SIGTERM, previous)
        password = None
        (ROOT / "initialize-request.enc").unlink(missing_ok=True)
    (ROOT / "initialize-result.json").write_text(json.dumps(state, indent=2))
    print(MARKER + json.dumps(state), flush=True)


def verify_loaded_data(ciphertext):
    import psycopg
    os.umask(0o077)
    original = json.loads((ROOT / "initialize-result.json").read_text())
    native_log = (ROOT / "initialize.log").read_text()
    if (original.get("state") != "Failed" or original.get("errorType") != "QueryCanceled"
            or original.get("sqlstate") != "57014" or original.get("database") != DATABASE
            or original.get("scale") != 13333 or not re.search(
                r"^done in [\d.]+ s \(drop tables .*primary keys [\d.]+ s\)\.$", native_log, re.M)):
        raise RuntimeError("Verification recovery requires the original completed-native/count-cancellation proof")
    unit = subprocess.check_output(
        ["systemctl", "show", "caldova-bare-initialize", "--property=ActiveState", "--value"],
        text=True, timeout=15).strip()
    if unit not in ("failed", "inactive"):
        raise RuntimeError("Original initialization must be stopped before read-only verification")
    if (ROOT / "verify-owner.json").exists() or (ROOT / "verify-result.json").exists():
        raise RuntimeError("Original verification already submitted; inspect, never replay")
    inventory()
    state = {"state": "Running", "phase": "DataVerification", "database": DATABASE, "scale": 13333,
             "expectedAccounts": 1333300000, "startedAt": time.time(), "counts": {},
             "statementTimeout": VERIFY_TIMEOUT, "transactionReadOnly": True, "benchmarkRun": False,
             "nativeInitializationCompleted": True}
    with (ROOT / "verify-owner.json").open("x") as stream:
        stream.write(json.dumps(state, indent=2))
    password = None

    def interrupted(_signal, _frame):
        raise RuntimeError("Owned verification interrupted; loaded data remains unchanged")

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        password = decrypt(ciphertext)
        root = ssl.get_default_verify_paths().cafile
        if not root or not Path(root).is_file():
            raise RuntimeError("System-root verified TLS required before data verification")
        with psycopg.connect(host=HOST, port=5432, dbname=DATABASE, user="caldovaadmin",
                             password=password, sslmode="verify-full", sslrootcert=root,
                             connect_timeout=15, autocommit=True) as connection:
            with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                peer, source = network.getpeername()[0], network.getsockname()[0]
            if not connection.pgconn.ssl_in_use or peer != EXPECTED or source != "10.74.3.4":
                raise RuntimeError("Verification is not using the approved private verified-TLS route")
            if not connection.execute("SELECT pg_try_advisory_lock(746331333)").fetchone()[0]:
                raise RuntimeError("Another owned database operation is active; no verification started")
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            connection.execute(f"SET LOCAL statement_timeout='{VERIFY_TIMEOUT}'")
            connection.execute("SET LOCAL lock_timeout='10s'")
            row = connection.execute(
                "SELECT current_setting('server_version_num')::int,pg_is_in_recovery(),"
                "current_setting('transaction_read_only'),current_database(),current_user").fetchone()
            if row != (170011, False, "on", DATABASE, "caldovaadmin"):
                raise RuntimeError("Exact PG17.11 writer/read-only isolated database not verified")
            state.update(peerAddress=peer, sourceAddress=source, sslmode="verify-full",
                         certificateVerified=True, serverVersionNum=170011)
            verify_counts(connection, state, lambda value: save_state("verify-owner.json", value))
            connection.execute("ROLLBACK")
        state.update(state="Succeeded", completedAt=time.time())
    except (RuntimeError, OSError, subprocess.SubprocessError, psycopg.Error) as error:
        reason = ("statement_timeout" if getattr(error, "sqlstate", None) == "57014"
                  and "statement timeout" in str(error).lower() else None)
        state.update(state="Failed", failedAt=time.time(), errorType=type(error).__name__,
                     sqlstate=getattr(error, "sqlstate", None), errorReason=reason)
        save_state("verify-result.json", state)
        raise RuntimeError(f"Data verification failed: {type(error).__name__}; inspect owned result") from None
    finally:
        password = None
        signal.signal(signal.SIGTERM, previous)
        (ROOT / "verify-request.enc").unlink(missing_ok=True)
    save_state("verify-result.json", state)
    print(MARKER + json.dumps(state), flush=True)


def benchmark_status(run_id):
    run_id = str(uuid.UUID(run_id))
    result = ROOT / f"benchmark-{run_id}-result.json"
    owner = ROOT / f"benchmark-{run_id}-owner.json"
    state = json.loads((result if result.exists() else owner).read_text())
    state["systemd"] = subprocess.check_output(
        ["systemctl", "show", f"caldova-bare-run-{run_id}",
         "--property=ActiveState,SubState,MainPID"], text=True, timeout=15).strip()
    return state


def benchmark(ciphertext, run_id):
    import psycopg
    from app import pgbench

    run_id = str(uuid.UUID(run_id))
    os.umask(0o077)
    owner = ROOT / f"benchmark-{run_id}-owner.json"
    result_name = f"benchmark-{run_id}-result.json"
    if owner.exists() or (ROOT / result_name).exists():
        raise RuntimeError("Owned benchmark already exists; never replay")
    proof = json.loads((ROOT / "verify-result.json").read_text())
    if (proof.get("state") != "Succeeded" or proof.get("counts") != EXPECTED_COUNTS
            or proof.get("primaryKeysVerified") is not True):
        raise RuntimeError("Completed exact dataset/key verification required")
    for unit in ("caldova-bare-initialize", "caldova-bare-verify"):
        active = subprocess.check_output(
            ["systemctl", "show", unit, "--property=ActiveState", "--value"],
            text=True, timeout=15).strip()
        if active not in ("inactive", "failed"):
            raise RuntimeError("Dataset operation is still active; benchmark not started")
    report = inventory()
    if (report["binarySha256"] !=
            "ec15d6e5d2545d43df2d4f920d89e048112c349c9c5d54e71a8acd447a859f0e"
            or report["workloadSha256"] !=
            "e8a8baf859ececfc83141d1688a8f1ac6c254bec1718702c26769f80e13808db"):
        raise RuntimeError("Native binary or stock workload changed")
    arguments = [str(ROOT / "pgbench"), "-c64", "-j64", "-T300", "-P15", "--no-vacuum"]
    state = {"state": "Running", "runId": run_id, "database": DATABASE, "scale": 13333,
             "clients": 64, "threads": 64, "duration": 300, "arguments": arguments[1:],
             "startedAt": time.time(), "inventory": report}
    with owner.open("x") as stream:
        stream.write(json.dumps(state, indent=2))
    stop = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    password = None
    try:
        password = decrypt(ciphertext)
        root = ssl.get_default_verify_paths().cafile
        if not root or not Path(root).is_file():
            raise RuntimeError("System-root verified TLS required")
        info = {"host": HOST, "port": 5432, "dbname": DATABASE, "user": "caldovaadmin",
                "password": password, "sslmode": "verify-full", "sslrootcert": root}
        with psycopg.connect(**info, connect_timeout=15, autocommit=True) as connection:
            with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                peer, source = network.getpeername()[0], network.getsockname()[0]
            if not connection.pgconn.ssl_in_use or peer != EXPECTED or source != "10.74.3.4":
                raise RuntimeError("Benchmark is not on the approved verified private route")
            connection.execute("SET statement_timeout='60s'")
            connection.execute("SET lock_timeout='10s'")
            identity = connection.execute(
                "SELECT current_setting('server_version_num')::int,pg_is_in_recovery(),"
                "current_setting('fsync'),current_setting('synchronous_commit'),"
                "current_database(),current_user").fetchone()
            if identity != (170011, False, "on", "on", DATABASE, "caldovaadmin"):
                raise RuntimeError("Exact writer/database/durability not verified")
            if not connection.execute("SELECT pg_try_advisory_lock(746331333)").fetchone()[0]:
                raise RuntimeError("Another owned database operation is active")
            keys = connection.execute(
                "SELECT c.relname,i.indisvalid,i.indisready FROM pg_index i "
                "JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND i.indisprimary ORDER BY c.relname").fetchall()
            if keys != [(table, True, True) for table in sorted(
                    ("pgbench_accounts", "pgbench_branches", "pgbench_tellers"))]:
                raise RuntimeError("Valid stock primary keys required")
            maximum, superuser, reserved, used = connection.execute(
                "SELECT current_setting('max_connections')::int,"
                "current_setting('superuser_reserved_connections')::int,"
                "current_setting('reserved_connections')::int,"
                "(SELECT count(*) FROM pg_stat_activity)").fetchone()
            available = maximum - superuser - reserved - used
            if available < 72:
                raise RuntimeError("Insufficient connection capacity for64clients plus8spare")
            limits = connection.execute(
                "SELECT d.datconnlimit,r.rolconnlimit,"
                "(SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()),"
                "(SELECT count(*) FROM pg_stat_activity WHERE usename=current_user) "
                "FROM pg_database d,pg_roles r WHERE d.datname=current_database() "
                "AND r.rolname=current_user").fetchone()
            if any(limit >= 0 and limit - count < 72
                   for limit, count in zip(limits[:2], limits[2:])):
                raise RuntimeError("Database/role connection limit lacks64clients plus8spare")
            history = connection.execute("SELECT count(*) FROM pgbench_history").fetchone()[0]
            state.update(peerAddress=peer, sourceAddress=source, sslmode="verify-full",
                         certificateVerified=True, serverVersionNum=170011,
                         historyBefore=history, availableConnections=available,
                         databaseRoleLimits=list(limits), nativeLaunchedAt=time.time())
            save_state(owner.name, state)
            with (ROOT / f"benchmark-{run_id}.log").open("x") as log:
                def receive(line):
                    log.write(line + "\n")
                    log.flush()

                code, text, expired = pgbench.native_process(
                    info, arguments, stop, 360, receive, None)
            state.update(nativeExit=code, nativeExpired=expired, nativeStopped=stop.is_set(),
                         nativeCompletedAt=time.time())
            save_state(owner.name, state)
            if code or expired or stop.is_set():
                raise RuntimeError("Native benchmark failed/canceled/timed out; inspect owned log")
            summary = pgbench.summary(text)
            history_after = connection.execute("SELECT count(*) FROM pgbench_history").fetchone()[0]
            state.update(summary=summary, historyAfter=history_after,
                         historyDelta=history_after - history)
            if summary["errors"] or state["historyDelta"] != summary["transactions"]:
                raise RuntimeError("Native errors or history reconciliation mismatch")
        state.update(state="Succeeded", completedAt=time.time())
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, psycopg.Error) as error:
        state.update(state="Failed", failedAt=time.time(), errorType=type(error).__name__,
                     sqlstate=getattr(error, "sqlstate", None),
                     errorReason=str(error) if isinstance(error, (RuntimeError, ValueError)) else None)
        save_state(result_name, state)
        raise RuntimeError(f"Owned benchmark failed: {type(error).__name__}; inspect result/log") from None
    finally:
        password = None
        signal.signal(signal.SIGTERM, previous)
        (ROOT / f"benchmark-{run_id}-request.enc").unlink(missing_ok=True)
    save_state(result_name, state)
    print(MARKER + json.dumps(state), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "inventory", "create-database", "initialize",
                                        "verify-data", "status", "benchmark", "benchmark-status"))
    parser.add_argument("--run-id")
    args = parser.parse_args()
    if args.phase == "benchmark":
        benchmark(input(), args.run_id)
    elif args.phase == "benchmark-status":
        print(MARKER + json.dumps(benchmark_status(args.run_id)), flush=True)
    elif args.phase == "verify-data":
        verify_loaded_data(input())
    elif args.phase == "initialize":
        initialize(input())
    elif args.phase == "status":
        print(MARKER + json.dumps(initialization_status()), flush=True)
    elif args.phase == "create-database":
        create_database(input())
    elif args.phase == "prepare":
        prepare()
    else:
        print(MARKER + json.dumps(inventory()), flush=True)


if __name__ == "__main__":
    main()
