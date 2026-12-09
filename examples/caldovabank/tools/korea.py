"""Isolated Korea/Australia HorizonDB allocation proof; defaults preserve Korea."""
import argparse
import hashlib
import json
import time

from app.environment import ENVIRONMENTS
from tools import japan

ROOT = japan.ROOT
SCOPE = ENVIRONMENTS["koreacentral"]
PROOF = ROOT / ".azure/korea-bootstrap-validation.json"
API = "2026-10-01-preview"
STEM = "korea"
CODE = "krc"


def select_environment(environment):
    global SCOPE, PROOF, STEM, CODE
    if environment not in ("koreacentral", "australiaeast"):
        raise ValueError("Allocation proof supports only Korea or Australia East")
    SCOPE = ENVIRONMENTS[environment]
    STEM, CODE = {"koreacentral": ("korea", "krc"),
                  "australiaeast": ("australia", "aue")}[environment]
    PROOF = ROOT / f".azure/{STEM}-bootstrap-validation.json"


def fingerprints():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
        "tools/korea.py", "tools/japan.py", "app/environment.py",
        "infra/korea-bootstrap.bicep", "infra/japan-vault.bicep", "infra/japan-horizon.bicep")}


def require_proof():
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 86400):
        raise RuntimeError(f"{SCOPE.region} validation is stale; validate again")


def preview(args):
    result = japan.cli(["deployment", *args, "--no-pretty-print", "-o", "json"])
    changes = result.get("changes")
    if not isinstance(changes, list) or not changes:
        raise RuntimeError(f"No inspectable {SCOPE.region} creation-only preview")
    japan.check_changes(changes, SCOPE)
    return changes


def bootstrap_args():
    return ["--subscription", SCOPE.subscription, "--location", SCOPE.region,
            "--template-file", str(ROOT / "infra/korea-bootstrap.bicep"),
            "--parameters", "environment=" + SCOPE.region]


def require_absent_group():
    if japan.cli(["group", "exists", "--subscription", SCOPE.subscription,
                  "--name", SCOPE.resource_group, "-o", "json"]):
        raise RuntimeError(f"{SCOPE.region} group exists; inspect rather than replay bootstrap")


def validate():
    require_absent_group()
    japan.cli(["bicep", "build", "--file", str(ROOT / "infra/korea-bootstrap.bicep"),
               "--outfile", str(ROOT / f"dist/{STEM}-bootstrap.json")])
    japan.cli(["deployment", "sub", "validate", *bootstrap_args(), "-o", "json"])
    changes = preview(["sub", "what-if", *bootstrap_args()])
    PROOF.write_text(json.dumps({"scope": SCOPE.resource_prefix, "at": time.time(),
                                "fingerprints": fingerprints(), "changes": changes}, indent=2))
    print(f"{SCOPE.region} bootstrap provider validation passed; creation-only isolated scope.", flush=True)


def bootstrap():
    require_proof()
    require_absent_group()
    result = japan.cli(["deployment", "sub", "create", *bootstrap_args(),
                        "--name", f"caldova-{CODE}-bootstrap", "-o", "json"])
    if result["properties"]["provisioningState"] != "Succeeded":
        raise RuntimeError(f"{SCOPE.region} bootstrap did not succeed; inspect before retry")
    print(f"{SCOPE.region} group and isolated credentials vault created.", flush=True)


def allocate(config):
    require_proof()
    group = japan.cli(["group", "show", "--subscription", SCOPE.subscription,
                      "--name", SCOPE.resource_group, "-o", "json"])
    if group["location"] != SCOPE.region or group.get("tags", {}).get("environment") != SCOPE.region:
        raise RuntimeError(f"{SCOPE.region} group ownership/location mismatch")
    existing = japan.cli(["resource", "list", "--subscription", SCOPE.subscription,
                         "-g", SCOPE.resource_group, "--resource-type", "Microsoft.HorizonDb/clusters",
                         "-o", "json"])
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if existing or any(item["name"] == SCOPE.cluster + "-allocation" for item in deployments):
        raise RuntimeError(f"{SCOPE.region} allocation already exists or was attempted; never replay")
    path = ROOT / f"dist/{STEM}-horizon-parameters.local.json"
    try:
        path.write_text(json.dumps({
            "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
            "contentVersion": "1.0.0.0", "parameters": {
                "location": {"value": SCOPE.region}, "clusterName": {"value": SCOPE.cluster},
                "administratorPassword": japan.password_reference(config, SCOPE)}}))
        args = ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
                "--template-file", str(ROOT / "infra/japan-horizon.bicep"),
                "--parameters", "@" + str(path)]
        japan.cli(["deployment", "group", "validate", *args, "-o", "json"])
        preview(["group", "what-if", *args])
        print(f"{SCOPE.region} new-API allocation validation/preview passed; submitting once.", flush=True)
        result = japan.cli(["deployment", "group", "create", *args, "--name",
                            SCOPE.cluster + "-allocation", "-o", "json"])
        if result["properties"]["provisioningState"] != "Succeeded":
            raise RuntimeError(f"{SCOPE.region} allocation did not succeed; inspect actual resources before retry")
        print(f"{SCOPE.region} allocation deployment succeeded; verify actual service health next.", flush=True)
    finally:
        path.unlink(missing_ok=True)


def observe():
    base = SCOPE.resource_prefix + "/providers/Microsoft.HorizonDb/clusters/" + SCOPE.cluster

    def get(suffix):
        return japan.cli(["rest", "--method", "get", "--url",
                          "https://management.azure.com" + base + suffix + "?api-version=" + API,
                          "-o", "json"])

    cluster = get("")
    pool = get("/pools/DefaultPool")
    nodes = get("/pools/DefaultPool/nodes")["value"]
    auth = get("/authentications/passwordMethod")
    rules = get("/pools/DefaultPool/firewallRules")["value"]
    endpoints = get("/endpoints")["value"]
    properties = pool["properties"]
    compute = properties["computeModel"]
    writers = [n for n in nodes if n["properties"]["role"] == "ReadWrite"]
    readers = [n for n in nodes if n["properties"]["role"] == "ReadOnly"]
    zones = {n["properties"]["availabilityZone"] for n in nodes}
    if (cluster["location"] != SCOPE.region
            or cluster["properties"].get("provisioningState") != "Succeeded"
            or cluster["properties"].get("postgreSqlVersion") != "17"
            or cluster["properties"].get("network", {}).get("publicAccess") != "Enabled"
            or properties.get("state") != "Ready"
            or properties.get("provisioningState") != "Succeeded"
            or properties.get("nodeCount") != 2
            or properties.get("highAvailability", {}).get("mode") != "ZoneRedundant"
            or compute != {"type": "Provisioned", "computeProcessor": "Intel",
                           "computeGeneration": 1, "vCores": 8}
            or len(nodes) != 2 or len(writers) != 1 or len(readers) != 1
            or len(zones) != 2 or not zones.issubset({"1", "2", "3"})
            or auth["properties"].get("state") != "Enabled"
            or len(rules) != 1 or any(rules[0]["properties"].get(field) != "0.0.0.0"
                                      for field in ("startIpAddress", "endIpAddress"))):
        raise RuntimeError(f"Actual {SCOPE.region} allocation/HA/authentication/network contract is not verified")
    writer_endpoints = [e["properties"]["fullyQualifiedDomainName"] for e in endpoints
                        if e["properties"].get("role") == "ReadWrite"
                        and e["properties"].get("scope") == "Cluster"]
    if len(writer_endpoints) != 1 or not writer_endpoints[0].endswith(".horizondb.azure.com"):
        raise RuntimeError(f"{SCOPE.region} generated writer endpoint is not verified")
    evidence = {"clusterId": cluster["id"], "region": SCOPE.region, "api": API,
                "compute": compute, "poolState": properties["state"],
                "nodes": [n["properties"] for n in nodes], "writerHost": writer_endpoints[0],
                "passwordAuthentication": "Enabled", "azureServicesOnly": True,
                "sqlConnectivity": "not verified", "observedAt": time.time()}
    (ROOT / f".azure/{STEM}-allocation-proof.json").write_text(json.dumps(evidence, indent=2))
    print(json.dumps(evidence, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "bootstrap", "allocate", "observe"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--environment", choices=("koreacentral", "australiaeast"),
                        default="koreacentral")
    args = parser.parse_args()
    select_environment(args.environment)
    config = {"tenantId": "72f988bf-86f1-41af-91ab-2d7cd011db47"}
    japan.operator(config, SCOPE)
    if args.phase in ("bootstrap", "allocate") and not args.approve:
        raise ValueError(f"{SCOPE.region} provisioning requires explicit --approve after user approval")
    if args.phase == "allocate":
        allocate(config)
    else:
        {"validate": validate, "bootstrap": bootstrap, "observe": observe}[args.phase]()


if __name__ == "__main__":
    main()
