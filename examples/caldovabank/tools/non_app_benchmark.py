"""Independent paired pgbench CLI. Shares safety helpers, never calls the app run path."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import time
import uuid
import zlib

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.storage.blob import BlobLeaseClient, BlobServiceClient

from app.environment import ENVIRONMENTS, current
from tools import japan

ROOT = japan.ROOT
TARGETS = ("selfhost", "horizon")


def read(container, name):
    try:
        return json.loads(container.get_blob_client(name).download_blob().readall())
    except ResourceNotFoundError:
        return None


def write(container, name, value):
    container.get_blob_client(name).upload_blob(json.dumps(value, allow_nan=False), overwrite=True)


def invoke(scope, target, request):
    encoded = base64.b64encode(json.dumps({**request, "target": target}).encode()).decode()
    source = (ROOT / "tools/non_app_worker.py").read_text()
    script = ("set -eu\ncd /opt/caldovabank\n/opt/caldovabank/venv/bin/python - <<'DIRECT_TEST'\n"
              + source + "\nimport base64\n"
              + f"request=json.loads(base64.b64decode('{encoded}'))\n"
              + "try:\n    result=main(request)\n"
              + "except Exception as exc:\n"
              + "    result={'phase':'failed','error':type(exc).__name__,"
              + "'detail':str(exc) if type(exc) in (RuntimeError,ValueError,TimeoutError) "
              + "else 'External worker check failed; inspect named VM operation'}\n"
              + "import zlib\n"
              + "if request['operation']=='run': result={'phase':result['phase']}\n"
              + "payload=base64.b64encode(zlib.compress(json.dumps(result,allow_nan=False).encode(),9)).decode()\n"
              + "if len(payload)>3500: raise RuntimeError('Direct evidence exceeds Run Command transport limit')\n"
              + "print('NON_APP_ZJSON='+payload)\nDIRECT_TEST\n")
    path = ROOT / "dist" / f"non-app-{scope.region}-{target}-{request['id']}.local.sh"
    try:
        path.write_text(script, newline="\n")
        result = japan.cli(["vm", "run-command", "invoke", "--subscription", scope.subscription,
                            "-g", scope.resource_group, "-n", "caldova-" + target,
                            "--command-id", "RunShellScript", "--scripts", "@" + str(path),
                            "-o", "json"])
        for entry in result["value"]:
            for line in entry.get("message", "").splitlines():
                if line.startswith("NON_APP_ZJSON="):
                    return json.loads(zlib.decompress(base64.b64decode(
                        line.removeprefix("NON_APP_ZJSON="))))
        raise RuntimeError(f"{target}: missing direct worker completion evidence")
    finally:
        path.unlink(missing_ok=True)


def validate_checks(values):
    from app.protocol import validate_pair
    for target, value in values.items():
        if value.get("phase") not in ("checked", "completed"):
            raise RuntimeError(f"{target}: {value.get('detail', value.get('error', 'check failed'))}")
        if (value["inventory"].get("server_version_num") != 170011
                or value["inventory"].get("scale") != current().scale):
            raise RuntimeError(f"Direct test requires PostgreSQL17.11 and initialized scale{current().scale}")
    errors = validate_pair({target: value["inventory"] for target, value in values.items()})
    if errors:
        raise RuntimeError("Direct benchmark blocked: " + "; ".join(errors))


def ensure_idle(container):
    active, maintenance = read(container, "active.json"), read(container, "maintenance.json")
    if (active and active.get("phase") not in ("completed", "failed", "cancelled")
            or maintenance and not maintenance.get("done")):
        raise RuntimeError("Run or maintenance pending; direct benchmark blocked")


def paired(scope, request):
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {target: pool.submit(invoke, scope, target, request) for target in TARGETS}
        return {target: future.result() for target, future in futures.items()}


def run(scope, request, container, operator):
    prefix = f"direct-tests/{request['id']}/"
    leases, launched = [], False
    safe_to_release = False
    owner = {"environment": scope.region, "id": request["id"], "leases": {}}
    try:
        for name in ("maintenance.json", "active.json"):
            blob = container.get_blob_client(name)
            try:
                blob.upload_blob("{}", overwrite=False)
            except ResourceExistsError:
                pass
            lease = BlobLeaseClient(blob)
            lease.acquire(lease_duration=-1)
            leases.append((name, lease))
        owner["leases"] = {name: lease.id for name, lease in leases}
        (ROOT / ".azure" / f"non-app-exclusions-{request['id']}.local.json").write_text(
            json.dumps(owner, indent=2))
        ensure_idle(container)
        container.get_blob_client(prefix + "request.json").upload_blob(
            json.dumps({**request, "operator": operator, "scope": scope.resource_prefix}),
            overwrite=False)
        control = {"id": request["id"], "environment": scope.region,
                   "cancel": False, "heartbeat": time.time()}
        write(container, prefix + "control.json", control)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {target: pool.submit(invoke, scope, target, request) for target in TARGETS}
            launched = True
            deadline = time.monotonic() + request["duration"] + 600
            next_health_check = time.monotonic()
            ha_samples = []
            while not all(future.done() for future in futures.values()):
                latest = read(container, prefix + "control.json")
                control["cancel"] = control["cancel"] or latest.get("cancel", False)
                if time.monotonic() >= deadline or any(
                    read(container, prefix + target + "-result.json")
                    for target in TARGETS if not read(container, prefix + target + "-ready.json")
                ):
                    control["cancel"] = True
                if not control.get("start_at") and all(
                    read(container, prefix + target + "-ready.json") for target in TARGETS
                ):
                    checks = {target: {"phase": "checked", **read(
                        container, prefix + target + "-ready.json")} for target in TARGETS}
                    try:
                        validate_checks(checks)
                    except RuntimeError as exc:
                        control["cancel"] = True
                        control["failure"] = str(exc)
                    if not control["cancel"]:
                        control["start_at"] = time.time() + 10
                if control.get("start_at") and time.monotonic() >= next_health_check:
                    from app.protocol import validate_pair
                    health = {target: read(container, f"health/{target}.json") or {}
                              for target in TARGETS}
                    errors = validate_pair(health)
                    ha_samples.append({"at": time.time(), "errors": errors})
                    if errors:
                        control.update(cancel=True, failure="In-run readiness/HA evidence failed")
                    next_health_check = time.monotonic() + 15
                control["heartbeat"] = time.time()
                write(container, prefix + "control.json", control)
                time.sleep(2)
            # Require persisted terminal evidence even if a Run Command transport fails.
            results = {target: read(container, prefix + target + "-result.json") for target in TARGETS}
            safe_to_release = all(value and value.get("terminal") is True
                                  and value.get("native_exited") is True for value in results.values())
            if not safe_to_release:
                raise RuntimeError("Missing terminal proof; original infinite exclusions retained")
            for future in futures.values():
                future.result()
        valid = all(value.get("verified") is True for value in results.values())
        skew = abs(results["selfhost"].get("launch_at", 0) - results["horizon"].get("launch_at", 0))
        if valid:
            validate_checks({target: {"phase": "completed", **value["post"]}
                             for target, value in results.items()})
        valid = valid and skew <= 2 and not control["cancel"]
        report = {"id": request["id"], "environment": scope.region, "verified": valid,
                  "launch_skew_seconds": skew, "targets": results,
                  "ha_samples": ha_samples, "failure": control.get("failure")}
        write(container, prefix + "result.json", report)
        (ROOT / "dist" / f"non-app-{request['id']}.local.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2), flush=True)
        if not valid:
            raise RuntimeError("Direct paired benchmark invalid; raw and partial evidence retained")
    finally:
        if not launched or safe_to_release:
            for _, lease in reversed(leases):
                lease.release()
            if any(container.get_blob_client(name).get_blob_properties().lease.status != "unlocked"
                   for name, _ in leases):
                raise RuntimeError("Original exclusion release could not be verified")
            if leases:
                owner["released"] = True
                (ROOT / ".azure" / f"non-app-exclusions-{request['id']}.local.json").write_text(
                    json.dumps(owner, indent=2))
                print("Original exclusions released and read back unlocked.", flush=True)
        else:
            print("Original infinite exclusions retained. Inspect owned native processes/results; "
                  "never break these leases or replay the test blindly.", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("check", "run", "cancel"))
    parser.add_argument("--environment", required=True, choices=tuple(ENVIRONMENTS))
    parser.add_argument("--clients", type=int, default=64)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--duration", type=int, default=300)
    parser.add_argument("--progress", type=int, default=15,
                        help="Native progress reporting interval in seconds (default: 15)")
    parser.add_argument("--run-id")
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--confirmation")
    args = parser.parse_args()
    scope = ENVIRONMENTS[args.environment]
    if args.operation != "check" and (
            not args.approve or args.confirmation != scope.resource_group + "/caldova_bank"):
        raise ValueError("Exact regional confirmation and explicit per-run approval required")
    if args.operation in ("run", "cancel") and not args.run_id:
        raise ValueError("Supply the exact new/owned --run-id")
    run_id = str(uuid.UUID(args.run_id)) if args.run_id else str(uuid.uuid4())
    os.environ.update(BANK_ENVIRONMENT=scope.region, COMPARISON_TOPOLOGY="multi-zone-ha")
    from tools.non_app_worker import command
    command("pgbench", args.clients, args.threads, args.duration, args.progress)
    request = {"operation": args.operation, "environment": scope.region, "id": run_id,
               "clients": args.clients, "threads": args.threads, "duration": args.duration,
               "progress": args.progress,
               "approved": args.approve, "confirmation": args.confirmation}
    japan.operator({"tenantId": "72f988bf-86f1-41af-91ab-2d7cd011db47"}, scope)
    with AzureCliCredential(tenant_id="72f988bf-86f1-41af-91ab-2d7cd011db47") as credential:
        with BlobServiceClient(scope.blob_url, credential=credential) as service:
            container = service.get_container_client("control")
            if args.operation == "cancel":
                name = f"direct-tests/{run_id}/control.json"
                value = read(container, name)
                if not value or value.get("environment") != scope.region or value.get("id") != run_id:
                    raise RuntimeError("Exact owned regional direct test not found")
                value["cancel"] = True
                write(container, name, value)
                print("Cancellation requested; inspect both terminal results before claiming stopped.")
                return
            ensure_idle(container)
            if args.operation == "check":
                checks = paired(scope, request)
                validate_checks(checks)
                print(json.dumps(checks, indent=2))
                return
            if container.get_blob_client(f"direct-tests/{run_id}/request.json").exists():
                raise RuntimeError("Direct test ID already exists; never replay")
            checks = paired(scope, {**request, "operation": "check"})
            validate_checks(checks)
            run(scope, request, container, japan.OPERATOR)


if __name__ == "__main__":
    main()
