import concurrent.futures
import time

import pytest

from app.protocol import cancel, checked_config, reconcile, snapshot, start, state_name, validate_pair
from app.store import Busy, LeaseGuard


def test_exact_minor_not_just_major(store):
    values = {t: store.read(f"health/{t}.json") for t in ("selfhost", "horizon")}
    assert not validate_pair(values)
    values["horizon"]["server_version_num"] = 170007
    assert "Mismatch or unknown: server_version_num" in validate_pair(values)
    values["selfhost"]["server_version_num"] = None
    assert validate_pair(values)


@pytest.mark.parametrize("target", ["selfhost", "horizon"])
@pytest.mark.parametrize("field,value", [
    ("full_page_writes", "on"), ("full_page_writes", None),
    ("fsync", "off"), ("synchronous_commit", "off"),
])
def test_demo_exception_requires_matching_off_and_keeps_other_durability_gates(store, target, field, value):
    values = {t: store.read(f"health/{t}.json") for t in ("selfhost", "horizon")}
    assert not validate_pair(values)
    values[target]["durability"][field] = value
    assert any("requires fsync=on" in error for error in validate_pair(values))


def test_demo_durability_warning_is_retained_in_run_evidence(store):
    run = start(store, {}, "operator")
    assert "full_page_writes=off on both databases" in run["disclosure"]
    assert "Not production-safe" in run["disclosure"]
    saved = store.read(f"runs/{run['id']}/manifest.json")
    assert saved["disclosure"] == run["disclosure"]
    assert all(inv["durability"]["full_page_writes"] == "off" for inv in saved["inventory"].values())


@pytest.mark.parametrize("key,value", [
    ("cores", 16), ("cpu_vendor", "AMD"), ("replicas", 1), ("compute_ha", True),
    ("protocol", None), ("client_code_hash", "other"), ("dataset_rows", 0),
    ("worker_memory_gib", 16), ("scale", 2), ("worker_sku", "other"),
    ("clock_synchronized", False), ("worker_cpu_model", "other"),
    ("observed_at", 0), ("memory_gib", 32), ("worker_cores", 4),
    ("durability", {"fsync": "off"}), ("schema_hash", "altered"),
    ("network_private", False), ("network", {"publicAccess": "Enabled"}),
    ("network", {"publicAccess": "Disabled", "azureServicesAllowed": True}),
    ("network", {"publicAccess": "Enabled", "azureServicesAllowed": False}),
    ("observed_at", None), ("memory_gib", None), ("schema_source_hash", "old"),
])
def test_safety_gates(store, key, value):
    values = {t: store.read(f"health/{t}.json") for t in ("selfhost", "horizon")}
    values["horizon"][key] = value
    assert validate_pair(values)


def test_atomic_single_pair_and_restart_ownership(store):
    def attempt(_):
        try:
            return start(store, {}, "operator")["id"]
        except Busy:
            return None
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sum(r is not None for r in results) == 1
    # Another controller instance sees Blob-owned state, not process memory.
    with pytest.raises(Busy):
        start(store, {}, "another")
    active = store.read("active.json")
    assert active["id"] != active["warmup_id"]


def test_cancel_does_not_release_ownership_early(store):
    run = start(store, {}, "operator")
    cancel(store, run["id"], "operator")
    with pytest.raises(Busy):
        start(store, {}, "operator")
    for target in ("selfhost", "horizon"):
        store.write(state_name(run["id"], target), {"phase": "cancelled"})
    assert reconcile(store)["phase"] == "cancelled"
    second = start(store, {}, "operator")
    assert second["id"] != run["id"]
    with pytest.raises(ValueError):
        cancel(store, run["id"], "operator")


def test_barriers_and_partial_failure_never_success(store):
    m = start(store, {}, "operator")
    path = state_name(m["id"], "selfhost")
    store.write(path, {"phase": "ready", "inventory": store.read("health/selfhost.json")})
    assert reconcile(store)["phase"] == "preparing"
    store.write(state_name(m["id"], "horizon"), {
        "phase": "ready", "inventory": store.read("health/horizon.json")
    })
    warm = reconcile(store)
    assert warm["phase"] == "warming"
    assert warm["warmup_at"] > time.time()
    store.write(path, {"phase": "failed", "error": "verification mismatch"})
    failed = reconcile(store)
    assert failed["cancel"]
    assert failed["phase"] != "completed"
    with pytest.raises(Busy):
        start(store, {}, "operator")


def test_completed_pair_requires_start_evidence_and_skew(store):
    m = start(store, {}, "operator")
    for t, stamp in (("selfhost", 100), ("horizon", 104)):
        store.write(state_name(m["id"], t), {"phase": "completed", "actual_start": stamp})
    assert reconcile(store)["phase"] == "failed"


def test_stale_is_not_success(store):
    m = start(store, {}, "operator")
    store.write(state_name(m["id"], "selfhost"), {"phase": "running", "heartbeat": 1})
    state = snapshot(store, m)
    assert state["targets"]["selfhost"]["stale"]
    assert reconcile(store)["phase"] != "completed"


def test_configuration_bounds():
    assert checked_config({}) == {"clients": 64, "threads": 64, "warmup": 30, "duration": 300}
    assert checked_config({"clients": 4, "threads": 4})["threads"] == 4
    assert checked_config({"warmup": 0})["warmup"] == 0
    for config in ({"warmup": -1}, {"warmup": False}, {"warmup": 601},
                   {"duration": 0}, {"clients": True}, {"threads": 65}, {"unknown": 1},
                   {"clients": 3, "threads": 2}, {"clients": 4, "threads": 8}):
        with pytest.raises(ValueError):
            checked_config(config)


def test_lease_guard_fences_after_renew_failure():
    class Lease:
        def release(self):
            pass
    guard = LeaseGuard(Lease())
    guard.lost.set()
    with pytest.raises(RuntimeError):
        guard.check()


def test_lease_guard_deadline_fences_even_when_sdk_renewal_hangs():
    class Lease:
        def release(self):
            pass
    guard = LeaseGuard(Lease())
    stopped = []
    guard.on_lost(lambda: stopped.append("owned I/O stopped"))
    guard.last_renewed = time.monotonic() - 36
    with pytest.raises(RuntimeError):
        guard.check()
    assert stopped == ["owned I/O stopped"]


def test_success_is_archived_and_allows_a_repeat_run(store):
    m = start(store, {}, "op")
    for target in ("selfhost", "horizon"):
        store.write(state_name(m["id"], target), {
            "phase": "completed", "actual_start": time.time(),
            "result": {"verified": True, "event_count": 100, "rollback_count": 0},
        })
    assert reconcile(store)["phase"] == "completed"
    assert store.read(f"runs/{m['id']}/manifest.json")["phase"] == "completed"
    assert start(store, {}, "op")["id"] != m["id"]


def test_warmup_minor_change_blocks_measurement_barrier(store):
    m = start(store, {}, "op")
    for target in ("selfhost", "horizon"):
        store.write(state_name(m["id"], target), {
            "phase": "ready", "inventory": store.read(f"health/{target}.json"),
        })
    assert reconcile(store)["phase"] == "warming"
    for target in ("selfhost", "horizon"):
        inv = store.read(f"health/{target}.json")
        if target == "horizon":
            inv["server_version_num"] = 170007
        store.write(state_name(m["id"], target), {"phase": "warmed", "inventory": inv})
    state = reconcile(store)
    assert state["cancel"]
    assert "measure_at" not in state
