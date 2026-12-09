"""Single approved same-cluster route diagnostic, with explicit private-only closure."""
import argparse
import copy
import hashlib
import ipaddress
import json
import socket
import time

from tools import japan, japan_foundation, korea_foundation, orcas_private_link as link
from tools import orcas_private_sql as secure, route_latency_probe as probe

ROOT = japan.ROOT
RULE = link.CLUSTER_ID + "/pools/benchmark/firewallRules/CaldovaRouteComparisonEgress"
CLIENT = link.PREFIX + "/providers/Microsoft.ContainerInstance/containerGroups/caldova-route-latency"
NAT = "52.141.1.16"
CONTINUATION = False
TLS_REPAIR = False
SOURCES = ("infra/korea-orcas-route-control.bicep", "infra/korea-orcas-route-client.bicep",
           "tools/orcas_route_latency.py", "tools/route_latency_probe.py", *secure.SOURCES)


def path(kind):
    prefix = ("orcas-route-latency-tls-repair" if TLS_REPAIR else
              "orcas-route-latency-continuation" if CONTINUATION else "orcas-route-latency")
    return ROOT / ".azure" / f"{prefix}-{kind}.local.json"


def deployment_stage(stage):
    return ("route-tls-repair-" if TLS_REPAIR else
            "route-continuation-" if CONTINUATION else "route-") + stage


def save(kind, value):
    path(kind).write_text(json.dumps(value, indent=2))


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def rules():
    return link.get(link.CLUSTER_ID + "/pools/benchmark/firewallRules", "2026-10-01-preview")["value"]


def snapshot(cluster):
    # This preview API otherwise reports deletions of omitted service-returned properties.
    properties = json.loads(json.dumps(cluster["properties"]))
    properties.pop("provisioningState", None)
    return {"tags": cluster.get("tags", {}), "properties": properties}


def inspect(public):
    cluster = link.get(link.CLUSTER_ID, "2026-10-01-preview")
    pool = link.get(link.CLUSTER_ID + "/pools/benchmark", "2026-10-01-preview")
    nodes = link.get(link.CLUSTER_ID + "/pools/benchmark/nodes", "2026-10-01-preview")["value"]
    expected = "Enabled" if public else "Disabled"
    save("readiness", {"scope": link.PREFIX, "observedAt": time.time(),
                       "expectedPublicAccess": expected, "cluster": snapshot(cluster),
                       "pool": {"id": pool["id"], "properties": pool["properties"]},
                       "nodes": nodes})
    if (cluster["id"].lower() != link.CLUSTER_ID.lower()
            or cluster["properties"].get("state") != "Ready"
            or cluster["properties"].get("postgreSqlVersion") != "17"
            or cluster["properties"].get("network", {}).get("publicAccess") != expected
            or cluster["properties"].get("readWritePool", {}).get(
                "designatedPoolResourceId", "").lower() != (link.CLUSTER_ID + "/pools/benchmark").lower()
            or pool["properties"].get("computeModel") != {
                "type": "Provisioned", "computeProcessor": "Intel", "computeGeneration": 1, "vCores": 8}):
        raise RuntimeError("Same-cluster approved public mode/PG17/eight-core writer is not verified")
    writers, readers = japan_foundation.validate_horizon_nodes(nodes, pool, True, {"2", "3"})
    if (writers[0]["properties"]["availabilityZone"] != "3"
            or readers[0]["properties"]["availabilityZone"] != "2"):
        raise RuntimeError("Writer/standby placement changed; route diagnostic is invalid")
    actual_rules = rules()
    if public:
        verify_rule(actual_rules)
    elif actual_rules:
        raise RuntimeError("Baseline must be private-only with no firewall rules")
    nat = link.get(link.NETWORK + "publicIPAddresses/caldova-proof-egress-ip")["properties"]
    if nat.get("provisioningState") != "Succeeded" or nat.get("ipAddress") != NAT:
        raise RuntimeError("Dedicated approved NAT address changed")
    public_addresses = {entry[4][0] for entry in socket.getaddrinfo(
        link.GENERATED_HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)}
    if len(public_addresses) != 1 or not all(ipaddress.ip_address(a).is_global for a in public_addresses):
        raise RuntimeError("Published service-generated public writer address is absent or ambiguous")
    root = snapshot(cluster)
    root["properties"]["network"]["publicAccess"] = "Disabled"
    original = json.loads(secure.path("auth", "owner").read_text())
    encrypted = secure.credential_path().read_bytes()
    credential = hashlib.sha256(encrypted).hexdigest()
    if (original.get("scope") != link.PREFIX or original.get("state") != "Succeeded"
            or original.get("context", {}).get("credentialFingerprint") != credential):
        raise RuntimeError("Original successful authentication and unchanged protected credential required")
    return {"baseline": root, "privateAddress": link.endpoint_evidence(),
            "publicAddress": next(iter(public_addresses)), "credentialFingerprint": credential}


def verify_rule(values):
    if (len(values) != 1 or values[0].get("id", "").lower() != RULE.lower()
            or any(values[0]["properties"].get(key) != NAT for key in (
                "startIpAddress", "endIpAddress"))):
        raise RuntimeError("Public mode must allow only the exact owned NAT /32 rule")


def check_changes(changes, stage):
    expected = {CLIENT.lower(): "Modify" if TLS_REPAIR else "Create"} if stage == "client" else {
        link.CLUSTER_ID.lower(): "Modify"}
    if stage == "open":
        expected[RULE.lower()] = "Create"
    changed = {}
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Route experiment requires an inspectable provider preview")
    for change in changes:
        resource = change["resourceId"].lower()
        if not resource.startswith(link.PREFIX.lower() + "/"):
            raise RuntimeError("Route preview crosses the new proof group")
        if change["changeType"] in ("Ignore", "NoChange"):
            continue
        if resource not in expected or change["changeType"] != expected[resource] or resource in changed:
            raise RuntimeError("Route preview contains an unapproved mutation")
        if resource == link.CLUSTER_ID.lower():
            delta = change.get("delta", [])
            if (len(delta) != 1 or delta[0].get("path") != "properties.network.publicAccess"
                    or delta[0].get("before") != ("Disabled" if stage == "open" else "Enabled")
                    or delta[0].get("after") != ("Enabled" if stage == "open" else "Disabled")):
                raise RuntimeError("Cluster update changes more than the approved publicAccess flag")
        changed[resource] = change["changeType"]
    if changed != expected:
        raise RuntimeError("Route preview does not show the exact approved changes")


def compile_templates():
    for name in ("control", "client"):
        japan.cli(["bicep", "build", "--file", str(ROOT / "infra" / f"korea-orcas-route-{name}.bicep"),
                   "--outfile", str(ROOT / "dist" / f"korea-orcas-route-{name}.json")])


def templates():
    return {name: json.loads((ROOT / "dist" / f"korea-orcas-route-{name}.json").read_text())
            for name in ("control", "client")}


def template_fingerprints(values):
    return {name: secure.template_fingerprint({"properties": {"template": value}})
            for name, value in values.items()}


def control_body(template, baseline, enabled):
    return {"properties": {"mode": "Incremental", "template": template, "parameters": {
        "enablePublic": {"value": enabled}, "clusterTags": {"value": baseline["tags"]},
        "clusterProperties": {"value": baseline["properties"]}}}}


def client_body(template, context):
    encrypted = secure.credential_path().read_bytes()
    if hashlib.sha256(encrypted).hexdigest() != context["credentialFingerprint"]:
        raise RuntimeError("Protected credential changed; no rotation permitted")
    return {"properties": {"mode": "Incremental", "template": template, "parameters": {
        "administratorPassword": {"value": secure.crypt(encrypted, False).decode()},
        "privateAddress": {"value": context["privateAddress"]},
        "publicAddress": {"value": context["publicAddress"]}}}}


def preview(arm, stage, payload):
    validation = arm.deployment(deployment_stage(stage), "validate", payload)
    if validation.get("properties", {}).get("error"):
        raise RuntimeError("Route provider validation failed")
    result = arm.deployment(deployment_stage(stage), "whatIf", {
        "properties": {**payload["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = result.get("properties", {}).get("changes")
    check_changes(changes, stage)
    return [{"resourceId": item["resourceId"], "changeType": item["changeType"],
             **({"delta": item["delta"]} if item.get("delta") else {})}
            for item in changes if item["changeType"] not in ("Ignore", "NoChange")]


def require_unattempted():
    if path("owner").exists():
        raise RuntimeError("Original route diagnostic owner exists; inspect, never replay")
    names = japan.cli(["deployment", "group", "list", "--subscription", link.SUBSCRIPTION,
                       "-g", link.GROUP, "--query", "[].name", "-o", "json"])
    if any("caldova-orcas-private-" + deployment_stage(stage) in names
           for stage in ("open", "client", "close")):
        raise RuntimeError("Route diagnostic was already attempted; never replay")
    resources = japan.cli(["resource", "list", "--subscription", link.SUBSCRIPTION,
                           "-g", link.GROUP, "--query", "[].id", "-o", "json"])
    client_exists = CLIENT.lower() in {item.lower() for item in resources}
    if client_exists and not TLS_REPAIR:
        raise RuntimeError("Diagnostic client already exists; no implicit replacement")
    if CONTINUATION:
        original_path = ROOT / ".azure" / "orcas-route-latency-owner.local.json"
        original = json.loads(original_path.read_text())
        if (original.get("scope") != link.PREFIX or original.get("restored") is not True
                or set(original.get("operations", {})) != {"open"}
                or original["operations"]["open"].get("state") != "Succeeded"
                or original.get("ruleDeleteSubmitted") is not True):
            raise RuntimeError("Continuation requires the inspected closed original pre-client failure")
    if TLS_REPAIR:
        if not client_exists:
            raise RuntimeError("TLS repair requires the original owned terminated diagnostic client")
        previous = json.loads((ROOT / ".azure" / "orcas-route-latency-continuation-owner.local.json").read_text())
        evidence = json.loads((ROOT / ".azure" / "orcas-route-latency-continuation-tls-result.local.json").read_text())
        raw = json.loads((ROOT / ".azure" / "orcas-route-latency-continuation-raw.local.json").read_text())
        current = link.get(CLIENT, "2023-05-01")
        current_state = current["properties"]["containers"][0]["properties"]["instanceView"]["currentState"]
        if (previous.get("scope") != link.PREFIX or not previous.get("restored")
                or previous.get("operations", {}).get("client", {}).get("state") != "Succeeded"
                or evidence.get("scope") != link.PREFIX or not evidence.get("privateOnlyBaselineUnchanged")
                or evidence.get("state", {}).get("exitCode") != 0
                or current.get("id", "").lower() != CLIENT.lower()
                or current_state != evidence["state"]
                or probe.BLOCK in raw["content"] or probe.FINAL in raw["content"]):
            raise RuntimeError("TLS repair requires the unchanged closed pre-measurement failure and TLS proof")
        lines = [line[len("CALDOVA_ROUTE_TLS="):] for line in evidence["content"].splitlines()
                 if line.startswith("CALDOVA_ROUTE_TLS=")]
        if len(lines) != 1:
            raise RuntimeError("Exactly one original TLS diagnostic proof required")
        full, alias = json.loads(lines[0])
        if (full.get("host") != link.GENERATED_HOST or full.get("verifyCode") != 62
                or full.get("certificateVerified") is not False
                or alias.get("host") != link.HOST or alias.get("certificateVerified") is not True
                or alias.get("peerAddress") != previous["context"]["privateAddress"]):
            raise RuntimeError("TLS repair is limited to the proven generated-name mismatch")


def validate(arm):
    require_unattempted()
    source = fingerprints()
    context = inspect(False)
    compile_templates()
    compiled = templates()
    control, client = compiled["control"], compiled["client"]
    changes = preview(arm, "open", control_body(control, context["baseline"], True))
    client_changes = preview(arm, "client", client_body(client, context))
    closed = arm.deployment(deployment_stage("close"), "validate",
                            control_body(control, context["baseline"], False))
    if closed.get("properties", {}).get("error"):
        raise RuntimeError("Private-only restoration template validation failed")
    if fingerprints() != source or inspect(False) != context:
        raise RuntimeError("Route source or immutable experiment context changed during validation")
    save("validation", {"scope": link.PREFIX, "at": time.time(), "fingerprints": source,
                        "context": context, "controlTemplate": control, "clientTemplate": client,
                        "templateFingerprints": template_fingerprints(compiled),
                        "changes": changes, "clientChanges": client_changes})
    print("Approved route open/client/restore provider validation passed; nothing changed.", flush=True)


def deploy(arm, owner, stage, payload):
    if stage in owner["operations"]:
        raise RuntimeError("Original route operation already submitted; inspect instead of replaying")
    owner["operations"][stage] = {"submittedAt": time.time()}
    save("owner", owner)
    arm.deployment(deployment_stage(stage), "", payload)
    deadline = time.monotonic() + 1200
    while True:
        result = arm.deployment(deployment_stage(stage), "")
        properties = result["properties"]
        if properties["provisioningState"] in ("Succeeded", "Failed", "Canceled"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original route deployment timed out; do not replay")
        time.sleep(5)
    owner["operations"][stage].update(
        state=properties["provisioningState"], correlationId=properties.get("correlationId"))
    save("owner", owner)
    if properties["provisioningState"] != "Succeeded":
        raise RuntimeError("Original route deployment failed; restoration still required")


def update_public_access(arm, owner, enabled):
    stage = "patch-open" if enabled else "patch-close"
    if stage in owner["operations"]:
        raise RuntimeError("Original network update already submitted; inspect instead of replaying")
    if enabled:
        verify_rule(rules())
    owner["operations"][stage] = {"submittedAt": time.time(), "publicAccess":
                                   "Enabled" if enabled else "Disabled"}
    save("owner", owner)
    response, headers = arm.request(
        "PATCH", "https://management.azure.com" + link.CLUSTER_ID + "?api-version=2026-10-01-preview",
        {"properties": {"network": {"publicAccess": "Enabled" if enabled else "Disabled"}}})
    normalized = {key.lower(): value for key, value in headers.items()}
    operation = normalized.get("azure-asyncoperation") or normalized.get("location")
    owner["operations"][stage].update(operationUrl=operation,
                                      requestId=normalized.get("x-ms-request-id"),
                                      terminal=not operation and response.get("properties", {}).get(
                                          "provisioningState") == "Succeeded")
    save("owner", owner)
    deadline = time.monotonic() + 600
    while True:
        if operation:
            result, _ = arm.request("GET", operation)
            status = result.get("status") or result.get("properties", {}).get("provisioningState")
            if status in ("Failed", "Canceled") or result.get("error"):
                owner["operations"][stage].update(state=status or "Failed", terminal=True)
                save("owner", owner)
                raise RuntimeError("Original network PATCH failed; no replay")
            if status not in (None, "Succeeded"):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Original network PATCH is not terminal; inspect before recovery")
                time.sleep(5)
                continue
            owner["operations"][stage]["terminal"] = True
            save("owner", owner)
        cluster = link.get(link.CLUSTER_ID, "2026-10-01-preview")
        save("network-update", {"stage": stage, "observedAt": time.time(), "cluster": snapshot(cluster)})
        if (cluster["properties"]["network"]["publicAccess"] == ("Enabled" if enabled else "Disabled")
                and cluster["properties"].get("state") == "Ready"
                and cluster["properties"].get("provisioningState") == "Succeeded"):
            owner["operations"][stage]["state"] = "Succeeded"
            save("owner", owner)
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("Network PATCH did not produce the required live flag/Ready state")
        time.sleep(5)


def open_network(arm, owner, plan):
    if not owner.get("patchNetwork"):
        deploy(arm, owner, "open", control_body(plan["controlTemplate"], plan["context"]["baseline"], True))
        return
    if "rule-create" in owner["operations"]:
        raise RuntimeError("Original temporary rule already submitted; do not replay")
    if rules():
        raise RuntimeError("Continuation baseline has unexpected firewall rules")
    owner["operations"]["rule-create"] = {"submittedAt": time.time()}
    save("owner", owner)
    arm.request("PUT", "https://management.azure.com" + RULE + "?api-version=2026-10-01-preview",
                {"properties": {"description": "Temporary approved route diagnostic; dedicated NAT IPv4 only",
                                "startIpAddress": NAT, "endIpAddress": NAT}})
    deadline = time.monotonic() + 180
    while not rules():
        if time.monotonic() >= deadline:
            raise TimeoutError("Owned NAT rule creation not visible; no replay")
        time.sleep(3)
    verify_rule(rules())
    owner["operations"]["rule-create"]["state"] = "Succeeded"
    save("owner", owner)
    update_public_access(arm, owner, True)


def diagnose_tls(arm, approve=False):
    if not CONTINUATION or TLS_REPAIR:
        raise RuntimeError("TLS diagnosis is restricted to the inspected closed continuation")
    owner = json.loads(path("owner").read_text())
    if owner.get("scope") != link.PREFIX or not owner.get("restored"):
        raise RuntimeError("TLS diagnosis requires the original closed continuation")
    context = inspect(False)
    if context != owner["context"]:
        raise RuntimeError("Private cluster/credential/route baseline changed")
    client = link.get(CLIENT, "2023-05-01")
    state = client["properties"]["containers"][0]["properties"]["instanceView"]["currentState"]
    content = json.loads(path("raw").read_text())["content"]
    if (client["id"].lower() != CLIENT.lower() or state.get("state") != "Terminated"
            or state.get("exitCode") != 1 or probe.BLOCK in content or probe.FINAL in content
            or "Route SQL failed: OperationalError; SQLSTATE=None" not in content):
        raise RuntimeError("Diagnosis is limited to the exact original pre-measurement connection failure")
    if path("tls-owner").exists():
        raise RuntimeError("Original TLS diagnostic already submitted; do not replay")
    template = copy.deepcopy(templates()["client"])
    template["parameters"] = {}
    resource = template["resources"][0]
    container = resource["properties"]["containers"][0]["properties"]
    container["environmentVariables"] = []
    source = (ROOT / "tools" / "private_link_probe.py").read_text()
    command = source.split('if __name__ == "__main__":')[0] + f"""
results = []
for host in {repr((link.GENERATED_HOST, link.HOST))}:
    try:
        results.append(probe(host, {context["privateAddress"]!r}))
    except ssl.SSLCertVerificationError as error:
        results.append({{"host": host, "certificateVerified": False,
                        "verifyCode": error.verify_code, "verifyMessage": error.verify_message}})
    except OSError as error:
        results.append({{"host": host, "certificateVerified": False,
                        "errorType": type(error).__name__, "errno": error.errno}})
print("CALDOVA_ROUTE_TLS=" + json.dumps(results), flush=True)
"""
    container["command"] = ["python3", "-u", "-c", command]
    payload = {"properties": {"mode": "Incremental", "template": template, "parameters": {}}}
    arm.deployment(deployment_stage("tls"), "validate", payload)
    preview_result = arm.deployment(deployment_stage("tls"), "whatIf", {
        "properties": {**payload["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = preview_result.get("properties", {}).get("changes", [])
    mutations = []
    for change in changes:
        if not change["resourceId"].lower().startswith(link.PREFIX.lower() + "/"):
            raise RuntimeError("TLS diagnostic preview crosses isolated scope")
        if change["changeType"] not in ("Ignore", "NoChange"):
            mutations.append({"resourceId": change["resourceId"], "changeType": change["changeType"]})
    if mutations != [{"resourceId": CLIENT, "changeType": "Modify"}]:
        raise RuntimeError("TLS diagnostic may only Modify the exact terminated client")
    save("tls-validation", {"scope": link.PREFIX, "changes": mutations,
                            "templateFingerprint": secure.template_fingerprint(payload)})
    if not approve:
        print("TLS-only diagnostic validated: exact owned client Modify; no credentials or public change.")
        return
    names = japan.cli(["deployment", "group", "list", "--subscription", link.SUBSCRIPTION,
                       "-g", link.GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-" + deployment_stage("tls") in names:
        raise RuntimeError("Original TLS diagnostic deployment exists; do not replay")
    diagnostic_owner = {"scope": link.PREFIX, "operations": {}, "context": context}
    # Keep diagnostic ownership distinct from the original client and network operations.
    with path("tls-owner").open("x") as stream:
        stream.write(json.dumps(diagnostic_owner, indent=2))
    diagnostic_owner["operations"]["tls"] = {"submittedAt": time.time()}
    save("tls-owner", diagnostic_owner)
    arm.deployment(deployment_stage("tls"), "", payload)
    deadline = time.monotonic() + 600
    while True:
        actual = link.get(CLIENT, "2023-05-01")
        current = actual["properties"]["containers"][0]["properties"].get(
            "instanceView", {}).get("currentState", {})
        if current.get("state") == "Terminated" and current.get("startTime") != state.get("startTime"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original TLS diagnostic remains incomplete; no replay")
        time.sleep(5)
    logs = link.get(CLIENT + "/containers/latency/logs", "2023-05-01").get("content", "")
    if secure.password() in logs:
        raise RuntimeError("TLS logs contain credential material; not retained")
    save("tls-result", {"scope": link.PREFIX, "state": current, "content": logs,
                        "privateOnlyBaselineUnchanged": inspect(False) == context})
    if current.get("exitCode") != 0 or logs.count("CALDOVA_ROUTE_TLS=") != 1:
        raise RuntimeError("TLS-only diagnostic failed; inspect retained sanitized evidence")
    print(logs, flush=True)


def restore(arm, owner):
    if (owner.get("scope") != link.PREFIX
            or template_fingerprints({"control": owner["controlTemplate"]})["control"]
            != owner["templateFingerprints"]["control"]):
        raise RuntimeError("Original scoped, validated closure template ownership is required")
    pending = owner.get("operations", {}).get("patch-open")
    if pending and not pending.get("terminal"):
        operation = pending.get("operationUrl")
        if not operation:
            raise RuntimeError("Network update response uncertain; cannot claim safe restoration or replay")
        deadline = time.monotonic() + 600
        while True:
            result, _ = arm.request("GET", operation)
            state = result.get("status") or result.get("properties", {}).get("provisioningState")
            if state in ("Succeeded", "Failed", "Canceled"):
                pending.update(terminal=True, state=state)
                save("owner", owner)
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Original enabling PATCH remains pending; closure cannot be certified")
            time.sleep(5)
    cluster = link.get(link.CLUSTER_ID, "2026-10-01-preview")
    if cluster["properties"]["network"]["publicAccess"] != "Disabled":
        if owner.get("patchNetwork"):
            update_public_access(arm, owner, False)
        else:
            payload = control_body(owner["controlTemplate"], snapshot(cluster), False)
            preview(arm, "close", payload)
            deploy(arm, owner, "close", payload)
    current = rules()
    owned = [entry for entry in current if entry.get("id", "").lower() == RULE.lower()]
    if owned:
        verify_rule(owned)
        if owner.get("ruleDeleteSubmitted"):
            raise RuntimeError("Original rule deletion already submitted; inspect instead of replaying")
        owner["ruleDeleteSubmitted"] = True
        save("owner", owner)
        arm.request("DELETE", "https://management.azure.com" + RULE + "?api-version=2026-10-01-preview")
        deadline = time.monotonic() + 180
        while any(entry.get("id", "").lower() == RULE.lower() for entry in rules()):
            if time.monotonic() >= deadline:
                raise TimeoutError("Owned temporary firewall rule deletion remains unverified")
            time.sleep(3)
    cluster = link.get(link.CLUSTER_ID, "2026-10-01-preview")
    if cluster["properties"]["network"]["publicAccess"] != "Disabled" or rules():
        raise RuntimeError("Private-only/no-firewall baseline is not restored")
    owner["restored"] = True
    owner["closedAt"] = time.time()
    save("owner", owner)
    print("Public access restored Disabled; owned temporary rule removed.", flush=True)


def parse_logs(content, context, complete=True):
    blocks, summary = [], []
    lines = content.splitlines() if complete else content.rsplit("\n", 1)[0].splitlines()
    if not complete and "\n" not in content:
        lines = []
    for line in lines:
        if line.startswith(probe.BLOCK):
            blocks.append(json.loads(line[len(probe.BLOCK):]))
        elif line.startswith(probe.FINAL):
            summary.append(json.loads(line[len(probe.FINAL):]))
    if not complete:
        return len(blocks), len(summary)
    if len(blocks) != 40 or len(summary) != 1:
        raise RuntimeError("Complete live raw blocks were not captured; stopped ACI logs are insufficient")
    values = {"private": [], "public": []}
    for index, block in enumerate(blocks):
        pair, position = divmod(index, 2)
        order = ("public", "private") if pair % 2 == 0 else ("private", "public")
        if (block.get("pair") != pair or block.get("position") != position
                or block.get("route") != order[position]
                or len(block.get("durationsNs", [])) != 1000):
            raise RuntimeError("Route block order/count is invalid")
        probe.distribution(block["durationsNs"])
        values[order[position]].extend(block["durationsNs"])
    report = summary[0]
    if (report.get("host") != probe.HOST or report.get("discoveryHost") != link.GENERATED_HOST
            or report.get("queriesPerRoute") != 20000
            or report.get("pairs") != 20 or report.get("database") != "postgres"
            or report.get("user") != "caldovaadmin" or report.get("serverVersionNum") != 170011
            or report.get("transactionReadOnly") != "on" or report.get("inRecovery") is not False
            or not 0 < report.get("measurementSeconds", 0) <= 180):
        raise RuntimeError("Same-writer read-only route identity is not verified")
    for route in ("private", "public"):
        identity = report["identities"][route]
        if (identity.get("peerAddress") != context[route + "Address"]
                or ipaddress.ip_address(identity.get("sourceAddress", "")) not in ipaddress.ip_network(
                    "10.74.2.0/24") or identity.get("sslmode") != "verify-full"
                or identity.get("certificateVerified") is not True
                or report["latency"][route] != probe.distribution(values[route])):
            raise RuntimeError("Route peer/certificate/latency differs from the complete raw evidence")
    if report["identities"]["private"]["postmasterStart"] != report["identities"]["public"]["postmasterStart"]:
        raise RuntimeError("Route sessions did not identify the same writer process")
    return report


def collect(context):
    retained, score = "", (0, 0)
    deadline = time.monotonic() + 600
    while True:
        client = link.get(CLIENT, "2023-05-01")
        properties = client["properties"]
        containers = properties.get("containers", [])
        if (client["id"].lower() != CLIENT.lower()
                or properties.get("restartPolicy") != "Never"
                or (properties.get("ipAddress") or {}).get("type") == "Public"
                or [item["id"].lower() for item in properties.get("subnetIds", [])] != [
                    (link.VNET + "/subnets/probe").lower()]
                or len(containers) != 1 or containers[0]["name"] != "latency"):
            raise RuntimeError("Private diagnostic client scope/identity changed")
        if containers[0]["properties"].get("resources", {}).get("requests") != {
                "cpu": 1.0, "memoryInGB": 2.0}:
            raise RuntimeError("Diagnostic client does not have the approved one CPU/two GiB")
        state = containers[0]["properties"]["instanceView"]["currentState"]
        if state["state"] in ("Running", "Terminated"):
            content = link.get(CLIENT + "/containers/latency/logs", "2023-05-01").get("content", "")
            if secure.password() in content:
                raise RuntimeError("Diagnostic logs contain credential material; not retained")
            current_score = parse_logs(content, context, complete=False)
            if current_score >= score:
                retained, score = content, current_score
                save("raw", {"scope": link.PREFIX, "content": retained, "observedAt": time.time()})
        save("client-state", {"scope": link.PREFIX, "state": state, "observedAt": time.time()})
        if state["state"] == "Terminated":
            if state.get("exitCode") != 0:
                raise RuntimeError("Original route client failed; inspect sanitized logs after restoration")
            return parse_logs(retained, context)
        if time.monotonic() >= deadline:
            raise TimeoutError("Diagnostic client did not finish; no completion claim")
        time.sleep(3)


def run(arm):
    require_unattempted()
    plan = json.loads(path("validation").read_text())
    if (plan.get("scope") != link.PREFIX or plan.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - plan.get("at", 0) <= 3600
            or plan.get("context") != inspect(False)):
        raise RuntimeError("Fresh source-bound approved route validation is required")
    compiled = templates()
    if (plan.get("templateFingerprints") != template_fingerprints(compiled)
            or compiled != {"control": plan["controlTemplate"], "client": plan["clientTemplate"]}):
        raise RuntimeError("Compiled route templates differ from their validated payloads")
    preview(arm, "open", control_body(compiled["control"], plan["context"]["baseline"], True))
    owner = {"scope": link.PREFIX, "startedAt": time.time(), "operations": {},
             "controlTemplate": plan["controlTemplate"], "context": plan["context"],
             "templateFingerprints": plan["templateFingerprints"],
             "fingerprints": plan["fingerprints"], "restored": False, "patchNetwork": CONTINUATION}
    with path("owner").open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    report = None
    try:
        open_network(arm, owner, plan)
        if inspect(True) != plan["context"] or fingerprints() != plan["fingerprints"]:
            raise RuntimeError("Same-cluster experiment context changed after route enable")
        payload = client_body(plan["clientTemplate"], plan["context"])
        preview(arm, "client", payload)
        deploy(arm, owner, "client", payload)
        report = collect(plan["context"])
        if inspect(True) != plan["context"]:
            raise RuntimeError("Cluster/client/route context changed during diagnostic")
    finally:
        restore(arm, owner)
    save("verified", {"scope": link.PREFIX, "observedAt": time.time(), "report": report,
                      "publicAccessRestored": "Disabled", "temporaryFirewallRemoved": True})
    print(json.dumps(report, indent=2), flush=True)


def main():
    global CONTINUATION, TLS_REPAIR
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "run", "close", "diagnose-tls"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--continue-closed-attempt", action="store_true",
                        help="Separately owned PATCH continuation of the inspected closed pre-client failure")
    parser.add_argument("--repair-verified-tls-host", action="store_true",
                        help="Modify only the owned terminated client after proven generated-name TLS mismatch")
    args = parser.parse_args()
    CONTINUATION = args.continue_closed_attempt
    TLS_REPAIR = args.repair_verified_tls_host
    if TLS_REPAIR and not CONTINUATION:
        raise ValueError("Verified TLS-host repair requires the inspected closed continuation")
    if args.phase not in ("validate", "diagnose-tls") and not args.approve:
        raise ValueError("Exact temporary public/NAT-only/read-only diagnostic/closure approval required")
    from types import SimpleNamespace
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=link.SUBSCRIPTION))
    arm = secure.Arm()
    if args.phase == "diagnose-tls":
        diagnose_tls(arm, args.approve)
    elif args.phase == "close":
        restore(arm, json.loads(path("owner").read_text()))
    else:
        {"validate": validate, "run": run}[args.phase](arm)


if __name__ == "__main__":
    main()
