"""Approved-deploy VM bootstrap. Waits for an explicit durable bootstrap command."""
import json
import os
import pwd
import re
import subprocess
import shutil
import tempfile
from ctypes.util import find_library
import time
from pathlib import Path

from azure.keyvault.secrets import SecretClient

from app import database
from app.protocol import DEMO_FULL_PAGE_WRITES
from app.store import Busy, Store
from app.environment import current
from app.disks import data_disk, verify_mount
from app.native_packages import exact_package


def command(args, **kwargs):
    # No shell, no unbounded command, no credential-bearing argument.
    return subprocess.run(args, check=True, timeout=900, **kwargs)


def observe_pin(store):
    with database.connect(store.credential, admin=True) as conn:
        version = conn.execute("SHOW server_version_num").fetchone()[0]
    version = int(version)
    major = version // 10000
    command(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
    listing = subprocess.check_output(["apt-cache", "madison", f"postgresql-client-{major}"],
                                      text=True, timeout=30)
    package = exact_package(version, listing)
    pin = {"server_version_num": version, "package": package, "major": major,
           "observed_at": time.time()}
    store.write("bootstrap/pin.json", pin)
    return pin


def prepare_pgbench(pin):
    from app.pgbench import BINARY, inspect_binary
    if not find_library("pq"):
        command(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
        command(["apt-get", "install", "-y", "--no-install-recommends", "libpq5"],
                stdout=subprocess.DEVNULL)
    if BINARY.exists():
        inspect_binary(pin["server_version_num"])
        return
    with tempfile.TemporaryDirectory(prefix="caldova-pgbench-package-") as directory:
        command(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
        command(["apt-get", "download", f"postgresql-{pin['major']}={pin['package']}"],
                cwd=directory, stdout=subprocess.DEVNULL)
        packages = list(Path(directory).glob("*.deb"))
        if len(packages) != 1:
            raise RuntimeError("Expected one exact-version pgbench package")
        extracted = Path(directory) / "extracted"
        command(["dpkg-deb", "--extract", str(packages[0]), str(extracted)],
                stdout=subprocess.DEVNULL)
        source = extracted / f"usr/lib/postgresql/{pin['major']}/bin/pgbench"
        BINARY.parent.mkdir(mode=0o755, exist_ok=True)
        shutil.copy2(source, BINARY)
        BINARY.chmod(0o755)
        inspect_binary(pin["server_version_num"])


def configure_database(store, pin):
    major, package = pin["major"], pin["package"]
    # Only explicit Bootstrap reaches formatting; Create never seeds/initializes PGDATA.
    device = data_disk()
    fs = subprocess.run(["blkid", "-o", "value", "-s", "TYPE", str(device)],
                        capture_output=True, text=True, timeout=15)
    if fs.returncode == 2:
        command(["mkfs.ext4", str(device)], stdout=subprocess.DEVNULL)
    elif fs.returncode or fs.stdout.strip() != "ext4":
        raise RuntimeError("Unknown existing filesystem; refusing format")
    Path("/pgdata").mkdir(exist_ok=True)
    fstab = Path("/etc/fstab")
    if "/pgdata" not in fstab.read_text():
        with fstab.open("a") as file:
            file.write(f"{device} /pgdata ext4 defaults,nofail 0 2\n")
    mounted_check = subprocess.run(["mountpoint", "-q", "/pgdata"], timeout=15)
    if mounted_check.returncode:
        command(["mount", "/pgdata"])
    # Refuse to place PGDATA on ephemeral OS/temp storage.
    verify_mount(device)
    command(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
    command(["apt-get", "install", "-y", "--no-install-recommends",
             f"postgresql-{major}={package}"], stdout=subprocess.DEVNULL)
    vault = SecretClient(os.environ["VAULT_URL"], store.credential)
    cert = vault.get_secret("db-tls-cert").value
    key = vault.get_secret("db-tls-key").value
    password = vault.get_secret(os.environ["DB_PASSWORD_SECRET"]).value
    pg = pwd.getpwnam("postgres")
    tls = Path("/etc/caldovabank")
    tls.mkdir(mode=0o750, exist_ok=True)
    os.chown(tls, pg.pw_uid, pg.pw_gid)
    for name, content in (("server.crt", cert), ("server.key", key)):
        path = tls / name
        path.write_text(content)
        path.chmod(0o600)
        os.chown(path, pg.pw_uid, pg.pw_gid)
    data = Path(f"/pgdata/{major}/main")
    if not data.exists():
        command(["pg_dropcluster", "--stop", str(major), "main"], stdout=subprocess.DEVNULL)
        command(["pg_createcluster", str(major), "main", "--datadir", str(data)],
                stdout=subprocess.DEVNULL)
    conf = Path(f"/etc/postgresql/{major}/main/conf.d/caldova.conf")
    conf.write_text(
        "listen_addresses = '10.42.1.4'\nssl = on\n"
        "ssl_cert_file = '/etc/caldovabank/server.crt'\nssl_key_file = '/etc/caldovabank/server.key'\n"
        f"fsync = on\nfull_page_writes = {DEMO_FULL_PAGE_WRITES}\nsynchronous_commit = on\n"
        "max_connections = 180\nshared_buffers = '16GB'\n"
    )
    Path(f"/etc/postgresql/{major}/main/pg_hba.conf").write_text(
        "local all postgres peer\nlocal all all peer\n"
        "hostssl caldova_bank caldova 10.42.2.4/32 scram-sha-256\n"
        "hostssl postgres caldova 10.42.2.4/32 scram-sha-256\n"
        "hostssl caldova_bank caldova 10.42.3.4/32 scram-sha-256\n"
    )
    command(["pg_ctlcluster", str(major), "main", "restart"], stdout=subprocess.DEVNULL)
    # SQL only on stdin; never shell/argv/logs. Password is supplied, not generated.
    escaped = password.replace("'", "''")
    sql = (
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='caldova') "
        "THEN CREATE ROLE caldova LOGIN CREATEDB; END IF; END $$;\n"
        f"ALTER ROLE caldova PASSWORD '{escaped}';\n"
    )
    command(["runuser", "-u", "postgres", "--", "psql", "-X", "-v", "ON_ERROR_STOP=1"],
            input=sql, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    actual = subprocess.check_output(
        ["runuser", "-u", "postgres", "--", "psql", "-XAtc", "SHOW server_version_num"],
        text=True, timeout=20,
    )
    if int(actual.strip()) != pin["server_version_num"]:
        raise RuntimeError("Installed server does not exactly match observed HorizonDB minor")
    command(["apt-mark", "hold", f"postgresql-{major}", f"postgresql-client-{major}"],
            stdout=subprocess.DEVNULL)


def database_report(store):
    from app.protocol import HA_ENABLED
    if HA_ENABLED:
        from app.ha import database_report as ha_report
        return ha_report(store)
    cpu = Path("/proc/cpuinfo").read_text()
    if "GenuineIntel" not in cpu:
        raise RuntimeError("Database VM CPU is not Intel")
    memory = int(re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
    # Record SKU memory separately: Linux available memory is below nominal 64GiB.
    from app.discovery import arm_get
    vm = arm_get(store, os.environ["DATABASE_VM_ID"], "2024-11-01")
    sku = vm["properties"]["hardwareProfile"]["vmSize"]
    if (sku != current().database_sku or vm["location"] != current().region
            or current().disk_controller == "NVMe"
            and vm["properties"]["storageProfile"].get("diskControllerType") != "NVMe"
            or vm["id"].lower() != os.environ["DATABASE_VM_ID"].lower()):
        raise RuntimeError("Unexpected database VM SKU; no substitutions")
    disks = vm["properties"]["storageProfile"]["dataDisks"]
    data_disks = [disk for disk in disks if disk["lun"] == 0]
    if len(data_disks) != 1:
        raise RuntimeError("Unexpected database disk topology")
    disk = arm_get(store, data_disks[0]["managedDisk"]["id"], "2024-03-02")
    if disk["sku"]["name"] != "PremiumV2_LRS":
        raise RuntimeError("Unapproved database data disk type")
    store.write("health/database.json", {
        "cores": os.cpu_count(), "cpu_vendor": "Intel", "memory_gib": 64,
        "os_visible_memory_gib": memory / 1024**2, "sku": sku,
        "replicas": 0, "compute_ha": False, "observed_at": time.time(),
        "storage": {
            "sku": disk["sku"]["name"], "capacity_gib": disk["properties"]["diskSizeGB"],
            "iops": disk["properties"]["diskIOPSReadWrite"],
            "throughput_mbps": disk["properties"]["diskMBpsReadWrite"],
            "cache": data_disks[0]["caching"],
        },
        "os_block_devices": json.loads(subprocess.check_output(
            ["lsblk", "-J", "-o", "NAME,SIZE,TYPE,MOUNTPOINTS"], timeout=15, text=True)),
        "durability": "Single VM, persistent Premium SSD v2 LUN0; no standby",
    })


def main():
    config = json.loads(Path("/etc/caldovabank/config.json").read_text())
    os.environ.update({k: str(v) for k, v in config.items()})
    store, kind = Store(), config["KIND"]
    target = config.get("TARGET")
    if kind not in ("database", "worker"):
        raise ValueError("KIND must be database or worker")
    identity = kind if kind == "database" else target
    completed = store.read(f"bootstrap/{identity}.json", {})
    initialized = store.read(f"bootstrap/initialized-{identity}.json", {})
    already = completed.get("phase") == "completed" or initialized.get("phase") == "completed"
    while not already:
        maintenance = store.read("maintenance.json", {})
        if maintenance.get("operation") == "bootstrap" and not maintenance.get("done"):
            break
        store.write(f"bootstrap/{identity}.json", {
            "phase": "awaiting_explicit_bootstrap", "observed_at": time.time(),
        })
        time.sleep(10)
    stage = "acquire_bootstrap_ownership"
    try:
        with store.locked(f"bootstrap/ownership-{identity}.json", renew=True) as guard:
            deadline = time.time() + 1200
            stage = "observe_private_horizon_version_and_exact_package"
            if target == "horizon":
                while not store.read("bootstrap/network.json", {}).get("host"):
                    if time.time() > deadline:
                        raise TimeoutError("Observed HorizonDB hostname not provided")
                    time.sleep(5)
                os.environ["DB_HOST"] = store.read("bootstrap/network.json")["host"]
            pin = (initialized.get("pin") or completed.get("pin")) if already else (
                observe_pin(store) if identity == "horizon" else None
            )
            while not pin:
                guard.check()
                pin = store.read("bootstrap/pin.json")
                if time.time() > deadline:
                    raise TimeoutError("No observed HorizonDB version pin")
                time.sleep(5)
            if already:
                pass
            elif kind == "database":
                stage = "configure_private_tls_database_exact_version"
                configure_database(store, pin)
            else:
                stage = "prepare_banking_application"
                if target == "selfhost":
                    stage = "load_database_ca_and_await_database_ready"
                    ca = SecretClient(config["VAULT_URL"], store.credential).get_secret("db-tls-ca").value
                    Path("/opt/caldovabank/db-ca.pem").write_text(ca)
                    while time.time() - store.read("health/database.json", {}).get("observed_at", 0) > 120:
                        guard.check()
                        if time.time() > deadline:
                            raise TimeoutError("Database bootstrap did not become ready")
                        time.sleep(5)
            guard.check()
            store.write(f"bootstrap/initialized-{identity}.json", {
                "phase": "completed", "pin": pin, "observed_at": time.time(),
            })
            if kind == "worker":
                stage = "prepare_exact_native_pgbench"
                prepare_pgbench(pin)
            guard.check()
            store.write(f"bootstrap/{identity}.json", {
                "phase": "completed", "pin": pin, "observed_at": time.time(),
            })
    except Busy:
        print(json.dumps({"phase": "waiting_for_bootstrap_ownership", "identity": identity}), flush=True)
        raise SystemExit(1) from None
    except Exception as exc:
        store.write(f"bootstrap/{identity}.json", {
            "phase": "failed", "error": type(exc).__name__,
            "stage": stage,
            "detail": str(exc) if type(exc) in (RuntimeError, ValueError, TimeoutError)
            else "External command/credential/network failure; inspect private cloud-init/systemd logs",
            "observed_at": time.time(),
        })
        raise SystemExit(1) from None
    if kind == "database":
        while True:
            database_report(store)
            time.sleep(30)
    else:
        user = pwd.getpwnam("caldova")
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
        # exec resets threads/SDK caches and systemd retains the process group.
        os.execv("/opt/caldovabank/venv/bin/python",
                 ["/opt/caldovabank/venv/bin/python", "-m", "app.worker"])


if __name__ == "__main__":
    main()
