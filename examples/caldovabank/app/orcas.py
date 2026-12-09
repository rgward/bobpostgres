"""Explicit adoption of the existing Orcas stock dataset; no database DDL."""
import contextlib
import hashlib
import os
import threading
import time

from app import database
from app.discovery import arm_get, observed_private_writer, validate_horizon_nodes
from app.environment import current

RUNS = {"horizon": "f227c461-c35d-44d5-8d3c-7c2abd453e17",
        "selfhost": "b90f9a9a-e2c8-48d3-a736-793f529380cb"}
COUNTS = {"pgbench_accounts": 1333300000, "pgbench_branches": 13333,
          "pgbench_tellers": 133330, "pgbench_history": 0}
LOCK_KEY = 746331333


def scope():
    if os.environ.get("BANK_ENVIRONMENT") != "orcas-pmteam":
        raise RuntimeError("Orcas integration requires explicit orcas-pmteam selection")
    return current()


def validate_adoption(store, target):
    scope()
    value = store.read(f"adoption/{target}.json", {})
    if (value.get("target") != target or value.get("database") != "caldova_bare"
            or value.get("scale") != 13333 or value.get("original_counts") != COUNTS
            or value.get("original_run_id") != RUNS[target]
            or value.get("exact_count_proof") is not True
            or value.get("primary_keys_verified") is not True
            or not value.get("schema_hash") or not value.get("binary_hash")
            or not value.get("proof_sha256")):
        raise RuntimeError("Original exact data proof and verified completed CLI run must be adopted")
    return value


@contextlib.contextmanager
def exclusion(credential):
    """Same session advisory lock as both original standalone controllers."""
    scope()
    with database.connect(credential) as connection:
        connection.autocommit = True
        if not connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            raise RuntimeError("Original CLI or another dashboard owns this database")
        # A session loss can silently relinquish advisory ownership. Fence the native
        # subprocess on the first failed heartbeat, not just when a final query fails.
        stop, failed = threading.Event(), threading.Event()
        last_observed = [time.monotonic()]
        class Ownership:
            def check(self):
                if failed.is_set() or time.monotonic() - last_observed[0] > 8:
                    raise RuntimeError("Shared standalone advisory ownership lost; result invalid")

        def watch():
            while not stop.wait(2):
                try:
                    connection.execute("SELECT 1")
                    last_observed[0] = time.monotonic()
                except Exception:
                    failed.set()
                    return
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield Ownership()
            if failed.is_set():
                raise RuntimeError("Shared standalone advisory ownership lost; result invalid")
        finally:
            stop.set()
            watcher.join(timeout=20)


def schema(connection):
    connection.execute("SET LOCAL statement_timeout='30s'")
    if connection.execute("SELECT current_database()").fetchone()[0] != "caldova_bare":
        raise RuntimeError("Wrong adopted database")
    tables = connection.execute(
        "SELECT relname,relpersistence FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND c.relkind IN ('r','p') ORDER BY relname").fetchall()
    if tables != [(name, "p") for name in sorted(COUNTS)]:
        raise RuntimeError("Exactly four ordinary logged stock tables required")
    keys = connection.execute(
        "SELECT c.relname,i.indisvalid,i.indisready FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND i.indisprimary "
        "ORDER BY c.relname").fetchall()
    if keys != [(name, True, True) for name in sorted(set(COUNTS) - {"pgbench_history"})]:
        raise RuntimeError("Three live valid/ready primary keys required")
    columns = connection.execute(
        "SELECT table_name,column_name,data_type,character_maximum_length,is_nullable "
        "FROM information_schema.columns WHERE table_schema='public' AND "
        "table_name=ANY(%s) ORDER BY table_name,ordinal_position", (list(COUNTS),)).fetchall()
    if [row[1] for row in columns if row[0] == "pgbench_history"] != [
            "tid", "bid", "aid", "delta", "mtime", "filler"]:
        raise RuntimeError("Stock history columns required")
    definitions = connection.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY indexname").fetchall()
    definitions += connection.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid IN "
        "('pgbench_accounts'::regclass,'pgbench_history'::regclass,"
        "'pgbench_branches'::regclass,'pgbench_tellers'::regclass) ORDER BY conname").fetchall()
    definitions += connection.execute(
        "SELECT relname,reloptions FROM pg_class WHERE oid IN "
        "('pgbench_accounts'::regclass,'pgbench_history'::regclass,"
        "'pgbench_branches'::regclass,'pgbench_tellers'::regclass) ORDER BY relname").fetchall()
    return hashlib.sha256(repr([*columns, *definitions]).encode()).hexdigest()


def hardware(store, target):
    env = scope()
    if target == "selfhost":
        report = store.read("health/database.json", {})
        if not 0 <= time.time() - report.get("observed_at", 0) <= 90:
            raise RuntimeError("Fresh actual PostgreSQL HA monitor evidence required")
        for node in ("primary", "standby"):
            peer = store.read(f"health/ha-{node}.json", {})
            if not 0 <= time.time() - peer.get("observed_at", 0) <= 90:
                raise RuntimeError("Fresh cross-zone database guest inventories required")
        return report
    cluster_id = env.resource_prefix + "/providers/Microsoft.HorizonDB/clusters/" + env.cluster
    cluster = arm_get(store, cluster_id, "2026-10-01-preview")
    pool_id = cluster_id + "/pools/" + env.horizon_pool
    pool = arm_get(store, pool_id, "2026-10-01-preview")
    nodes = arm_get(store, pool_id + "/nodes", "2026-10-01-preview")["value"]
    writers, readers = validate_horizon_nodes(nodes, pool, True, env.zones[:2])
    rules = arm_get(store, pool_id + "/firewallRules", "2026-10-01-preview")["value"]
    if cluster["properties"]["network"].get("publicAccess") != "Disabled" or rules:
        raise RuntimeError("Orcas Horizon public access must remain Disabled with no firewall rules")
    compute = pool["properties"]["computeModel"]
    model = store.read("adoption/horizon-hardware.json", {})
    if (model.get("compute_model") != compute or model.get("cores") != 8
            or model.get("memory_gib") != 64 or not model.get("capabilities_sha256")):
        raise RuntimeError("Observed Horizon compute model lacks verified capability evidence")
    return {"cores": 8, "cpu_vendor": "Intel", "memory_gib": 64,
            "replicas": 1, "compute_ha": True, "observed_at": time.time(),
            "ha": {"healthy": True, "primary_zone": writers[0]["properties"]["availabilityZone"],
                   "standby_zone": readers[0]["properties"]["availabilityZone"]},
            "network": {"privateEndpoint": observed_private_writer(store),
                        "publicAccess": "Disabled", "azureServicesAllowed": False}}


def inventory(store, target, control=None, adopting=False):
    from app.pgbench import inspect_binary
    from app.protocol import PROTOCOL, application_hash, workload_hash
    scope()
    adoption = None if adopting else validate_adoption(store, target)
    with database.run_connection(store.credential, control) as connection:
        fingerprint = schema(connection)
        version, build = connection.execute(
            "SELECT current_setting('server_version_num')::int,version()").fetchone()
        settings = dict(connection.execute(
            "SELECT name,setting FROM pg_settings WHERE name IN "
            "('fsync','synchronous_commit','full_page_writes')").fetchall())
        size = connection.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        tls = connection.pgconn.ssl_in_use is True
        maximum, superuser, reserved, used, db_limit, role_limit, db_used, role_used = connection.execute(
            "SELECT current_setting('max_connections')::int,current_setting('superuser_reserved_connections')::int,"
            "current_setting('reserved_connections')::int,(SELECT count(*) FROM pg_stat_activity),"
            "d.datconnlimit,r.rolconnlimit,"
            "(SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()),"
            "(SELECT count(*) FROM pg_stat_activity WHERE usename=current_user) "
            "FROM pg_database d,pg_roles r WHERE d.datname=current_database() AND r.rolname=current_user").fetchone()
        if maximum - superuser - reserved - used < 72 or any(
                limit >= 0 and limit - count < 72
                for limit, count in ((db_limit, db_used), (role_limit, role_used))):
            raise RuntimeError("64 clients plus eight spare connections required")
    native = inspect_binary(version)
    if version != 170011 or (adoption and (
            fingerprint != adoption["schema_hash"] or native["pgbench_binary_hash"] != adoption["binary_hash"])):
        raise RuntimeError("Adopted dataset schema/native17.11 evidence changed")
    return {**hardware(store, target), **database.machine_inventory(), **native,
            "server_version_num": version, "engine_build": build,
            "client_code_hash": application_hash(), "workload_hash": workload_hash(),
            "protocol": PROTOCOL, "schema_hash": fingerprint,
            "seed_hash": "adopted-stock-pgbench-17.11-scale13333",
            "adopted_original_proof": adoption is not None,
            "scale": 13333, "dataset_rows": 1333300000, "database_bytes": size,
            "durability": settings, "observed_at": time.time(), "network_private": True,
            "database_route": "private-link" if target == "horizon" else "private",
            "database_host": os.environ["DB_HOST"], "tls_verified": tls,
            **({"database_addresses": ["10.74.1.4"]} if target == "horizon" else {})}
