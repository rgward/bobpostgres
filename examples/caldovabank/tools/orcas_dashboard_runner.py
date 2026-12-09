"""Install only isolated dashboard clients/monitors; never initialize a database."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import uuid

ROOT = Path("/opt/caldova-orcas-dashboard")
CONFIG = Path("/etc/caldova-orcas-dashboard")
ENV = CONFIG / "service.env"
MARKER = "CALDOVA_ORCAS_DASHBOARD="


def run(arguments, **kwargs):
    return subprocess.run(arguments, check=True, timeout=kwargs.pop("timeout", 900), **kwargs)


def prepare_native(mode, package):
    from app.native_packages import exact_package
    directory = ROOT / "native"
    directory.mkdir(mode=0o700)
    if not package or not re.fullmatch(r"[a-zA-Z0-9.+:~_-]+", package):
        raise RuntimeError("Exact original signed-repository libpq package required")
    if mode == "horizon":
        original = Path("/opt/caldova-bare/pgbench")
        observed = subprocess.check_output(
            ["dpkg-query", "-W", "-f=${Version}", "libpq5"], text=True, timeout=15).strip()
        if observed != package:
            raise RuntimeError("Original libpq changed during adoption")
        shutil.copy2(original, directory / "pgbench")
    else:
        run(["apt-get", "update", "-q"])
        run(["apt-get", "install", "-y", "--no-install-recommends", "ca-certificates",
             "curl", "gnupg", "python3-venv"])
        key = ROOT / "pgdg.asc"
        run(["curl", "--max-time", "90", "-fsSL",
             "https://www.postgresql.org/media/keys/ACCC4CF8.asc", "-o", str(key)])
        fingerprints = subprocess.check_output(
            ["gpg", "--show-keys", "--with-colons", str(key)], text=True, timeout=20)
        if "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8" not in fingerprints:
            raise RuntimeError("Trusted PGDG signing-key fingerprint mismatch")
        shutil.copy2(key, "/usr/share/keyrings/caldova-orcas-pgdg.asc")
        Path("/usr/share/keyrings/caldova-orcas-pgdg.asc").chmod(0o644)
        repository = Path("/etc/apt/sources.list.d/caldova-orcas-pgdg.list")
        if repository.exists():
            raise RuntimeError("Original isolated package preparation exists; never replay")
        repository.write_text(
            "deb [signed-by=/usr/share/keyrings/caldova-orcas-pgdg.asc] "
            "https://apt.postgresql.org/pub/repos/apt noble-pgdg main\n")
        repository.chmod(0o644)
        run(["apt-get", "update", "-q"])
        listing = subprocess.check_output(
            ["apt-cache", "madison", "postgresql-17"], text=True, timeout=30)
        pg_package = exact_package(170011, listing)
        run(["apt-get", "install", "-y", "--no-install-recommends", "libpq5=" + package])
        scratch = ROOT / "packages"
        scratch.mkdir(mode=0o700)
        run(["apt-get", "download", "postgresql-17=" + pg_package], cwd=scratch)
        archives = list(scratch.glob("*.deb"))
        if len(archives) != 1:
            raise RuntimeError("Exactly one repository-verified PostgreSQL17.11 package required")
        run(["dpkg-deb", "--extract", str(archives[0]), str(scratch / "extracted")])
        shutil.copy2(scratch / "extracted/usr/lib/postgresql/17/bin/pgbench", directory / "pgbench")
        shutil.rmtree(scratch)
    BINARY_HASH = "ec15d6e5d2545d43df2d4f920d89e048112c349c9c5d54e71a8acd447a859f0e"
    if hashlib.sha256((directory / "pgbench").read_bytes()).hexdigest() != BINARY_HASH:
        raise RuntimeError("Native binary differs from original verified PostgreSQL17.11")
    return ctypes.CDLL("libpq.so.5").PQlibVersion()


def prepare(value):
    if ROOT != Path.cwd() or ENV.exists():
        raise RuntimeError("Separate owned dashboard directory required; never replay")
    mode, client = value["mode"], value["client_id"]
    if mode not in ("selfhost", "horizon", "monitor") or str(uuid.UUID(client)) != client:
        raise RuntimeError("Invalid isolated service identity/mode")
    os.umask(0o077)
    CONFIG.mkdir(mode=0o700)
    (ROOT / "runtime").mkdir(mode=0o700)
    common = {
        "BANK_ENVIRONMENT": "orcas-pmteam", "COMPARISON_TOPOLOGY": "multi-zone-ha",
        "AZURE_CLIENT_ID": client, "BLOB_URL": "https://cdborcaspmteam.blob.core.windows.net",
        "VAULT_URL": "https://cdb-orcas-pmteam.vault.azure.net",
        "TMPDIR": str(ROOT / "runtime"), "PYTHONUNBUFFERED": "1",
    }
    if mode == "monitor":
        name = value["node"]
        if name not in ("primary", "standby"):
            raise RuntimeError("Only existing PG data-node monitoring is supported")
        from tools.bare_postgres_node import hardware
        hardware(name)
        common["MONITOR_NODE"] = name
    else:
        common.update(TARGET=mode, DB_HOST=("database.caldova.internal" if mode == "selfhost"
                                          else "rw.e29a367db587.koreacentral.horizondb.azure.com"),
                      DB_PASSWORD_SECRET="db-password" if mode == "selfhost" else "horizon-db-password")
    ENV.write_text("".join(f"{key}={item}\n" for key, item in common.items()))
    os.environ.update(common)
    if mode != "monitor":
        prepare_native(mode, value["libpq_package"])
    run(["python3", "-m", "venv", str(ROOT / "venv")])
    run([str(ROOT / "venv/bin/python"), "-m", "pip", "install", "--only-binary=:all:",
         "--disable-pip-version-check", "-r", str(ROOT / "requirements.txt")])
    unit = "caldova-orcas-dashboard-" + ("monitor" if mode == "monitor" else "worker")
    module = "tools.orcas_dashboard_monitor" if mode == "monitor" else "app.worker"
    target = Path("/etc/systemd/system/" + unit + ".service")
    if target.exists():
        raise RuntimeError("Owned dashboard unit already exists; never overwrite")
    target.write_text(
        "[Unit]\nDescription=Isolated Orcas paired dashboard agent\nAfter=network-online.target\n"
        "[Service]\nUser=root\nUMask=0077\n"
        f"WorkingDirectory={ROOT}\nEnvironmentFile={ENV}\n"
        f"ExecStart={ROOT}/venv/bin/python -m {module}\n"
        "Restart=on-failure\nRestartSec=10\nTimeoutStopSec=45\nKillMode=control-group\n"
        "NoNewPrivileges=true\nPrivateTmp=false\n"
        "[Install]\nWantedBy=multi-user.target\n")
    target.chmod(0o644)
    run(["systemctl", "daemon-reload"])
    if mode == "monitor":
        run(["systemctl", "enable", "--now", unit])
    print(MARKER + json.dumps({"state": "Succeeded", "mode": mode, "at": time.time()}))


def inspect():
    for line in ENV.read_text().splitlines():
        name, value = line.split("=", 1)
        os.environ[name] = value
    from app import database
    from app.orcas import inventory, exclusion
    from app.store import Store
    store = Store()
    with exclusion(store.credential):
        report = inventory(store, os.environ["TARGET"], adopting=True)
        history = database.history_count(store.credential)
    print(MARKER + json.dumps({"state": "Succeeded", "inventory": report, "history_after": history}))


def postgres_access_config(value, node):
    from tools.bare_postgres_node import CLUSTER
    if (node not in ("primary", "standby") or value.get("name") != node
            or value.get("scope") != CLUSTER
            or value.get("postgresql", {}).get("data_dir") != "/pgdata/17/main"):
        raise RuntimeError("Existing isolated Patroni node configuration required")
    rules = value["postgresql"].get("pg_hba")
    old_rule = "hostssl all caldova 10.74.3.4/32 scram-sha-256"
    new_rule = "hostssl all caldova 10.74.3.5/32 scram-sha-256"
    if not isinstance(rules, list) or rules.count(old_rule) != 1 or new_rule in rules:
        raise RuntimeError("Original exact private-client TLS access rule required; never replay")
    result = json.loads(json.dumps(value))
    result["postgresql"]["pg_hba"].insert(rules.index(old_rule) + 1, new_rule)
    return result


def allow_postgres(value):
    from app.ha_bootstrap import sql
    from tools.bare_postgres_node import hardware
    node = value["node"]
    hardware(node)
    path = Path("/etc/caldova-ha/patroni.json")
    before = path.read_bytes()
    updated = postgres_access_config(json.loads(before), node)
    pid = int(subprocess.check_output(
        ["systemctl", "show", "caldova-patroni", "-p", "MainPID", "--value"],
        text=True, timeout=15).strip())
    if pid <= 1 or b"patroni" not in Path(f"/proc/{pid}/cmdline").read_bytes():
        raise RuntimeError("Running original Patroni process required for reload-only access update")
    started = sql("SELECT pg_postmaster_start_time();")
    metadata = path.stat()
    backup = CONFIG / "patroni-before-runner-access.json"
    with backup.open("xb") as stream:
        stream.write(before)
    temporary = path.with_name("patroni-dashboard-runner.json")
    with temporary.open("x") as stream:
        stream.write(json.dumps(updated))
    os.chmod(temporary, metadata.st_mode & 0o777)
    os.chown(temporary, metadata.st_uid, metadata.st_gid)
    temporary.replace(path)
    os.kill(pid, signal.SIGHUP)
    deadline = time.monotonic() + 60
    query = (
        "SELECT count(*) FROM pg_hba_file_rules WHERE type='hostssl' "
        "AND database=ARRAY['all'] AND user_name=ARRAY['caldova'] "
        "AND address='10.74.3.5' AND netmask='255.255.255.255' "
        "AND auth_method='scram-sha-256' AND error IS NULL;")
    while sql(query) != "1":
        if time.monotonic() >= deadline:
            raise RuntimeError("New private runner TLS rule was not loaded; inspect without replay")
        time.sleep(2)
    after_pid = int(subprocess.check_output(
        ["systemctl", "show", "caldova-patroni", "-p", "MainPID", "--value"],
        text=True, timeout=15).strip())
    if after_pid != pid or sql("SELECT pg_postmaster_start_time();") != started:
        raise RuntimeError("Database process continuity was not preserved during access reload")
    print(MARKER + json.dumps({
        "state": "Succeeded", "node": node, "privateClient": "10.74.3.5/32",
        "tlsRequired": True, "databaseRestarted": False, "at": time.time(),
    }))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "inspect", "allow-postgres"))
    parser.add_argument("configuration", nargs="?")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(json.loads(args.configuration))
    elif args.action == "inspect":
        inspect()
    else:
        allow_postgres(json.loads(args.configuration))


if __name__ == "__main__":
    main()
