"""Activate the approved fresh Korea HA deployment without the dashboard or data load."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import time
import uuid

from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from azure.storage.blob import BlobLeaseClient, BlobServiceClient

from app.ha import validate_empty_data
from tools import ha_activate, japan, japan_foundation, korea_foundation, korea_ha, korea_runtime
from tools.non_app_benchmark import ensure_idle, read, write

ROOT, SCOPE = korea_ha.ROOT, korea_ha.SCOPE
DEPLOYMENT = "caldova-krc-ha-access"
PARAMETERS = ROOT / "dist/korea-v6-ha-access.parameters.local.json"
PROOF = ROOT / ".azure/korea-v6-ha-activation-validation.json"
OWNER = ROOT / ".azure/korea-v6-ha-activation-leases.local.json"
STEM = "korea-v6"


def select_environment(environment):
    global SCOPE, STEM, DEPLOYMENT, PARAMETERS, PROOF, OWNER
    korea_ha.select_environment(environment)
    SCOPE, STEM = korea_ha.SCOPE, korea_ha.STEM
    code = "krc" if environment == "koreacentral" else "jpe"
    DEPLOYMENT = f"caldova-{code}-ha-access"
    PARAMETERS = ROOT / f"dist/{STEM}-ha-access.parameters.local.json"
    PROOF = ROOT / f".azure/{STEM}-ha-activation-validation.json"
    OWNER = ROOT / f".azure/{STEM}-ha-activation-leases.local.json"


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in (
        "dist/build.json", "infra/ha-access.bicep", "tools/korea_ha_activate.py",
        "tools/ha_activate.py", "app/ha.py", "app/ha_bootstrap.py",
        str(PARAMETERS.relative_to(ROOT)).replace("\\", "/"))}


def arguments():
    return ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra/ha-access.bicep"),
            "--parameters", "@" + str(PARAMETERS)]


def check_access_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Missing Korea HA access preview")
    identities = {(SCOPE.resource_prefix +
                   "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/caldova-ha-" + node).lower()
                  for node in ("standby", "quorum")}
    scopes = {
        (SCOPE.resource_prefix + "/providers/Microsoft.KeyVault/vaults/" +
         SCOPE.vault_name + "/secrets/ha-" + node).lower(): 1 for node in ("standby", "quorum")
    }
    storage = SCOPE.resource_prefix + "/providers/Microsoft.Storage/storageAccounts/" + SCOPE.storage_name
    scopes.update({(storage + "/blobServices/default/containers/packages").lower(): 2,
                   (storage + "/blobServices/default/containers/control").lower(): 1,
                   SCOPE.resource_prefix.lower(): 1})
    seen = set()
    for change in changes:
        resource = change.get("resourceId", "").lower()
        SCOPE.check_resource(resource)
        if change.get("changeType") in ("NoChange", "Ignore"):
            continue
        if change.get("changeType") != "Create" or resource in seen:
            raise RuntimeError("HA access must be new scoped identities/grants only")
        seen.add(resource)
        if resource in identities:
            identities.remove(resource)
        else:
            scope, separator, name = resource.rpartition("/providers/microsoft.authorization/roleassignments/")
            if not separator or not name or scopes.get(scope, 0) <= 0:
                raise RuntimeError("HA access preview includes an unapproved role scope")
            scopes[scope] -= 1
    if identities or any(scopes.values()):
        raise RuntimeError("HA access preview is missing identities/grants")


def require_fresh():
    if OWNER.exists():
        raise RuntimeError("Prior Korea HA activation ownership exists; inspect instead of replaying")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if any(item["name"] == DEPLOYMENT for item in deployments):
        raise RuntimeError("Korea HA access already attempted; inspect instead of replaying")
    korea_ha.verify_resources()
    korea_runtime.verify_route()


def original_owner():
    owner = json.loads(OWNER.read_text())
    if (owner.get("scope") != SCOPE.resource_prefix or owner.get("released")
            or set(owner.get("leases", {})) != {"maintenance.json", "active.json"}):
        raise RuntimeError("Pre-quorum recovery requires both original owned Korea activation leases")
    for identifier in owner["leases"].values():
        uuid.UUID(identifier)
    return owner


def existing_access():
    result = japan.cli(["deployment", "group", "show", "--subscription", SCOPE.subscription,
                        "-g", SCOPE.resource_group, "-n", DEPLOYMENT, "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Pre-quorum recovery requires successful original access deployment")


def verify_access(changes):
    check_access_changes(changes)
    principals = {}
    for node in ("standby", "quorum"):
        identity = japan.cli(["identity", "show", "--subscription", SCOPE.subscription,
                              "-g", SCOPE.resource_group, "-n", "caldova-ha-" + node, "-o", "json"])
        principals[node] = identity["principalId"].lower()
    storage = SCOPE.resource_prefix + "/providers/Microsoft.Storage/storageAccounts/" + SCOPE.storage_name
    expected = {
        ((SCOPE.resource_prefix + "/providers/Microsoft.KeyVault/vaults/" + SCOPE.vault_name +
          "/secrets/ha-" + node).lower(), principals[node], "4633458b-17de-408a-b874-0445c86b69e6")
        for node in principals
    }
    expected.update({((storage + "/blobServices/default/containers/packages").lower(), principal,
                      "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1") for principal in principals.values()})
    expected.update({
        ((storage + "/blobServices/default/containers/control").lower(), principals["standby"],
         "ba92f5b4-2d11-453d-a403-e96b0029c9fe"),
        (SCOPE.resource_prefix.lower(), principals["standby"], "acdd72a7-3385-48ef-bd42-f606fba81ae7"),
    })
    observed = set()
    for change in changes:
        resource = change["resourceId"]
        if change.get("changeType") != "Create" or "/roleAssignments/" not in resource:
            continue
        value = japan.cli(["rest", "--method", "get", "--url",
                          "https://management.azure.com" + resource + "?api-version=2022-04-01",
                          "-o", "json"])["properties"]
        observed.add((value["scope"].lower(), value["principalId"].lower(),
                      value["roleDefinitionId"].rsplit("/", 1)[-1].lower()))
    if observed != expected:
        raise RuntimeError("Live Korea HA identities/grants differ from the approved scoped contract")


def validate(resume_before_quorum=False):
    metadata = japan_foundation.verify_build()
    if "tools/korea_ha_activate.py" not in metadata["sourceFiles"]:
        raise RuntimeError("Rebuild with the fresh Korea HA activation controller")
    if resume_before_quorum:
        original_owner()
        existing_access()
        original = json.loads(PROOF.read_text())
        if original["fingerprints"]["infra/ha-access.bicep"] != japan_foundation.digest(ROOT / "infra/ha-access.bicep"):
            raise RuntimeError("Original HA access template changed during recovery")
        verify_access(original["changes"])
        korea_ha.verify_resources()
        korea_runtime.verify_route()
    else:
        require_fresh()
    PARAMETERS.write_text(json.dumps({
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {key: {"value": value} for key, value in {
            "location": SCOPE.region, "vaultName": SCOPE.vault_name,
            "storageName": SCOPE.storage_name,
        }.items()},
    }, indent=2))
    if resume_before_quorum:
        preview = {"changes": original["changes"]}
    else:
        japan.cli(["deployment", "group", "validate", *arguments(), "-o", "json"])
        preview = japan.cli(["deployment", "group", "what-if", *arguments(),
                             "--no-pretty-print", "-o", "json"])
        check_access_changes(preview.get("changes"))
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "resume_before_quorum": resume_before_quorum,
                                "fingerprints": fingerprints(),
                                "changes": preview["changes"]}, indent=2))
    print(f"{SCOPE.region} HA access and activation release validated; no database mutation.", flush=True)


def remote(node, client, stage, package, install=False):
    return ha_activate.remote(node, client, stage, package, install=install,
                              scope=SCOPE, baseline_mode="fresh-empty")


def snapshot(output):
    value = json.loads(next(line.split(":", 1)[1] for line in output.splitlines()
                           if line.startswith("CALDOVA_HA_COUNTS:")))
    validate_empty_data(value)
    return value


def probe_worker(target, package):
    script = """set -eu
cd /opt/caldovabank
/opt/caldovabank/venv/bin/python - <<'HA_WORKER_PROBE'
import json,os,time
from pathlib import Path
config=json.loads(Path('/etc/caldovabank/config.json').read_text())
if (config.get('BANK_ENVIRONMENT')!='__ENVIRONMENT__' or config.get('TARGET')!='__TARGET__'
    or config.get('COMPARISON_TOPOLOGY')!='multi-zone-ha'
    or config.get('PACKAGE_SHA256')!='__PACKAGE__'):
    raise RuntimeError('HA worker deployment/scope mismatch')
os.environ.update({key:str(value) for key,value in config.items()})
from app import database,pgbench
from app.store import Store
store=Store()
if config['TARGET']=='horizon':
    os.environ['DB_HOST']=store.read('bootstrap/network.json')['host']
with database.connect(store.credential) as connection:
    connection.execute('SET TRANSACTION READ ONLY')
    connection.execute("SET LOCAL statement_timeout='15s'")
    version,recovery=connection.execute("SELECT current_setting('server_version_num')::int,pg_is_in_recovery()").fetchone()
    populations={name:connection.execute('SELECT count(*) FROM '+name).fetchone()[0]
        for name in ('pgbench_accounts','pgbench_branches','pgbench_tellers','pgbench_history','benchmark_profile')}
    if version!=170011 or recovery or not connection.pgconn.ssl_in_use or any(populations.values()):
        raise RuntimeError('HA worker fresh database/TLS writer verification failed')
    proof={'target':config['TARGET'],'host':connection.info.host,'server_version_num':version,
        'writer':not recovery,'tls_verified':True,'sslmode':'verify-full',
        'populations':populations,'observed_at':time.time(),**pgbench.inspect_binary(version)}
store.write('ha/worker-'+config['TARGET']+'.json',proof)
print('CALDOVA_KOREA_HA_WORKER_VERIFIED')
HA_WORKER_PROBE
""".replace("__TARGET__", target).replace("__PACKAGE__", package).replace("__ENVIRONMENT__", SCOPE.region)
    path = ROOT / "dist" / f"{STEM}-ha-probe-{target}.local.sh"
    try:
        path.write_text(script, newline="\n")
        result = japan.cli(["vm", "run-command", "invoke", "--subscription", SCOPE.subscription,
                            "-g", SCOPE.resource_group, "-n", "caldova-" + target,
                            "--command-id", "RunShellScript", "--scripts", "@" + str(path), "-o", "json"])
        if "CALDOVA_KOREA_HA_WORKER_VERIFIED" not in "\n".join(
                item.get("message", "") for item in result["value"]):
            raise RuntimeError(f"{target}: fresh HA worker SQL/TLS proof failed; inspect VM logs")
    finally:
        path.unlink(missing_ok=True)


def activate(resume_before_quorum=False):
    metadata = japan_foundation.verify_build()
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix
            or proof.get("fingerprints") != fingerprints()
            or proof.get("resume_before_quorum", False) != resume_before_quorum
            or not 0 <= time.time() - proof.get("at", 0) <= 86400):
        raise RuntimeError("Korea HA activation validation is stale")
    if not resume_before_quorum:
        check_access_changes(proof.get("changes"))
    if "Status: Validated" not in (ROOT / ".azure/deployment-plan.md").read_text():
        raise RuntimeError("Complete azure-validate before Korea HA activation")
    if resume_before_quorum:
        owner = original_owner()
        existing_access()
        verify_access(proof["changes"])
    else:
        require_fresh()
        owner = {"scope": SCOPE.resource_prefix, "leases": {}, "started_at": time.time()}
    leases, uncertain, started, completed = [], False, False, False
    with AzureCliCredential(tenant_id=korea_foundation.CONFIG["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            control = service.get_container_client("control")
            try:
                for name in ("maintenance.json", "active.json"):
                    identifier = owner["leases"][name] if resume_before_quorum else str(uuid.uuid4())
                    if not resume_before_quorum:
                        owner["leases"][name] = identifier
                        OWNER.write_text(json.dumps(owner, indent=2))
                    lease = BlobLeaseClient(control.get_blob_client(name), lease_id=identifier)
                    uncertain = True
                    if resume_before_quorum:
                        lease.renew()
                    else:
                        lease.acquire(lease_duration=-1)
                    uncertain = False
                    leases.append((name, lease))
                ensure_idle(control)
                previous = read(control, "ha/activation.json")
                if (not resume_before_quorum and previous is not None
                        or (read(control, "maintenance.json") or {}).get("success") is not True):
                    raise RuntimeError("Fresh successful bootstrap and no prior HA activation required")
                if resume_before_quorum and (
                        not previous or previous.get("phase") != "activating"
                        or previous.get("scope") != SCOPE.resource_prefix
                        or previous.get("benchmark_authorized") is not False
                        or read(control, "ha/pre-activation-data.json") is not None):
                    raise RuntimeError("Recovery is restricted to the original pre-quorum failure")
                started = True
                if not resume_before_quorum:
                    write(control, "ha/activation.json", {
                        "phase": "activating", "started_at": owner["started_at"],
                        "scope": SCOPE.resource_prefix, "benchmark_authorized": False})
                    with SecretClient(SCOPE.vault_url, credential) as vault:
                        ha_activate.create_bundles(vault)
                    result = japan.cli(["deployment", "group", "create", *arguments(),
                                        "-n", DEPLOYMENT, "-o", "json"])
                    if result["properties"]["provisioningState"] != "Succeeded":
                        raise RuntimeError("HA access deployment failed; inspect, never replay")
                    verify_access(proof["changes"])
                clients = {}
                for node, name in (("primary", "caldova-database"),
                                   ("standby", "caldova-ha-standby"), ("quorum", "caldova-ha-quorum")):
                    identity = japan.cli(["identity", "show", "--subscription", SCOPE.subscription,
                                          "-g", SCOPE.resource_group, "-n", name, "-o", "json"])
                    clients[node] = identity["clientId"]
                    if node != "primary" and not resume_before_quorum:
                        ha_activate.attach_identity(credential, node, identity["id"], scope=SCOPE)
                package = metadata["workers.zip"]
                blob = service.get_blob_client("packages", package + ".zip")
                if not blob.exists():
                    with (ROOT / "dist/workers.zip").open("rb") as archive:
                        blob.upload_blob(archive, overwrite=False)
                with ThreadPoolExecutor(max_workers=3) as pool:
                    tasks = [pool.submit(remote, node, clients[node], "preflight", package, True)
                             for node in clients]
                    for task in tasks:
                        task.result()
                with ThreadPoolExecutor(max_workers=3) as pool:
                    tasks = [pool.submit(remote, node, clients[node], "prepare", package)
                             for node in clients]
                    for task in tasks:
                        task.result()
                remote("primary", clients["primary"], "quorum", package)
                baseline = snapshot(remote("primary", clients["primary"], "counts", package))
                write(control, "ha/pre-activation-data.json", baseline)
                remote("primary", clients["primary"], "postgres", package)
                remote("standby", clients["standby"], "postgres", package)
                remote("primary", clients["primary"], "wait", package)
                remote("primary", clients["primary"], "restart", package)
                remote("primary", clients["primary"], "wait", package)
                counts = {node: snapshot(remote(node, clients[node], "counts", package))
                          for node in ("primary", "standby")}
                if any(value != baseline for value in counts.values()):
                    raise RuntimeError("HA activation changed fresh data or physical system identifier")
                write(control, "ha/preserved-data.json", counts)
                remote("primary", clients["primary"], "verify", package)
                ha_activate.arm(credential, SCOPE.resource_prefix +
                                "/providers/Microsoft.Network/privateDnsZones/caldova.internal/A/database",
                                "2020-06-01", "PUT",
                                {"properties": {"ttl": 30, "aRecords": [{"ipv4Address": "10.42.1.10"}]}})
                with ThreadPoolExecutor(max_workers=3) as pool:
                    tasks = []
                    for node in ("database", "selfhost", "horizon"):
                        deployment = japan.cli(["deployment", "group", "show", "--subscription",
                                                SCOPE.subscription, "-g", SCOPE.resource_group,
                                                "-n", "caldova-vm-" + node, "-o", "json"])
                        config = deployment["properties"]["parameters"]["config"]["value"]
                        tasks.append(pool.submit(ha_activate.refresh_agent, node, config, package,
                                                 scope=SCOPE))
                    for task in tasks:
                        task.result()
                ha_activate.configure_reporter(clients["standby"], package, scope=SCOPE)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    tasks = [pool.submit(probe_worker, target, package)
                             for target in ("selfhost", "horizon")]
                    for task in tasks:
                        task.result()
                deadline = time.monotonic() + 300
                while True:
                    hardware = read(control, "health/database.json") or {}
                    ha = hardware.get("ha", {})
                    peers = [read(control, f"health/ha-{node}.json") or {}
                             for node in ("primary", "standby")]
                    if (0 <= time.time() - hardware.get("observed_at", 0) < 120
                            and hardware.get("compute_ha") is True and ha.get("healthy") is True
                            and ha.get("strict_synchronous") is True
                            and ha.get("healthy_quorum_voters") == 3
                            and all(0 <= time.time() - peer.get("observed_at", 0) < 120 for peer in peers)):
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Fresh actual HA hardware/replication reporter evidence missing")
                    time.sleep(10)
                korea_runtime.verify_route()
                write(control, "ha/activation.json", {
                    "phase": "completed", "completed_at": time.time(), "scope": SCOPE.resource_prefix,
                    "hardware": hardware, "data_verified": True, "data_seeded": False,
                    "benchmark_started": False, "dashboard_published": False})
                completed = True
            finally:
                if completed or (not started and not uncertain and not resume_before_quorum):
                    for name, lease in leases:
                        lease.release()
                        if control.get_blob_client(name).get_blob_properties().lease.status != "unlocked":
                            raise RuntimeError("Original HA activation exclusion release not verified")
                    owner["released"] = True
                    OWNER.write_text(json.dumps(owner, indent=2))
                else:
                    print("HA activation incomplete: original owned exclusions retained; inspect before recovery.",
                          flush=True)
    print(f"{SCOPE.region} PostgreSQL HA and worker TLS verified. Phase4 complete; no data load or benchmark.",
          flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "activate"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--environment", choices=("koreacentral", "japaneast"),
                        default="koreacentral")
    parser.add_argument("--resume-before-quorum", action="store_true",
                        help="Only for inspected pre-quorum failure with original leases and no HA config")
    args = parser.parse_args()
    select_environment(args.environment)
    if args.resume_before_quorum and args.environment != "koreacentral":
        raise ValueError("Historical pre-quorum recovery remains restricted to Korea")
    if args.phase == "activate" and not args.approve:
        raise ValueError("Existing explicit HA setup approval is required")
    japan.operator(korea_foundation.CONFIG, SCOPE)
    {"validate": validate, "activate": activate}[args.phase](args.resume_before_quorum)


if __name__ == "__main__":
    main()
