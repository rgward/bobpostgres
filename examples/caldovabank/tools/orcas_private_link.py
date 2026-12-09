"""Isolated Orcas Private Link proof; never touches existing workers or SQL data."""
import argparse
import ipaddress
import json
import time
from types import SimpleNamespace

from tools import japan, japan_foundation, korea_foundation, korea_private_proof
from tools.private_link_probe import MARKER

ROOT = japan.ROOT
SUBSCRIPTION = "5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30"
GROUP = "caldovabank-krc-orcas-pl-rg"
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}"
NETWORK = PREFIX + "/providers/Microsoft.Network/"
CLUSTER = "caldova-bank-krc-orcas-pl"
CLUSTER_ID = PREFIX + "/providers/Microsoft.HorizonDb/clusters/" + CLUSTER
VNET = NETWORK + "virtualNetworks/caldova-proof-vnet"
ENDPOINT = NETWORK + "privateEndpoints/caldova-horizon"
CLIENT = PREFIX + "/providers/Microsoft.ContainerInstance/containerGroups/caldova-private-probe"
ZONE = "e29a367db587.koreacentral.horizondb.azure.com"
HOST = "rw." + ZONE
GENERATED_HOST = CLUSTER + "." + HOST
SOURCES = ("infra/korea-orcas-private-network.bicep", "infra/korea-orcas-private-probe.bicep",
           "infra/private-endpoint.bicep", "tools/orcas_private_link.py",
           "tools/private_link_probe.py", *korea_private_proof.SOURCES)


def path(stage, kind):
    return ROOT / ".azure" / f"orcas-private-{stage}-{kind}.local.json"


def save(stage, kind, value):
    path(stage, kind).write_text(json.dumps(value, indent=2))


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def get(resource, version="2024-05-01"):
    if not resource.lower().startswith(PREFIX.lower() + "/"):
        raise RuntimeError("Private proof ARM read crosses the isolated scope")
    return japan.cli(["rest", "--method", "get", "--subscription", SUBSCRIPTION, "--url",
                      "https://management.azure.com" + resource + "?api-version=" + version,
                      "-o", "json"])


def contract():
    korea_private_proof.select_target("orcas-pmteam")
    summary = korea_private_proof.observe()
    if summary["writerEndpoint"]["fullyQualifiedDomainName"] != GENERATED_HOST:
        raise RuntimeError("Observed writer hostname changed; inspect before network changes")
    return {"writer": GENERATED_HOST, "groupId": summary["writerPrivateLinkResource"]["groupId"],
            "publicAccess": "Disabled"}


def verify_endpoint(endpoint, nics):
    properties = endpoint["properties"]
    connections = properties.get("privateLinkServiceConnections", [])
    if (endpoint.get("id", "").lower() != ENDPOINT.lower()
            or properties.get("provisioningState") != "Succeeded"
            or properties.get("subnet", {}).get("id", "").lower() != (VNET + "/subnets/endpoints").lower()
            or len(connections) != 1):
        raise RuntimeError("Isolated endpoint identity, state or subnet is not verified")
    connection = connections[0]["properties"]
    if (connection.get("privateLinkServiceId", "").lower() != CLUSTER_ID.lower()
            or connection.get("groupIds") != [CLUSTER]
            or connection.get("privateLinkServiceConnectionState", {}).get("status") != "Approved"):
        raise RuntimeError("Exact cluster-writer Private Link connection is not Approved")
    references = {item["id"].lower() for item in properties.get("networkInterfaces", [])}
    if len(references) != 1 or {nic["id"].lower() for nic in nics} != references:
        raise RuntimeError("Private endpoint NIC inventory is incomplete or ambiguous")
    addresses = []
    for nic in nics:
        if not nic["id"].lower().startswith(NETWORK.lower() + "networkinterfaces/"):
            raise RuntimeError("Endpoint NIC crosses the isolated scope")
        if nic["properties"].get("provisioningState") != "Succeeded":
            raise RuntimeError("Private endpoint NIC is not Succeeded")
        for item in nic["properties"].get("ipConfigurations", []):
            configuration = item["properties"]
            link = configuration.get("privateLinkConnectionProperties", {})
            hosts = {name.rstrip(".").lower().replace(
                ".privatelink.horizondb.azure.com", ".horizondb.azure.com")
                for name in link.get("fqdns", [])}
            if (link.get("groupId") != CLUSTER or link.get("requiredMemberName") != CLUSTER
                    or not hosts.intersection({HOST, GENERATED_HOST})):
                raise RuntimeError("NIC does not identify the observed cluster-writer group and hostname")
            address = configuration["privateIPAddress"]
            if ipaddress.ip_address(address) not in ipaddress.ip_network("10.74.1.0/24"):
                raise RuntimeError("Writer NIC address is outside the isolated endpoint subnet")
            addresses.append(address)
    if len(addresses) != 1:
        raise RuntimeError("Exactly one ARM-verified private writer address is required")
    return addresses[0]


def endpoint_evidence():
    endpoint = get(ENDPOINT)
    nics = [get(item["id"]) for item in endpoint["properties"].get("networkInterfaces", [])]
    save("network", "actual", {"endpoint": endpoint, "nics": nics, "observedAt": time.time()})
    return verify_endpoint(endpoint, nics)


def context(stage):
    result = contract()
    if stage == "probe":
        owner = json.loads(path("network", "owner").read_text())
        if owner.get("scope") != PREFIX or owner.get("state") != "Succeeded":
            raise RuntimeError("Original successful isolated network ownership is required")
        result["writerAddress"] = endpoint_evidence()
    return result


def expected_creates(stage):
    if stage == "network":
        zone = NETWORK + "privateDnsZones/privatelink.horizondb.azure.com"
        values = {VNET, NETWORK + "publicIPAddresses/caldova-proof-egress-ip",
                  NETWORK + "natGateways/caldova-proof-egress",
                  NETWORK + "networkSecurityGroups/caldova-proof-client-nsg",
                  ENDPOINT, ENDPOINT + "/privateDnsZoneGroups/default",
                  zone, zone + "/virtualNetworkLinks/caldova-horizon"}
    else:
        zone = NETWORK + "privateDnsZones/" + ZONE
        values = {zone, zone + "/A/rw", zone + "/A/" + CLUSTER + ".rw",
                  zone + "/virtualNetworkLinks/caldova-proof", CLIENT}
    return {value.lower() for value in values}


def check_changes(changes, stage):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Private proof requires an inspectable creation-only preview")
    expected = expected_creates(stage)
    tracking = (PREFIX + "/providers/Microsoft.Resources/deployments/"
                "caldova-orcas-proof-endpoint-resources").lower()
    allowed = expected | ({tracking} if stage == "network" else set())
    created = set()
    for change in changes:
        resource = change["resourceId"].lower()
        if not resource.startswith(PREFIX.lower() + "/"):
            raise RuntimeError("Private proof preview crosses the isolated group")
        if change["changeType"] in ("Ignore", "NoChange"):
            continue
        if change["changeType"] != "Create" or resource not in allowed or resource in created:
            raise RuntimeError("Private proof would mutate an existing or unapproved resource")
        created.add(resource)
    if created & expected != expected:
        raise RuntimeError("Private proof preview is missing the exact new resources")


def require_unattempted(stage):
    if path(stage, "owner").exists():
        raise RuntimeError("Original stage ownership exists; inspect instead of replaying")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SUBSCRIPTION,
                             "-g", GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-" + stage in deployments:
        raise RuntimeError("Stage deployment was already attempted; never replay uncertainty")


def arguments(stage, values):
    args = ["--subscription", SUBSCRIPTION, "-g", GROUP, "--template-file",
            str(ROOT / "infra" / f"korea-orcas-private-{stage}.bicep")]
    if stage == "probe":
        args += ["--parameters", "writerAddress=" + values["writerAddress"]]
    return args


def validate(stage):
    require_unattempted(stage)
    source = fingerprints()
    values = context(stage)
    args = arguments(stage, values)
    for name in ("network", "probe"):
        japan.cli(["bicep", "build", "--file",
                   str(ROOT / "infra" / f"korea-orcas-private-{name}.bicep"),
                   "--outfile", str(ROOT / "dist" / f"korea-orcas-private-{name}.json")])
    validation = japan.cli(["deployment", "group", "validate", *args, "-o", "json"])
    if validation.get("error"):
        raise RuntimeError("Private proof provider validation failed")
    preview = japan.cli(["deployment", "group", "what-if", *args,
                        "--no-pretty-print", "-o", "json"])
    check_changes(preview.get("changes"), stage)
    if fingerprints() != source:
        raise RuntimeError("Private proof sources changed during validation")
    save(stage, "validation", {"scope": PREFIX, "at": time.time(), "fingerprints": source,
                              "context": values, "changes": preview["changes"]})
    print(f"{stage}: exact creation-only validation passed; nothing deployed.", flush=True)


def require_proof(stage):
    proof = json.loads(path(stage, "validation").read_text())
    if (proof.get("scope") != PREFIX or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 3600):
        raise RuntimeError("Fresh source-bound private proof validation is required")
    check_changes(proof.get("changes"), stage)
    if proof.get("context") != context(stage):
        raise RuntimeError("Validated writer contract/address changed; validate again")
    return proof


def verify_report(content, address):
    lines = [line[len(MARKER):] for line in content.splitlines() if line.startswith(MARKER)]
    if len(lines) != 1:
        raise RuntimeError("One complete private-client TLS proof is required")
    report = json.loads(lines[0])
    if (report.get("host") != HOST or report.get("resolvedAddresses") != [address]
            or report.get("peerAddress") != address
            or ipaddress.ip_address(report.get("sourceAddress", "")) not in ipaddress.ip_network(
                "10.74.2.0/24")
            or report.get("tlsVersion") not in ("TLSv1.2", "TLSv1.3")
            or report.get("certificateVerified") is not True
            or report.get("postgresSslRequestAccepted") is not True
            or report.get("sqlConnectivity") != "not tested"):
        raise RuntimeError("Private-client DNS, peer, source or verified PostgreSQL TLS proof failed")
    return report


def observe(stage):
    values = context(stage)
    address = values.get("writerAddress") or endpoint_evidence()
    if stage == "network":
        print(json.dumps({"endpointApproved": True, "writerAddress": address,
                          "privateClientConnectivity": "not tested"}), flush=True)
        return
    client = get(CLIENT, "2023-05-01")
    properties = client["properties"]
    if (client["id"].lower() != CLIENT.lower()
            or properties.get("provisioningState") != "Succeeded"
            or [entry["id"].lower() for entry in properties.get("subnetIds", [])] != [
                (VNET + "/subnets/probe").lower()]
            or (properties.get("ipAddress") or {}).get("type") == "Public"
            or properties.get("restartPolicy") != "Never"):
        raise RuntimeError("One-shot private client identity/state/subnet is not verified")
    containers = properties.get("containers", [])
    if len(containers) != 1 or containers[0].get("name") != "probe":
        raise RuntimeError("Exactly one expected private probe container is required")
    state = containers[0]["properties"]["instanceView"]["currentState"]
    save("probe", "actual", {"client": client, "observedAt": time.time()})
    if state.get("state") == "Terminated":
        logs = get(CLIENT + "/containers/probe/logs", "2023-05-01")
        save("probe", "actual", {"client": client, "logs": logs, "observedAt": time.time()})
    if state.get("state") != "Terminated" or state.get("exitCode") != 0:
        raise RuntimeError("Private probe has not terminated successfully; inspect its original logs")
    report = verify_report(logs["content"], address)
    save("probe", "verified", {"scope": PREFIX, "observedAt": time.time(),
                               "writerAddress": address, "publicAccess": "Disabled",
                               "privateLinkConnectivity": "verified", "report": report})
    print(json.dumps(report, indent=2), flush=True)


def provision(stage):
    proof = require_proof(stage)
    require_unattempted(stage)
    owner = {"scope": PREFIX, "stage": stage, "fingerprints": proof["fingerprints"],
             "context": proof["context"], "submittedAt": time.time()}
    with path(stage, "owner").open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    result = japan.cli(["deployment", "group", "create", *arguments(stage, proof["context"]),
                        "--name", "caldova-orcas-private-" + stage, "-o", "json"])
    owner.update(state=result["properties"]["provisioningState"],
                 correlationId=result["properties"].get("correlationId"))
    save(stage, "owner", owner)
    if owner["state"] != "Succeeded":
        raise RuntimeError("Original private stage did not succeed; inspect, never replay")
    observe(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "provision", "observe"))
    parser.add_argument("stage", choices=("network", "probe"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    if args.phase == "provision" and not args.approve:
        raise ValueError("Exact isolated network/client deployment approval is required")
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=SUBSCRIPTION))
    {"validate": validate, "provision": provision, "observe": observe}[args.phase](args.stage)


if __name__ == "__main__":
    main()
