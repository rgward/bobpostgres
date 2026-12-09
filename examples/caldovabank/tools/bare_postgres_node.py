"""Owned empty PostgreSQL HA setup; never seeds or benchmarks a database."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import urllib.request

from app import ha
from app.native_packages import exact_package

ROOT = Path("/opt/caldova-pg")
SUBSCRIPTION = "5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30"
GROUP = "caldovabank-krc-orcas-pl-rg"
CLUSTER = "caldova-bare-postgres-ha"
HOST = "database.caldova.internal"
DATABASE = "caldova_bare"
CLIENT = "10.74.3.4"
FRONTEND = "10.74.4.10"
NODES = {
    "primary": {"ip": "10.74.4.4", "zone": "3", "vm": "caldova-bare-pg-primary"},
    "standby": {"ip": "10.74.4.5", "zone": "2", "vm": "caldova-bare-pg-standby"},
    "quorum": {"ip": "10.74.4.6", "zone": "1", "vm": "caldova-bare-pg-quorum"},
}
MARKER = "CALDOVA_BARE_POSTGRES="


def run(args, **kwargs):
    return subprocess.run(args, check=True, timeout=kwargs.pop("timeout", 900), **kwargs)


def save(name, value):
    target = ROOT / (name + ".json")
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(target)


def begin(stage, node):
    ROOT.mkdir(mode=0o700, exist_ok=True)
    with (ROOT / (stage + "-owner.json")).open("x") as stream:
        stream.write(json.dumps({"node": node, "stage": stage, "state": "Running", "at": time.time()}))


def hardware(node):
    request = urllib.request.Request(
        "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01",
        headers={"Metadata": "true"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
        metadata = json.load(response)
    expected = NODES[node]
    cpus = 2 if node == "quorum" else 8
    sku = "Standard_D2s_v5" if node == "quorum" else "Standard_E8s_v6"
    memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) / 1048576
    cpu = Path("/proc/cpuinfo").read_text()
    if (metadata.get("subscriptionId") != SUBSCRIPTION
            or metadata.get("resourceGroupName", "").lower() != GROUP
            or metadata.get("name") != expected["vm"] or metadata.get("zone") != expected["zone"]
            or metadata.get("location", "").lower() != "koreacentral" or metadata.get("vmSize") != sku
            or os.cpu_count() != cpus or "GenuineIntel" not in cpu
            or node != "quorum" and not 60 <= memory <= 65):
        raise RuntimeError("Approved private PostgreSQL VM hardware/scope not verified")
    return {"node": node, "vm": expected["vm"], "zone": expected["zone"], "cpus": cpus,
            "memoryGiB": memory, "cpuModel": re.search(r"model name\s*:\s*(.+)", cpu)[1],
            "sku": sku}


def prepare(node, stage="prepare"):
    begin(stage, node)
    ROOT.chmod(0o755)
    report = hardware(node)
    run(["apt-get", "update", "-q"])
    run(["apt-get", "install", "-y", "--no-install-recommends", "ca-certificates", "curl",
         "openssl", "gnupg", "python3-venv", "etcd-server", "etcd-client"])
    run(["systemctl", "disable", "--now", "etcd"])
    if node != "quorum":
        run(["apt-get", "install", "-y", "--no-install-recommends", "postgresql-common"])
        with Path("/etc/postgresql-common/createcluster.conf").open("a") as stream:
            stream.write("\ncreate_main_cluster = false\n")
        run(["curl", "--max-time", "90", "-fsSL", "https://www.postgresql.org/media/keys/ACCC4CF8.asc",
             "-o", "/usr/share/keyrings/pgdg.asc"])
        Path("/usr/share/keyrings/pgdg.asc").chmod(0o644)
        repository = Path("/etc/apt/sources.list.d/pgdg.list")
        repository.write_text(
            "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt noble-pgdg main\n")
        repository.chmod(0o644)
        run(["apt-get", "update", "-q"])
        listing = subprocess.check_output(
            ["apt-cache", "madison", "postgresql-17"], text=True, timeout=30)
        package = exact_package(170011, listing)
        run(["apt-get", "install", "-y", "--no-install-recommends",
             "postgresql-17=" + package, "postgresql-client-17=" + package])
        run(["apt-mark", "hold", "postgresql-17", "postgresql-client-17"])
        if Path("/var/lib/postgresql/17/main/PG_VERSION").exists():
            raise RuntimeError("Unexpected automatically initialized database; no adoption or deletion")
        report["package"] = package
    previous_umask = os.umask(0o022)
    try:
        run(["python3", "-m", "venv", str(ROOT / "venv")])
        run([str(ROOT / "venv/bin/python"), "-m", "pip", "install", "--disable-pip-version-check",
             "-r", str(ROOT / "app/bare-postgres-requirements.txt")])
    finally:
        os.umask(previous_umask)
    if (ROOT / "transport.pem").exists():
        raise RuntimeError("Original transport key exists; never rotate implicitly")
    run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
         "-out", str(ROOT / "transport.pem")], stderr=subprocess.DEVNULL)
    (ROOT / "transport.pem").chmod(0o600)
    save(stage + "-result", {"state": "Succeeded", **report})


def recover_prepare(node):
    original = json.loads((ROOT / "prepare-result.json").read_text())
    if (node != "primary" or original.get("state") != "Failed"
            or original.get("node") != "primary" or original.get("errorType") != "RuntimeError"
            or (ROOT / "transport.pem").exists() or (ROOT / "node-bundle.json").exists()
            or Path("/usr/lib/postgresql/17/bin/postgres").exists()
            or (ha.DIRECTORY / "etcd.json").exists() or Path("/pgdata/17/main").exists()
            or (ROOT / "configure-owner.json").exists()):
        raise RuntimeError("Case recovery is restricted to the inspected pre-native metadata failure")
    hardware(node)
    prepare(node, "prepare-case-recovery")


def envelope_decrypt(value):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    envelope = json.loads(value)
    if set(envelope) != {"key", "nonce", "data"}:
        raise RuntimeError("Encrypted node bundle has an invalid envelope")
    key = subprocess.check_output([
        "openssl", "pkeyutl", "-decrypt", "-inkey", str(ROOT / "transport.pem"),
        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256"],
        input=base64.b64decode(envelope["key"], validate=True), timeout=10)
    try:
        return json.loads(AESGCM(key).decrypt(base64.b64decode(envelope["nonce"], validate=True),
                                            base64.b64decode(envelope["data"], validate=True),
                                            CLUSTER.encode()))
    except InvalidTag:
        raise RuntimeError("Encrypted node bundle failed authentication") from None


def phase_result(stage):
    recovery = {"prepare": "prepare-case-recovery", "configure": "configure-ready-recovery"}
    recovered = ROOT / (recovery.get(stage, stage) + "-result.json")
    original = ROOT / (stage + "-result.json")
    return json.loads((recovered if recovered.exists() else original).read_text())


def configure(node, encrypted, stage="configure"):
    from app import ha_bootstrap as setup
    from app.disks import data_disk, verify_mount

    hardware(node)
    if phase_result("prepare").get("state") != "Succeeded":
        raise RuntimeError("Exact successful native preparation required")
    begin(stage, node)
    value = envelope_decrypt(encrypted)
    if value.get("node") != node or value.get("cluster") != CLUSTER:
        raise RuntimeError("Encrypted PostgreSQL bundle crosses scope")
    if node != "quorum":
        device = data_disk("NVMe")
        filesystem = subprocess.run(
            ["blkid", "-o", "value", "-s", "TYPE", device], capture_output=True, text=True, timeout=15)
        if filesystem.returncode != 2:
            raise RuntimeError("Only a new blank approved LUN0 may be formatted")
        run(["mkfs.ext4", device], stdout=subprocess.DEVNULL)
        Path("/pgdata").mkdir()
        run(["mount", device, "/pgdata"])
        verify_mount(device)
        disk_uuid = subprocess.check_output(
            ["blkid", "-s", "UUID", "-o", "value", device], text=True, timeout=15).strip()
        if not re.fullmatch(r"[a-fA-F0-9-]+", disk_uuid):
            raise RuntimeError("New data filesystem UUID not verified")
        with Path("/etc/fstab").open("a") as stream:
            stream.write(f"UUID={disk_uuid} /pgdata ext4 defaults 0 2\n")
        data = Path("/pgdata/17")
        data.mkdir(mode=0o700)
        run(["chown", "postgres:postgres", str(data)])
    setup.prepare(node, value, nodes=NODES, cluster=CLUSTER, postgres_prepared=True)
    if node != "quorum":
        (ROOT / "node-bundle.json").write_text(json.dumps(value))
    save(stage + "-result", {"state": "Succeeded", "node": node})


def recover_configure(node, encrypted):
    original = json.loads((ROOT / "configure-result.json").read_text())
    if (node != "primary" or original.get("state") != "Failed"
            or original.get("errorType") != "RuntimeError"
            or (ROOT / "configure-owner.json").exists() or (ROOT / "node-bundle.json").exists()
            or (ha.DIRECTORY / "etcd.json").exists() or Path("/pgdata/17/main").exists()
            or phase_result("prepare").get("state") != "Succeeded"):
        raise RuntimeError("Configuration recovery requires the inspected pre-format readiness failure")
    configure(node, encrypted, "configure-ready-recovery")


def fresh_patroni_config(node, value):
    config = ha.patroni_config(node, value, nodes=NODES, client_ip=CLIENT, cluster=CLUSTER)
    config["postgresql"].pop("config_dir")
    config["bootstrap"]["initdb"] = [{"encoding": "UTF8"}, "data-checksums"]
    return config


def repair_config_location(node):
    from app import ha_bootstrap as setup
    from app.disks import data_disk, verify_mount

    hardware(node)
    path = ha.DIRECTORY / "patroni.json"
    config = json.loads(path.read_text())
    if (node != "primary" or phase_result("configure").get("state") != "Succeeded"
            or json.loads((ROOT / "start-result.json").read_text()).get("state") != "Succeeded"
            or (ROOT / "create-empty-owner.json").exists()
            or config.get("scope") != CLUSTER or config.get("name") != "primary"
            or config.get("postgresql", {}).get("config_dir") != "/etc/postgresql/17/main"
            or config["postgresql"].get("data_dir") != "/pgdata/17/main"
            or ha.quorum_health(nodes=NODES) != 3):
        raise RuntimeError("Repair requires the inspected never-ready primary and unchanged isolated configuration")
    verify_mount(data_disk("NVMe"))
    begin("repair-config-location", node)
    run(["systemctl", "stop", "caldova-patroni"])
    data = Path("/pgdata/17/main")
    if data.exists() and any(data.iterdir()):
        raise RuntimeError("Primary has retained PGDATA after stop; no deletion or adoption is permitted")
    with (ROOT / "patroni-before-config-location.json").open("x") as stream:
        stream.write(json.dumps(config))
    config["postgresql"].pop("config_dir")
    setup.write(path, json.dumps(config), user="postgres", group="etcd")
    run(["systemctl", "start", "caldova-patroni"])
    report = {"state": "Succeeded", "node": node, "configurationDirectory": "/pgdata/17/main",
              "primaryRestartSubmitted": True, "dataDeleted": False, "haVerified": False}
    save("repair-config-location-result", report)
    return report


def start(node):
    from app import ha_bootstrap as setup
    from app.disks import data_disk, verify_mount

    hardware(node)
    if node == "quorum" or ha.quorum_health(nodes=NODES) != 3:
        raise RuntimeError("Three healthy voters and a data-node target required")
    value = json.loads((ROOT / "node-bundle.json").read_text())
    if value.get("node") != node or value.get("cluster") != CLUSTER:
        raise RuntimeError("Original configured bundle scope mismatch")
    if phase_result("configure").get("state") != "Succeeded":
        raise RuntimeError("Original successful node configuration required")
    verify_mount(data_disk("NVMe"))
    if Path("/pgdata/17/main").exists():
        raise RuntimeError("Existing PGDATA must never be replaced or adopted")
    if node == "standby":
        leader = ha.patroni_status("primary", nodes=NODES)
        if leader.get("role") != "primary" or leader.get("state") != "running":
            raise RuntimeError("Approved primary must own the cluster before cloning")
    begin("start", node)
    config = fresh_patroni_config(node, value)
    setup.write(ha.DIRECTORY / "patroni.json", json.dumps(config), user="postgres", group="etcd")
    setup.write("/etc/systemd/system/caldova-patroni.service",
                "[Unit]\nDescription=Caldova standalone synchronous PostgreSQL HA\n"
                "After=network-online.target caldova-etcd.service\nRequiresMountsFor=/pgdata\n"
                "[Service]\nUser=postgres\nGroup=postgres\nSupplementaryGroups=etcd\n"
                f"ExecStart={ROOT}/venv/bin/patroni {ha.DIRECTORY}/patroni.json\n"
                "Restart=on-failure\nRestartSec=5\nTimeoutStopSec=60\nKillMode=mixed\n"
                "[Install]\nWantedBy=multi-user.target\n", mode=0o644)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "disable", "postgresql"])
    run(["systemctl", "mask", "postgresql@17-main.service"])
    run(["systemctl", "enable", "--now", "caldova-patroni"])
    if node == "standby":
        (ROOT / "node-bundle.json").unlink()
    save("start-result", {"state": "Succeeded", "node": node})


def health(node):
    from app.ha_bootstrap import sql
    report = hardware(node)
    statuses = {name: ha.patroni_status(name, nodes=NODES) for name in ("primary", "standby")}
    rows = json.loads(sql(
        "SELECT coalesce(json_agg(json_build_array(state,sync_state,host(client_addr))), '[]') "
        "FROM pg_stat_replication;"))
    report["ha"] = ha.replication_evidence(
        statuses, rows, ha.quorum_health(nodes=NODES),
        ha.patroni_status(node, "config", nodes=NODES), nodes=NODES)
    settings = sql(
        "SELECT current_setting('server_version_num'),pg_is_in_recovery(),"
        "current_setting('fsync'),current_setting('full_page_writes'),"
        "current_setting('synchronous_commit'),current_setting('data_directory');")
    if settings != "170011|f|on|on|on|/pgdata/17/main":
        raise RuntimeError("Exact PostgreSQL writer/durability/data directory not verified")
    report["serverVersionNum"] = 170011
    return report


def create_empty(node):
    from app.ha_bootstrap import sql

    if node != "primary":
        raise RuntimeError("Empty database creation is restricted to the approved primary")
    health(node)
    if sql("SELECT count(*) FROM pg_database WHERE datname='caldova_bare';") != "0":
        raise RuntimeError("Isolated database already exists; no implicit adoption/recreation")
    if sql("SELECT count(*) FROM pg_roles WHERE rolname='caldova';") != "0":
        raise RuntimeError("Isolated role already exists; no credential rotation")
    begin("create-empty", node)
    value = json.loads((ROOT / "node-bundle.json").read_text())
    password = value["db-password"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,100}", password):
        raise RuntimeError("Unexpected generated credential encoding")
    sql(f"CREATE ROLE caldova LOGIN PASSWORD '{password}';")
    sql("CREATE DATABASE caldova_bare OWNER caldova;")
    report = health(node)
    if sql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
           "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f');", DATABASE) != "0":
        raise RuntimeError("New isolated database is not empty")
    report.update(state="Succeeded", database=DATABASE, empty=True, datasetInitialized=False,
                  benchmarkRun=False)
    save("create-empty-result", report)
    (ROOT / "node-bundle.json").unlink()
    return report


def status(node):
    report = hardware(node)
    for stage in ("prepare", "configure", "start", "create-empty"):
        path = ROOT / (stage + "-result.json")
        report[stage] = json.loads(path.read_text()) if path.exists() else None
    for stage in ("prepare", "configure"):
        if (ROOT / ({"prepare": "prepare-case-recovery", "configure": "configure-ready-recovery"}[stage]
                    + "-result.json")).exists():
            report["original" + stage.title()] = report[stage]
            report[stage] = phase_result(stage)
    if (ROOT / "transport.pem").exists():
        report["transportPublicKey"] = subprocess.check_output(
            ["openssl", "pkey", "-in", str(ROOT / "transport.pem"), "-pubout"], text=True, timeout=10)
    return report


def verify_client(encrypted):
    import psycopg

    value = json.loads(encrypted)
    if value.get("node") != "client" or value.get("cluster") != CLUSTER:
        raise RuntimeError("Private SQL request crosses scope")
    addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(
        HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)})
    if addresses != [FRONTEND]:
        raise RuntimeError("Private PostgreSQL DNS does not resolve to the approved LB")
    password = subprocess.check_output([
        "openssl", "pkeyutl", "-decrypt", "-inkey", "/opt/caldova-bare/transport.pem",
        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256"],
        input=base64.b64decode(value["credential"], validate=True), timeout=10).decode()
    ca = Path("/opt/caldova-bare/postgres-ca.crt")
    ca.write_text(value["db-tls-ca"])
    with psycopg.connect(host=HOST, dbname=DATABASE, user="caldova", password=password,
                         port=5432, sslmode="verify-full", sslrootcert=str(ca),
                         connect_timeout=15, autocommit=True) as connection:
        with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
            peer, source = network.getpeername()[0], network.getsockname()[0]
        identity = connection.execute(
            "SELECT current_setting('server_version_num')::int,pg_is_in_recovery(),"
            "current_setting('fsync'),current_setting('full_page_writes'),"
            "current_setting('synchronous_commit'),current_database(),current_user").fetchone()
        if (identity != (170011, False, "on", "on", "on", DATABASE, "caldova")
                or not connection.pgconn.ssl_in_use or peer != FRONTEND or source != CLIENT):
            raise RuntimeError("Exact private PostgreSQL writer/identity/durability not verified")
        connection.execute("BEGIN READ ONLY")
        connection.execute("SET LOCAL statement_timeout='15s'")
        tables = connection.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')").fetchone()[0]
        connection.execute("ROLLBACK")
        if tables != 0:
            raise RuntimeError("Approved new benchmark database must remain empty")
    return {"state": "Succeeded", "host": HOST, "peerAddress": peer, "sourceAddress": source,
            "sslmode": "verify-full", "certificateVerified": True, "serverVersionNum": 170011,
            "database": DATABASE, "empty": True, "benchmarkRun": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "configure", "start", "status",
                                         "health", "create-empty", "verify-client", "prepare-case-recovery",
                                         "configure-ready-recovery", "repair-config-location"))
    parser.add_argument("--node", choices=tuple(NODES))
    args = parser.parse_args()
    os.umask(0o077)
    errors = (RuntimeError, ValueError, OSError, subprocess.SubprocessError)
    if args.phase == "verify-client":
        import psycopg
        errors += (psycopg.Error,)
    try:
        if args.phase == "verify-client":
            report = verify_client(input())
        else:
            if args.node is None:
                raise ValueError("An exact owned PostgreSQL node is required")
            if args.phase in ("configure", "configure-ready-recovery"):
                {"configure": configure, "configure-ready-recovery": recover_configure}[args.phase](args.node, input())
                report = status(args.node)
            elif args.phase in ("health", "create-empty", "status", "repair-config-location"):
                report = {"health": health, "create-empty": create_empty, "status": status,
                          "repair-config-location": repair_config_location}[args.phase](args.node)
            else:
                {"prepare": prepare, "start": start, "prepare-case-recovery": recover_prepare}[args.phase](args.node)
                report = status(args.node)
        print(MARKER + json.dumps(report), flush=True)
    except errors as error:
        if args.phase != "verify-client":
            save(args.phase + "-result", {"state": "Failed", "node": args.node,
                                         "errorType": type(error).__name__, "at": time.time(),
                                         "errorReason": str(error) if isinstance(error, RuntimeError) else None})
        raise RuntimeError(f"Owned PostgreSQL {args.phase} failed: {type(error).__name__}; inspect retained state") from None


if __name__ == "__main__":
    main()
