import contextlib
import copy
import threading
import time

import pytest
from app.database import digest
from app.protocol import ROOT, application_hash, workload_hash

from app.store import Busy


class MemoryStore:
    """Test-only strict lease simulator; production has no local store adapter."""
    credential = None

    def __init__(self):
        self.values, self.locks = {}, {}
        self.mutex = threading.Lock()

    def read(self, name, default=None):
        return copy.deepcopy(self.values.get(name, default))

    def write(self, name, value, lease=None):
        if name in self.locks and lease != self.locks[name]:
            raise Busy("Unfenced write")
        self.values[name] = copy.deepcopy(value)

    def create(self, name, value):
        self.values.setdefault(name, copy.deepcopy(value))

    @contextlib.contextmanager
    def locked(self, name, renew=False):
        with self.mutex:
            if name in self.locks:
                raise Busy("Held")
            token = object()
            self.locks[name] = token
        self.create(name, {})
        owner = self

        class Guard:
            def on_lost(self, callback):
                self.check()

            def check(self):
                if owner.locks.get(name) is not token:
                    raise RuntimeError("Lost lease")

            def write(self, store, key, value):
                self.check()
                if key != name:
                    raise RuntimeError("Wrong fence")
                store.write(key, value, token)
        try:
            yield Guard()
        finally:
            with self.mutex:
                self.locks.pop(name, None)


def inventory():
    return {
        "server_version_num": 170006, "protocol": "banking-pgbench-stock-v2",
        "pgbench_version": "pgbench (PostgreSQL) 17.6",
        "pgbench_binary_hash": "0"*64,
        "pgbench_libpq_version": 170006,
        "pgbench_workload_hash": workload_hash(),
        "client_code_hash": application_hash(), "worker_instance_id": "worker",
        "workload_hash": workload_hash(), "dataset_rows": 1600000000, "scale": 16000,
        "seed_hash": digest(ROOT / "workloads/seed.sql"),
        "schema_source_hash": digest(ROOT / "workloads/schema.sql"),
        "schema_hash": "schema-sha", "cores": 8,
        "memory_gib": 64, "cpu_vendor": "Intel", "replicas": 0, "compute_ha": False,
        "durability": {"fsync": "on", "synchronous_commit": "on", "full_page_writes": "off"},
        "worker_platform": "ubuntu24.04", "worker_cores": 8, "worker_cpu_vendor": "Intel",
        "worker_memory_gib": 32,
        "network_private": True, "network": {"publicAccess": "Disabled"},
        "clock_synchronized": True,
        "worker_sku": "Standard_D8ds_v5", "worker_cpu_model": "Intel Xeon",
        "observed_at": time.time(),
    }


@pytest.fixture
def store():
    result = MemoryStore()
    for target in ("selfhost", "horizon"):
        observed = inventory()
        if target == "horizon":
            observed["network"] = {"publicAccess": "Enabled", "azureServicesAllowed": True}
        result.write(f"health/{target}.json", observed)
    return result
