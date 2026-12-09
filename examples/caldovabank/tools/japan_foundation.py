"""Creation-only foundation stages for the independently approved Japan build."""
import argparse
import hashlib
import json
import re
import time

from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from azure.storage.blob import BlobServiceClient

from app.discovery import validate_horizon_nodes
from tools import credentials, japan

ROOT = japan.ROOT
SCOPE = japan.SCOPE
PROOF = ROOT / ".azure/japan-foundation-validation.json"
PARAMETERS = ROOT / "dist/japan-foundation.parameters.local.json"
DEPLOYMENT = "caldova-jpe-foundation"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_build():
    metadata = json.loads((ROOT / "dist/build.json").read_text())
    for name, expected in metadata["sourceFiles"].items():
        if digest(ROOT / name) != expected:
            raise RuntimeError(f"Source changed since release build: {name}")
    for name in ("app.zip", "workers.zip"):
        if digest(ROOT / "dist" / name) != metadata[name]:
            raise RuntimeError(f"Release archive differs from build manifest: {name}")
    if "tools/japan_foundation.py" not in metadata["sourceFiles"]:
        raise RuntimeError("Rebuild with the Japan foundation controller included")
    return metadata


def resources():
    return japan.cli(["resource", "list", "--subscription", SCOPE.subscription,
                      "-g", SCOPE.resource_group, "-o", "json"])


def require_empty_foundation():
    group = japan.cli(["group", "show", "--subscription", SCOPE.subscription,
                      "--name", SCOPE.resource_group, "-o", "json"])
    if group["location"] != SCOPE.region or group.get("tags", {}).get("environment") != "japaneast":
        raise RuntimeError("Japan group location and ownership are not verified")
    allowed = {"microsoft.keyvault/vaults", "microsoft.horizondb/clusters"}
    for resource in resources():
        SCOPE.check_resource(resource["id"])
        if resource["type"].lower() not in allowed:
            raise RuntimeError("Japan foundation already contains resources; inspect instead of replaying")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if any(item["name"] == DEPLOYMENT for item in deployments):
        raise RuntimeError("Japan foundation was already attempted; inspect its actual outcome")


def verify_primary(scope=SCOPE):
    base = ("https://management.azure.com" + scope.resource_prefix
            + "/providers/Microsoft.HorizonDB/clusters/" + scope.cluster)
    cluster = japan.cli(["rest", "--method", "get", "--url",
                         base + "?api-version=2026-10-01-preview", "-o", "json"])
    pool = japan.cli(["rest", "--method", "get", "--url",
                      base + "/pools/DefaultPool?api-version=2026-10-01-preview", "-o", "json"])
    nodes = japan.cli(["rest", "--method", "get", "--url",
                       base + "/pools/DefaultPool/nodes?api-version=2026-10-01-preview",
                       "-o", "json"])["value"]
    writers, readers = validate_horizon_nodes(nodes, pool, True, scope.zones[:2])
    compute = pool["properties"]["computeModel"]
    if (cluster["location"] != scope.region or compute["vCores"] != 8
            or cluster["properties"].get("provisioningState") != "Succeeded"
            or compute["type"] != "Provisioned" or compute["computeGeneration"] != 1
            or compute["computeProcessor"] != "Intel"
            or writers[0]["properties"]["availabilityZone"] != scope.zones[0]):
        raise RuntimeError("Healthy regional Intel eight-core approved-zone primary is not verified")
    return {"clusterId": cluster["id"], "compute": compute,
            "primaryZone": writers[0]["properties"]["availabilityZone"],
            "standbyZone": readers[0]["properties"]["availabilityZone"]}


def parameters(config, metadata, scope=SCOPE):
    # Reuse only the approved operator's public ARM metadata, never a private key.
    keys = japan.cli(["vm", "show", "--subscription", scope.subscription,
                      "-g", "caldovabank-rg", "-n", "caldova-database",
                      "--query", "osProfile.linuxConfiguration.ssh.publicKeys[].keyData",
                      "-o", "json"])
    if len(keys) != 1 or not re.fullmatch(
            r"(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+(?: [^\r\n]*)?", keys[0].strip()):
        raise RuntimeError("The existing approved operator public key is unavailable or ambiguous")
    values = {
        "location": scope.region, "bankEnvironment": scope.region,
        "vmZone": scope.zones[0],
        "clusterName": scope.cluster, "credentialsVaultName": scope.vault_name,
        "credentialsVaultResourceGroup": scope.resource_group,
        "credentialsVaultSubscriptionId": scope.subscription,
        "storageName": scope.storage_name, "appServiceSku": "P1v3",
        "deployerObjectId": japan.OPERATOR, "sshPublicKey": keys[0].strip(),
        "packageSha256": metadata["workers.zip"], "operatorIpCidr": config["operatorIpCidr"],
        "dataDiskGiB": 1024, "dataDiskIops": 10000, "dataDiskMBps": 600,
        "deployDashboard": config.get("deployDashboard", True),
    }
    return {"$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
            "contentVersion": "1.0.0.0",
            "parameters": {key: {"value": value} for key, value in values.items()}}


def arguments():
    return ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra/main.bicep"),
            "--parameters", "@" + str(PARAMETERS)]


def fingerprints():
    return {name: digest(ROOT / name) for name in (
        "dist/build.json", "dist/japan-foundation.parameters.local.json",
        "environments/japaneast.json", "tools/japan_foundation.py", "tools/japan.py")}


def validate(config):
    metadata = verify_build()
    require_empty_foundation()
    primary = verify_primary()
    PARAMETERS.write_text(json.dumps(parameters(config, metadata), indent=2))
    japan.cli(["deployment", "group", "validate", *arguments(), "-o", "json"])
    preview = japan.cli(["deployment", "group", "what-if", *arguments(),
                         "--no-pretty-print", "-o", "json"])
    changes = preview.get("changes")
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("No inspectable Japan foundation preview")
    japan.check_changes(changes)
    if config.get("deployDashboard") is False and any(
            "/providers/microsoft.web/" in change["resourceId"].lower()
            or change["resourceId"].lower().endswith("/caldova-app")
            for change in changes if change["changeType"] == "Create"):
        raise RuntimeError("Benchmark-only foundation must not create dashboard resources")
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "deployDashboard": config.get("deployDashboard", True),
                                "fingerprints": fingerprints(), "primary": primary,
                                "changes": changes}, indent=2))
    print("Japan foundation provider validation passed; creation-only, isolated scope.")


def provision(config):
    verify_build()
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix
            or proof.get("deployDashboard", True) != config.get("deployDashboard", True)
            or not 0 <= time.time() - proof.get("at", 0) <= 86400
            or proof.get("fingerprints") != fingerprints()):
        raise RuntimeError("Japan foundation validation is stale; validate again")
    require_empty_foundation()
    verify_primary()
    with AzureCliCredential(tenant_id=config["tenantId"]) as credential:
        with SecretClient(SCOPE.vault_url, credential) as client:
            result = credentials.provision(client)
    print(f"Japan-only credentials: {len(result['created'])} created; "
          f"{len(result['retained'])} retained. No values exported.", flush=True)
    result = japan.cli(["deployment", "group", "create", *arguments(),
                        "--name", DEPLOYMENT, "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Japan foundation did not succeed; inspect before any retry")
    publish(config)
    print("Japan foundation created and worker archive published; databases and HA are NOT ready.")


def publish(config):
    metadata = verify_build()
    result = japan.cli(["deployment", "group", "show", "--subscription", SCOPE.subscription,
                        "-g", SCOPE.resource_group, "-n", DEPLOYMENT, "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Worker publication requires a successful Japan foundation")
    outputs = result["properties"]["outputs"]
    if outputs["storageName"]["value"] != SCOPE.storage_name:
        raise RuntimeError("Foundation output references foreign control storage")
    with AzureCliCredential(tenant_id=config["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            blob = service.get_blob_client("packages", metadata["workers.zip"] + ".zip")
            if not blob.exists():
                with (ROOT / "dist/workers.zip").open("rb") as archive:
                    blob.upload_blob(archive, overwrite=False)
    print("Content-addressed worker archive available in Japan-only package storage.", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "provision", "publish"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--without-dashboard", action="store_true")
    args = parser.parse_args()
    config = japan.configuration()
    config["deployDashboard"] = not args.without_dashboard
    japan.operator(config)
    if args.phase != "validate" and not args.approve:
        raise ValueError("Japan foundation changes require explicit --approve after deployment approval")
    {"validate": validate, "provision": provision, "publish": publish}[args.phase](config)


if __name__ == "__main__":
    main()
