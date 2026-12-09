"""Isolated paired dashboard lifecycle. Never invokes database initialization."""
import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
import zipfile

if __name__ == "__main__":
    os.environ["BANK_ENVIRONMENT"] = "orcas-pmteam"
    os.environ["COMPARISON_TOPOLOGY"] = "multi-zone-ha"

from tools import japan, orcas_bare_benchmark as bare
from tools import orcas_bare_postgres as postgres
from tools import orcas_private_link as link, orcas_private_sql as secure

ROOT = japan.ROOT
SUBSCRIPTION = link.SUBSCRIPTION
GROUP = link.GROUP
PREFIX = link.PREFIX
APP_NAME = "caldova-bank-orcas-dashboard"
STORAGE = "cdborcaspmteam"
VAULT = "cdb-orcas-pmteam"
DEPLOYMENT = "dashboard"
TEMPLATE = "infra/korea-orcas-dashboard.bicep"
ACCESS_TEMPLATE = "infra/korea-orcas-dashboard-secret-access.bicep"
APP_TEMPLATE = "infra/korea-orcas-dashboard-app.bicep"
DIRECTORY = "/opt/caldova-orcas-dashboard"
CONFIG = "/etc/caldova-orcas-dashboard"
MI_NAMES = ("caldova-orcas-dashboard-app", "caldova-orcas-dashboard-workers",
            "caldova-orcas-dashboard-horizon", "caldova-orcas-dashboard-monitor")
RUNNERS = {"selfhost": "caldova-orcas-postgres-runner", "horizon": "caldova-bare-pgbench"}
TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"
MARKER = "CALDOVA_ORCAS_DASHBOARD="


def resource(kind, name):
    return PREFIX + "/providers/" + kind + "/" + name


def identity(index):
    return resource("Microsoft.ManagedIdentity/userAssignedIdentities", MI_NAMES[index])


def path(stage):
    return ROOT / ".azure" / ("orcas-dashboard-" + stage + ".local.json")


def save(stage, value, exclusive=False):
    with path(stage).open("x" if exclusive else "w") as stream:
        json.dump(value, stream, indent=2)


def get(arm, identifier, version="2024-05-01"):
    if not identifier.lower().startswith(PREFIX.lower() + "/"):
        raise RuntimeError("Dashboard resource is outside the fixed Orcas group")
    return arm.request("GET", "https://management.azure.com" + identifier + "?api-version=" + version)[0]


def operator_id():
    value = japan.cli(["ad", "signed-in-user", "show", "--query", "id", "-o", "json"])
    if str(uuid.UUID(value)) != value:
        raise RuntimeError("Current signed-in operator object ID is not verified")
    return value


def guid(*values):
    return str(uuid.uuid5(uuid.UUID("11fb06fb-712d-4ddd-98c7-e71bbd588830"), "-".join(values)))


def expected_resources(operator, secret_access=False):
    storage = resource("Microsoft.Storage/storageAccounts", STORAGE)
    control = storage + "/blobServices/default/containers/control"
    vault = resource("Microsoft.KeyVault/vaults", VAULT)
    app = resource("Microsoft.Web/sites", APP_NAME)
    result = {storage, storage + "/blobServices/default", control, vault, app,
              resource("Microsoft.Web/serverfarms", "caldova-orcas-dashboard-plan"),
              app + "/basicPublishingCredentialsPolicies/ftp",
              app + "/basicPublishingCredentialsPolicies/scm",
              resource("Microsoft.Network/networkInterfaces", RUNNERS["selfhost"] + "-nic"),
              resource("Microsoft.Compute/virtualMachines", RUNNERS["selfhost"]),
              resource("Microsoft.Network/networkSecurityGroups", "caldova-bare-pg-nsg")
              + "/securityRules/dashboard-postgres-runner",
              *(identity(i) for i in range(4))}
    roles = {
        "blob": "/subscriptions/" + SUBSCRIPTION + "/providers/Microsoft.Authorization/roleDefinitions/ba92f5b4-2d11-453d-a403-e96b0029c9fe",
        "secret": "/subscriptions/" + SUBSCRIPTION + "/providers/Microsoft.Authorization/roleDefinitions/4633458b-17de-408a-b874-0445c86b69e6",
        "officer": "/subscriptions/" + SUBSCRIPTION + "/providers/Microsoft.Authorization/roleDefinitions/b86a8fe4-44ce-4948-aee5-eccb2c155cd7",
        "reader": "/subscriptions/" + SUBSCRIPTION + "/providers/Microsoft.Authorization/roleDefinitions/acdd72a7-3385-48ef-bd42-f606fba81ae7",
    }
    grants = [(control, identity(i), roles["blob"]) for i in range(4)]
    grants += [(control, operator, roles["blob"]), (vault, operator, roles["officer"])]
    grants += [(PREFIX, identity(i), roles["reader"]) for i in (1, 2)]
    if secret_access:
        return {vault + "/secrets/" + name + "/providers/Microsoft.Authorization/roleAssignments/" +
                guid(vault + "/secrets/" + name, identity(i), roles["secret"])
                for i, name in ((1, "db-password"), (2, "horizon-db-password"))}
    result |= {scope + "/providers/Microsoft.Authorization/roleAssignments/" + guid(scope, who, role)
               for scope, who, role in grants}
    result.add(storage + "/providers/Microsoft.Authorization/roleAssignments/" +
               guid(storage, operator, "db58b8e5-c6ad-4a2a-8342-4190687cbf4a"))
    return result


def check_changes(changes, operator, secret_access=False):
    expected = {value.lower() for value in expected_resources(operator, secret_access)}
    seen = set()
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Exact creation-only dashboard provider preview required")
    for item in changes:
        identifier, action = item["resourceId"].lower(), item["changeType"]
        if not identifier.startswith(PREFIX.lower() + "/"):
            raise RuntimeError("Dashboard preview crosses fixed scope")
        if action in ("NoChange", "Ignore"):
            continue
        if action != "Create" or identifier not in expected or identifier in seen:
            raise RuntimeError("Dashboard preview modifies existing infrastructure or an unapproved resource")
        seen.add(identifier)
    if seen != expected:
        raise RuntimeError("Dashboard preview must create exactly the approved isolated resource allowlist")


def sources():
    names = [TEMPLATE, ACCESS_TEMPLATE, APP_TEMPLATE, "requirements.txt", "tools/orcas_dashboard.py",
             "tools/orcas_dashboard_runner.py", "tools/orcas_dashboard_monitor.py",
             "tools/orcas_dashboard_identity.py"]
    names += [str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*")
              if p.is_file() and "__pycache__" not in p.parts]
    names += [str(p.relative_to(ROOT)) for p in (ROOT / "workloads").glob("*.sql")]
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sorted(names)}


def same_deployed_sources(saved):
    # App-only releases do not change the already verified infrastructure/workers.
    def immutable(name):
        name = name.replace("\\", "/")
        return name not in ("tools/orcas_dashboard.py", "app/auth.py", "app/main.py") and not (
            name.startswith("app/templates/") or name.startswith("app/static/")
        )
    return {name: digest for name, digest in saved.items() if immutable(name)} == {
        name: digest for name, digest in sources().items() if immutable(name)
    }


def original_proofs():
    from app.orcas import COUNTS, RUNS
    result = {}
    for target, run_id in RUNS.items():
        counts_path = postgres.path("data-ready") if target == "selfhost" else bare.path("data-verified")
        run_path = (postgres.path("run-" + run_id + "-verified") if target == "selfhost"
                    else bare.path("run-" + run_id + "-verified"))
        count_wrapper, run_wrapper = json.loads(counts_path.read_text()), json.loads(run_path.read_text())
        counts, run = count_wrapper["report"], run_wrapper["report"]
        summary = run.get("summary", {})
        if (count_wrapper["scope"] != PREFIX or run_wrapper["scope"] != PREFIX
                or counts.get("state") != "Succeeded" or counts.get("counts") != COUNTS
                or counts.get("primaryKeysVerified") is not True
                or run.get("runId") != run_id or run.get("state") != "Succeeded"
                or run.get("nativeExit") != 0 or run.get("database") != "caldova_bare"
                or run.get("scale") != 13333 or summary.get("errors") != 0
                or summary.get("unknown") != 0
                or run.get("historyDelta") != summary.get("transactions")):
            raise RuntimeError("Original exact data and completed reconciled CLI proof is incomplete")
        result[target] = {
            "target": target, "database": "caldova_bare", "scale": 13333,
            "original_counts": COUNTS, "original_run_id": run_id, "exact_count_proof": True,
            "primary_keys_verified": True,
            "binary_hash": (run.get("nativeInventory") or run["inventory"])["binarySha256"],
            "proof_sha256": hashlib.sha256(counts_path.read_bytes() + run_path.read_bytes()).hexdigest(),
            "original_history_after": run["historyAfter"],
        }
    return result


def preflight(arm):
    original_proofs()
    cluster = get(arm, link.CLUSTER_ID, "2026-10-01-preview")
    pool_id = link.CLUSTER_ID + "/pools/benchmark"
    pool = get(arm, pool_id, "2026-10-01-preview")
    nodes = get(arm, pool_id + "/nodes", "2026-10-01-preview")["value"]
    from app.discovery import validate_horizon_nodes
    validate_horizon_nodes(nodes, pool, True, ("3", "2"))
    if (cluster["location"].lower() != "koreacentral"
            or cluster["properties"]["network"].get("publicAccess") != "Disabled"
            or get(arm, pool_id + "/firewallRules", "2026-10-01-preview")["value"]):
        raise RuntimeError("Existing Horizon private-only routing changed")
    if link.endpoint_evidence() != "10.74.1.4":
        raise RuntimeError("Original Private Link writer changed")
    client = get(arm, bare.VM, "2024-11-01")
    if (client["properties"]["hardwareProfile"]["vmSize"] != "Standard_E8s_v6"
            or client.get("zones") != ["3"]):
        raise RuntimeError("Original HorizonDB runner hardware changed")
    nic = get(arm, bare.NIC)
    config = nic["properties"]["ipConfigurations"]
    if (len(config) != 1 or config[0]["properties"]["privateIPAddress"] != "10.74.3.4"
            or config[0]["properties"].get("publicIPAddress")
            or config[0]["properties"]["subnet"]["id"].lower() != bare.SUBNET.lower()):
        raise RuntimeError("Original client private address/subnet changed")
    subnet = get(arm, bare.SUBNET)["properties"]
    if (subnet.get("addressPrefix") != "10.74.3.0/24"
            or subnet.get("networkSecurityGroup", {}).get("id", "").lower() !=
            (link.NETWORK + "networkSecurityGroups/caldova-proof-client-nsg").lower()
            or subnet.get("natGateway", {}).get("id", "").lower() !=
            (link.NETWORK + "natGateways/caldova-proof-egress").lower()):
        raise RuntimeError("Existing shared private-client subnet security/egress changed")
    protected = []
    for name, spec in postgres.node.NODES.items():
        vm_id = resource("Microsoft.Compute/virtualMachines", spec["vm"])
        vm = get(arm, vm_id, "2024-11-01")
        profile = vm["properties"]
        if (vm.get("zones") != [spec["zone"]] or vm.get("location", "").lower() != "koreacentral"
                or profile["hardwareProfile"]["vmSize"] !=
                ("Standard_D2s_v5" if name == "quorum" else "Standard_E8s_v6")):
            raise RuntimeError("Existing PostgreSQL node approved hardware/zone changed")
        view = get(arm, vm_id + "/instanceView", "2024-11-01")
        if not any(item.get("code") == "PowerState/running" for item in view.get("statuses", [])):
            raise RuntimeError("Existing PostgreSQL node is not running")
        if name != "quorum":
            disks = profile["storageProfile"]["dataDisks"]
            if (profile["storageProfile"].get("diskControllerType") != "NVMe" or len(disks) != 1
                    or disks[0].get("lun") != 0 or disks[0].get("caching") != "None"):
                raise RuntimeError("Existing PostgreSQL persistent disk attachment changed")
            disk = get(arm, disks[0]["managedDisk"]["id"], "2024-03-02")
            settings = disk["properties"]
            if (disk["sku"]["name"] != "PremiumV2_LRS" or settings.get("diskSizeGB") != 1024
                    or settings.get("diskIOPSReadWrite") != 10000
                    or settings.get("diskMBpsReadWrite") != 600):
                raise RuntimeError("Existing PostgreSQL approved persistent storage changed")
        protected.append({"vm": vm_id, "zone": spec["zone"], "ip": spec["ip"]})
    hardware = verify_capabilities(arm)
    protected_credentials = {}
    for label, credential_path in (("horizon", secure.credential_path()),
                                   ("selfhost", postgres.secret_path())):
        if not credential_path.is_file():
            raise RuntimeError("Original protected database credentials missing; no provisioning fallback")
        protected_credentials[label] = hashlib.sha256(credential_path.read_bytes()).hexdigest()
    return {"scope": PREFIX, "compute_model": pool["properties"]["computeModel"],
            "privateAddress": "10.74.1.4", "horizonRunnerAddress": "10.74.3.4",
            "selfhostRunnerAddress": "10.74.3.5",
            "operator": operator_id(), "database_nodes": protected, "horizon_hardware": hardware,
            "protected_credential_sha256": protected_credentials,
            "benchmark_ready": False, "runtime": "runner adoption and live verification required"}


def require_new(arm, operator):
    if path("owner").exists():
        raise RuntimeError("Original dashboard deployment already submitted; never replay")
    existing = japan.cli(["resource", "list", "--subscription", SUBSCRIPTION, "-g", GROUP,
                          "--query", "[].id", "-o", "json"])
    if {r.lower() for r in existing} & {r.lower() for r in expected_resources(operator)}:
        raise RuntimeError("Dashboard names already exist; inspect original deployment")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SUBSCRIPTION,
                             "-g", GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-dashboard" in deployments:
        raise RuntimeError("Original dashboard ARM deployment exists; never replay")
    available = japan.cli(["network", "vnet", "check-ip-address", "--subscription", SUBSCRIPTION,
                          "-g", GROUP, "-n", "caldova-proof-vnet", "--ip-address", "10.74.3.5",
                          "-o", "json"])
    if available.get("available") is not True:
        raise RuntimeError("Proposed10.74.3.5 is not verified unused")
    usage = japan.cli(["vm", "list-usage", "--subscription", SUBSCRIPTION, "-l", "koreacentral",
                      "-o", "json"])
    for family in ("cores", "standardEsv6Family"):
        entries = [r for r in usage if r["name"]["value"].lower() == family.lower()]
        if len(entries) != 1 or int(entries[0]["limit"]) - int(entries[0]["currentValue"]) < 8:
            raise RuntimeError("Matched eight-core runner quota unknown/insufficient")
    sizes = japan.cli(["vm", "list-skus", "--subscription", SUBSCRIPTION, "-l", "koreacentral",
                      "--size", "Standard_E8s_v6", "--all", "-o", "json"])
    sizes = [item for item in sizes if item["name"] == "Standard_E8s_v6"]
    if (len(sizes) != 1 or sizes[0].get("restrictions")
            or not any("3" in item.get("zones", []) for item in sizes[0].get("locationInfo", []))):
        raise RuntimeError("Matched Intel runner SKU/zone3 availability not verified")
    return arm


def payload(operator):
    profile = japan.cli(["vm", "show", "--subscription", SUBSCRIPTION, "-g", GROUP,
                         "-n", RUNNERS["horizon"], "-o", "json"])
    keys = profile["osProfile"]["linuxConfiguration"]["ssh"]["publicKeys"]
    image = profile["storageProfile"]["imageReference"]
    if (profile["osProfile"].get("adminUsername") != "azureoperator"
            or len(keys) != 1 or not keys[0]["keyData"].startswith(("ssh-rsa ", "ssh-ed25519 "))
            or image.get("publisher") != "Canonical" or image.get("offer") != "ubuntu-24_04-lts"
            or image.get("sku") != "server" or not image.get("exactVersion")):
        raise RuntimeError("Original runner public key and exact Ubuntu image release required")
    return {"properties": {"mode": "Incremental",
                           "template": json.loads((ROOT / "dist/korea-orcas-dashboard.json").read_text()),
                           "parameters": {"sshPublicKey": {"value": keys[0]["keyData"]},
                                          "operatorObjectId": {"value": operator},
                                          "imageVersion": {"value": image["exactVersion"]},
                                          "adminUsername": {"value": profile["osProfile"]["adminUsername"]}}}}


def validate(arm):
    baseline = preflight(arm)
    require_new(arm, baseline["operator"])
    source = sources()
    japan.cli(["bicep", "build", "--file", str(ROOT / TEMPLATE),
               "--outfile", str(ROOT / "dist/korea-orcas-dashboard.json")])
    japan.cli(["bicep", "build", "--file", str(ROOT / ACCESS_TEMPLATE),
               "--outfile", str(ROOT / "dist/korea-orcas-dashboard-secret-access.json")])
    body = payload(baseline["operator"])
    arm.deployment(DEPLOYMENT, "validate", body)
    result = arm.deployment(DEPLOYMENT, "whatIf", {
        "properties": {**body["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = result.get("changes", result.get("properties", {}).get("changes"))
    check_changes(changes, baseline["operator"])
    if source != sources() or baseline != preflight(arm):
        raise RuntimeError("Source or existing private target changed during preview")
    save("validation", {"scope": PREFIX, "at": time.time(), "sources": source,
                        "baseline": baseline, "payload_sha256": secure.template_fingerprint(body),
                        "changes": [{"resourceId": r["resourceId"], "changeType": r["changeType"]}
                                    for r in changes if r["changeType"] == "Create"]})
    print("Exact dashboard creation-only provider validation passed; no deployment performed.")


def deploy(arm):
    proof = json.loads(path("validation").read_text())
    baseline = preflight(arm)
    require_new(arm, baseline["operator"])
    body = payload(baseline["operator"])
    if (proof["scope"] != PREFIX or not 0 <= time.time() - proof["at"] <= 3600
            or proof["sources"] != sources() or proof["baseline"] != baseline
            or proof["payload_sha256"] != secure.template_fingerprint(body)):
        raise RuntimeError("Fresh unchanged exact provider validation required")
    save("owner", {"scope": PREFIX, "at": time.time(), "sources": sources()}, exclusive=True)
    arm.deployment(DEPLOYMENT, "", body)
    print("Original dashboard deployment submitted; use status, never replay.")


def status(arm):
    result = arm.deployment(DEPLOYMENT, "")
    state = result.get("properties", {}).get("provisioningState")
    print(json.dumps({"state": state, "scope": PREFIX}))
    return state


def require_foundation(arm):
    owner = json.loads(path("owner").read_text())
    if owner.get("scope") != PREFIX:
        raise RuntimeError("Owned foundation scope mismatch")
    state = arm.deployment(DEPLOYMENT, "")["properties"]["provisioningState"]
    if state == "Succeeded" and same_deployed_sources(owner.get("sources", {})):
        return
    if state == "Failed" and path("app-repaired").is_file():
        repair = json.loads(path("app-repaired").read_text())
        if (repair.get("scope") == PREFIX and same_deployed_sources(repair.get("sources", {}))
                and repair.get("original_owner_sha256") == hashlib.sha256(path("owner").read_bytes()).hexdigest()
                and arm.deployment("dashboard-app-repair", "")["properties"]["provisioningState"] == "Succeeded"):
            return
    raise RuntimeError("Owned foundation or inspected app-only repair is not verified; do not replay")


def repair_app(arm):
    """Recover only the inspected reserved-appsetting failure; never replay VMs."""
    owner = json.loads(path("owner").read_text())
    original = arm.deployment(DEPLOYMENT, "")["properties"]
    error = json.dumps(original.get("error", {}))
    if (owner.get("scope") != PREFIX or original.get("provisioningState") != "Failed"
            or "WEBSITE_AUTH_ENABLED" not in error
            or path("app-repair-owner").exists()):
        raise RuntimeError("App-only recovery requires the original inspected reserved-setting failure")
    baseline = preflight(arm)
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    expected = {app_id, app_id + "/basicPublishingCredentialsPolicies/ftp",
                app_id + "/basicPublishingCredentialsPolicies/scm"}
    existing = japan.cli(["resource", "list", "--subscription", SUBSCRIPTION, "-g", GROUP,
                          "--query", "[].id", "-o", "json"])
    if app_id.lower() in {value.lower() for value in existing}:
        raise RuntimeError("Dashboard site already exists; inspect instead of replaying recovery")
    for identifier in (
        resource("Microsoft.Web/serverfarms", "caldova-orcas-dashboard-plan"),
        resource("Microsoft.Compute/virtualMachines", RUNNERS["selfhost"]),
        resource("Microsoft.Storage/storageAccounts", STORAGE),
        resource("Microsoft.KeyVault/vaults", VAULT),
        *(identity(index) for index in range(4)),
    ):
        value = get(arm, identifier, (
            "2023-12-01" if "/Microsoft.Web/" in identifier else
            "2023-01-31" if "/Microsoft.ManagedIdentity/" in identifier else
            "2023-07-01" if "/Microsoft.KeyVault/" in identifier else
            "2023-05-01" if "/Microsoft.Storage/" in identifier else "2024-11-01"))
        properties = value.get("properties", {})
        if (value.get("id", "").lower() != identifier.lower()
                or "provisioningState" in properties and properties["provisioningState"] != "Succeeded"):
            raise RuntimeError("Existing foundation resource is not Succeeded")
    japan.cli(["bicep", "build", "--file", str(ROOT / APP_TEMPLATE),
               "--outfile", str(ROOT / "dist/korea-orcas-dashboard-app.json")])
    body = {"properties": {"mode": "Incremental",
                          "template": json.loads((ROOT / "dist/korea-orcas-dashboard-app.json").read_text()),
                          "parameters": {"operatorObjectId": {"value": baseline["operator"]}}}}
    stage = "dashboard-app-repair"
    arm.deployment(stage, "validate", body)
    preview = arm.deployment(stage, "whatIf", {
        "properties": {**body["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = preview.get("changes", preview.get("properties", {}).get("changes"))
    if not isinstance(changes, list):
        raise RuntimeError("App-only recovery requires an inspectable provider preview")
    creates = []
    for change in changes:
        if change["changeType"] in ("NoChange", "Ignore"):
            continue
        if change["changeType"] != "Create" or change["resourceId"].lower() not in {
            value.lower() for value in expected
        }:
            raise RuntimeError("App-only recovery must not alter existing foundation resources")
        creates.append(change["resourceId"].lower())
    if len(creates) != 3 or set(creates) != {value.lower() for value in expected}:
        raise RuntimeError("App-only recovery requires exactly three approved Creates")
    record = {"scope": PREFIX, "at": time.time(), "sources": sources(),
              "original_owner_sha256": hashlib.sha256(path("owner").read_bytes()).hexdigest()}
    save("app-repair-owner", record, exclusive=True)
    arm.deployment(stage, "", body)
    deadline = time.monotonic() + 1200
    while True:
        state = arm.deployment(stage, "")["properties"]["provisioningState"]
        if state == "Succeeded":
            break
        if state in ("Failed", "Canceled") or time.monotonic() >= deadline:
            raise RuntimeError("Original app-only recovery did not succeed; inspect, never replay")
        time.sleep(10)
    save("app-repaired", {**record, "state": state, "observedAt": time.time()})
    print("App-only recovery Succeeded; original foundation failure retained, no VM/database replay.")


def control_store(arm):
    from azure.storage.blob import BlobServiceClient
    return BlobServiceClient(f"https://{STORAGE}.blob.core.windows.net",
                             credential=arm.credential).get_container_client("control")


def no_active(container):
    from azure.core.exceptions import ResourceNotFoundError
    for name in ("active.json", "maintenance.json"):
        try:
            value = json.loads(container.download_blob(name).readall())
        except ResourceNotFoundError:
            continue
        if value and not (value.get("phase") in ("completed", "failed", "cancelled")
                          if name == "active.json" else value.get("done")):
            raise RuntimeError("Active run/maintenance blocks adoption/publication")


def attach_identity(arm, vm_name, mi):
    identifier = resource("Microsoft.Compute/virtualMachines", vm_name)
    before = get(arm, identifier, "2024-11-01")
    current = before.get("identity", {})
    assigned = {key: {} for key in current.get("userAssignedIdentities", {})}
    assigned[mi] = {}
    kind = "SystemAssigned, UserAssigned" if "SystemAssigned" in current.get("type", "") else "UserAssigned"
    arm.request("PATCH", "https://management.azure.com" + identifier + "?api-version=2024-11-01",
                {"identity": {"type": kind, "userAssignedIdentities": assigned}})
    after = get(arm, identifier, "2024-11-01")
    if ({key.lower() for key in after["identity"].get("userAssignedIdentities", {})} !=
            {key.lower() for key in assigned}
            or "SystemAssigned" in current.get("type", "") and (
                "SystemAssigned" not in after["identity"].get("type", "")
                or after["identity"].get("principalId") != current.get("principalId"))
            or before["properties"]["storageProfile"] != after["properties"]["storageProfile"]
            or before["properties"]["osProfile"] != after["properties"]["osProfile"]):
        raise RuntimeError("Existing VM identity merge/preserved initialization not verified")


def remote(arm, vm_name, stage, script):
    save(stage + "-owner", {"scope": PREFIX, "vm": vm_name, "at": time.time()}, exclusive=True)
    vm = resource("Microsoft.Compute/virtualMachines", vm_name)
    result, headers = arm.request("POST", "https://management.azure.com" + vm +
                                 "/runCommand?api-version=2024-11-01",
                                 {"commandId": "RunShellScript", "script": ["set -eu\n" + script]})
    location = headers.get("Location") or headers.get("location")
    save(stage + "-owner", {"scope": PREFIX, "vm": vm_name, "at": time.time(),
                            "operationUrl": location})
    deadline = time.monotonic() + 1800
    while location:
        state = arm.request("GET", location)[0]
        if state.get("status") in ("Failed", "Canceled"):
            raise RuntimeError("Owned runner command failed; inspect, never replay")
        if state.get("value"):
            result = state
            break
        if time.monotonic() > deadline:
            raise TimeoutError("Original runner operation timed out; never replay")
        time.sleep(5)
    messages = "\n".join(item.get("message", "") for item in result.get("value", []))
    records = [json.loads(line[len(MARKER):]) for line in messages.splitlines() if line.startswith(MARKER)]
    if len(records) != 1 or records[0].get("state") != "Succeeded":
        raise RuntimeError("Owned runner command lacks its exact success marker")
    save(stage + "-result", records[0])
    return records[0]


def archive():
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w", zipfile.ZIP_DEFLATED) as package:
        for folder in ("app", "workloads"):
            for file in (ROOT / folder).rglob("*"):
                if file.is_file() and "__pycache__" not in file.parts:
                    package.write(file, file.relative_to(ROOT))
        for file in ("bare_postgres_node.py", "orcas_dashboard_monitor.py", "orcas_dashboard_runner.py"):
            package.write(ROOT / "tools" / file, "tools/" + file)
        package.write(ROOT / "requirements.txt", "requirements.txt")
    return memory.getvalue()


def install_script(mode, client_id, node_name=None, libpq_package=None):
    encoded = base64.b64encode(archive()).decode()
    options = json.dumps({"mode": mode, "client_id": client_id, "node": node_name,
                          "libpq_package": libpq_package})
    return (("cloud-init status --wait >/dev/null\n" if mode == "selfhost" else "") +
            f"test ! -e {DIRECTORY}\n"
            f"install -d -m0700 {DIRECTORY}\n"
            "python3 - <<'PY'\nimport base64,io,zipfile\n"
            f"zipfile.ZipFile(io.BytesIO(base64.b64decode('{encoded}'))).extractall('{DIRECTORY}')\nPY\n"
            f"cd {DIRECTORY}\npython3 -m tools.orcas_dashboard_runner prepare '{options}'\n")


def adopt(arm):
    require_foundation(arm)
    preflight(arm)
    container = control_store(arm)
    no_active(container)
    from azure.keyvault.secrets import SecretClient
    from azure.core.exceptions import ResourceNotFoundError
    vault = SecretClient(f"https://{VAULT}.vault.azure.net", arm.credential)
    values = postgres.bundles()["primary"]
    passwords = {"db-password": values["db-password"], "horizon-db-password": secure.password()}
    missing = []
    for name, value in passwords.items():
        try:
            if vault.get_secret(name).value != value:
                raise RuntimeError("Existing adopted secret differs; never rotate implicitly")
        except ResourceNotFoundError:
            missing.append(name)
    save("adopt-owner", {"scope": PREFIX, "at": time.time()}, exclusive=True)
    for name in missing:
        vault.set_secret(name, passwords[name], tags={"purpose": "orcas-pmteam-existing-credential"})
    del passwords
    grant_secret_access(arm)
    container.upload_blob("bootstrap/network.json", json.dumps({"host": link.HOST}), overwrite=False)
    original = remote(arm, RUNNERS["horizon"], "original-proof", original_script())
    proofs = original_proofs()
    for target in proofs:
        if original["proofs"][target]["history_after"] != proofs[target]["original_history_after"]:
            raise RuntimeError("Original runner evidence differs from local adoption proof")
    pq_package = original["libpq_package"]
    for name in ("primary", "standby"):
        vm = postgres.node.NODES[name]["vm"]
        attach_identity(arm, vm, identity(3))
        client = get(arm, identity(3), "2023-01-31")["properties"]["clientId"]
        remote(arm, vm, "monitor-" + name, install_script("monitor", client, name))
        remote(arm, vm, "postgres-access-" + name,
               f"cd {DIRECTORY}\n"
               f"python3 -m tools.orcas_dashboard_runner allow-postgres '{json.dumps({'node': name})}'\n")
    for target, mi_index in (("selfhost", 1), ("horizon", 2)):
        attach_identity(arm, RUNNERS[target], identity(mi_index))
        client = get(arm, identity(mi_index), "2023-01-31")["properties"]["clientId"]
        remote(arm, RUNNERS[target], "prepare-" + target,
               install_script(target, client, libpq_package=pq_package))
        if target == "selfhost":
            ca = base64.b64encode(original["postgres_ca_pem"].encode()).decode()
            remote(arm, RUNNERS[target], "public-ca",
                   "python3 - <<'PY'\nimport base64\nfrom pathlib import Path\n"
                   f"p=Path('{DIRECTORY}/db-ca.pem')\n"
                   f"p.write_bytes(base64.b64decode('{ca}'))\np.chmod(0o600)\nPY\n"
                   f"printf '{MARKER}{{\"state\":\"Succeeded\"}}\\n'\n")
    horizon_hardware = verify_capabilities(arm)
    container.upload_blob("adoption/horizon-hardware.json", json.dumps(horizon_hardware), overwrite=False)
    for target in proofs:
        no_active(container)
        report = remote(arm, RUNNERS[target], "inspect-" + target,
                        f"cd {DIRECTORY}\n{DIRECTORY}/venv/bin/python -m tools.orcas_dashboard_runner inspect\n")
        if report["history_after"] != proofs[target]["original_history_after"]:
            raise RuntimeError("Fresh history differs from last proven CLI run; inspect without recount/reload")
        proof = {**proofs[target], "schema_hash": report["inventory"]["schema_hash"]}
        if report["inventory"]["pgbench_binary_hash"] != proof["binary_hash"]:
            raise RuntimeError("New native binary differs from original trusted17.11 release")
        container.upload_blob("adoption/" + target + ".json", json.dumps(proof), overwrite=False)
    no_active(container)
    for target in proofs:
        remote(arm, RUNNERS[target], "start-" + target,
               "systemctl enable --now caldova-orcas-dashboard-worker\n"
               f"printf '{MARKER}{{\"state\":\"Succeeded\"}}\\n'\n")
    save("adopted", {"scope": PREFIX, "at": time.time(), "sources": sources()})
    print("Both runners adopted; no benchmark or database mutation performed. Verify fresh health next.")


def grant_secret_access(arm):
    """Only after both SDK-created secret scopes actually exist."""
    stage = "dashboard-secret-access"
    if path("secret-access-owner").exists():
        raise RuntimeError("Original secret-scope grant deployment exists; never replay")
    japan.cli(["bicep", "build", "--file", str(ROOT / ACCESS_TEMPLATE),
               "--outfile", str(ROOT / "dist/korea-orcas-dashboard-secret-access.json")])
    body = {"properties": {"mode": "Incremental", "template": json.loads(
        (ROOT / "dist/korea-orcas-dashboard-secret-access.json").read_text())}}
    arm.deployment(stage, "validate", body)
    result = arm.deployment(stage, "whatIf", {
        "properties": {**body["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = result.get("changes", result.get("properties", {}).get("changes"))
    check_changes(changes, operator_id(), secret_access=True)
    save("secret-access-owner", {"scope": PREFIX, "at": time.time(),
                                 "template_sha256": secure.template_fingerprint(body)}, exclusive=True)
    arm.deployment(stage, "", body)
    deadline = time.monotonic() + 900
    while True:
        state = arm.deployment(stage, "")["properties"]["provisioningState"]
        if state == "Succeeded":
            break
        if state in ("Failed", "Canceled") or time.monotonic() >= deadline:
            raise RuntimeError("Original secret-scope grants not Succeeded; inspect, never replay")
        time.sleep(5)
    save("secret-access-verified", {"scope": PREFIX, "at": time.time(), "state": state})


def original_script():
    return """python3 - <<'PY'
import hashlib,json,subprocess
from pathlib import Path
r=Path('/opt/caldova-bare')
proofs={}
for target,root,datafile,runfile in (
 ('horizon',r,'verify-result.json','benchmark-f227c461-c35d-44d5-8d3c-7c2abd453e17-result.json'),
 ('selfhost',r/'postgres-data','initialize-result.json','runs/b90f9a9a-e2c8-48d3-a736-793f529380cb/result.json')):
 data=json.loads((root/datafile).read_text()); run=json.loads((root/runfile).read_text())
 expected={'pgbench_accounts':1333300000,'pgbench_branches':13333,'pgbench_tellers':133330,'pgbench_history':0}
 if data.get('state')!='Succeeded' or data.get('counts')!=expected or data.get('primaryKeysVerified') is not True or run.get('state')!='Succeeded' or run.get('nativeExit')!=0:
  raise RuntimeError('Original completed evidence required')
 proofs[target]={'history_after':run['historyAfter'],'sha256':hashlib.sha256((root/datafile).read_bytes()+(root/runfile).read_bytes()).hexdigest()}
units=subprocess.check_output(['systemctl','list-units','--all','--type=service','--plain','--no-legend','caldova-bare-*'],text=True,timeout=15)
for line in units.splitlines():
 p=dict(v.split('=',1) for v in subprocess.check_output(['systemctl','show',line.split()[0],'--property=ActiveState,MainPID'],text=True,timeout=15).splitlines())
 if p.get('ActiveState') not in ('inactive','failed') or p.get('MainPID')!='0': raise RuntimeError('Original native unit active')
pq=subprocess.check_output(['dpkg-query','-W','-f=${Version}','libpq5'],text=True,timeout=15).strip()
print('CALDOVA_ORCAS_DASHBOARD='+json.dumps({'state':'Succeeded','proofs':proofs,'libpq_package':pq,'postgres_ca_pem':(r/'postgres-ca.crt').read_text()}))
PY
"""


def verify_capabilities(arm):
    pool = get(arm, link.CLUSTER_ID + "/pools/benchmark", "2026-10-01-preview")["properties"]
    compute = pool["computeModel"]
    result = arm.request("GET", "https://management.azure.com/subscriptions/" + SUBSCRIPTION +
                         "/providers/Microsoft.HorizonDB/locations/koreacentral/capabilities?api-version=2026-10-01-preview")[0]
    regions = result.get("value", [result])
    sizes = [size for region in regions if region.get("location", "koreacentral") == "koreacentral"
             for processor in region["poolCapabilities"]["supportedProcessors"]
             if processor["name"] == compute["computeProcessor"]
             for generation in processor["supportedGenerations"]
             if generation["computeGeneration"] == compute["computeGeneration"]
             for model in generation["supportedComputeModels"] if model["type"] == compute["type"]
             for size in model["supportedComputeSizes"] if size["vCores"] == compute["vCores"]]
    if (len(sizes) != 1 or compute["vCores"] != 8 or compute["computeProcessor"] != "Intel"
            or sizes[0]["memoryPerVCoreInMb"] * 8 / 1024 != 64):
        raise RuntimeError("Actual provider Intel8core/64GiB capability evidence required")
    return {"compute_model": compute, "cores": 8, "memory_gib": 64,
            "capabilities_sha256": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()}


def verify(arm):
    from app.protocol import validate_pair
    container = control_store(arm)
    no_active(container)
    inventories = {target: json.loads(container.download_blob(f"health/{target}.json").readall())
                   for target in RUNNERS}
    errors = validate_pair(inventories)
    if errors:
        raise RuntimeError("; ".join(errors))
    if inventories["selfhost"]["worker_instance_id"] == inventories["horizon"]["worker_instance_id"]:
        raise RuntimeError("Paired workers must be distinct actual matched VM instances")
    save("verified", {"scope": PREFIX, "at": time.time(), "inventories": inventories})
    print("Fresh paired data/native/TLS/HA inventories verified; this check launched no benchmark.")


def publish(arm):
    require_foundation(arm)
    package_status(arm)
    verify(arm)
    from tools.orcas_dashboard_identity import configure, verify_auth
    proof = configure(APP_NAME, identity(0))
    if proof.get("operatorRestricted") is not True or proof.get("secretless") is not True:
        raise RuntimeError("Persisted operator-only secretless Entra authentication required")
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    verify_auth(get(arm, app_id + "/config/authsettingsV2", "2024-11-01")["properties"], proof["appId"])
    for policy in ("ftp", "scm"):
        if get(arm, app_id + "/basicPublishingCredentialsPolicies/" + policy,
               "2023-12-01")["properties"].get("allow") is not False:
            raise RuntimeError("Basic publishing must remain disabled before public dashboard access")
    # SCM remains deny-all independent of public dashboard; deployment uses ARM OneDeploy.
    config = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
    config.update(ipSecurityRestrictions=[], ipSecurityRestrictionsDefaultAction="Allow",
                  scmIpSecurityRestrictionsUseMain=False,
                  scmIpSecurityRestrictions=[{"name": "deny-public-scm", "action": "Deny",
                                              "ipAddress": "0.0.0.0/0", "priority": 100}],
                  scmIpSecurityRestrictionsDefaultAction="Deny")
    try:
        arm.request("PUT", "https://management.azure.com" + app_id +
                    "/config/web?api-version=2023-12-01", {"properties": config})
        actual = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
        if (actual.get("ipSecurityRestrictionsDefaultAction") != "Allow"
                or actual.get("scmIpSecurityRestrictionsUseMain") is not False
                or actual.get("scmIpSecurityRestrictionsDefaultAction") != "Deny"):
            raise RuntimeError("Public app/protected SCM readback failed")
        verify_auth(get(arm, app_id + "/config/authsettingsV2", "2024-11-01")["properties"], proof["appId"])
        site = get(arm, app_id, "2023-12-01")["properties"]
        scm = [host for host in site.get("enabledHostNames", []) if ".scm." in host]
        if len(scm) != 1:
            raise RuntimeError("Actual SCM hostname unavailable for deny-all verification")
        anonymous_probe(proof["origin"], scm[0])
    except Exception:
        config.update(ipSecurityRestrictions=[{
            "name": "deny-after-publication-verification-failure", "action": "Deny",
            "ipAddress": "0.0.0.0/0", "priority": 100}], ipSecurityRestrictionsDefaultAction="Deny")
        arm.request("PUT", "https://management.azure.com" + app_id +
                    "/config/web?api-version=2023-12-01", {"properties": config})
        raise
    save("published", {"scope": PREFIX, "auth": proof, "at": time.time()})
    print("Operator-only Entra dashboard network published; signed-in browser verification still required.")


def anonymous_probe(origin, scm_host):
    class NoFollow(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoFollow())
    origin_parts = urllib.parse.urlsplit(origin)
    if (origin_parts.scheme != "https" or not origin_parts.hostname
            or not origin_parts.hostname.endswith(".azurewebsites.net")
            or not scm_host.endswith(".azurewebsites.net")):
        raise RuntimeError("Unexpected dashboard/SCM verification host")
    def request(url):
        try:
            with opener.open(url, timeout=30) as response:
                return response.status, response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.headers
    code, headers = request(origin.rstrip("/") + "/dashboard")
    destination = urllib.parse.urlsplit(urllib.parse.urljoin(origin, headers.get("Location", "")))
    if code not in (302, 303) or not (
            destination.netloc == origin_parts.netloc and destination.path == "/.auth/login/aad"
            or destination.hostname == "login.microsoftonline.com"):
        raise RuntimeError("Anonymous dashboard request did not redirect to Entra; access closed")
    if request("https://" + scm_host + "/")[0] != 403:
        raise RuntimeError("Actual SCM deny-all was not observed; dashboard access closed")


def package_app(arm):
    require_foundation(arm)
    no_active(control_store(arm))
    from tools.japan_foundation import verify_build
    from azure.storage.blob import BlobServiceClient, BlobSasPermissions, generate_blob_sas
    metadata = verify_build()
    data = (ROOT / "dist/app.zip").read_bytes()
    if hashlib.sha256(data).hexdigest() != metadata["app.zip"]:
        raise RuntimeError("Linux App Service package differs from the verified release build")
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    arm.request("PATCH", "https://management.azure.com" + app_id + "?api-version=2023-12-01", {
        "properties": {"siteConfig": {
            "appCommandLine": (
                "PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages "
                "python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 "
                "--proxy-headers --forwarded-allow-ips=127.0.0.1"
            ),
        }},
    })
    settings = arm.request("POST", "https://management.azure.com" + app_id +
                           "/config/appsettings/list?api-version=2023-12-01")[0]["properties"]
    settings["SCM_DO_BUILD_DURING_DEPLOYMENT"] = "false"
    arm.request("PUT", "https://management.azure.com" + app_id +
                "/config/appsettings?api-version=2023-12-01", {"properties": settings})
    service = BlobServiceClient(f"https://{STORAGE}.blob.core.windows.net", credential=arm.credential)
    name = "packages/dashboard-" + uuid.uuid4().hex + ".zip"
    now = datetime.datetime.now(datetime.timezone.utc)
    key = service.get_user_delegation_key(now - datetime.timedelta(minutes=5), now + datetime.timedelta(hours=1))
    signature = generate_blob_sas(STORAGE, "control", name, user_delegation_key=key,
                                  permission=BlobSasPermissions(read=True),
                                  expiry=now + datetime.timedelta(minutes=30))
    save("package-owner", {"scope": PREFIX, "blob": name, "at": time.time(),
                           "sha256": hashlib.sha256(data).hexdigest()}, exclusive=True)
    service.get_blob_client("control", name).upload_blob(data, overwrite=False)
    arm.request("PUT", "https://management.azure.com" + resource("Microsoft.Web/sites", APP_NAME) +
                "/extensions/onedeploy?api-version=2023-12-01",
                {"properties": {"packageUri": f"https://{STORAGE}.blob.core.windows.net/control/{name}?{signature}",
                                "type": "zip", "clean": True, "restart": True}})
    print("Owned app ZIP submitted through ARM; inspect deployment before publication, never replay.")


def deployment_timestamp(value):
    if not isinstance(value, str):
        raise RuntimeError("Actual package deployment received timestamp unavailable")
    # ARM uses .NET's seven fractional digits; Python 3.10 accepts at most six.
    normalized = re.sub(r"(\.\d{6})\d+(?=Z|[+-]|$)", r"\1", value)
    try:
        parsed = datetime.datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Timezone required")
        return parsed.timestamp()
    except ValueError:
        raise RuntimeError("Actual package deployment received timestamp unavailable") from None


def package_status(arm):
    owner = json.loads(path("package-owner").read_text())
    if owner.get("scope") != PREFIX:
        raise RuntimeError("Original dashboard package ownership required")
    deployments = get(arm, resource("Microsoft.Web/sites", APP_NAME) + "/deployments",
                      "2023-12-01").get("value", [])
    active = [item for item in deployments if item.get("properties", {}).get("active") is True]
    if len(active) != 1:
        raise RuntimeError("Exactly one successful active App Service package deployment required")
    report = active[0]["properties"]
    received = report.get("receivedTime", report.get("received_time", ""))
    timestamp = deployment_timestamp(received)
    if int(report.get("status", -1)) != 4 or timestamp < owner["at"] - 30:
        raise RuntimeError("Original package deployment is not successful/current; never replay")
    proof = {"scope": PREFIX, "deploymentId": active[0]["id"], "packageSha256": owner["sha256"],
             "status": "Succeeded", "observedAt": time.time()}
    save("package-verified", proof)
    print("Active App Service deployment completed; authenticated browser runtime remains unverified.")
    return proof


def scm_request(arm, hostname, method, route, data=None):
    if (not hostname.endswith(".scm.azurewebsites.net")
            or not hostname.startswith(APP_NAME + ".")
            or not route.startswith("/api/")):
        raise RuntimeError("Deployment request crosses the observed dashboard SCM scope")
    token = arm.credential.get_token("https://management.azure.com/.default").token
    request = urllib.request.Request(
        "https://" + hostname + route, method=method, data=data,
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/zip" if data is not None else "application/json"},
    )
    try:
        with urllib.request.build_opener(secure.NoRedirect()).open(request, timeout=180) as response:
            raw = response.read()
            return (json.loads(raw) if raw else {}, dict(response.headers))
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Authenticated ZIP deployment {method} failed: HTTP {error.code}") from None


def require_settled_failed_package(arm):
    owner = json.loads(path("package-owner").read_text())
    if owner.get("scope") != PREFIX:
        raise RuntimeError("Original failed package ownership required")
    deployments = get(arm, resource("Microsoft.Web/sites", APP_NAME) + "/deployments",
                      "2023-12-01").get("value", [])
    if not deployments or any(
        int(item.get("properties", {}).get("status", -1)) in (0, 1, 2)
        and item.get("properties", {}).get("complete") is not True
        and not item.get("name", "").split("/")[-1].startswith("temp-")
        for item in deployments
    ):
        raise RuntimeError("An existing package operation is still pending; no parallel ZIP submission")
    if not any(int(item.get("properties", {}).get("status", -1)) == 3 for item in deployments):
        raise RuntimeError("Recovery requires the inspected terminal failed OneDeploy")
    return owner


def recover_package(arm):
    """One bounded authenticated ZIP recovery after the original OneDeploy settled."""
    from tools.japan_foundation import verify_build
    require_foundation(arm)
    no_active(control_store(arm))
    previous = require_settled_failed_package(arm)
    if path("zip-recovery-owner").exists():
        raise RuntimeError("ZIP recovery was already submitted; inspect recovery-status, never replay")
    metadata = verify_build()
    data = (ROOT / "dist/app.zip").read_bytes()
    if hashlib.sha256(data).hexdigest() != metadata["app.zip"]:
        raise RuntimeError("Recovery ZIP differs from the verified Linux release")
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    site = get(arm, app_id, "2023-12-01")
    hosts = [host for host in site["properties"]["enabledHostNames"] if ".scm." in host]
    if len(hosts) != 1:
        raise RuntimeError("One actual SCM hostname required")
    origin = "https://" + site["properties"]["defaultHostName"]
    for policy in ("ftp", "scm"):
        if get(arm, app_id + "/basicPublishingCredentialsPolicies/" + policy,
               "2023-12-01")["properties"].get("allow") is not False:
            raise RuntimeError("Basic publishing must remain disabled for bearer-token ZIP deployment")
    settings_url = "https://management.azure.com" + app_id + "/config/appsettings"
    settings = arm.request("POST", settings_url + "/list?api-version=2023-12-01")[0]["properties"]
    settings.update(SCM_DO_BUILD_DURING_DEPLOYMENT="false", ENABLE_ORYX_BUILD="false",
                    APP_ACCESS_MODE="public-demo", APP_ORIGIN=origin)
    arm.request("PUT", settings_url + "?api-version=2023-12-01", {"properties": settings})
    config = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
    if config.get("ipSecurityRestrictionsDefaultAction") != "Deny":
        raise RuntimeError("Keep the app closed until the recovery package is verified")
    web_url = "https://management.azure.com" + app_id + "/config/web?api-version=2023-12-01"
    saved = {
        "scmIpSecurityRestrictionsUseMain": False, "scmIpSecurityRestrictionsDefaultAction": "Deny",
        "scmIpSecurityRestrictions": [{"name": "deny-public-scm", "action": "Deny",
                                      "ipAddress": "0.0.0.0/0", "priority": 100}],
    }
    try:
        # Network access is temporary; the deployment endpoint still requires Azure RBAC.
        config.update(scmIpSecurityRestrictionsUseMain=False,
                      scmIpSecurityRestrictionsDefaultAction="Allow", scmIpSecurityRestrictions=[])
        arm.request("PUT", web_url, {"properties": config})
        deadline = time.monotonic() + 180
        while True:
            try:
                observed = scm_request(arm, hosts[0], "GET", "/api/settings")[0]
                if (str(observed.get("SCM_DO_BUILD_DURING_DEPLOYMENT", "")).lower() == "false"
                        and str(observed.get("ENABLE_ORYX_BUILD", "")).lower() == "false"):
                    break
                raise RuntimeError("Deployment container has not observed no-build settings")
            except (RuntimeError, urllib.error.URLError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(10)
        save("zip-recovery-owner", {
            "scope": PREFIX, "at": time.time(), "sha256": metadata["app.zip"],
            "originalPackageSha256": previous["sha256"],
        }, exclusive=True)
        _, headers = scm_request(arm, hosts[0], "POST", "/api/zipdeploy?isAsync=true", data)
        location = headers.get("Location", headers.get("location"))
        parsed = urllib.parse.urlsplit(location or "")
        if (parsed.hostname != hosts[0] or parsed.scheme != "https"
                or not parsed.path.startswith("/api/deployments/") or parsed.query):
            raise RuntimeError("ZIP recovery did not return an exact trusted status location")
        save("zip-recovery-submitted", {"scope": PREFIX, "at": time.time(),
                                       "statusLocation": location})
        deadline = time.monotonic() + 600
        while True:
            report = scm_request(arm, hosts[0], "GET", parsed.path)[0]
            state = report.get("status")
            save("zip-recovery-progress", {
                "scope": PREFIX, "at": time.time(), "deploymentId": report.get("id"),
                "status": state, "complete": report.get("complete"), "active": report.get("active"),
            })
            if state == 4 and report.get("active") is True:
                break
            if state == 3 or time.monotonic() >= deadline:
                raise RuntimeError("Original ZIP recovery failed or timed out; inspect without replay")
            time.sleep(10)
    finally:
        config.update(saved)
        arm.request("PUT", web_url, {"properties": config})
        actual = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
        if (actual.get("scmIpSecurityRestrictionsDefaultAction") != "Deny"
                or actual.get("scmIpSecurityRestrictionsUseMain") is not False):
            raise RuntimeError("SCM network access did not return to deny-all")
    print("Authenticated standard ZIP recovery submitted once; SCM access returned to deny-all.")


def recovery_status(arm):
    owner = json.loads(path("zip-recovery-owner").read_text())
    if owner.get("scope") != PREFIX:
        raise RuntimeError("Scoped recovery ownership required")
    deployments = get(arm, resource("Microsoft.Web/sites", APP_NAME) + "/deployments",
                      "2023-12-01").get("value", [])
    for item in deployments:
        report = item.get("properties", {})
        received = report.get("receivedTime") or report.get("received_time")
        if not received:
            continue
        timestamp = deployment_timestamp(received)
        if timestamp < owner["at"] - 30:
            continue
        if int(report.get("status", -1)) == 4 and report.get("active") is True:
            save("zip-recovery-verified", {
                "scope": PREFIX, "at": time.time(), "sha256": owner["sha256"],
                "deploymentId": item["id"], "status": "Succeeded",
            })
            print("Standard ZIP deployment Succeeded and is the active App Service release.")
            return
        if int(report.get("status", -1)) == 3:
            raise RuntimeError("Original ZIP recovery failed; inspect without replay")
    raise RuntimeError("Original ZIP recovery is not yet a current successful active deployment")


def open_public(arm):
    require_foundation(arm)
    recovery_status(arm)
    verify(arm)
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    settings = arm.request("POST", "https://management.azure.com" + app_id +
                           "/config/appsettings/list?api-version=2023-12-01")[0]["properties"]
    if settings.get("APP_ACCESS_MODE") != "public-demo" or settings.get("BANK_ENVIRONMENT") != "orcas-pmteam":
        raise RuntimeError("Explicit scoped public-demo release required")
    authentication = get(arm, app_id + "/config/authsettingsV2", "2023-12-01")["properties"]
    if authentication.get("platform", {}).get("enabled") is True:
        raise RuntimeError("Entra work was deferred; do not implicitly change authentication")
    site = get(arm, app_id, "2023-12-01")["properties"]
    origin = "https://" + site["defaultHostName"]
    if settings.get("APP_ORIGIN") != origin:
        raise RuntimeError("Actual dashboard origin does not match CSRF restriction")
    config = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
    config.update(ipSecurityRestrictions=[], ipSecurityRestrictionsDefaultAction="Allow",
                  scmIpSecurityRestrictionsUseMain=False,
                  scmIpSecurityRestrictionsDefaultAction="Deny",
                  scmIpSecurityRestrictions=[{"name": "deny-public-scm", "action": "Deny",
                                              "ipAddress": "0.0.0.0/0", "priority": 100}])
    arm.request("PUT", "https://management.azure.com" + app_id +
                "/config/web?api-version=2023-12-01", {"properties": config})
    public_status(arm)


def public_status(arm):
    """Verify the public runtime without repeating deployment or access changes."""
    recovery_status(arm)
    app_id = resource("Microsoft.Web/sites", APP_NAME)
    site = get(arm, app_id, "2023-12-01")["properties"]
    origin = "https://" + site["defaultHostName"]
    config = get(arm, app_id + "/config/web", "2023-12-01")["properties"]
    if (config.get("ipSecurityRestrictionsDefaultAction") != "Allow"
            or config.get("scmIpSecurityRestrictionsDefaultAction") != "Deny"
            or config.get("scmIpSecurityRestrictionsUseMain") is not False):
        raise RuntimeError("Public app and independently closed SCM restrictions required")
    deadline = time.monotonic() + 180
    while True:
        try:
            with urllib.request.urlopen(origin + "/healthz", timeout=30) as response:
                health = json.load(response)
            break
        except urllib.error.HTTPError as error:
            if error.code not in (403, 502, 503, 504) or time.monotonic() >= deadline:
                raise RuntimeError(f"Public dashboard health failed: HTTP {error.code}") from None
            time.sleep(10)
    if health != {"status": "ok", "configured": True}:
        raise RuntimeError("Public dashboard did not return actual configured application health")
    with urllib.request.urlopen(origin + "/api/status", timeout=90) as response:
        status_value = json.load(response)
    if status_value.get("preflight", {}).get("ready") is not True:
        raise RuntimeError("Actual dashboard API does not pass paired-worker readiness")
    save("public-verified", {"scope": PREFIX, "at": time.time(), "origin": origin,
                             "access": "public-demo", "preflight": status_value["preflight"]})
    print("Public dashboard health and paired-worker API readiness verified: " + origin + "/dashboard")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "validate", "deploy", "status", "repair-app", "adopt",
                                          "verify", "package", "package-status", "publish",
                                          "recover-package", "recovery-status", "open-public", "public-status"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    os.environ["BANK_ENVIRONMENT"] = "orcas-pmteam"
    os.environ["COMPARISON_TOPOLOGY"] = "multi-zone-ha"
    if args.action in ("deploy", "repair-app", "adopt", "package", "publish",
                       "recover-package", "open-public") and not args.approve:
        raise RuntimeError("Explicit scoped approval required")
    arm = secure.Arm()
    if args.action == "preflight":
        print(json.dumps(preflight(arm)))
    else:
        {"validate": validate, "deploy": deploy, "status": status, "repair-app": repair_app, "adopt": adopt,
         "verify": verify, "package": package_app, "package-status": package_status,
         "publish": publish, "recover-package": recover_package,
         "recovery-status": recovery_status, "open-public": open_public,
         "public-status": public_status}[args.action](arm)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        detail = str(exc) if type(exc) in (RuntimeError, ValueError, TimeoutError) else type(exc).__name__
        print(f"Orcas dashboard blocked: {detail}; no fallback or replay.", file=sys.stderr)
        sys.exit(1)
