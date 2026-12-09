"""Explicit, scoped HA maintenance on the three already-approved private VMs."""
import argparse
import base64
import json
import os
import pwd
import subprocess
import sys
import time
import traceback
import urllib.request
import urllib.error
from pathlib import Path

from app.ha import CLUSTER, DIRECTORY, NODES, patroni_config, patroni_status, quorum_health
from app.environment import current
from app.disks import data_disk, verify_mount



def run(args, **kwargs):
    return subprocess.run(args, check=True, timeout=kwargs.pop("timeout", 900), **kwargs)


def sql(statement, database="postgres"):
    result = run(
        ["runuser", "-u", "postgres", "--", "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
         "-d", database], input=statement, text=True, capture_output=True, timeout=3700,
    )
    return result.stdout.strip()


def write(path, content, user="root", group=None, mode=0o600):
    path = Path(path)
    owner = pwd.getpwnam(user)
    gid = owner.pw_gid if group is None else __import__("grp").getgrnam(group).gr_gid
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as file:
        os.fchmod(file.fileno(), mode)
        os.fchown(file.fileno(), owner.pw_uid, gid)
        file.write(content)


def vm_scope(node):
    request = urllib.request.Request(
        "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01",
        headers={"Metadata": "true"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as r:
        vm = json.load(r)
    if (vm["name"] != NODES[node]["vm"] or vm["location"].lower() != current().region
            or vm["zone"] != NODES[node]["zone"]
            or vm["subscriptionId"] != current().subscription
            or vm["resourceGroupName"].lower() != current().resource_group.lower()):
        raise RuntimeError("HA VM metadata scope mismatch")


def bundle(node, client_id):
    from azure.identity import ManagedIdentityCredential
    from azure.keyvault.secrets import SecretClient
    from azure.core.exceptions import HttpResponseError

    credential = ManagedIdentityCredential(client_id=client_id)
    client = SecretClient(current().vault_url, credential)
    deadline = time.monotonic() + 900
    while True:
        try:
            value = json.loads(client.get_secret(f"ha-{node}").value)
            break
        except HttpResponseError as exc:
            if exc.status_code != 403 or time.monotonic() >= deadline:
                raise
            print("Waiting for the scoped HA secret grant to propagate.", flush=True)
            time.sleep(15)
    if value["node"] != node or value["cluster"] != CLUSTER:
        raise RuntimeError("HA secret bundle scope mismatch")
    return value


def prepare_postgres_config():
    directory = Path("/etc/postgresql/17/main")
    directory.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    directory.parent.chmod(0o755)
    (directory / "conf.d").mkdir(parents=True, exist_ok=True)
    run(["chown", "postgres:postgres", str(directory), str(directory / "conf.d")])
    if not (directory / "pg_ident.conf").exists():
        write(directory / "pg_ident.conf", "", user="postgres", mode=0o640)


def prepare(node, value, *, nodes=None, cluster=CLUSTER, postgres_prepared=False):
    nodes = NODES if nodes is None else nodes
    run(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
    run(["apt-get", "install", "-y", "--no-install-recommends", "etcd-server", "etcd-client"],
        stdout=subprocess.DEVNULL)
    run(["systemctl", "disable", "--now", "etcd"], stdout=subprocess.DEVNULL)
    DIRECTORY.mkdir(mode=0o750, exist_ok=True)
    run(["chown", "root:etcd", str(DIRECTORY)])
    run(["chmod", "750", str(DIRECTORY)])
    for name in ("ca.crt", "node.crt", "node.key"):
        write(DIRECTORY / name, value[name], user="etcd", mode=0o640)
    ip = nodes[node]["ip"]
    data = Path("/var/lib/caldova-etcd")
    data.mkdir(mode=0o700, exist_ok=True)
    run(["chown", "etcd:etcd", str(data)])
    config = {
        "name": node, "data-dir": str(data),
        "listen-client-urls": f"https://{ip}:2379",
        "advertise-client-urls": f"https://{ip}:2379",
        "listen-peer-urls": f"https://{ip}:2380",
        "initial-advertise-peer-urls": f"https://{ip}:2380",
        "initial-cluster": ",".join(f"{k}=https://{v['ip']}:2380" for k, v in nodes.items()),
        "initial-cluster-state": "new", "initial-cluster-token": cluster,
        "enable-grpc-gateway": True,
        "client-transport-security": {
            "cert-file": str(DIRECTORY / "node.crt"), "key-file": str(DIRECTORY / "node.key"),
            "client-cert-auth": True, "trusted-ca-file": str(DIRECTORY / "ca.crt"),
        },
        "peer-transport-security": {
            "cert-file": str(DIRECTORY / "node.crt"), "key-file": str(DIRECTORY / "node.key"),
            "client-cert-auth": True, "trusted-ca-file": str(DIRECTORY / "ca.crt"),
        },
    }
    write(DIRECTORY / "etcd.json", json.dumps(config), user="etcd")
    write("/etc/systemd/system/caldova-etcd.service",
          "[Unit]\nDescription=Caldova HA quorum\nAfter=network-online.target\n"
          "[Service]\nUser=etcd\nGroup=etcd\n"
          f"ExecStart=/usr/bin/etcd --config-file={DIRECTORY}/etcd.json\n"
          "Restart=on-failure\nRestartSec=5\nLimitNOFILE=65536\n"
          "[Install]\nWantedBy=multi-user.target\n", mode=0o644)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", "caldova-etcd"], stdout=subprocess.DEVNULL)
    if node == "quorum":
        return
    if node == "standby" and not postgres_prepared:
        run(["apt-get", "install", "-y", "--no-install-recommends", "postgresql-common", "curl",
             "ca-certificates"], stdout=subprocess.DEVNULL)
        with Path("/etc/postgresql-common/createcluster.conf").open("a") as file:
            file.write("\ncreate_main_cluster = false\n")
        run(["curl", "-fsSL", "https://www.postgresql.org/media/keys/ACCC4CF8.asc",
             "-o", "/usr/share/keyrings/pgdg.asc"])
        write("/etc/apt/sources.list.d/pgdg.list",
              "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt noble-pgdg main\n",
              mode=0o644)
        run(["apt-get", "update", "-q"], stdout=subprocess.DEVNULL)
        package = value["package"]
        if package != "17.11-1.pgdg24.04+2":
            raise RuntimeError("Unapproved PostgreSQL package")
        run(["apt-get", "install", "-y", "--no-install-recommends", f"postgresql-17={package}",
             f"postgresql-client-17={package}"], stdout=subprocess.DEVNULL)
        run(["apt-mark", "hold", "postgresql-17", "postgresql-client-17"], stdout=subprocess.DEVNULL)
    run(["usermod", "-a", "-G", "etcd", "postgres"])
    tls = Path("/etc/caldovabank")
    tls.mkdir(mode=0o750, exist_ok=True)
    run(["chown", "postgres:postgres", str(tls)])
    for name, secret in (("server.crt", "db-tls-cert"), ("server.key", "db-tls-key")):
        write(tls / name, value[secret], user="postgres")
    write(DIRECTORY / "db-ca.crt", value["db-tls-ca"], user="postgres", group="etcd", mode=0o640)


def start_postgres(node, value, baseline_mode="existing-scale16000"):
    if node == "quorum":
        raise ValueError("Witness must never run PostgreSQL")
    if quorum_health() != 3:
        raise RuntimeError("Quorum is not ready")
    if node == "primary":
        observed = sql("SELECT current_setting('data_directory'),current_setting('server_version_num'),pg_is_in_recovery();")
        if observed != "/pgdata/17/main|170011|f":
            raise RuntimeError("Existing PostgreSQL primary scope mismatch")
        if baseline_mode == "fresh-empty":
            from app.ha import validate_empty_data
            if current().region not in ("koreacentral", "japaneast"):
                raise RuntimeError("Fresh HA adoption is restricted to approved Korea/Japan builds")
            validate_empty_data(data_snapshot(True))
        elif baseline_mode != "existing-scale16000":
            raise ValueError("Unknown HA baseline mode")
        elif sql("SELECT scale FROM benchmark_profile;", "caldova_bank") != "16000":
            raise RuntimeError("Existing benchmark profile mismatch")
        password = value["replication_password"].replace("'", "''")
        sql("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='caldova_ha_repl') "
            "THEN CREATE ROLE caldova_ha_repl LOGIN REPLICATION; END IF; END $$;\n"
            f"ALTER ROLE caldova_ha_repl PASSWORD '{password}';")
        conf = Path("/etc/postgresql/17/main/conf.d/caldova.conf")
        content = conf.read_text()
        if "full_page_writes = off" not in content and "full_page_writes = on" not in content:
            raise RuntimeError("Unknown existing full-page-write configuration")
        write(conf, content.replace("full_page_writes = off", "full_page_writes = on"), user="postgres")
        sql("SELECT pg_reload_conf();")
    else:
        if patroni_status("primary").get("role") != "primary":
            raise RuntimeError("Existing primary must own Patroni before cloning")
        device = data_disk()
        fs = subprocess.run(["blkid", "-o", "value", "-s", "TYPE", device],
                            capture_output=True, text=True, timeout=15)
        if fs.returncode == 2:
            run(["mkfs.ext4", device], stdout=subprocess.DEVNULL)
        elif fs.returncode or fs.stdout.strip() != "ext4":
            raise RuntimeError("Unknown standby filesystem; refusing format")
        Path("/pgdata").mkdir(exist_ok=True)
        if subprocess.run(["mountpoint", "-q", "/pgdata"], timeout=15).returncode:
            run(["mount", device, "/pgdata"])
        verify_mount(device)
        uuid = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", device], text=True).strip()
        if "/pgdata" not in Path("/etc/fstab").read_text():
            with Path("/etc/fstab").open("a") as file:
                file.write(f"UUID={uuid} /pgdata ext4 defaults 0 2\n")
        data = Path("/pgdata/17/main")
        if data.exists() and any(data.iterdir()) and not (DIRECTORY / "clone-started").exists():
            raise RuntimeError("Refusing to overwrite existing standby data")
        data.mkdir(parents=True, mode=0o700, exist_ok=True)
        run(["chown", "-R", "postgres:postgres", "/pgdata/17"])
        write(DIRECTORY / "clone-started", CLUSTER)
        prepare_postgres_config()
    write(DIRECTORY / "patroni.json", json.dumps(patroni_config(node, value)),
          user="postgres", group="etcd")
    write("/etc/systemd/system/caldova-patroni.service",
          "[Unit]\nDescription=Caldova synchronous PostgreSQL HA\n"
          "After=network-online.target caldova-etcd.service\nRequiresMountsFor=/pgdata\n"
          "[Service]\nUser=postgres\nGroup=postgres\nSupplementaryGroups=etcd\n"
          f"ExecStart=/opt/caldova-ha/venv/bin/patroni {DIRECTORY}/patroni.json\n"
          "Restart=on-failure\nRestartSec=5\nTimeoutStopSec=60\nKillMode=mixed\n"
          "[Install]\nWantedBy=multi-user.target\n", mode=0o644)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", "caldova-patroni"], stdout=subprocess.DEVNULL)
    run(["systemctl", "disable", "postgresql"], stdout=subprocess.DEVNULL)
    run(["systemctl", "mask", "postgresql@17-main.service"], stdout=subprocess.DEVNULL)
    if node == "primary":
        wait_primary()


def wait_primary():
    deadline = time.monotonic() + 900
    while True:
        try:
            status = patroni_status("primary")
            if status.get("role") == "primary" and status.get("state") == "running":
                return
        except (urllib.error.URLError, TimeoutError):
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError("Patroni primary adoption did not become healthy within fifteen minutes")
        time.sleep(5)


def restart(node, value):
    auth = base64.b64encode(f"caldova-ha:{value['api_password']}".encode()).decode()
    request = urllib.request.Request(
        f"http://{NODES[node]['ip']}:8008/restart", data=b"{}", method="POST",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=90):
        pass


def data_snapshot(include_populations):
    populations = (
        "'accounts',(SELECT count(*) FROM pgbench_accounts),"
        "'branches',(SELECT count(*) FROM pgbench_branches),"
        "'tellers',(SELECT count(*) FROM pgbench_tellers),"
    ) if include_populations else ""
    return json.loads(sql(
        "SET statement_timeout='3600s';\n"
        "SELECT json_build_object(" + populations +
        "'history',(SELECT count(*) FROM pgbench_history),"
        "'sample',(SELECT md5(string_agg(aid::text||':'||abalance::text,',' ORDER BY aid)) "
        "FROM pgbench_accounts WHERE aid IN (1,100000000,1600000000)),"
        "'scale',(SELECT scale FROM benchmark_profile),'version',current_setting('server_version_num'),"
        "'system_identifier',(SELECT system_identifier::text FROM pg_control_system()));",
        "caldova_bank",
    ).splitlines()[-1])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("prepare", "postgres", "restart", "verify", "report",
                                         "quorum", "wait", "counts", "baseline", "preflight"))
    parser.add_argument("--node", choices=tuple(NODES), required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--baseline-mode", choices=("existing-scale16000", "fresh-empty"),
                        default="existing-scale16000")
    args = parser.parse_args()
    vm_scope(args.node)
    if args.stage == "preflight":
        if (DIRECTORY / "etcd.json").exists() or (DIRECTORY / "patroni.json").exists():
            raise RuntimeError("Existing HA service configuration blocks pre-quorum recovery")
        if args.node == "primary":
            from app.ha import validate_empty_data
            if sql("SELECT current_setting('data_directory'),current_setting('server_version_num'),pg_is_in_recovery();") != "/pgdata/17/main|170011|f":
                raise RuntimeError("Original fresh primary state changed")
            validate_empty_data(data_snapshot(True))
        elif args.node == "standby" and Path("/pgdata/17/main/PG_VERSION").exists():
            raise RuntimeError("Standby is already initialized; pre-quorum recovery blocked")
    elif args.stage in ("prepare", "postgres", "restart"):
        value = bundle(args.node, args.client_id)
        if args.stage == "postgres":
            start_postgres(args.node, value, args.baseline_mode)
        else:
            {"prepare": prepare, "restart": restart}[args.stage](args.node, value)
    elif args.stage == "quorum":
        print(json.dumps({"healthy_quorum_voters": quorum_health()}))
    elif args.stage == "wait":
        from app.ha import replication_evidence
        deadline = time.monotonic() + 14400
        last_progress = 0
        while True:
            try:
                statuses = {n: patroni_status(n) for n in ("primary", "standby")}
                rows = [line.split("|") for line in sql(
                    "SELECT state,sync_state,client_addr FROM pg_stat_replication;"
                ).splitlines()]
                replication_evidence(statuses, rows, quorum_health(), patroni_status(args.node, "config"))
                break
            except (urllib.error.URLError, RuntimeError) as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Synchronous standby did not become ready within four hours") from exc
                if time.monotonic() - last_progress > 60:
                    print("Waiting for verified cross-zone synchronous standby.", flush=True)
                    last_progress = time.monotonic()
                time.sleep(15)
    elif args.stage in ("counts", "baseline"):
        print("CALDOVA_HA_COUNTS:" + json.dumps(data_snapshot(args.stage == "counts")))
    elif args.stage == "verify":
        from app.ha import replication_evidence
        voters = quorum_health()
        statuses = {n: patroni_status(n) for n in ("primary", "standby")}
        replication = sql("SELECT state,sync_state,client_addr FROM pg_stat_replication;")
        settings = sql("SELECT current_setting('full_page_writes'),current_setting('fsync'),"
                       "current_setting('synchronous_commit'),current_setting('wal_log_hints');")
        if settings != "on|on|on|on":
            raise RuntimeError("Ordinary PostgreSQL HA durability settings are not verified")
        evidence = replication_evidence(
            statuses, [line.split("|") for line in replication.splitlines()],
            voters, patroni_status(args.node, "config"),
        )
        print(json.dumps({
            "node": args.node, "quorum": voters, "status": statuses,
            "ha": evidence, "settings": settings,
        }))
    else:
        config = json.loads((DIRECTORY / "agent.json").read_text())
        os.environ.update(config)
        from app.ha import database_report
        from app.store import Store
        store = Store()
        while True:
            database_report(store)
            time.sleep(30)
    print(f"CALDOVA_HA_{args.stage.upper()}_COMPLETE", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        write("/var/log/caldova-ha-error.log", traceback.format_exc())
        print(f"Caldova HA operation failed ({type(exc).__name__}); inspect private VM logs.",
              file=sys.stderr, flush=True)
        sys.exit(1)
