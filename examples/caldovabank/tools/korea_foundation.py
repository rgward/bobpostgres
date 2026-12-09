"""Creation-only Korea foundation using verified release and regional scope."""
import argparse
import json
import time

from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from azure.storage.blob import BlobServiceClient

from tools import credentials, japan, japan_foundation, korea

ROOT, SCOPE = korea.ROOT, korea.SCOPE
PROOF = ROOT / ".azure/korea-v6-foundation-validation.json"
PARAMETERS = ROOT / "dist/korea-v6-foundation.parameters.local.json"
DEPLOYMENT = "caldova-krc-foundation"
CONFIG = {"tenantId": "72f988bf-86f1-41af-91ab-2d7cd011db47",
          "operatorIpCidr": "4.255.188.0/24", "deployDashboard": False}


def require_unattempted():
    group = japan.cli(["group", "show", "--subscription", SCOPE.subscription,
                      "--name", SCOPE.resource_group, "-o", "json"])
    if group["location"] != SCOPE.region or group.get("tags", {}).get("environment") != SCOPE.region:
        raise RuntimeError("Korea group ownership/location mismatch")
    resources = japan.cli(["resource", "list", "--subscription", SCOPE.subscription,
                          "-g", SCOPE.resource_group, "-o", "json"])
    allowed = {
        SCOPE.resource_prefix + "/providers/Microsoft.HorizonDb/clusters/" + SCOPE.cluster,
        SCOPE.resource_prefix + "/providers/Microsoft.KeyVault/vaults/" + SCOPE.vault_name,
    }
    if {r["id"].lower() for r in resources} != {r.lower() for r in allowed}:
        raise RuntimeError("Korea contains unexpected/foundation resources; refuse replay")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if any(d["name"] == DEPLOYMENT for d in deployments):
        raise RuntimeError("Korea foundation already attempted; inspect its actual outcome")


def arguments():
    return ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra/main.bicep"), "--parameters", "@" + str(PARAMETERS)]


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in (
        "dist/build.json", str(PARAMETERS.relative_to(ROOT)).replace("\\", "/"),
        "tools/korea_foundation.py", "tools/japan_foundation.py", "app/environment.py")}


def validate():
    metadata = japan_foundation.verify_build()
    require_unattempted()
    primary = japan_foundation.verify_primary(SCOPE)
    PARAMETERS.write_text(json.dumps(japan_foundation.parameters(CONFIG, metadata, SCOPE), indent=2))
    japan.cli(["deployment", "group", "validate", *arguments(), "-o", "json"])
    changes = korea.preview(["group", "what-if", *arguments()])
    if any("/providers/microsoft.web/" in change["resourceId"].lower()
           or change["resourceId"].lower().endswith("/caldova-app")
           for change in changes if change["changeType"] == "Create"):
        raise RuntimeError("Korea benchmark-only foundation must not create dashboard resources")
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "fingerprints": fingerprints(), "primary": primary,
                                "changes": changes}, indent=2))
    print("Korea foundation validation passed: creation-only isolated scope.", flush=True)


def provision():
    japan_foundation.verify_build()
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 86400):
        raise RuntimeError("Korea foundation proof stale; validate again")
    require_unattempted()
    japan_foundation.verify_primary(SCOPE)
    with AzureCliCredential(tenant_id=CONFIG["tenantId"]) as credential:
        with SecretClient(SCOPE.vault_url, credential) as vault:
            result = credentials.provision(vault)
    print(f"Korea-only credentials: {len(result['created'])} created; "
          f"{len(result['retained'])} retained; no values exported.", flush=True)
    result = japan.cli(["deployment", "group", "create", *arguments(), "--name", DEPLOYMENT,
                        "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Korea foundation did not succeed; inspect instead of replaying")
    publish()


def outputs():
    result = japan.cli(["deployment", "group", "show", "--subscription", SCOPE.subscription,
                        "-g", SCOPE.resource_group, "-n", DEPLOYMENT, "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Successful Korea foundation is required")
    values = {key: item["value"] for key, item in result["properties"]["outputs"].items()}
    if (values["storageName"] != SCOPE.storage_name or values["vaultName"] != SCOPE.vault_name
            or values["appName"] or values["appUrl"]
            or values["horizonId"].lower() != (SCOPE.resource_prefix +
                "/providers/Microsoft.HorizonDB/clusters/" + SCOPE.cluster).lower()):
        raise RuntimeError("Korea foundation outputs reference foreign resources")
    return values


def publish():
    metadata = japan_foundation.verify_build()
    outputs()
    with AzureCliCredential(tenant_id=CONFIG["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            blob = service.get_blob_client("packages", metadata["workers.zip"] + ".zip")
            if not blob.exists():
                with (ROOT / "dist/workers.zip").open("rb") as archive:
                    blob.upload_blob(archive, overwrite=False)
    print("Korea foundation succeeded; matching worker archive published. Bootstrap still required.",
          flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "provision", "publish"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    japan.operator(CONFIG, SCOPE)
    if args.phase != "validate" and not args.approve:
        raise ValueError("Korea foundation changes require explicit approval")
    {"validate": validate, "provision": provision, "publish": publish}[args.phase]()


if __name__ == "__main__":
    main()
