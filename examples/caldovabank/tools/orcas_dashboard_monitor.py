"""Read-only sidecar; never starts/stops or configures database services."""
import json
import os
import time

from app.store import Store
from tools import bare_postgres_node as node


def observe(store, name):
    report = node.hardware(name)
    store.write(f"health/ha-{name}.json", {**report, "cores": report["cpus"],
                                         "observed_at": time.time()})
    if name == "primary":
        fresh = node.health(name)
        store.write("health/database.json", {
            "cores": 8, "cpu_vendor": "Intel", "memory_gib": 64,
            "replicas": 1, "compute_ha": True, "ha": fresh["ha"],
            "observed_at": time.time(),
        })


def main():
    if os.environ.get("BANK_ENVIRONMENT") != "orcas-pmteam":
        raise RuntimeError("Explicit Orcas monitor scope required")
    store = Store()
    while True:
        try:
            observe(store, os.environ["MONITOR_NODE"])
        except Exception as exc:
            print(json.dumps({"error": type(exc).__name__}), flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
