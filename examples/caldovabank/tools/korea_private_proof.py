"""Separate empty Korea allocation; no endpoint, DNS, authentication or data changes."""
import argparse
import json
import time
from types import SimpleNamespace

from tools import japan, japan_foundation, korea_foundation

ROOT = japan.ROOT
TARGET = "azure-sql"
SUBSCRIPTION = "0efc44aa-c965-420f-aac4-fff305dbcc97"
GROUP = "caldovabank-krc-pl-rg"
CLUSTER = "caldova-bank-krc-pl"
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}"
CLUSTER_ID = PREFIX + "/providers/Microsoft.HorizonDb/clusters/" + CLUSTER
PROOF = ROOT / ".azure/korea-private-proof-validation.local.json"
OWNER = ROOT / ".azure/korea-private-proof-owner.local.json"
ACTUAL = ROOT / ".azure/korea-private-proof-allocation.local.json"
DEPLOYMENT = "caldova-krc-pl-proof"
API = "2026-10-01-preview"
SOURCES = ("infra/korea-private-proof-group.bicep", "infra/korea-private-proof.bicep",
           "tools/korea_private_proof.py", "tools/japan.py", "tools/japan_foundation.py")


def select_target(target):
    global TARGET, SUBSCRIPTION, GROUP, CLUSTER, PREFIX, CLUSTER_ID, PROOF, OWNER, ACTUAL, DEPLOYMENT
    if target not in ("azure-sql", "orcas-pmteam"):
        raise ValueError("Select an explicitly supported private proof subscription")
    TARGET = target
    orcas = target == "orcas-pmteam"
    SUBSCRIPTION = ("5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30" if orcas
                    else "0efc44aa-c965-420f-aac4-fff305dbcc97")
    GROUP = "caldovabank-krc-orcas-pl-rg" if orcas else "caldovabank-krc-pl-rg"
    CLUSTER = "caldova-bank-krc-orcas-pl" if orcas else "caldova-bank-krc-pl"
    PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}"
    CLUSTER_ID = PREFIX + "/providers/Microsoft.HorizonDb/clusters/" + CLUSTER
    stem = "korea-private-proof-orcas" if orcas else "korea-private-proof"
    PROOF = ROOT / ".azure" / f"{stem}-validation.local.json"
    OWNER = ROOT / ".azure" / f"{stem}-owner.local.json"
    ACTUAL = ROOT / ".azure" / f"{stem}-allocation.local.json"
    DEPLOYMENT = "caldova-krc-orcas-pl-proof" if orcas else "caldova-krc-pl-proof"


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def arguments():
    return ["--subscription", SUBSCRIPTION, "--location", "koreacentral",
            "--template-file", str(ROOT / "infra/korea-private-proof-group.bicep"),
            "--parameters", "target=" + TARGET]


def check_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("New private proof requires an inspectable deployment preview")
    expected = {value.lower() for value in (PREFIX, CLUSTER_ID, CLUSTER_ID + "/pools/benchmark")}
    tracking = (PREFIX + "/providers/Microsoft.Resources/deployments/" + (
        "caldova-krc-orcas-pl-allocation" if TARGET == "orcas-pmteam"
        else "caldova-krc-pl-allocation")).lower()
    created = set()
    for change in changes:
        resource = change.get("resourceId", "").lower()
        if not resource.startswith(f"/subscriptions/{SUBSCRIPTION}/".lower()):
            raise RuntimeError("Private proof preview crosses the approved subscription")
        if change.get("changeType") in ("Ignore", "NoChange"):
            continue
        if (change.get("changeType") != "Create" or resource not in expected | {tracking}
                or resource in created):
            raise RuntimeError("Private proof preview would change an existing or unapproved resource")
        created.add(resource)
    if created - {tracking} != expected:
        raise RuntimeError("Private proof preview does not show the exact new group, cluster and pool")


def require_absent():
    if OWNER.exists():
        raise RuntimeError("Original proof allocation ownership exists; inspect instead of replaying")
    if TARGET == "orcas-pmteam":
        feature = japan.cli([
            "feature", "show", "--subscription", SUBSCRIPTION, "--namespace", "Microsoft.HorizonDB",
            "--name", "enableHorizonDBPrivateEndpoints_private", "--query", "properties.state",
            "-o", "json",
        ])
        if feature != "Registered":
            raise RuntimeError("Orcas Private Link preview registration is not verified Registered")
    if japan.cli(["group", "exists", "--subscription", SUBSCRIPTION, "--name", GROUP, "-o", "json"]):
        raise RuntimeError("New proof group already exists; inspect instead of replaying allocation")
    deployments = japan.cli(["deployment", "sub", "list", "--subscription", SUBSCRIPTION,
                             "--query", "[].name", "-o", "json"])
    if DEPLOYMENT in deployments:
        raise RuntimeError("New proof allocation was already attempted; inspect the original operation")


def validate():
    source = fingerprints()
    require_absent()
    for name in ("korea-private-proof", "korea-private-proof-group"):
        japan.cli(["bicep", "build", "--file", str(ROOT / "infra" / (name + ".bicep")),
                   "--outfile", str(ROOT / "dist" / (name + ".json"))])
    result = japan.cli(["deployment", "sub", "validate", *arguments(), "-o", "json"])
    if result.get("error"):
        raise RuntimeError("Provider validation rejected the separate private proof")
    preview = japan.cli(["deployment", "sub", "what-if", *arguments(),
                        "--no-pretty-print", "-o", "json"])
    check_changes(preview.get("changes"))
    if source != fingerprints():
        raise RuntimeError("Private proof sources changed during validation; validate again")
    proof = {"scope": PREFIX, "at": time.time(), "fingerprints": source,
             "changes": preview["changes"], "api": "2026-10-01-preview",
             "publicAccess": "Disabled", "privateLink": "not deployed or proven"}
    PROOF.write_text(json.dumps(proof, indent=2))
    print("New empty Korea cluster provider validation and creation-only preview passed. "
          "Nothing deployed; Private Link and SQL remain unproven.", flush=True)


def require_proof():
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != PREFIX or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 3600):
        raise RuntimeError("Fresh source-bound empty-cluster validation is required")
    check_changes(proof.get("changes"))
    return proof


def allocation_evidence(values):
    cluster, pool = values["cluster"], values["pool"]
    properties = pool["properties"]
    nodes = values["nodes"]["value"]
    expected_pool = CLUSTER_ID + "/pools/benchmark"
    if (cluster.get("id", "").lower() != CLUSTER_ID.lower()
            or pool.get("id", "").lower() != expected_pool.lower()
            or cluster.get("location") != "koreacentral"
            or cluster["properties"].get("state") != "Ready"
            or cluster["properties"].get("provisioningState") != "Succeeded"
            or cluster["properties"].get("postgreSqlVersion") != "17"
            or cluster["properties"].get("network", {}).get("publicAccess") != "Disabled"
            or cluster["properties"].get("readWritePool", {}).get(
                "designatedPoolResourceId", "").lower() != expected_pool.lower()
            or properties.get("computeModel") != {
                "type": "Provisioned", "computeProcessor": "Intel", "computeGeneration": 1, "vCores": 8}):
        raise RuntimeError("Actual private-only eight-core named writer pool is not verified")
    writers, readers = japan_foundation.validate_horizon_nodes(
        nodes, pool, True, {node["properties"].get("availabilityZone") for node in nodes})
    zones = {node["properties"].get("availabilityZone") for node in nodes}
    if len(zones) != 2 or not zones.issubset({"1", "2", "3"}):
        raise RuntimeError("Actual two-node cross-zone allocation is not verified")
    endpoints = [entry for entry in values["endpoints"]["value"]
                 if entry["properties"].get("scope") == "Cluster"
                 and entry["properties"].get("role") == "ReadWrite"
                 and entry["properties"].get("associatedResourceId", "").lower() == CLUSTER_ID.lower()]
    groups = [entry["properties"] for entry in values["privateLinkResources"]["value"]
              if entry["properties"].get("groupId") == CLUSTER]
    if (len(endpoints) != 1
            or not endpoints[0]["properties"].get("fullyQualifiedDomainName", "").endswith(
                ".koreacentral.horizondb.azure.com")
            or len(groups) != 1 or groups[0].get("requiredMembers") != [CLUSTER]
            or groups[0].get("requiredZoneNames") != ["privatelink.horizondb.azure.com"]):
        raise RuntimeError("Cluster-writer Private Link contract is absent or ambiguous; do not guess")
    return {"clusterId": CLUSTER_ID, "allocationVerified": True,
            "primaryZone": writers[0]["properties"]["availabilityZone"],
            "standbyZone": readers[0]["properties"]["availabilityZone"],
            "writerEndpoint": endpoints[0]["properties"],
            "writerPrivateLinkResource": groups[0], "privateLinkConnectivity": "not tested",
            "sqlConnectivity": "not tested"}


def observe():
    values = {"scope": PREFIX, "observedAt": time.time()}
    for key, suffix in (("cluster", ""), ("pool", "/pools/benchmark"),
                        ("nodes", "/pools/benchmark/nodes"), ("endpoints", "/endpoints"),
                        ("privateLinkResources", "/privateLinkResources")):
        values[key] = japan.cli([
            "rest", "--method", "get", "--subscription", SUBSCRIPTION, "--url",
            "https://management.azure.com" + CLUSTER_ID + suffix + "?api-version=" + API,
            "-o", "json",
        ])
        ACTUAL.write_text(json.dumps(values, indent=2))
    summary = allocation_evidence(values)
    values["verification"] = summary
    ACTUAL.write_text(json.dumps(values, indent=2))
    print(json.dumps(summary, indent=2), flush=True)
    return summary


def provision():
    proof = require_proof()
    require_absent()
    owner = {"scope": PREFIX, "deployment": DEPLOYMENT,
             "fingerprints": proof["fingerprints"], "submittedAt": time.time()}
    with OWNER.open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    print("Submitting the approved empty-cluster allocation once; no Private Link or SQL proof yet.",
          flush=True)
    result = japan.cli(["deployment", "sub", "create", *arguments(),
                        "--name", DEPLOYMENT, "-o", "json"])
    owner.update(state=result["properties"]["provisioningState"],
                 correlationId=result["properties"].get("correlationId"))
    OWNER.write_text(json.dumps(owner, indent=2))
    if owner["state"] != "Succeeded":
        raise RuntimeError("Original empty-cluster deployment did not succeed; inspect, never replay")
    observe()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "provision", "observe"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--target", choices=("azure-sql", "orcas-pmteam"), default="azure-sql")
    args = parser.parse_args()
    if args.phase == "provision" and not args.approve:
        raise ValueError("Exact separate empty-cluster deployment approval is required")
    select_target(args.target)
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=SUBSCRIPTION))
    {"validate": validate, "provision": provision, "observe": observe}[args.phase]()


if __name__ == "__main__":
    main()
