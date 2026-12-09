"""Guarded first-stage Japan provisioning; never operates the existing environment."""
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import time

from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient

from app.environment import ENVIRONMENTS

ROOT = Path(__file__).resolve().parent.parent
SCOPE = ENVIRONMENTS["japaneast"]
PROOF = ROOT / ".azure/japan-bootstrap-validation.json"
OPERATOR = "6da7c2dd-8e2e-469f-a216-c384312e2a2d"


def cli(args):
    az = shutil.which("az")
    if not az:
        raise RuntimeError("Azure CLI is required")
    result = subprocess.run([az, *args, "--only-show-errors"], cwd=ROOT,
                            capture_output=True, text=True, timeout=1800)
    if result.returncode:
        raise RuntimeError(f"Azure command failed: {' '.join(args[:3])}; inspect its scoped operation before retrying")
    return json.loads(result.stdout) if result.stdout.strip() else None


def configuration():
    config = json.loads((ROOT / "environments/japaneast.json").read_text())
    expected = {
        "environment": "japaneast", "subscriptionId": SCOPE.subscription,
        "resourceGroup": SCOPE.resource_group, "location": SCOPE.region,
        "clusterName": SCOPE.cluster, "vaultName": SCOPE.vault_name,
        "storageName": SCOPE.storage_name, "operatorObjectId": OPERATOR,
        "appServiceSku": "P1v3", "scale": 16000,
        "operatorIpCidr": "4.255.188.0/24", "comparisonTopology": "multi-zone-ha",
        "tenantId": "72f988bf-86f1-41af-91ab-2d7cd011db47",
        "primaryZone": SCOPE.zones[0], "standbyZone": SCOPE.zones[1],
        "quorumZone": SCOPE.zones[2],
    }
    if any(config.get(key) != value for key, value in expected.items()):
        raise ValueError("Japan configuration differs from the explicitly selected isolated scope")
    return config


def operator(config, scope=SCOPE):
    account = cli(["account", "show", "--subscription", scope.subscription, "-o", "json"])
    oid = cli(["ad", "signed-in-user", "show", "--query", "id", "-o", "json"])
    if (account["id"] != scope.subscription or account["tenantId"] != config["tenantId"]
            or oid != OPERATOR):
        raise RuntimeError("Use the approved subscription, tenant and signed-in operator")


def fingerprints():
    names = ("infra/japan-bootstrap.bicep", "infra/japan-vault.bicep",
             "infra/japan-horizon.bicep", "environments/japaneast.json", "tools/japan.py",
             "app/environment.py")
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}


def check_changes(changes, scope=SCOPE):
    group = scope.resource_prefix.lower()
    for change in changes:
        resource_id = change["resourceId"].lower()
        if resource_id != group and not resource_id.startswith(group + "/"):
            raise RuntimeError("What-if touches resources outside the isolated resource group")
        if change["changeType"] not in ("Create", "NoChange", "Ignore"):
            raise RuntimeError("First-stage provisioning must not modify or delete resources")


def validate_bootstrap():
    if cli(["group", "exists", "--subscription", SCOPE.subscription,
            "--name", SCOPE.resource_group, "-o", "json"]):
        raise RuntimeError("Japan resource group already exists; inspect it instead of replaying bootstrap")
    args = ["--subscription", SCOPE.subscription, "--location", SCOPE.region,
            "--template-file", str(ROOT / "infra/japan-bootstrap.bicep")]
    cli(["bicep", "build", "--file", str(ROOT / "infra/japan-bootstrap.bicep"),
         "--outfile", str(ROOT / "dist/japan-bootstrap.json")])
    cli(["deployment", "sub", "validate", *args, "-o", "json"])
    preview = cli(["deployment", "sub", "what-if", *args, "--no-pretty-print", "-o", "json"])
    changes = preview.get("changes")
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("No inspectable bootstrap what-if changes")
    check_changes(changes)
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "fingerprints": fingerprints(), "changes": changes}, indent=2))
    print("Japan bootstrap validation passed; only isolated new-group resources are allowed.")


def require_proof():
    if not PROOF.exists():
        raise RuntimeError("Validate the Japan bootstrap before provisioning")
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix
            or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 86400):
        raise RuntimeError("Japan bootstrap validation is stale; validate again")


def provision_bootstrap():
    require_proof()
    if cli(["group", "exists", "--subscription", SCOPE.subscription,
            "--name", SCOPE.resource_group, "-o", "json"]):
        raise RuntimeError("Japan resource group exists; bootstrap will not be replayed")
    result = cli(["deployment", "sub", "create", "--subscription", SCOPE.subscription,
                  "--location", SCOPE.region, "--name", "caldova-jpe-bootstrap",
                  "--template-file", str(ROOT / "infra/japan-bootstrap.bicep"), "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Japan bootstrap did not succeed; inspect before retry")
    print("Created only the Japan resource group, independent vault and scoped secret access.")


def password_reference(config, scope=SCOPE):
    vault = SecretClient(scope.vault_url, AzureCliCredential(tenant_id=config["tenantId"]))
    deadline = time.monotonic() + 600
    while True:
        try:
            try:
                vault.get_secret("horizon-db-password")
            except ResourceNotFoundError:
                vault.set_secret("horizon-db-password", secrets.token_urlsafe(48))
            break
        except HttpResponseError as exc:
            if exc.status_code != 403 or time.monotonic() >= deadline:
                raise
            print("Waiting for new-vault secret permissions to propagate.", flush=True)
            time.sleep(15)
    return {"reference": {
        "keyVault": {"id": scope.resource_prefix + "/providers/Microsoft.KeyVault/vaults/" + scope.vault_name},
        "secretName": "horizon-db-password",
    }}


def allocate(config):
    require_proof()
    group = cli(["group", "show", "--subscription", SCOPE.subscription,
                 "--name", SCOPE.resource_group, "-o", "json"])
    if group["location"] != SCOPE.region or group.get("tags", {}).get("environment") != "japaneast":
        raise RuntimeError("Japan resource group ownership/location is not verified")
    existing = cli(["resource", "list", "--subscription", SCOPE.subscription,
                    "-g", SCOPE.resource_group, "--resource-type", "Microsoft.HorizonDB/clusters",
                    "-o", "json"])
    if existing:
        raise RuntimeError("A Japan HorizonDB cluster already exists; never replay allocation")
    parameters = {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {
            "location": {"value": SCOPE.region}, "clusterName": {"value": SCOPE.cluster},
            "administratorPassword": password_reference(config),
        },
    }
    path = ROOT / "dist/japan-horizon-parameters.local.json"
    try:
        path.write_text(json.dumps(parameters))
        args = ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
                "--template-file", str(ROOT / "infra/japan-horizon.bicep"),
                "--parameters", "@" + str(path)]
        cli(["deployment", "group", "validate", *args, "-o", "json"])
        preview = cli(["deployment", "group", "what-if", *args, "--no-pretty-print", "-o", "json"])
        changes = preview.get("changes")
        if not isinstance(changes, list) or not changes:
            raise RuntimeError("No inspectable Japan allocation what-if changes")
        check_changes(changes)
        result = cli(["deployment", "group", "create", *args, "--name",
                      "caldova-bank-jpe-allocation", "-o", "json"])
        if result["properties"]["provisioningState"] != "Succeeded":
            raise RuntimeError("Japan allocation did not succeed; inspect actual cluster before retry")
        print("Japan new-API cluster and eight-core two-node pool deployed. "
              "Actual topology, exact version and application readiness are NOT yet verified.")
    finally:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("inspect", "validate-bootstrap", "provision-bootstrap", "allocate"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    config = configuration()
    operator(config)
    if args.phase in ("provision-bootstrap", "allocate") and not args.approve:
        raise ValueError("Provisioning requires explicit --approve after user deployment approval")
    if args.phase == "inspect":
        print(json.dumps(config, indent=2))
    elif args.phase == "validate-bootstrap":
        validate_bootstrap()
    elif args.phase == "provision-bootstrap":
        provision_bootstrap()
    else:
        allocate(config)


if __name__ == "__main__":
    main()
