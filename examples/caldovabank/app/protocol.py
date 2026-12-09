"""Paired-run state machine, protected by a single durable control lease."""
import hashlib
import os
import re
import time
import uuid
from pathlib import Path

from app.store import Busy
from app.environment import current

TARGETS = ("selfhost", "horizon")
TERMINAL = {"completed", "failed", "cancelled"}
DEMO_FULL_PAGE_WRITES = "off"
COMPARISON_TOPOLOGY = os.environ.get("COMPARISON_TOPOLOGY", "single-primary")
if COMPARISON_TOPOLOGY not in ("single-primary", "multi-zone-ha"):
    raise ValueError("Unknown comparison topology")
HA_ENABLED = COMPARISON_TOPOLOGY == "multi-zone-ha"
PROTOCOL = "banking-pgbench-ha-v3" if HA_ENABLED else "banking-pgbench-stock-v2"
VIDEO_SCALE = current().scale
DEMO_WARNING = (
    f"Demo only: full_page_writes={DEMO_FULL_PAGE_WRITES} on both databases; "
    "VM protection against torn pages after a crash is reduced. Not production-safe."
)
if HA_ENABLED:
    DEMO_WARNING = (
        "Multi-zone compute HA: 8-core primary plus 8-core standby per database. "
        "PostgreSQL full_page_writes=on; HorizonDB uses shared zone-resilient WAL/storage. "
        "Strict synchronous PostgreSQL writes wait if its standby is unavailable."
    )
DISCLOSURE = (
    "HorizonDB uses service-managed zone-redundant storage/WAL; self-host is a "
    "single VM with a single managed data disk. Durability and hardware are not identical. "
    f"{DEMO_WARNING} fsync=on and synchronous_commit=on remain required. "
    f"Approved workload: built-in tpcb-like, scale {VIDEO_SCALE}, 64 clients/64 jobs, 300s. "
    "Current PostgreSQL/pgbench versions are 17.11, not video 17.9/14.22; "
    "the video's synchronous standby is not reproduced. "
    "Stock history is verified by exclusive-run before/after counts, without run-ID columns."
)
if HA_ENABLED:
    DISCLOSURE = (
        f"{DEMO_WARNING} fsync=on and synchronous_commit=on are required on both targets. "
        "PostgreSQL uses Patroni, three cross-zone quorum voters and synchronous streaming; "
        "HorizonDB replicas share durable service-managed storage/WAL. Architectures differ. "
        f"Stock tpcb-like, scale{VIDEO_SCALE}; PG/pgbench17.11. "
        "Stock history is verified by exclusive-run before/after counts."
    )
if current().horizon_private_link:
    DISCLOSURE += (
        f" {current().region} HorizonDB uses verified TLS over its approved Private Link writer. "
        "The existing public Azure-services access rule is retained, not used by this connection."
    )
    if current().resource_group == "caldovabank-krc-orcas-pl-rg":
        DISCLOSURE = DISCLOSURE.replace(
            "The existing public Azure-services access rule is retained, not used by this connection.",
            "Public database access is disabled and no firewall rules are permitted.",
        )
        DISCLOSURE += (
            " Population is adopted from retained exact count proofs; readiness rechecks "
            "live schema/indexes and HA without repeating billion-row counts."
        )
elif current().horizon_public_host:
    DISCLOSURE += (
        f" {current().region} HorizonDB uses its public TLS endpoint with Allow Azure services, not Private Link. "
        "That firewall rule permits Azure-origin access beyond this subscription; database "
        "authentication and full TLS verification remain required. Self-host routing stays private."
    )
ROOT = Path(__file__).resolve().parent.parent


def workload_hash():
    text = (ROOT / "workloads/tpcb-like.sql").read_text().rstrip()+"\n"
    return hashlib.sha256(text.encode()).hexdigest()


def application_hash():
    files = ("banking.py", "pgbench.py", "database.py", "metrics.py", "worker.py", "protocol.py",
             "ha.py", "discovery.py", "environment.py", "disks.py")
    if os.environ.get("BANK_ENVIRONMENT") == "orcas-pmteam":
        files += ("orcas.py",)
    return hashlib.sha256(b"".join((ROOT / "app" / name).read_bytes() for name in files)).hexdigest()


def validate_pair(inventories):
    errors = []
    if set(inventories) != set(TARGETS):
        return ["Both worker inventories are required"]
    inventories = {t: value if isinstance(value, dict) else {} for t, value in inventories.items()}
    if current().resource_group == "caldovabank-krc-orcas-pl-rg" and (
            not inventories["selfhost"].get("worker_instance_id")
            or inventories["selfhost"].get("worker_instance_id") ==
            inventories["horizon"].get("worker_instance_id")):
        errors.append("Orcas paired workers must be distinct actual matched VM instances")
    for field in ("server_version_num", "client_code_hash", "protocol",
                  "workload_hash", "dataset_rows", "seed_hash", "schema_hash", "worker_platform",
                  "worker_sku", "worker_cpu_model", "scale", "pgbench_version",
                  "pgbench_binary_hash", "pgbench_libpq_version", "pgbench_workload_hash"):
        values = [inventories[t].get(field) for t in TARGETS]
        if not all(values) or values[0] != values[1]:
            errors.append(f"Mismatch or unknown: {field}")
    for target, inv in inventories.items():
        version = inv.get("server_version_num")
        if type(version) is not int or version < 170000:
            errors.append(f"{target}: server_version_num is unknown/unsupported")
        if inv.get("cores") != 8 or inv.get("cpu_vendor") != "Intel":
            errors.append(f"{target}: requires observed Intel 8-core database")
        memory = inv.get("memory_gib")
        if type(memory) not in (int, float) or memory != 64:
            errors.append(f"{target}: requires observed 64 GiB database memory")
        if inv.get("replicas") != (1 if HA_ENABLED else 0) or inv.get("compute_ha") is not HA_ENABLED:
            errors.append(f"{target}: unexpected/unknown compute topology")
        if HA_ENABLED:
            ha = inv.get("ha", {})
            expected_zones = set(current().zones[:2])
            if ({ha.get("primary_zone"), ha.get("standby_zone")} != expected_zones
                    or ha.get("healthy") is not True):
                errors.append(f"{target}: healthy cross-zone primary/standby is not verified")
            if target == "selfhost" and (
                ha.get("sync_state") != "sync" or ha.get("standby_state") != "streaming"
                or ha.get("healthy_quorum_voters") != 3 or ha.get("strict_synchronous") is not True
            ):
                errors.append("selfhost: synchronous streaming and three healthy quorum voters required")
        rows = inv.get("dataset_rows")
        if type(rows) is not int or rows < 100000 or rows != inv.get("scale", 0)*100000:
            errors.append(f"{target}: unseeded or nonmatching dataset")
        if inv.get("scale") != current().scale:
            errors.append(f"{target}: approved workload requires scale {current().scale}")
        full_page_writes = "on" if HA_ENABLED and target == "selfhost" else DEMO_FULL_PAGE_WRITES
        if inv.get("durability") != {
            "fsync": "on", "synchronous_commit": "on", "full_page_writes": full_page_writes
        }:
            errors.append(
                f"{target}: requires fsync=on, synchronous_commit=on and "
                f"full_page_writes={full_page_writes} for the approved topology"
            )
        if inv.get("worker_cores") != 8 or inv.get("worker_cpu_vendor") != "Intel":
            errors.append(f"{target}: requires observed Intel 8-core load worker")
        if inv.get("worker_sku") != current().worker_sku:
            errors.append(f"{target}: unapproved load-worker SKU")
        if inv.get("worker_memory_gib") != current().worker_memory_gib:
            errors.append(f"{target}: requires observed {current().worker_memory_gib} GiB worker")
        if target == "horizon" and current().horizon_public_host:
            if (inv.get("network_private") is not current().horizon_private_link
                    or inv.get("database_route") != current().horizon_route
                    or inv.get("database_host") != current().horizon_public_host
                    or inv.get("tls_verified") is not True):
                errors.append(f"horizon: approved {current().horizon_route} TLS connectivity is unknown")
            if current().horizon_private_link:
                endpoint = inv.get("network", {}).get("privateEndpoint", {})
                if (endpoint.get("verified") is not True
                        or not endpoint.get("addresses")
                        or inv.get("database_addresses") != endpoint["addresses"]):
                    errors.append("horizon: DNS does not match the approved private writer endpoint")
        elif inv.get("network_private") is not True:
            errors.append(f"{target}: private database connectivity is unknown")
        if inv.get("clock_synchronized") is not True:
            errors.append(f"{target}: worker clock synchronization is unknown")
        if inv.get("protocol") != PROTOCOL:
            errors.append(f"{target}: native pgbench banking driver is not ready")
        if type(version) is int and not re.fullmatch(
            rf"pgbench \(PostgreSQL\) {version//10000}\.{version%10000}(?:\s.*)?",
            str(inv.get("pgbench_version", "")),
        ):
            errors.append(f"{target}: native pgbench version must match the server exactly")
        if not re.fullmatch(r"[0-9a-f]{64}", str(inv.get("pgbench_binary_hash", ""))):
            errors.append(f"{target}: native pgbench binary hash is unknown")
        if type(inv.get("pgbench_libpq_version")) is not int or inv["pgbench_libpq_version"] < 170000:
            errors.append(f"{target}: native pgbench libpq version is unknown/unsupported")
        orcas = current().resource_group == "caldovabank-krc-orcas-pl-rg"
        if target == "horizon" and not orcas and (
            inv.get("network", {}).get("publicAccess") != "Enabled"
            or inv.get("network", {}).get("azureServicesAllowed") is not True
        ):
            errors.append("horizon: approved Azure-services access is not verified")
        if target == "horizon" and orcas and (
                inv.get("network", {}).get("publicAccess") != "Disabled"
                or inv.get("network", {}).get("azureServicesAllowed") is not False):
            errors.append("horizon: Orcas public access must stay disabled without firewall rules")
        observed = inv.get("observed_at")
        if type(observed) not in (int, float) or not 0 <= time.time() - observed <= 120:
            errors.append(f"{target}: stale inventory")
        expected = {
            "workload_hash": workload_hash(),
            "pgbench_workload_hash": workload_hash(),
            "client_code_hash": application_hash(),
            "seed_hash": hashlib.sha256((ROOT / "workloads/seed.sql").read_bytes()).hexdigest(),
            "schema_source_hash": hashlib.sha256((ROOT / "workloads/schema.sql").read_bytes()).hexdigest(),
        }
        if orcas:
            expected["seed_hash"] = "adopted-stock-pgbench-17.11-scale13333"
            expected.pop("schema_source_hash")
            if inv.get("adopted_original_proof") is not True:
                errors.append(f"{target}: original exact dataset/run proof not adopted")
        for field, value in expected.items():
            if inv.get(field) != value:
                errors.append(f"{target}: {field} does not match this application release")
    return errors


def checked_config(config):
    result = {"clients": 64, "threads": 64, "warmup": 30, "duration": 300}
    if set(config) - set(result):
        raise ValueError("Unknown configuration fields")
    result.update(config)
    for key, value in result.items():
        limit = 600 if key in ("warmup", "duration") else 64 if key == "threads" else 128
        minimum = 0 if key == "warmup" else 1
        if type(value) is not int or not minimum <= value <= limit:
            raise ValueError(f"{key} must be an integer in {minimum}..{limit}")
    if result["threads"] > result["clients"] or result["clients"] % result["threads"]:
        raise ValueError("Native jobs must not exceed clients and must divide clients evenly")
    if current().resource_group == "caldovabank-krc-orcas-pl-rg" and (
            result["clients"] > 64 or result["threads"] > 64):
        raise ValueError("Orcas live headroom gate supports at most64clients/64jobs")
    return result


def state_name(run_id, target):
    return f"runs/{run_id}/{target}.json"


def snapshot(store, manifest):
    if not manifest:
        return {"phase": "idle", "disclosure": DISCLOSURE, "targets": {}}
    result = dict(manifest)
    result["targets"] = {
        t: store.read(state_name(manifest["id"], t), {"phase": "preparing"})
        for t in TARGETS
    }
    now = time.time()
    for state in result["targets"].values():
        state["stale"] = state.get("phase") not in TERMINAL and now - state.get("heartbeat", 0) > 45
    starts = [s.get("actual_start") for s in result["targets"].values()]
    result["start_skew_seconds"] = abs(starts[0] - starts[1]) if all(starts) else None
    return result


def reconcile(store):
    """Any controller/worker can reconcile; never infers success from silence."""
    with store.locked("active.json") as lock:
        m = store.read("active.json", {})
        if not m or m.get("phase") in TERMINAL:
            return snapshot(store, m)
        states = {t: store.read(state_name(m["id"], t), {}) for t in TARGETS}
        phases = [s.get("phase") for s in states.values()]
        if any(p == "failed" for p in phases):
            m["cancel"] = True
            m["failure"] = "One or more workers failed; paired result is invalid"
        if all(p in TERMINAL for p in phases):
            starts = [s.get("actual_start") for s in states.values()]
            if not m.get("cancel") and (not all(starts) or abs(starts[0] - starts[1]) > 2):
                m["failure"] = "Missing measured start or start skew exceeds 2 seconds"
            if not m.get("cancel") and not all(
                s.get("result", {}).get("verified") is True for s in states.values()
            ):
                m["failure"] = "Missing authoritative history verification"
            m["phase"] = "failed" if m.get("failure") else (
                "cancelled" if m.get("cancel") else
                "completed"
            )
            m["finished_at"] = time.time()
        elif not m.get("cancel"):
            if all(p == "ready" for p in phases) and m["phase"] == "preparing":
                errors = validate_pair({t: states[t].get("inventory", {}) for t in TARGETS})
                if errors:
                    m["cancel"] = True
                    m["failure"] = "; ".join(errors)
                else:
                    m["phase"] = "warming"
                    m["warmup_at"] = time.time() + 15
            elif all(p == "warmed" for p in phases) and m["phase"] == "warming":
                errors = validate_pair({t: states[t].get("inventory", {}) for t in TARGETS})
                if errors:
                    m["cancel"] = True
                    m["failure"] = "; ".join(errors)
                else:
                    m["phase"] = "running"
                    m["measure_at"] = time.time() + 15
            elif m["phase"] == "running" and any(p == "verifying" for p in phases):
                m["phase"] = "verifying"
        # Stale owners are never cleared here. Worker lease takeover must fence/reconcile.
        lock.write(store, "active.json", m)
        store.write(f"runs/{m['id']}/manifest.json", m)
        return snapshot(store, m)


def start(store, config, operator):
    config = checked_config(config)
    with store.locked("active.json") as lock:
        active = store.read("active.json", {})
        if active and active.get("phase") not in TERMINAL:
            raise Busy("Existing paired run must finish/reconcile before another can start")
        inventory = {t: store.read(f"health/{t}.json", {}) for t in TARGETS}
        errors = validate_pair(inventory)
        if errors:
            raise ValueError("; ".join(errors))
        run_id = str(uuid.uuid4())
        m = {
            "id": run_id, "warmup_id": str(uuid.uuid4()), "phase": "preparing",
            "config": config, "operator": operator, "created_at": time.time(),
            "random_seed": uuid.UUID(run_id).int % (2**31),
            "workload_hash": workload_hash(), "cancel": False, "inventory": inventory,
            "disclosure": DISCLOSURE,
        }
        store.write(f"runs/{run_id}/manifest.json", m)
        lock.write(store, "active.json", m)
        return m


def cancel(store, run_id, operator):
    with store.locked("active.json") as lock:
        m = store.read("active.json", {})
        if m.get("id") != run_id:
            raise ValueError("Run is not the active owned run")
        if m["phase"] not in TERMINAL:
            m.update(cancel=True, cancelled_by=operator)
            lock.write(store, "active.json", m)
        return m
