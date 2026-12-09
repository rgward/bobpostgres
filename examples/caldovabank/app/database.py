"""Only private agents connect to PostgreSQL. Never serialize connection secrets."""
import hashlib
import contextlib
import ipaddress
import os
import socket
import subprocess
import time
import threading
import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import psycopg
from azure.keyvault.secrets import SecretClient
from psycopg import sql

from app.protocol import ROOT, workload_hash
from app.environment import current

DBNAME = current().database_name


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def connection_info(credential, admin=False):
    target = os.environ["TARGET"]
    host = os.environ["DB_HOST"]
    from app.protocol import HA_ENABLED
    pinned_host = current().horizon_public_host if target == "horizon" else None
    route = current().horizon_route if target == "horizon" else "private"
    if pinned_host and host != pinned_host:
        raise RuntimeError(f"Database hostname is not the approved {route} HorizonDB writer")
    permitted = ipaddress.ip_network("10.42.3.0/24") if target == "horizon" else {
        ipaddress.ip_address("10.42.1.10" if HA_ENABLED else "10.42.1.4")
    }
    if current().resource_group == "caldovabank-krc-orcas-pl-rg":
        permitted = {ipaddress.ip_address("10.74.1.4" if target == "horizon" else "10.74.4.10")}
    addresses = {entry[4][0] for entry in socket.getaddrinfo(host, 5432, type=socket.SOCK_STREAM)}
    if route == "azure-services":
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise RuntimeError("Database hostname does not resolve exclusively to approved public routing")
    elif not addresses or any(ipaddress.ip_address(address) not in permitted for address in addresses):
        raise RuntimeError("Database hostname does not resolve exclusively to the approved private subnet")
    if target == "horizon" and current().horizon_private_link:
        from app.discovery import observed_private_writer
        endpoint = observed_private_writer(SimpleNamespace(credential=credential))
        if addresses != set(endpoint["addresses"]):
            raise RuntimeError("Database DNS does not match the approved private writer endpoint")
    if os.environ["VAULT_URL"].rstrip("/") != current().vault_url:
        raise RuntimeError("Credentials vault is outside the selected banking environment")
    vault = SecretClient(os.environ["VAULT_URL"], credential)
    password = vault.get_secret(os.environ["DB_PASSWORD_SECRET"]).value
    if target == "horizon":
        user = os.environ.get("DB_USER", "caldovaadmin")
        root = "/etc/ssl/certs/ca-certificates.crt"
    else:
        user = "caldova"
        root = ("/opt/caldova-orcas-dashboard/db-ca.pem"
                if current().resource_group == "caldovabank-krc-orcas-pl-rg"
                else "/opt/caldovabank/db-ca.pem")
    info = {
        "host": host, "port": 5432, "user": user, "password": password,
        "dbname": "postgres" if admin else current().database_name, "sslmode": "verify-full",
        "sslrootcert": root, "connect_timeout": 15, "application_name": "caldovabank-backend",
    }
    if current().resource_group == "caldovabank-krc-orcas-pl-rg":
        info.update(keepalives=1, keepalives_idle=5, keepalives_interval=1, keepalives_count=2,
                    tcp_user_timeout=5000)
    return info


def connect(credential, admin=False):
    return psycopg.connect(**connection_info(credential, admin))


class RunCancelled(Exception):
    """The owned run was cancelled, not successfully verified."""


@contextlib.contextmanager
def run_connection(credential, control=None):
    if control:
        control.check()
    with connect(credential) as conn:
        if control is None:
            yield conn
            return
        finished = threading.Event()
        errors = []

        def interrupt():
            while not finished.wait(.1):
                if control.stop.is_set():
                    try:
                        # Repeat to cover cancellation between two statements.
                        conn.cancel_safe(timeout=1)
                    except Exception as exc:
                        errors.append(exc)
                        return

        watcher = threading.Thread(target=interrupt, daemon=True)
        watcher.start()
        try:
            control.check()
            try:
                yield conn
            except psycopg.errors.QueryCanceled:
                control.check()
                raise
            control.check()
        finally:
            finished.set()
            watcher.join()
            if errors:
                raise RuntimeError("Could not interrupt owned database query") from errors[0]


def maintenance(credential, operation, rows, guard, publish=lambda line: None):
    """Explicit durable command only; never called by read-only preflight."""
    if current().resource_group == "caldovabank-krc-orcas-pl-rg":
        raise RuntimeError("Orcas dashboard cannot bootstrap, reload, seed or reset existing data")
    if operation == "reinitialize":
        from app.pgbench import initialize, inspect_binary
        if type(rows) is not int or not 100000 <= rows <= 2_147_400_000 or rows % 100000:
            raise ValueError("Invalid stock initialization account count")
        with connect(credential) as connection:
            guard.on_lost(lambda: connection.cancel_safe(timeout=5))
            if connection.execute("SELECT current_database()").fetchone()[0] != DBNAME:
                raise RuntimeError("Database scope violation")
            version = int(connection.execute("SHOW server_version_num").fetchone()[0])
            inspect_binary(version)
            connection.execute("DELETE FROM benchmark_profile")
            guard.check()
        evidence = initialize(connection_info(credential), rows//100000, guard, publish)
        with connect(credential) as connection:
            guard.on_lost(lambda: connection.cancel_safe(timeout=5))
            connection.execute("SET LOCAL statement_timeout='3600s'")
            for table, expected in (("pgbench_accounts", rows), ("pgbench_branches", rows//100000),
                                    ("pgbench_tellers", rows//10000), ("pgbench_history", 0)):
                actual = connection.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
                ).fetchone()[0]
                if actual != expected:
                    raise ValueError(f"Stock initialization row count mismatch: {table}")
            connection.execute(
                "INSERT INTO benchmark_profile VALUES (true,%s,%s,%s)",
                (rows//100000, digest(ROOT / "workloads/seed.sql"), digest(ROOT / "workloads/schema.sql")),
            )
            guard.check()
        return evidence
    if operation == "bootstrap":
        with connect(credential, admin=True) as connection:
            guard.on_lost(lambda: connection.cancel_safe(timeout=5))
            connection.autocommit = True
            if not connection.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DBNAME,)).fetchone():
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DBNAME)))
        with connect(credential) as connection:
            guard.on_lost(lambda: connection.cancel_safe(timeout=5))
            connection.execute("SET statement_timeout='30s'")
            connection.execute((ROOT / "workloads/schema.sql").read_text())
        return
    with connect(credential) as connection:
        guard.on_lost(lambda: connection.cancel_safe(timeout=5))
        connection.execute("SET lock_timeout='5s'")
        connection.execute("SET statement_timeout='30s'")
        if connection.execute("SELECT current_database()").fetchone()[0] != DBNAME:
            raise RuntimeError("Database scope violation")
        if operation == "reset":
            connection.execute("TRUNCATE pgbench_history, pgbench_accounts, pgbench_tellers, pgbench_branches, benchmark_profile")
        elif operation == "seed":
            connection.execute("SET statement_timeout = '2700s'")
            if type(rows) is not int or rows < 100000 or rows % 100000:
                raise ValueError("Account rows must be a positive multiple of 100000")
            scale = rows // 100000
            existing = connection.execute("SELECT count(*) FROM pgbench_accounts").fetchone()[0]
            if existing:
                raise ValueError("Dataset already exists; explicit reset required before re-seeding")
            with psycopg.ClientCursor(connection) as cursor:
                cursor.execute((ROOT / "workloads/seed.sql").read_text(), {"scale": scale})
            connection.execute(
                "INSERT INTO benchmark_profile VALUES (true,%s,%s,%s)",
                (scale, digest(ROOT / "workloads/seed.sql"), digest(ROOT / "workloads/schema.sql")),
            )
            if connection.execute("SELECT count(*) FROM pgbench_accounts").fetchone()[0] != rows:
                raise ValueError("Seed row count mismatch")
        else:
            raise ValueError("Unsupported operation")
        guard.check()  # never commit after fencing, even if the SQL just completed
    if operation == "seed":
        with connect(credential) as connection:
            connection.autocommit = True
            for table in ("pgbench_accounts", "pgbench_branches", "pgbench_tellers", "pgbench_history"):
                guard.check()
                connection.execute(sql.SQL("VACUUM ANALYZE {}").format(sql.Identifier(table)))


def machine_inventory():
    request = urllib.request.Request(
        "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01",
        headers={"Metadata": "true"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
        vm = json.load(response)
    scope = current()
    if (vm["location"].lower() != scope.region or vm["subscriptionId"] != scope.subscription
            or vm["resourceGroupName"].lower() != scope.resource_group.lower()):
        raise RuntimeError("Worker metadata is outside the selected banking environment")
    if vm["vmSize"] != scope.worker_sku:
        raise RuntimeError("Unapproved worker SKU; no substitutions")
    if scope.resource_group == "caldovabank-krc-orcas-pl-rg":
        expected = ("caldova-orcas-postgres-runner" if os.environ["TARGET"] == "selfhost"
                    else "caldova-bare-pgbench")
        memory = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                          if line.startswith("MemTotal:"))) / 1024**2
        if vm.get("name") != expected or vm.get("zone") != "3" or not 60 <= memory <= 65:
            raise RuntimeError("Actual Orcas runner name/zone/64GiB hardware does not match approval")
    return {
        "worker_instance_id": vm["vmId"],
        "worker_cores": os.cpu_count(),
        "worker_cpu_vendor": "Intel" if "GenuineIntel" in Path("/proc/cpuinfo").read_text() else "unknown",
        "worker_platform": digest("/etc/os-release"),
        "worker_sku": vm["vmSize"],
        "worker_memory_gib": scope.worker_memory_gib,
        "worker_os_visible_memory_gib": int(next(
            line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith("MemTotal:")
        ))/1024**2,
        "worker_cpu_model": next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        "clock_synchronized": subprocess.check_output(
            ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            timeout=10, text=True,
        ).strip() == "yes",
    }


def inventory(credential, hardware, control=None):
    from app.protocol import PROTOCOL, application_hash
    from app.pgbench import inspect_binary
    with run_connection(credential, control) as conn:
        database_host = conn.info.host
        tls_verified = conn.pgconn.ssl_in_use is True
        version_num, version = conn.execute(
            "SELECT current_setting('server_version_num')::int, version()"
        ).fetchone()
        settings = dict(conn.execute(
            "SELECT name,setting FROM pg_settings WHERE name IN "
            "('fsync','synchronous_commit','full_page_writes')"
        ).fetchall())
        profile = conn.execute("SELECT scale, seed_hash, schema_hash FROM benchmark_profile").fetchone()
        relations = conn.execute(
            "SELECT relname, relpersistence FROM pg_class WHERE oid IN "
            "('pgbench_accounts'::regclass,'pgbench_history'::regclass,'benchmark_profile'::regclass,"
            "'pgbench_branches'::regclass,'pgbench_tellers'::regclass) ORDER BY relname"
        ).fetchall()
        if len(relations) != 5 or any(persistence != "p" for _, persistence in relations):
            raise ValueError("All workload tables must be ordinary logged tables")
        definitions = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
            "AND tablename IN ('pgbench_accounts','pgbench_history','benchmark_profile','pgbench_branches','pgbench_tellers') ORDER BY indexname"
        ).fetchall() + conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid IN "
            "('pgbench_accounts'::regclass,'pgbench_history'::regclass,'benchmark_profile'::regclass,"
            "'pgbench_branches'::regclass,'pgbench_tellers'::regclass) ORDER BY conname"
        ).fetchall()
        definitions += conn.execute(
            "SELECT table_name,column_name,data_type,character_maximum_length,is_nullable "
            "FROM information_schema.columns WHERE table_schema='public' AND "
            "table_name IN ('pgbench_accounts','pgbench_history','pgbench_branches','pgbench_tellers') "
            "ORDER BY table_name,ordinal_position"
        ).fetchall()
        history_columns = [row[1] for row in definitions
                           if len(row) == 5 and row[0] == "pgbench_history"]
        if history_columns != ["tid", "bid", "aid", "delta", "mtime", "filler"]:
            raise ValueError("Stock pgbench history schema required; explicit reinitialization needed")
        definitions += conn.execute(
            "SELECT relname,reloptions FROM pg_class WHERE oid IN "
            "('pgbench_accounts'::regclass,'pgbench_history'::regclass,"
            "'pgbench_branches'::regclass,'pgbench_tellers'::regclass) ORDER BY relname"
        ).fetchall()
        size = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    return {
        **hardware, **machine_inventory(),
        **inspect_binary(version_num),
        "server_version_num": version_num, "engine_build": version,
        "client_code_hash": application_hash(), "workload_hash": workload_hash(),
        "schema_hash": hashlib.sha256(repr(definitions).encode()).hexdigest(),
        "schema_source_hash": profile[2] if profile else None,
        "seed_hash": profile[1] if profile else None,
        "protocol": PROTOCOL,
        "scale": profile[0] if profile else 0,
        "dataset_rows": profile[0]*100000 if profile else 0,
        "database_bytes": size, "durability": settings, "observed_at": time.time(),
        "network_private": not (
            os.environ.get("TARGET") == "horizon" and current().horizon_route == "azure-services"),
        "database_route": current().horizon_route if os.environ.get("TARGET") == "horizon" else "private",
        **({"database_addresses": sorted({
            entry[4][0] for entry in socket.getaddrinfo(database_host, 5432, type=socket.SOCK_STREAM)
        })} if os.environ.get("TARGET") == "horizon" and current().horizon_private_link else {}),
        "database_host": database_host, "tls_verified": tls_verified,
    }


def rollback_count(credential):
    with connect(credential) as conn:
        conn.execute("SELECT pg_stat_clear_snapshot()")
        return conn.execute(
            "SELECT xact_rollback FROM pg_stat_database WHERE datname=current_database()"
        ).fetchone()[0]


def history_count(credential, control=None):
    with run_connection(credential, control) as conn:
        conn.execute("SET statement_timeout = '120s'")
        return conn.execute("SELECT count(*) FROM pgbench_history").fetchone()[0]


def prepare_run(credential, warmup, guard, control=None):
    """Check the initialization record; full counts belong to explicit maintenance."""
    if current().resource_group == "caldovabank-krc-orcas-pl-rg":
        from app.orcas import validate_adoption
        from app.store import Store
        validate_adoption(Store(), os.environ["TARGET"])
        guard.check()
        return
    with run_connection(credential, control) as conn:
        guard.on_lost(lambda: conn.cancel_safe(timeout=5))
        conn.execute("SET LOCAL statement_timeout='30s'")
        profile = conn.execute("SELECT scale,seed_hash,schema_hash FROM benchmark_profile").fetchone()
        if not profile:
            raise ValueError("No initialized banking population")
        if (type(profile[0]) is not int or profile[0] != current().scale
                or profile[1] != digest(ROOT / "workloads/seed.sql")
                or profile[2] != digest(ROOT / "workloads/schema.sql")):
            raise ValueError("Initialized banking profile does not match this workload")
        guard.check()
