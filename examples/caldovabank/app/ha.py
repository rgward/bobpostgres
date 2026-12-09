"""Observed synchronous HA contract and private Patroni/quorum configuration."""
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from app.environment import current

NODES = {
    "primary": {"ip": "10.42.1.4", "zone": current().zones[0], "vm": "caldova-database"},
    "standby": {"ip": "10.42.1.5", "zone": current().zones[1], "vm": "caldova-database-standby"},
    "quorum": {"ip": "10.42.1.6", "zone": current().zones[2], "vm": "caldova-quorum"},
}
DIRECTORY = Path("/etc/caldova-ha")
CLUSTER = "caldova-bank-ha"


def validate_empty_data(value):
    expected = {"accounts": 0, "branches": 0, "tellers": 0, "history": 0,
                "sample": None, "scale": None, "version": "170011"}
    if (set(value) != {*expected, "system_identifier"}
            or any(value.get(key) != wanted for key, wanted in expected.items())
            or any(type(value.get(key)) is not int for key in ("accounts", "branches", "tellers", "history"))
            or not isinstance(value.get("system_identifier"), str)
            or not value["system_identifier"].isdigit()):
        raise RuntimeError("Fresh HA requires an exactly empty PostgreSQL17.11 banking schema")


def patroni_status(node, path="patroni", *, nodes=None):
    ip = (NODES if nodes is None else nodes)[node]["ip"]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{ip}:8008/{path}", timeout=5) as response:
        return json.load(response)


def patroni_config(node, bundle, *, nodes=None, client_ip="10.42.2.4", cluster=CLUSTER):
    nodes = NODES if nodes is None else nodes
    if node not in ("primary", "standby"):
        raise ValueError("Only approved data nodes may run Patroni")
    ip = nodes[node]["ip"]
    parameters = {
        "fsync": "on", "full_page_writes": "on", "synchronous_commit": "on",
        "wal_level": "replica", "wal_log_hints": "on", "max_wal_senders": 10,
        "max_replication_slots": 10, "hot_standby": "on",
        "max_connections": 180, "shared_buffers": "16GB",
        "ssl": "on", "ssl_cert_file": "/etc/caldovabank/server.crt",
        "ssl_key_file": "/etc/caldovabank/server.key",
    }
    return {
        "scope": cluster, "namespace": "/service/", "name": node,
        "restapi": {
            "listen": f"{ip}:8008", "connect_address": f"{ip}:8008",
            "authentication": {"username": "caldova-ha", "password": bundle["api_password"]},
        },
        "etcd3": {
            "hosts": ",".join(f"{n['ip']}:2379" for n in nodes.values()),
            "protocol": "https", "cacert": str(DIRECTORY / "ca.crt"),
            "cert": str(DIRECTORY / "node.crt"), "key": str(DIRECTORY / "node.key"),
        },
        "bootstrap": {"dcs": {
            "ttl": 30, "loop_wait": 10, "retry_timeout": 10,
            "synchronous_mode": True, "synchronous_mode_strict": True,
            "synchronous_node_count": 1, "check_timeline": True,
            "postgresql": {"use_slots": True, "parameters": parameters},
        }},
        "postgresql": {
            "listen": f"{ip}:5432", "connect_address": f"{ip}:5432",
            "data_dir": "/pgdata/17/main", "config_dir": "/etc/postgresql/17/main",
            "bin_dir": "/usr/lib/postgresql/17/bin", "use_unix_socket": True,
            "pgpass": "/var/lib/postgresql/caldova-ha.pgpass",
            "authentication": {
                "superuser": {"username": "postgres"},
                "replication": {
                    "username": "caldova_ha_repl", "password": bundle["replication_password"],
                    "sslmode": "verify-ca", "sslrootcert": str(DIRECTORY / "db-ca.crt"),
                },
            },
            "parameters": parameters,
            "pg_hba": [
                "local all postgres peer", "local all all peer",
                f"hostssl replication caldova_ha_repl {nodes['primary']['ip']}/32 scram-sha-256",
                f"hostssl replication caldova_ha_repl {nodes['standby']['ip']}/32 scram-sha-256",
                f"hostssl all caldova {client_ip}/32 scram-sha-256",
            ],
            "create_replica_methods": ["basebackup"],
            "basebackup": {"checkpoint": "fast", "max-rate": "300M"},
            "remove_data_directory_on_rewind_failure": False,
            "remove_data_directory_on_diverged_timelines": False,
        },
    }


def quorum_health(*, nodes=None):
    nodes = NODES if nodes is None else nodes
    args = [
        "etcdctl", "--endpoints=" + ",".join(f"https://{n['ip']}:2379" for n in nodes.values()),
        f"--cacert={DIRECTORY / 'ca.crt'}", f"--cert={DIRECTORY / 'node.crt'}",
        f"--key={DIRECTORY / 'node.key'}", "--command-timeout=8s",
    ]
    health = json.loads(subprocess.check_output(
        [*args, "endpoint", "health", "-w", "json"], timeout=15,
    ))
    members = json.loads(subprocess.check_output(
        [*args, "member", "list", "-w", "json"], timeout=15,
    ))["members"]
    expected = {f"https://{n['ip']}:2379" for n in nodes.values()}
    if (len(health) != 3 or {h["endpoint"] for h in health} != expected
            or not all(h["health"] is True for h in health)
            or len(members) != 3 or {m["name"] for m in members} != set(nodes)
            or {url for m in members for url in m["clientURLs"]} != expected
            or any(m.get("isLearner", False) for m in members)):
        raise RuntimeError("Three healthy approved quorum voters are required")
    return 3


def replication_evidence(statuses, rows, voters, config, *, nodes=None):
    nodes = NODES if nodes is None else nodes
    writers = [name for name, value in statuses.items() if value.get("role") == "primary"]
    readers = [name for name, value in statuses.items() if value.get("role") in ("replica", "standby_leader")]
    if (set(statuses) != {"primary", "standby"} or len(writers) != 1 or len(readers) != 1
            or any(value.get("state") != "running" for value in statuses.values())
            or voters != 3 or len(rows) != 1
            or config.get("synchronous_mode") is not True
            or config.get("synchronous_mode_strict") is not True
            or config.get("synchronous_node_count") != 1):
        raise RuntimeError("One healthy primary, synchronous standby and three voters are required")
    state, sync, address = rows[0]
    if state != "streaming" or sync != "sync" or address != nodes[readers[0]]["ip"]:
        raise RuntimeError("Cross-zone synchronous streaming replication is not healthy")
    return {
        "primary_node": writers[0], "standby_node": readers[0],
        "primary_zone": nodes[writers[0]]["zone"], "standby_zone": nodes[readers[0]]["zone"],
        "sync_state": sync, "standby_state": state, "healthy_quorum_voters": voters,
        "strict_synchronous": True,
        "healthy": True,
    }


def database_report(store):
    from app.discovery import arm_get
    request = urllib.request.Request(
        "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01",
        headers={"Metadata": "true"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as r:
        metadata = json.load(r)
    local = next((n for n in ("primary", "standby") if NODES[n]["vm"] == metadata["name"]), None)
    cpu = Path("/proc/cpuinfo").read_text()
    if (local is None or metadata["vmSize"] != current().database_sku
            or metadata["zone"] != NODES[local]["zone"] or metadata["location"].lower() != current().region
            or os.cpu_count() != 8 or "GenuineIntel" not in cpu):
        raise RuntimeError("Unapproved HA database guest hardware")
    store.write(f"health/ha-{local}.json", {
        "observed_at": time.time(), "cores": os.cpu_count(),
        "cpu_model": re.search(r"model name\s*:\s*(.+)", cpu)[1],
        "memory_kib": int(re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())[1]),
    })
    statuses = {node: patroni_status(node) for node in ("primary", "standby")}
    if statuses[local].get("role") != "primary":
        return
    for node in ("primary", "standby"):
        report = store.read(f"health/ha-{node}.json", {})
        if not 0 <= time.time() - report.get("observed_at", 0) <= 120 or report.get("cores") != 8:
            raise RuntimeError("HA peer guest hardware evidence is stale")
    result = subprocess.check_output([
        "runuser", "-u", "postgres", "--", "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c",
        "SELECT state,sync_state,client_addr FROM pg_stat_replication;",
    ], text=True, timeout=10)
    rows = [line.split("|") for line in result.strip().splitlines()]
    evidence = replication_evidence(
        statuses, rows, quorum_health(), patroni_status(local, "config"),
    )
    prefix = current().resource_prefix
    storage = {}
    for node in ("primary", "standby"):
        vm = arm_get(store, prefix + "/providers/Microsoft.Compute/virtualMachines/" + NODES[node]["vm"],
                     "2024-11-01")
        if (vm["properties"]["hardwareProfile"]["vmSize"] != current().database_sku
                or current().disk_controller == "NVMe"
                and vm["properties"]["storageProfile"].get("diskControllerType") != "NVMe"
                or vm["zones"] != [NODES[node]["zone"]] or vm["location"] != current().region):
            raise RuntimeError("HA database ARM hardware mismatch")
        disks = vm["properties"]["storageProfile"]["dataDisks"]
        if len(disks) != 1 or disks[0]["lun"] != 0 or disks[0]["caching"] != "None":
            raise RuntimeError("HA persistent disk attachment mismatch")
        disk = arm_get(store, disks[0]["managedDisk"]["id"], "2024-03-02")
        properties = disk["properties"]
        if (disk["sku"]["name"] != "PremiumV2_LRS" or properties["diskSizeGB"] != 1024
                or properties["diskIOPSReadWrite"] != 10000 or properties["diskMBpsReadWrite"] != 600):
            raise RuntimeError("HA matched persistent disk settings are not verified")
        storage[node] = {
            "sku": disk["sku"]["name"], "capacity_gib": properties["diskSizeGB"],
            "iops": properties["diskIOPSReadWrite"], "throughput_mbps": properties["diskMBpsReadWrite"],
            "cache": disks[0]["caching"],
        }
    store.write("health/database.json", {
        "cores": 8, "cpu_vendor": "Intel", "memory_gib": 64, "sku": current().database_sku,
        "replicas": 1, "compute_ha": True, "observed_at": time.time(),
        "storage": storage, "ha": evidence,
        "durability": "Cross-zone synchronous PostgreSQL, full_page_writes=on; strict two-copy writes",
    })
