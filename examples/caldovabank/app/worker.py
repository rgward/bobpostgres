"""Private MI-polling worker. Blob leases own every run and maintenance command."""
import json
import os
import threading
import time
import uuid
from contextlib import nullcontext

from app import database
from app.pgbench import run as banking_run
from app.metrics import verified
from app.protocol import DISCLOSURE, TARGETS, TERMINAL, reconcile, state_name, validate_pair
from app.store import Busy, Store


class RunControl:
    """Observe cancellation independently of SQL and native progress output."""
    def __init__(self, worker, run_id, guard, ownership=None):
        self.worker, self.run_id, self.guard = worker, run_id, guard
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.ownership = ownership

    def __enter__(self):
        def watch():
            while not self.finished.is_set():
                try:
                    self.guard.check()
                    if self.ownership:
                        self.ownership.check()
                    if self.worker.is_cancelled(self.run_id):
                        self.stop.set()
                        return
                except Exception as exc:
                    self.error = exc
                    self.stop.set()
                    return
                self.finished.wait(.5)
        self.thread = threading.Thread(target=watch, daemon=True)
        self.thread.start()
        return self

    def check(self):
        self.guard.check()
        if self.ownership:
            self.ownership.check()
        if self.error:
            raise RuntimeError("Run cancellation monitor failed; result is invalid") from self.error
        if self.stop.is_set() or self.worker.is_cancelled(self.run_id):
            self.stop.set()
            raise database.RunCancelled()

    def __exit__(self, *exc):
        self.finished.set()
        self.thread.join()


class Worker:
    def __init__(self, store, target):
        if target not in TARGETS:
            raise ValueError("Unknown worker target")
        self.store, self.target = store, target
        self.credential = store.credential
        if target == "horizon":
            os.environ["DB_HOST"] = store.read("bootstrap/network.json")["host"]
    def inventory(self, control=None):
        if os.environ.get("BANK_ENVIRONMENT") == "orcas-pmteam":
            from app.orcas import inventory
            return inventory(self.store, self.target, control)
        return database.inventory(self.credential, self.hardware(), control)

    def hardware(self):
        from app.discovery import hardware
        return hardware(self.store, self.target)

    def health(self):
        try:
            inv = self.inventory()
            self.store.write(f"health/{self.target}.json", inv)
            return inv
        except Exception as exc:
            # Never expose DB connection errors, passwords, tokens or SQL to clients.
            self.store.write(f"health/{self.target}.json", {
                "observed_at": time.time(), "error": type(exc).__name__,
                "detail": "Inventory unavailable; inspect private agent journal",
            })
            return {}

    def is_cancelled(self, run_id):
        active = self.store.read("active.json", {})
        return active.get("id") != run_id or active.get("cancel", False)

    def reconcile(self):
        try:
            return reconcile(self.store)
        except Busy:
            return None

    def wait_until(self, when, run_id, guard, state, path):
        while time.time() < when:
            guard.check()
            if self.is_cancelled(run_id):
                return False
            state["heartbeat"] = time.time()
            guard.write(self.store, path, state)
            time.sleep(min(2, max(0, when - time.time())))
        return not self.is_cancelled(run_id)

    def execute(self, manifest, run_uuid, duration, guard, state, path, control=None):
        run_uuid = str(uuid.UUID(run_uuid))
        warmup = run_uuid != manifest["id"]
        scale = state["inventory"]["scale"]
        stop = control.stop if control else threading.Event()
        guard.on_lost(stop.set)
        started = time.time()
        if not warmup:
            state["actual_start"] = started
        state.update(live_event_count=None, progress_errors=0, samples=[], current={})
        cancelled = False

        def publish(sample):
            nonlocal cancelled
            guard.check()
            self.reconcile()
            if self.is_cancelled(manifest["id"]):
                cancelled = True
                stop.set()
            state.update(heartbeat=time.time(), current=sample)
            if not warmup and sample.get("first_transaction_at"):
                state["actual_start"] = sample["first_transaction_at"]
            state["samples"].append(sample)
            state["samples"] = state["samples"][-1200:]
            guard.write(self.store, path, state)

        guard.write(self.store, path, state)
        try:
            # Resolve MI->KeyVault and DNS before timed connection acquisition.
            info = database.connection_info(self.credential)
            if control:
                control.check()
            result = banking_run(
                info, run_uuid, scale, manifest["config"]["clients"], manifest["config"]["threads"],
                duration, stop, publish, warmup, manifest["random_seed"],
            )
        finally:
            if control is None:
                stop.set()
        guard.check()
        finished = time.time()
        if not warmup:
            state["actual_finished"] = result.get("first_transaction_at", started)+result["elapsed"]
            state["actual_start"] = result.get("first_transaction_at") or started
        result["disclosure"] = DISCLOSURE
        native_output = result.pop("native_output", None)
        self.store.write(f"runs/{manifest['id']}/{self.target}/{run_uuid}-raw.json", {
            "backend_summary": result,
            "pgbench_output": native_output,
            "actual_start": started, "finished_at": finished,
            "samples": state["samples"], "disclosure": DISCLOSURE,
        })
        if control:
            control.check()
        if cancelled or self.is_cancelled(manifest["id"]):
            return None
        if result.get("native_error"):
            raise RuntimeError(result["native_error"])
        if result["unknown"]:
            raise ValueError("Uncertain COMMIT outcome; no replay and no verified result")
        if result.get("benchmark_elapsed", result["elapsed"]) < duration-.05:
            raise ValueError("Native backend ended before the requested measurement window")
        state.update(phase="verifying", heartbeat=time.time())
        guard.write(self.store, path, state)
        before = state["history_baseline"]
        after = database.history_count(self.credential, control)
        count = after-before
        if count < 0:
            raise ValueError("Stock history shrank during execution; paired result is invalid")
        state["verification"] = {
            "run_id": run_uuid, "reported_transactions": result["transactions"],
            "history_count": count, "unknown": result["unknown"],
            "method": "exclusive-run stock history delta", "history_before": before,
            "history_after": after,
        }
        guard.write(self.store, path, state)
        post = self.inventory(control)
        for field in ("server_version_num", "client_code_hash", "protocol", "scale",
                      "workload_hash", "schema_hash", "dataset_rows", "seed_hash",
                      "pgbench_version", "pgbench_binary_hash", "pgbench_libpq_version",
                      "pgbench_workload_hash", "durability"):
            if post.get(field) != state["inventory"].get(field):
                raise ValueError(f"{field} changed during execution; result is invalid")
        state["post_inventory"] = post
        state["history_baseline"] = after
        return verified(result, count)

    def run(self, manifest):
        if os.environ.get("BANK_ENVIRONMENT") == "orcas-pmteam":
            from app.orcas import exclusion
            ownership = exclusion(self.credential)
        else:
            ownership = nullcontext()
        with ownership as exclusion_guard:
            return self._run(manifest, exclusion_guard)

    def _run(self, manifest, ownership=None):
        path = state_name(manifest["id"], self.target)
        with self.store.locked(path, renew=True) as guard, RunControl(
            self, manifest["id"], guard, ownership
        ) as control:
            previous = self.store.read(path, {})
            if previous.get("phase") in TERMINAL:
                return
            if previous.get("phase"):
                # Never re-execute a possibly committed phase after takeover/restart.
                previous.update(phase="failed", heartbeat=time.time(),
                                error="Worker restarted/lost ownership; phase not replayed")
                guard.write(self.store, path, previous)
                return
            state = {"phase": "preparing", "heartbeat": time.time(), "samples": []}
            guard.write(self.store, path, state)
            try:
                control.check()
                database.prepare_run(self.credential, False, guard, control)
                inv = self.inventory(control)
                state.update(phase="ready", inventory=inv,
                             history_baseline=database.history_count(self.credential, control))
                guard.write(self.store, path, state)
                deadline = time.time() + 3600
                while True:
                    guard.check()
                    self.reconcile()
                    m = self.store.read("active.json")
                    if self.is_cancelled(manifest["id"]):
                        state["phase"] = "cancelled"
                        break
                    if time.time() > deadline:
                        raise TimeoutError("Peer/barrier preparation timed out")
                    if m.get("warmup_at"):
                        # Compare both freshly observed engines, not configured major.
                        peers = {
                            t: self.store.read(state_name(m["id"], t), {}).get("inventory", {})
                            for t in TARGETS
                        }
                        errors = validate_pair(peers)
                        if errors:
                            raise ValueError("; ".join(errors))
                        if not self.wait_until(m["warmup_at"], m["id"], guard, state, path):
                            state["phase"] = "cancelled"
                            break
                        warmup = None
                        if m["config"]["warmup"] > 0:
                            state["phase"] = "warming"
                            warmup = self.execute(m, m["warmup_id"], m["config"]["warmup"],
                                                  guard, state, path, control)
                            if warmup is None:
                                state["phase"] = "cancelled"
                                break
                        state["warmup_skipped"] = m["config"]["warmup"] == 0
                        state.update(phase="warmed", warmup_result=warmup, samples=[],
                                     current=None, live_event_count=None)
                        state["inventory"] = self.inventory(control)
                        guard.write(self.store, path, state)
                        deadline = time.time() + 180
                        while True:
                            self.reconcile()
                            m = self.store.read("active.json")
                            if self.is_cancelled(m["id"]):
                                state["phase"] = "cancelled"
                                break
                            if m.get("measure_at"):
                                if self.wait_until(m["measure_at"], m["id"], guard, state, path):
                                    state["phase"] = "running"
                                    result = self.execute(m, m["id"], m["config"]["duration"],
                                                          guard, state, path, control)
                                    control.check()
                                    state.update(result=result, phase="completed" if result else "cancelled")
                                else:
                                    state["phase"] = "cancelled"
                                break
                            if time.time() > deadline:
                                raise TimeoutError("Peer warmup barrier timed out")
                            state["heartbeat"] = time.time()
                            guard.write(self.store, path, state)
                            time.sleep(2)
                        break
                    state["heartbeat"] = time.time()
                    guard.write(self.store, path, state)
                    time.sleep(2)
            except database.RunCancelled:
                state.update(phase="cancelled", result=None)
            except Exception as exc:
                state.update(phase="failed", error=type(exc).__name__,
                             detail=str(exc) if type(exc) in (ValueError, RuntimeError, TimeoutError)
                             else "Phase failed; preserved raw evidence is not a valid paired result")
            finally:
                state["heartbeat"] = time.time()
                guard.write(self.store, path, state)

    def maintain(self):
        command = self.store.read("maintenance.json", {})
        if not command or command.get("done"):
            return
        path = f"maintenance/{command['id']}/{self.target}.json"
        with self.store.locked(path, renew=True) as guard:
            old = self.store.read(path, {})
            if not old.get("phase"):
                guard.write(self.store, path, {"phase": "working", "at": time.time()})
                try:
                    def publish(line):
                        guard.check()
                        guard.write(self.store, path, {
                            "phase": "working", "at": time.time(), "progress": line[:4096],
                        })
                    evidence = database.maintenance(
                        self.credential, command["operation"], command["rows"], guard, publish,
                    )
                    result = {"phase": "completed", "at": time.time(), "evidence": evidence}
                except Exception as exc:
                    result = {"phase": "failed", "error": type(exc).__name__, "at": time.time(),
                              "detail": str(exc) if type(exc) in (ValueError, RuntimeError, TimeoutError)
                              else "External database/credential/network operation failed"}
                guard.write(self.store, path, result)
            elif old.get("phase") == "working":
                # Seed may have committed; never replay. Operator must inspect/reset explicitly.
                guard.write(self.store, path, {
                    "phase": "failed", "error": "Interrupted maintenance; not replayed",
                    "at": time.time(),
                })
        with self.store.locked("maintenance.json") as lock:
            latest = self.store.read("maintenance.json")
            results = {
                t: self.store.read(f"maintenance/{command['id']}/{t}.json", {})
                for t in TARGETS
            }
            if latest["id"] == command["id"] and all(
                s.get("phase") in TERMINAL for s in results.values()
            ):
                latest.update(done=True, results=results,
                              success=all(s["phase"] == "completed" for s in results.values()))
                lock.write(self.store, "maintenance.json", latest)

    def loop(self):
        while True:
            try:
                self.maintain()
                manifest = self.store.read("active.json", {})
                if manifest and manifest["phase"] not in TERMINAL:
                    self.run(manifest)
                    self.reconcile()
                self.health()
            except Busy:
                pass
            except Exception as exc:
                print(json.dumps({"error": type(exc).__name__, "target": self.target}), flush=True)
            time.sleep(5)


if __name__ == "__main__":
    Worker(Store(), os.environ["TARGET"]).loop()
