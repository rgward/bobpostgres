"""Creation-only Korea HA infrastructure; does not activate or benchmark databases."""
import argparse
import json
import re
import time
import uuid

from azure.identity import AzureCliCredential
from azure.storage.blob import BlobLeaseClient, BlobServiceClient

from tools import japan, japan_foundation, korea, korea_foundation, korea_runtime
from tools.non_app_benchmark import ensure_idle, read

ROOT, SCOPE = korea.ROOT, korea.SCOPE
DEPLOYMENT = "caldova-krc-ha-foundation"
ROUTING_DEPLOYMENT = "caldova-krc-ha-routing"
PROOF = ROOT / ".azure/korea-v6-ha-foundation-validation.json"
PARAMETERS = ROOT / "dist/korea-v6-ha-foundation.parameters.local.json"
OWNER = ROOT / ".azure/korea-v6-ha-foundation-leases.local.json"
STEM = "korea-v6"


def select_environment(environment):
    global SCOPE, STEM, DEPLOYMENT, ROUTING_DEPLOYMENT, PROOF, PARAMETERS, OWNER
    korea_runtime.select_environment(environment)
    SCOPE, STEM = korea_runtime.SCOPE, korea_runtime.STEM
    code = "krc" if environment == "koreacentral" else "jpe"
    DEPLOYMENT = f"caldova-{code}-ha-foundation"
    ROUTING_DEPLOYMENT = f"caldova-{code}-ha-routing"
    PROOF = ROOT / f".azure/{STEM}-ha-foundation-validation.json"
    PARAMETERS = ROOT / f"dist/{STEM}-ha-foundation.parameters.local.json"
    OWNER = ROOT / f".azure/{STEM}-ha-foundation-leases.local.json"


def expected_resources():
    resources = [
        "Microsoft.Network/networkSecurityGroups/caldova-db-nsg/securityRules/" + name
        for name in ("ha-postgres", "ha-quorum", "ha-patroni",
                     "ha-primary-probe", "ha-worker-postgres")
    ]
    resources += [
        "Microsoft.Compute/disks/caldova-pgdata-standby",
        "Microsoft.Network/networkInterfaces/caldova-database-standby-nic",
        "Microsoft.Network/networkInterfaces/caldova-quorum-nic",
        "Microsoft.Compute/virtualMachines/caldova-database-standby",
        "Microsoft.Compute/virtualMachines/caldova-quorum",
        "Microsoft.Network/loadBalancers/caldova-postgres-ha",
    ]
    return {(SCOPE.resource_prefix + "/providers/" + name).lower() for name in resources}


def check_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Missing inspectable Korea HA preview")
    expected = expected_resources()
    created = set()
    for change in changes:
        resource_id = change.get("resourceId", "").lower()
        SCOPE.check_resource(resource_id)
        if change.get("changeType") in ("NoChange", "Ignore"):
            continue
        if change.get("changeType") != "Create" or resource_id not in expected:
            raise RuntimeError("Korea HA preview contains an unexpected resource or non-Create action")
        if resource_id in created:
            raise RuntimeError("Korea HA preview contains duplicate resource changes")
        created.add(resource_id)
    if created != expected:
        raise RuntimeError("Korea HA preview is missing approved infrastructure")


def arguments():
    return ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra/ha-foundation.bicep"),
            "--parameters", "@" + str(PARAMETERS)]


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in (
        "infra/ha-foundation.bicep", "infra/ha-routing.bicep",
        "tools/korea_ha.py", "app/environment.py",
        str(PARAMETERS.relative_to(ROOT)).replace("\\", "/"), "dist/build.json")}


def require_unattempted():
    korea_runtime.verify_foundation()
    resources = japan.cli(["resource", "list", "--subscription", SCOPE.subscription,
                          "-g", SCOPE.resource_group, "-o", "json"])
    if any(item["id"].lower() in expected_resources() for item in resources):
        raise RuntimeError("Korea HA resources already exist; inspect instead of replaying")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if any(item["name"] in (DEPLOYMENT, ROUTING_DEPLOYMENT) for item in deployments) or OWNER.exists():
        raise RuntimeError("Korea HA was already attempted; inspect original deployment/leases")


def validate():
    metadata = japan_foundation.verify_build()
    if "tools/korea_ha.py" not in metadata["sourceFiles"]:
        raise RuntimeError("Rebuild with the Korea HA controller before validation")
    require_unattempted()
    japan_foundation.verify_primary(SCOPE)
    vm = japan.cli(["vm", "show", "--subscription", SCOPE.subscription,
                    "-g", SCOPE.resource_group, "-n", "caldova-database", "-o", "json"])
    if (vm["location"] != SCOPE.region or vm["zones"] != [SCOPE.zones[0]]
            or SCOPE.disk_controller == "NVMe"
            and vm["storageProfile"].get("diskControllerType") != "NVMe"
            or vm["hardwareProfile"]["vmSize"] != SCOPE.database_sku):
        raise RuntimeError("Korea primary hardware/zone does not match approved HA")
    keys = vm["osProfile"]["linuxConfiguration"]["ssh"]["publicKeys"]
    if len(keys) != 1 or not re.fullmatch(
            r"(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+(?: [^\r\n]*)?",
            keys[0]["keyData"].strip()):
        raise RuntimeError("Korea primary operator public key is unavailable")
    PARAMETERS.write_text(json.dumps({
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {key: {"value": value} for key, value in {
            "location": SCOPE.region, "standbyZone": SCOPE.zones[1], "quorumZone": SCOPE.zones[2],
            "sshPublicKey": keys[0]["keyData"].strip(),
        }.items()},
    }, indent=2))
    japan.cli(["deployment", "group", "validate", *arguments(), "-o", "json"])
    result = japan.cli(["deployment", "group", "what-if", *arguments(),
                        "--no-pretty-print", "-o", "json"])
    check_changes(result.get("changes"))
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "fingerprints": fingerprints(),
                                "changes": result["changes"]}, indent=2))
    print(f"{SCOPE.region} HA infrastructure validated: exactly11 approved creations; no activation.",
          flush=True)


def verify_resources():
    for name, zone, size in (("database-standby", SCOPE.zones[1], SCOPE.database_sku),
                             ("quorum", SCOPE.zones[2], "Standard_D2s_v5")):
        vm = japan.cli(["vm", "show", "--subscription", SCOPE.subscription,
                        "-g", SCOPE.resource_group, "-n", "caldova-" + name, "-o", "json"])
        if (vm["location"] != SCOPE.region or vm["zones"] != [zone]
                or vm["hardwareProfile"]["vmSize"] != size
                or name == "database-standby" and SCOPE.disk_controller == "NVMe"
                and vm["storageProfile"].get("diskControllerType") != "NVMe"
                or vm["provisioningState"] != "Succeeded"):
            raise RuntimeError("Actual Korea HA VM hardware/zone/provisioning mismatch")
    disk = japan.cli(["disk", "show", "--subscription", SCOPE.subscription,
                      "-g", SCOPE.resource_group, "-n", "caldova-pgdata-standby", "-o", "json"])
    if (disk["location"] != SCOPE.region or disk["zones"] != [SCOPE.zones[1]]
            or disk["sku"]["name"] != "PremiumV2_LRS" or disk["diskSizeGB"] != 1024
            or disk["diskIOPSReadWrite"] != 10000 or disk["diskMBpsReadWrite"] != 600):
        raise RuntimeError("Actual Korea standby disk does not match primary storage contract")
    lb = japan.cli(["network", "lb", "show", "--subscription", SCOPE.subscription,
                    "-g", SCOPE.resource_group, "-n", "caldova-postgres-ha", "-o", "json"])
    addresses = {item["ipAddress"] for item in
                 lb["backendAddressPools"][0]["loadBalancerBackendAddresses"]}
    if (lb["location"] != SCOPE.region or lb["sku"]["name"] != "Standard"
            or lb["frontendIPConfigurations"][0]["privateIPAddress"] != "10.42.1.10"
            or addresses != {"10.42.1.4", "10.42.1.5"}):
        raise RuntimeError("Actual Korea private HA load balancer contract mismatch")
    return {"at": time.time(), "scope": SCOPE.resource_prefix,
            "infrastructure_verified": True, "database_ha_verified": False}


def check_routing_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Missing inspectable backend-only preview")
    expected = (SCOPE.resource_prefix + "/providers/Microsoft.Network/loadBalancers/"
                "caldova-postgres-ha/backendAddressPools/databases").lower()
    mutations = []
    for change in changes:
        SCOPE.check_resource(change.get("resourceId", ""))
        if change.get("changeType") in ("NoChange", "Ignore"):
            continue
        if (change.get("resourceId", "").lower() != expected
                or change.get("changeType") != "Modify"):
            raise RuntimeError("Routing preview exceeds the existing Korea backend-only scope")
        mutations.append(change)
    if len(mutations) > 1:
        raise RuntimeError("Duplicate backend routing changes")


def complete_routing():
    args = ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra/ha-routing.bicep")]
    japan.cli(["deployment", "group", "validate", *args, "-o", "json"])
    preview = japan.cli(["deployment", "group", "what-if", *args,
                         "--no-pretty-print", "-o", "json"])
    check_routing_changes(preview.get("changes"))
    result = japan.cli(["deployment", "group", "create", *args,
                        "-n", ROUTING_DEPLOYMENT, "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError("Korea backend completion failed; inspect instead of replaying")


def provision():
    japan_foundation.verify_build()
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix
            or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 86400):
        raise RuntimeError("Korea HA validation is stale; validate again")
    check_changes(proof.get("changes"))
    if "Status: Validated" not in (ROOT / ".azure/deployment-plan.md").read_text():
        raise RuntimeError("Complete azure-validate before Korea HA deployment")
    require_unattempted()
    japan_foundation.verify_primary(SCOPE)
    owner = {"scope": SCOPE.resource_prefix, "deployment": DEPLOYMENT, "leases": {}}
    leases, started, uncertain, completed = [], False, False, False
    with AzureCliCredential(tenant_id=korea_foundation.CONFIG["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            container = service.get_container_client("control")
            try:
                for name in ("maintenance.json", "active.json"):
                    proposed = str(uuid.uuid4())
                    owner["leases"][name] = proposed
                    OWNER.write_text(json.dumps(owner, indent=2))
                    lease = BlobLeaseClient(container.get_blob_client(name), lease_id=proposed)
                    uncertain = True
                    lease.acquire(lease_duration=-1)
                    uncertain = False
                    leases.append((name, lease))
                ensure_idle(container)
                maintenance = read(container, "maintenance.json")
                if not maintenance or maintenance.get("success") is not True:
                    raise RuntimeError("Successful Korea bootstrap is required before HA")
                started = True
                result = japan.cli(["deployment", "group", "create", *arguments(),
                                    "-n", DEPLOYMENT, "-o", "json"])
                if result["properties"]["provisioningState"] != "Succeeded":
                    raise RuntimeError("Korea HA infrastructure did not succeed; never replay")
                complete_routing()
                evidence = verify_resources()
                (ROOT / f".azure/{STEM}-ha-foundation-result.json").write_text(
                    json.dumps(evidence, indent=2))
                completed = True
            finally:
                if completed or (not started and not uncertain):
                    for name, lease in leases:
                        lease.release()
                        if container.get_blob_client(name).get_blob_properties().lease.status != "unlocked":
                            raise RuntimeError("Korea HA exclusion release is not verified")
                    owner["released"] = True
                    OWNER.write_text(json.dumps(owner, indent=2))
                else:
                    print("Korea HA outcome incomplete; original exclusions retained. Inspect, do not replay.",
                          flush=True)
    print(f"{SCOPE.region} HA infrastructure deployed and verified. Database activation still pending.",
          flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "provision"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--environment", choices=("koreacentral", "japaneast"),
                        default="koreacentral")
    args = parser.parse_args()
    select_environment(args.environment)
    if args.phase == "provision" and not args.approve:
        raise ValueError("Korea HA provisioning requires existing explicit setup approval")
    japan.operator(korea_foundation.CONFIG, SCOPE)
    {"validate": validate, "provision": provision}[args.phase]()


if __name__ == "__main__":
    main()
