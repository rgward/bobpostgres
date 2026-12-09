"""Read observed ARM topology; never infer a deployed configuration from UI defaults."""
import json
import ipaddress
import os
import urllib.request

from app.protocol import HA_ENABLED
from app.environment import current


def private_writer_endpoint(endpoint, nics, scope=None):
    scope = scope or current()
    expected = scope.resource_prefix + "/providers/Microsoft.Network/privateEndpoints/caldova-horizon"
    properties = endpoint.get("properties", endpoint)
    connections = properties.get("privateLinkServiceConnections", [])
    orcas = scope.resource_group == "caldovabank-krc-orcas-pl-rg"
    subnet = scope.resource_prefix + "/providers/Microsoft.Network/virtualNetworks/" + (
        "caldova-proof-vnet" if orcas else "caldova-vnet") + "/subnets/endpoints"
    cluster = scope.resource_prefix + "/providers/Microsoft.HorizonDB/clusters/" + scope.cluster
    if (endpoint.get("id", "").lower() != expected.lower()
            or properties.get("provisioningState") != "Succeeded"
            or properties.get("subnet", {}).get("id", "").lower() != subnet.lower()
            or len(connections) != 1):
        raise RuntimeError("Private endpoint scope, subnet or provisioning is not verified")
    connection = connections[0].get("properties", connections[0])
    if (connection.get("privateLinkServiceId", "").lower() != cluster.lower()
            or connection.get("groupIds") != [scope.cluster if orcas else "DefaultPool"]
            or connection.get("privateLinkServiceConnectionState", {}).get("status") != "Approved"):
        raise RuntimeError("Private endpoint is not approved for the exact Horizon pool")
    references = {item["id"].lower() for item in properties.get("networkInterfaces", [])}
    if not references or {nic.get("id", "").lower() for nic in nics} != references:
        raise RuntimeError("Private endpoint NIC inventory is incomplete")
    addresses = []
    for nic in nics:
        scope.check_resource(nic["id"])
        for item in nic.get("properties", nic).get("ipConfigurations", []):
            configuration = item.get("properties", item)
            link = configuration.get("privateLinkConnectionProperties", {})
            if (link.get("groupId") != (scope.cluster if orcas else "DefaultPool")
                    or link.get("requiredMemberName") != (scope.cluster if orcas else "rw")):
                continue
            hosts = {
                name.rstrip(".").lower().replace(".privatelink.horizondb.azure.com",
                                                ".horizondb.azure.com")
                for name in link.get("fqdns", [])
            }
            if scope.horizon_public_host not in hosts:
                raise RuntimeError("Private writer NIC does not identify the pinned Horizon hostname")
            address = configuration.get("privateIPAddress", "")
            try:
                valid = (address == "10.74.1.4" if orcas else
                         ipaddress.ip_address(address) in ipaddress.ip_network("10.42.3.0/24"))
            except ValueError:
                valid = False
            if not valid:
                raise RuntimeError("Private writer address is outside the approved endpoint subnet")
            addresses.append(address)
    if len(addresses) != 1:
        raise RuntimeError("Exactly one service-provided private writer address is required")
    return {"id": expected, "verified": True, "addresses": addresses,
            "groupId": scope.cluster if orcas else "DefaultPool"}


def arm_get(store, resource_id, version):
    current().check_resource(resource_id)
    token = store.credential.get_token("https://management.azure.com/.default").token
    request = urllib.request.Request(
        f"https://management.azure.com{resource_id}?api-version={version}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def observed_private_writer(store):
    endpoint = arm_get(
        store, current().resource_prefix + "/providers/Microsoft.Network/privateEndpoints/caldova-horizon",
        "2024-05-01",
    )
    nics = [arm_get(store, item["id"], "2024-05-01")
            for item in endpoint["properties"]["networkInterfaces"]]
    return private_writer_endpoint(endpoint, nics)


def validate_horizon_replicas(replicas, ha_enabled):
    writers = [r for r in replicas if r["properties"].get("role") == "ReadWrite"]
    readers = [r for r in replicas if r["properties"].get("role") == "Read"]
    if (len(writers) != 1 or len(replicas) != (2 if ha_enabled else 1)
            or any(r["properties"].get("status") != "Succeeded" for r in replicas)
            or (ha_enabled and (len(readers) != 1 or {
                r["properties"].get("availabilityZone") for r in replicas
            } != {"1", "2"}))):
        raise RuntimeError("HorizonDB healthy approved primary/standby topology is not verified")
    return writers, readers


def validate_horizon_nodes(nodes, pool, ha_enabled, zones):
    properties = pool["properties"]
    writers = [node for node in nodes if node["properties"].get("role") == "ReadWrite"]
    readers = [node for node in nodes if node["properties"].get("role") == "ReadOnly"]
    expected = 2 if ha_enabled else 1
    if (properties.get("provisioningState") != "Succeeded" or properties.get("state") != "Ready"
            or properties.get("nodeCount") != expected or len(nodes) != expected
            or len(writers) != 1
            or properties.get("highAvailability", {}).get("mode") != (
                "ZoneRedundant" if ha_enabled else "Disabled")
            or (ha_enabled and (len(readers) != 1 or {
                node["properties"].get("availabilityZone") for node in nodes
            } != set(zones)))):
        raise RuntimeError("HorizonDB healthy approved primary/standby topology is not verified")
    return writers, readers


def hardware(store, target):
    if target == "selfhost":
        report = store.read("health/database.json", {})
        import time
        if time.time() - report.get("observed_at", 0) > 120:
            raise RuntimeError("Database hardware report stale")
        return report
    new_api = current().region != "centralus"
    cluster = arm_get(store, os.environ["HORIZON_ID"],
                      "2026-10-01-preview" if new_api else "2026-01-20-preview")
    pool = arm_get(store, os.environ["HORIZON_ID"] + "/pools/DefaultPool", "2026-10-01-preview")
    replicas = arm_get(store, os.environ["HORIZON_ID"] + "/pools/DefaultPool/" + (
        "nodes" if new_api else "replicas"),
                       "2026-10-01-preview")["value"]
    writers, readers = (validate_horizon_nodes(replicas, pool, HA_ENABLED, current().zones[:2]) if new_api
                       else validate_horizon_replicas(replicas, HA_ENABLED))
    network = cluster["properties"]["network"]
    public_access = network.get("publicAccess" if new_api else "publicNetworkAccess")
    firewall_rules = arm_get(
        store, os.environ["HORIZON_ID"] + "/pools/DefaultPool/firewallRules",
        "2026-10-01-preview" if new_api else "2026-01-20-preview",
    )["value"]
    azure_services_allowed = (
        len(firewall_rules) == 1
        and firewall_rules[0]["properties"].get("startIpAddress") == "0.0.0.0"
        and firewall_rules[0]["properties"].get("endIpAddress") == "0.0.0.0"
    )
    if public_access != "Enabled" or not azure_services_allowed:
        raise RuntimeError("HorizonDB requires public access with only the approved Azure-services rule")
    private_endpoint = {}
    if current().horizon_private_link:
        private_endpoint = observed_private_writer(store)
    properties = pool["properties"]
    compute = properties["computeModel"]
    # Captured from the current provider by Bootstrap; avoids subscription-wide worker Reader.
    capabilities = store.read("bootstrap/capabilities.json")
    if not capabilities:
        raise RuntimeError("No provider capability evidence")
    processors = [
        processor for region in capabilities["value"] if region["location"] == current().region
        for processor in region["poolCapabilities"]["supportedProcessors"]
    ]
    sizes = [
        size for processor in processors if processor["name"] == compute["computeProcessor"]
        for generation in processor["supportedGenerations"]
        if ("computeGeneration" not in compute
            or generation["computeGeneration"] == compute["computeGeneration"])
        for model in generation["supportedComputeModels"] if model["type"] == compute["type"]
        for size in model["supportedComputeSizes"] if size["vCores"] == compute["vCores"]
    ]
    if len(sizes) != 1 or cluster["location"] != current().region:
        raise RuntimeError("Unknown hardware/region")
    return {
        "cores": compute["vCores"], "cpu_vendor": compute["computeProcessor"],
        "memory_gib": sizes[0]["memoryPerVCoreInMb"] * compute["vCores"] / 1024,
        "replicas": len(replicas) - 1,
        "compute_ha": HA_ENABLED,
        **({"ha": {
            "healthy": True,
            "primary_zone": writers[0]["properties"]["availabilityZone"],
            "standby_zone": readers[0]["properties"]["availabilityZone"],
            "storage": "Shared zone-resilient data/WAL",
        }} if HA_ENABLED else {}),
        "network": {
            "publicAccess": public_access,
            "azureServicesAllowed": azure_services_allowed,
            **({"privateEndpoint": private_endpoint} if private_endpoint else {}),
        },
        "storage": "Service-managed zone-redundant storage/WAL",
        "compute_model": compute,
    }
