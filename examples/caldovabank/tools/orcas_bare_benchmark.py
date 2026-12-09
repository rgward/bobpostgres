"""Separately owned private native client; initialization and measurements are not implicit."""
import argparse
import base64
import hashlib
import ipaddress
import json
import re
import time
import uuid
from types import SimpleNamespace

from tools import japan, japan_foundation, korea_foundation, orcas_private_link as link
from tools import orcas_private_sql as secure, orcas_route_latency as route

ROOT = japan.ROOT
VM = link.PREFIX + "/providers/Microsoft.Compute/virtualMachines/caldova-bare-pgbench"
NIC = link.NETWORK + "networkInterfaces/caldova-bare-pgbench-nic"
SUBNET = link.VNET + "/subnets/bare-client"
DEPLOYMENT = "bare-client"
MARKER = "CALDOVA_BARE_CLIENT="
SOURCES = ("infra/korea-orcas-bare-client.bicep", "tools/bare_pgbench_client.py",
           "tools/orcas_bare_benchmark.py", "app/native_packages.py", "workloads/tpcb-like.sql")


def path(kind):
    return ROOT / ".azure" / f"orcas-bare-{kind}.local.json"


def save(kind, value):
    path(kind).write_text(json.dumps(value, indent=2))


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def public_key():
    keys = japan.cli(["vm", "show", "--subscription", "0efc44aa-c965-420f-aac4-fff305dbcc97",
                      "-g", "caldovabank-krc-rg", "-n", "caldova-database",
                      "--query", "osProfile.linuxConfiguration.ssh.publicKeys[].keyData", "-o", "json"])
    if len(keys) != 1 or not re.fullmatch(
            r"(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+(?: [^\r\n]*)?", keys[0].strip()):
        raise RuntimeError("Existing approved operator public key is missing or ambiguous")
    return keys[0].strip()


def baseline():
    context = route.inspect(False)
    if context["privateAddress"] != "10.74.1.4":
        raise RuntimeError("Previously proven private writer address changed")
    vnet = link.get(link.VNET)
    proposed = ipaddress.ip_network("10.74.3.0/24")
    subnets = vnet["properties"].get("subnets", [])
    for subnet in subnets:
        properties = subnet["properties"]
        prefixes = properties.get("addressPrefixes", []) + (
            [properties["addressPrefix"]] if properties.get("addressPrefix") else [])
        if any(proposed.overlaps(ipaddress.ip_network(prefix)) for prefix in prefixes):
            raise RuntimeError("Proposed dedicated native-client subnet already exists or overlaps")
    nat = link.get(link.NETWORK + "natGateways/caldova-proof-egress")
    nsg = link.get(link.NETWORK + "networkSecurityGroups/caldova-proof-client-nsg")
    if any(value["properties"].get("provisioningState") != "Succeeded" for value in (nat, nsg)):
        raise RuntimeError("Existing outbound NAT/deny-inbound NSG not ready")
    denies = nsg["properties"].get("securityRules", [])
    if not any(item["properties"].get("direction") == "Inbound"
               and item["properties"].get("access") == "Deny"
               and item["properties"].get("sourceAddressPrefix") == "*"
               and item["properties"].get("destinationPortRange") == "*" for item in denies):
        raise RuntimeError("Existing client NSG lacks the required deny-inbound rule")
    usage = japan.cli(["vm", "list-usage", "--subscription", link.SUBSCRIPTION,
                      "--location", "koreacentral", "-o", "json"])
    for name in ("cores", "standardEsv6Family"):
        entries = [item for item in usage if item["name"]["value"].lower() == name.lower()]
        if len(entries) != 1 or int(entries[0]["limit"]) - int(entries[0]["currentValue"]) < 8:
            raise RuntimeError("Insufficient/unknown approved eight-core client quota")
    skus = japan.cli(["vm", "list-skus", "--subscription", link.SUBSCRIPTION, "--location",
                     "koreacentral", "--size", "Standard_E8s_v6", "--all", "-o", "json"])
    matches = [item for item in skus if item["name"] == "Standard_E8s_v6"]
    if (len(matches) != 1 or matches[0].get("restrictions")
            or not any("3" in item.get("zones", []) for item in matches[0].get("locationInfo", []))):
        raise RuntimeError("Approved eight-core SKU/zone3 availability not verified")
    return context


def require_unattempted():
    if path("client-owner").exists():
        raise RuntimeError("Bare client already submitted; inspect original, never replay")
    names = japan.cli(["deployment", "group", "list", "--subscription", link.SUBSCRIPTION,
                      "-g", link.GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-" + DEPLOYMENT in names:
        raise RuntimeError("Original native-client deployment exists; never replay")
    resources = japan.cli(["resource", "list", "--subscription", link.SUBSCRIPTION,
                          "-g", link.GROUP, "--query", "[].id", "-o", "json"])
    if {VM.lower(), NIC.lower()}.intersection(item.lower() for item in resources):
        raise RuntimeError("Native client resource names are not unused")


def check_changes(changes):
    expected = {resource.lower() for resource in (VM, NIC, SUBNET)}
    created = set()
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Exact creation-only native-client preview required")
    for change in changes:
        resource = change["resourceId"].lower()
        if not resource.startswith(link.PREFIX.lower() + "/"):
            raise RuntimeError("Native client preview crosses the isolated Orcas scope")
        if change["changeType"] in ("Ignore", "NoChange"):
            continue
        if change["changeType"] != "Create" or resource not in expected or resource in created:
            raise RuntimeError("Native client preview contains an unapproved existing-resource mutation")
        created.add(resource)
    if created != expected:
        raise RuntimeError("Native-client preview must create exactly subnet, NIC and VM")


def body():
    return {"properties": {"mode": "Incremental",
                           "template": json.loads((ROOT / "dist/korea-orcas-bare-client.json").read_text()),
                           "parameters": {"sshPublicKey": {"value": public_key()}}}}


def validate(arm):
    require_unattempted()
    source = fingerprints()
    context = baseline()
    japan.cli(["bicep", "build", "--file", str(ROOT / "infra/korea-orcas-bare-client.bicep"),
               "--outfile", str(ROOT / "dist/korea-orcas-bare-client.json")])
    payload = body()
    arm.deployment(DEPLOYMENT, "validate", payload)
    result = arm.deployment(DEPLOYMENT, "whatIf", {
        "properties": {**payload["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    changes = result.get("properties", {}).get("changes", [])
    check_changes(changes)
    if fingerprints() != source or baseline() != context:
        raise RuntimeError("Source/private target changed during native-client validation")
    save("client-validation", {"scope": link.PREFIX, "at": time.time(), "fingerprints": source,
                              "templateFingerprint": secure.template_fingerprint(payload),
                              "publicKeySha256": hashlib.sha256(
                                  payload["properties"]["parameters"]["sshPublicKey"]["value"].encode()).hexdigest(),
                              "context": context, "changes": [
                                  {"resourceId": item["resourceId"], "changeType": item["changeType"]}
                                  for item in changes if item["changeType"] not in ("Ignore", "NoChange")]})
    print("Private native client provider validation passed: only dedicated subnet, NIC and VM Creates.")


def command(arm, stage, script, *, vm=VM, marker=MARKER, redact_values=()):
    target = path(stage + "-owner")
    with target.open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "vm": vm, "submittedAt": time.time()}))
    result, headers = arm.request("POST", "https://management.azure.com" + vm +
                                  "/runCommand?api-version=2024-11-01",
                                  {"commandId": "RunShellScript", "script": [script]})
    operation = headers.get("Location") or headers.get("location")
    save(stage + "-owner", {"scope": link.PREFIX, "vm": vm, "submittedAt": time.time(),
                            "operationUrl": operation})
    if operation:
        deadline = time.monotonic() + 1800
        while True:
            result, _ = arm.request("GET", operation)
            if result.get("status") in ("Failed", "Canceled") or result.get("error"):
                raise RuntimeError("Original native-client command failed; do not replay")
            if result.get("value"):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Original native-client command still incomplete; inspect, never replay")
            time.sleep(5)
    messages = "\n".join(item.get("message", "") for item in result.get("value", []))
    if any(secret and secret in messages for secret in (secure.password(), *redact_values)):
        raise RuntimeError("Native-client output contains credential material; not retained")
    save(stage + "-result", {"scope": link.PREFIX, "result": result, "observedAt": time.time()})
    lines = [line[len(marker):] for line in messages.splitlines() if line.startswith(marker)]
    if len(lines) != 1:
        raise RuntimeError("One complete native-client result is required; inspect original output")
    return json.loads(lines[0])


def inspect_client():
    owner = json.loads(path("client-owner").read_text())
    if owner.get("scope") != link.PREFIX or owner.get("state") != "Succeeded":
        raise RuntimeError("Successful original native-client deployment ownership required")
    vm = link.get(VM, "2024-11-01")
    deadline = time.monotonic() + 600
    while vm["properties"].get("provisioningState") != "Succeeded":
        if vm["properties"].get("provisioningState") in ("Failed", "Canceled"):
            raise RuntimeError("Original native VM is not healthy; inspect without recreating")
        if time.monotonic() >= deadline:
            raise TimeoutError("Original native VM is still updating; do not replay allocation")
        time.sleep(5)
        vm = link.get(VM, "2024-11-01")
    nic = link.get(NIC)
    properties = vm["properties"]
    configs = nic["properties"]["ipConfigurations"]
    if (properties["hardwareProfile"]["vmSize"] != "Standard_E8s_v6" or vm.get("zones") != ["3"]
            or len(configs) != 1 or configs[0]["properties"].get("publicIPAddress")
            or configs[0]["properties"]["privateIPAddress"] != "10.74.3.4"
            or configs[0]["properties"]["subnet"]["id"].lower() != SUBNET.lower()):
        raise RuntimeError("Actual native client is not the approved private eight-core/zone3 configuration")
    disk = properties["storageProfile"]["osDisk"]["managedDisk"]["id"]
    if not disk.lower().startswith(link.PREFIX.lower() + "/providers/microsoft.compute/disks/"):
        raise RuntimeError("Implicit native-client OS disk crosses scope")
    return owner, disk


def observe(arm):
    owner, disk = inspect_client()
    if not owner.get("osDiskTagged"):
        owner["osDiskTagSubmitted"] = True
        save("client-owner", owner)
        arm.request("PATCH", "https://management.azure.com" + disk +
                    "/providers/Microsoft.Resources/tags/default?api-version=2021-04-01",
                    {"operation": "Merge", "properties": {"tags": {"Contact": "Bob Ward", "demo": "caldovabank"}}})
        owner["osDiskTagged"] = True
        save("client-owner", owner)
    report = command(arm, "inventory", "set -eu\ncloud-init status --wait >/dev/null\n"
                     "python3 /opt/caldova-bare/client.py inventory")
    verify_inventory(report)


def verify_inventory(report):
    expected_hash = hashlib.sha256((ROOT / "workloads/tpcb-like.sql").read_text().rstrip().encode() + b"\n").hexdigest()
    if (report.get("cpus") != 8 or not 60 <= report.get("memoryGiB", 0) <= 65
            or report.get("host") != link.HOST or report.get("resolvedAddresses") != ["10.74.1.4"]
            or report.get("workloadSha256") != expected_hash
            or not re.fullmatch(r"pgbench \(PostgreSQL\) 17\.11(?:\s.*)?", report.get("pgbenchVersion", ""))):
        raise RuntimeError("Observed native client/workload/version differs from the approved configuration")
    save("client-verified", {"scope": link.PREFIX, "report": report, "observedAt": time.time()})
    print(json.dumps({key: value for key, value in report.items() if key != "transportPublicKey"}, indent=2))


def repair_client(arm):
    owner = json.loads(path("client-owner").read_text())
    diagnosis = json.loads(path("diagnose-result").read_text())
    messages = "\n".join(item.get("message", "") for item in diagnosis["result"].get("value", []))
    markers = [json.loads(line[len(MARKER):]) for line in messages.splitlines() if line.startswith(MARKER)]
    if (owner.get("scope") != link.PREFIX or owner.get("state") != "Succeeded"
            or diagnosis.get("scope") != link.PREFIX or len(markers) != 1
            or markers[0] != {"readyExists": False, "nativeExists": False, "transportKeyExists": False}
            or "Unknown error executing apt-key" not in messages or path("client-verified").exists()):
        raise RuntimeError("Dependency repair is limited to the inspected original pre-native bootstrap failure")
    route.inspect(False)
    source = base64.b64encode((ROOT / "tools/bare_pgbench_client.py").read_bytes()).decode()
    script = """set -eu
test ! -e /opt/caldova-bare/ready.json
test ! -e /opt/caldova-bare/pgbench
test ! -e /opt/caldova-bare/transport.pem
chmod 0644 /usr/share/keyrings/pgdg.asc /etc/apt/sources.list.d/pgdg.list
python3 - <<'CALDOVA_CLIENT'
import base64
from pathlib import Path
target = Path('/opt/caldova-bare/client.py')
target.write_bytes(base64.b64decode('""" + source + """'))
target.chmod(0o700)
CALDOVA_CLIENT
python3 /opt/caldova-bare/client.py prepare
"""
    report = command(arm, "prepare-repair", script)
    verify_inventory(report)


def provision(arm):
    require_unattempted()
    proof = json.loads(path("client-validation").read_text())
    payload = body()
    if (proof.get("scope") != link.PREFIX or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 3600
            or proof.get("context") != baseline()
            or proof.get("templateFingerprint") != secure.template_fingerprint(payload)
            or proof.get("publicKeySha256") != hashlib.sha256(
                payload["properties"]["parameters"]["sshPublicKey"]["value"].encode()).hexdigest()):
        raise RuntimeError("Fresh source/compiled/private-target-bound client validation required")
    check_changes(proof["changes"])
    owner = {"scope": link.PREFIX, "submittedAt": time.time(), "context": proof["context"],
             "fingerprints": proof["fingerprints"]}
    with path("client-owner").open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    arm.deployment(DEPLOYMENT, "", payload)
    deadline = time.monotonic() + 1800
    while True:
        result = arm.deployment(DEPLOYMENT, "")
        properties = result["properties"]
        if properties["provisioningState"] in ("Succeeded", "Failed", "Canceled"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original native client allocation remains incomplete; do not replay")
        time.sleep(5)
    owner.update(state=properties["provisioningState"], correlationId=properties.get("correlationId"))
    save("client-owner", owner)
    if owner["state"] != "Succeeded":
        raise RuntimeError("Native client deployment failed; inspect original, never replay")
    observe(arm)


def create_database(arm):
    proof = json.loads(path("client-verified").read_text())
    if proof.get("scope") != link.PREFIX:
        raise RuntimeError("Original scoped verified native client required")
    route.inspect(False)
    encrypted = encrypted_credential()
    report = command(arm, "database", "set -eu\n/opt/caldova-bare/venv/bin/python "
                     "/opt/caldova-bare/client.py create-database <<'CALDOVA_CIPHERTEXT'\n"
                     + encrypted + "\nCALDOVA_CIPHERTEXT\n")
    if (report.get("database") != "caldova_bare" or report.get("created") is not True
            or report.get("peerAddress") != "10.74.1.4" or report.get("sourceAddress") != "10.74.3.4"
            or report.get("sslmode") != "verify-full" or report.get("certificateVerified") is not True
            or report.get("serverVersionNum") != 170011
            or report.get("datasetInitialized") is not False or report.get("benchmarkRun") is not False):
        raise RuntimeError("Private isolated empty-database creation proof failed")
    save("database-verified", {"scope": link.PREFIX, "report": report, "observedAt": time.time()})
    print(json.dumps(report, indent=2))


def encrypted_credential(password=None):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    proof = json.loads(path("client-verified").read_text())
    if proof.get("scope") != link.PREFIX:
        raise RuntimeError("Original verified native-client transport key required")
    key = serialization.load_pem_public_key(proof["report"]["transportPublicKey"].encode())
    return base64.b64encode(key.encrypt((secure.password() if password is None else password).encode(), padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()


def initialize(arm):
    proof = json.loads(path("database-verified").read_text())
    if (proof.get("scope") != link.PREFIX or proof.get("report", {}).get("database") != "caldova_bare"
            or proof["report"].get("datasetInitialized") is not False):
        raise RuntimeError("Original isolated empty-database proof required")
    route.inspect(False)
    source = base64.b64encode((ROOT / "tools/bare_pgbench_client.py").read_bytes()).decode()
    ciphertext = encrypted_credential()
    script = """set -eu
test ! -e /opt/caldova-bare/initialize-owner.json
test ! -e /opt/caldova-bare/initialize-result.json
test ! -e /opt/caldova-bare/initialize-request.enc
python3 - <<'CALDOVA_INITIAL_LOAD'
import base64, os
from pathlib import Path
os.umask(0o077)
Path('/opt/caldova-bare/client.py').write_bytes(base64.b64decode('""" + source + """'))
with Path('/opt/caldova-bare/initialize-request.enc').open('x') as stream:
    stream.write('""" + ciphertext + """\\n')
CALDOVA_INITIAL_LOAD
systemd-run --unit=caldova-bare-initialize --property=Type=exec --property=RuntimeMaxSec=32400 --property=TimeoutStopSec=30 --property=KillMode=control-group /bin/bash -c 'exec /opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py initialize < /opt/caldova-bare/initialize-request.enc'
/opt/caldova-bare/venv/bin/python - <<'CALDOVA_VERIFY_START'
import sys, time, json
sys.path.insert(0, '/opt/caldova-bare')
import client
for _ in range(20):
    state = client.initialization_status()
    if state.get('nativePid') or state.get('state') in ('Failed', 'Succeeded'):
        print(client.MARKER + json.dumps(state), flush=True)
        break
    time.sleep(3)
else:
    raise TimeoutError('Original initial-load start is not yet verified; inspect without replay')
CALDOVA_VERIFY_START
"""
    report = command(arm, "initialize-launch", script)
    if (report.get("database") != "caldova_bare" or report.get("scale") != 13333
            or report.get("expectedAccounts") != 1333300000
            or report.get("state") not in ("Running", "Succeeded")
            or report.get("peerAddress") != "10.74.1.4"
            or report.get("sourceAddress") != "10.74.3.4"
            or "ActiveState=active" not in report.get("systemd", "") and report.get("state") != "Succeeded"):
        raise RuntimeError("Initial load launch is not verified; inspect original unit/result, never replay")
    save("initialize-status", {"scope": link.PREFIX, "observedAt": time.time(), "report": report})
    print(json.dumps(report, indent=2))


def verify_data(arm):
    if path("verify-launch-owner").exists():
        raise RuntimeError("Original verification already submitted; inspect, never replay")
    owner = json.loads(path("initialize-launch-owner").read_text())
    if owner.get("scope") != link.PREFIX or owner.get("vm") != VM:
        raise RuntimeError("Original scoped initial-load ownership is required")
    route.inspect(False)
    original = command(arm, "verify-preflight-" + str(time.time_ns()), "set -eu\n"
                       "/opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py status")
    if (original.get("state") != "Failed" or original.get("database") != "caldova_bare"
            or original.get("scale") != 13333 or original.get("errorType") != "QueryCanceled"
            or original.get("sqlstate") != "57014"
            or not re.search(r"^done in [\d.]+ s \(drop tables .*primary keys [\d.]+ s\)\.$",
                             original.get("recentNativeOutput", ""), re.M)
            or "ActiveState=failed" not in original.get("systemd", "")):
        raise RuntimeError("Read-only verification requires the inspected completed-load/count-cancellation failure")
    source = base64.b64encode((ROOT / "tools/bare_pgbench_client.py").read_bytes()).decode()
    ciphertext = encrypted_credential()
    save("verify-context", {"scope": link.PREFIX, "originalFailure": original,
                            "fingerprints": fingerprints(), "approvedOperation": "read-only verification only"})
    script = """set -eu
test ! -e /opt/caldova-bare/verify-owner.json
test ! -e /opt/caldova-bare/verify-result.json
test ! -e /opt/caldova-bare/verify-request.enc
python3 - <<'CALDOVA_VERIFY_DEPLOY'
import base64, os
from pathlib import Path
os.umask(0o077)
Path('/opt/caldova-bare/client.py').write_bytes(base64.b64decode('""" + source + """'))
with Path('/opt/caldova-bare/verify-request.enc').open('x') as stream:
    stream.write('""" + ciphertext + """\\n')
CALDOVA_VERIFY_DEPLOY
systemd-run --unit=caldova-bare-verify --property=Type=exec --property=RuntimeMaxSec=10800 --property=TimeoutStopSec=30 --property=KillMode=control-group /bin/bash -c 'exec /opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py verify-data < /opt/caldova-bare/verify-request.enc'
/opt/caldova-bare/venv/bin/python - <<'CALDOVA_VERIFY_RUNNING'
import sys, time, json
from pathlib import Path
sys.path.insert(0, '/opt/caldova-bare')
import client
for _ in range(20):
    if Path('/opt/caldova-bare/verify-owner.json').exists():
        state = client.initialization_status()
        if state.get('peerAddress') or state.get('state') in ('Failed', 'Succeeded'):
            print(client.MARKER + json.dumps(state), flush=True)
            break
    time.sleep(3)
else:
    raise TimeoutError('Original verification start is not yet verified; inspect without replay')
CALDOVA_VERIFY_RUNNING
"""
    report = command(arm, "verify-launch", script)
    save("initialize-status", {"scope": link.PREFIX, "observedAt": time.time(), "report": report})
    if (report.get("phase") != "DataVerification" or report.get("database") != "caldova_bare"
            or report.get("state") not in ("Running", "Succeeded")
            or report.get("statementTimeout") != "2h" or report.get("transactionReadOnly") is not True
            or report.get("peerAddress") != "10.74.1.4" or report.get("sourceAddress") != "10.74.3.4"
            or report.get("benchmarkRun") is not False
            or report.get("state") == "Running" and "ActiveState=active" not in report.get("systemd", "")):
        raise RuntimeError("Owned verification did not start as the approved private read-only operation")
    print(json.dumps(report, indent=2))


def status(arm):
    owner = json.loads(path("initialize-launch-owner").read_text())
    if owner.get("scope") != link.PREFIX or owner.get("vm") != VM:
        raise RuntimeError("Original exact initial-load ownership is required")
    report = command(arm, "initialize-status-" + str(time.time_ns()), "set -eu\n"
                     "/opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py status")
    save("initialize-status", {"scope": link.PREFIX, "observedAt": time.time(), "report": report})
    if (report.get("state") == "Failed"
            or report.get("state") == "Running" and "ActiveState=active" not in report.get("systemd", "")):
        raise RuntimeError("Original native initial load failed; inspect retained result/log, do not replay")
    if report.get("state") == "Succeeded":
        if (report.get("counts") != {"pgbench_branches": 13333, "pgbench_tellers": 133330,
                                    "pgbench_history": 0, "pgbench_accounts": 1333300000}
                or report.get("primaryKeysVerified") is not True):
            raise RuntimeError("Complete exact counts and valid primary keys are required for data readiness")
        route.inspect(False)
        save("data-verified", {"scope": link.PREFIX, "report": report, "observedAt": time.time()})
    print(json.dumps(report, indent=2))


def benchmark_readiness():
    context = route.inspect(False)
    return {"context": context, "readiness": json.loads(route.path("readiness").read_text())}


def run_benchmark(arm, run_id):
    run_id = str(uuid.UUID(run_id))
    stage = "run-" + run_id
    if path(stage + "-launch-owner").exists():
        raise RuntimeError("Owned benchmark already submitted; inspect, never replay")
    status(arm)
    if not path("data-verified").exists():
        raise RuntimeError("Completed live data verification required")
    baseline = benchmark_readiness()
    samples = [{"observedAt": time.time(), "context": baseline}]
    save(stage + "-approval", {"scope": link.PREFIX, "runId": run_id, "clients": 64,
                              "threads": 64, "duration": 300, "database": "caldova_bare",
                              "approvedAt": time.time(), "workload": "stock tpcb-like",
                              "noWarmup": True, "noVacuum": True})
    files = {"client.py": "tools/bare_pgbench_client.py",
             "app/__init__.py": "app/__init__.py", "app/pgbench.py": "app/pgbench.py",
             "app/native_packages.py": "app/native_packages.py"}
    bundle = {target: base64.b64encode((ROOT / source).read_bytes()).decode()
              for target, source in files.items()}
    save(stage + "-sources", {"scope": link.PREFIX, "sha256": {
        source: japan_foundation.digest(ROOT / source) for source in files.values()}})
    ciphertext = encrypted_credential()
    unit = "caldova-bare-run-" + run_id
    script = """set -eu
test ! -e /opt/caldova-bare/benchmark-""" + run_id + """-owner.json
test ! -e /opt/caldova-bare/benchmark-""" + run_id + """-result.json
test ! -e /opt/caldova-bare/benchmark-""" + run_id + """-request.enc
python3 - <<'CALDOVA_BENCHMARK_DEPLOY'
import base64, json, os
from pathlib import Path
os.umask(0o077)
root = Path('/opt/caldova-bare')
for name, data in json.loads('""" + json.dumps(bundle) + """').items():
    target = root / name
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(base64.b64decode(data))
with (root / 'benchmark-""" + run_id + """-request.enc').open('x') as stream:
    stream.write('""" + ciphertext + """\\n')
CALDOVA_BENCHMARK_DEPLOY
systemd-run --unit=""" + unit + """ --property=Type=exec --property=RuntimeMaxSec=900 --property=TimeoutStopSec=15 --property=KillMode=control-group /bin/bash -c 'exec /opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py benchmark --run-id """ + run_id + """ < /opt/caldova-bare/benchmark-""" + run_id + """-request.enc'
/opt/caldova-bare/venv/bin/python - <<'CALDOVA_BENCHMARK_START'
import sys, time, json
sys.path.insert(0, '/opt/caldova-bare')
import client
for _ in range(20):
    if (client.ROOT / 'benchmark-""" + run_id + """-owner.json').exists():
        state = client.benchmark_status('""" + run_id + """')
        if state.get('nativeLaunchedAt') or state.get('state') in ('Failed', 'Succeeded'):
            print(client.MARKER + json.dumps(state), flush=True)
            break
    time.sleep(3)
else:
    raise TimeoutError('Owned benchmark start unknown; inspect, never replay')
CALDOVA_BENCHMARK_START
"""
    report = command(arm, stage + "-launch", script)
    deadline = time.monotonic() + 900
    while True:
        save(stage + "-status", {"scope": link.PREFIX, "report": report, "observedAt": time.time()})
        if report.get("state") != "Running":
            break
        if "ActiveState=active" not in report.get("systemd", ""):
            raise RuntimeError("Owned benchmark unit stopped without a terminal result; inspect, never replay")
        try:
            samples.append({"observedAt": time.time(), "context": benchmark_readiness()})
        except (RuntimeError, ValueError, OSError):
            command(arm, stage + "-ha-stop", "systemctl stop " + unit + "\n"
                    "/opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py "
                    "benchmark-status --run-id " + run_id)
            raise RuntimeError("Private HA readiness failed during benchmark; owned unit stop requested") from None
        save(stage + "-ha", {"scope": link.PREFIX, "samples": samples})
        if time.monotonic() >= deadline:
            raise TimeoutError("Owned benchmark terminal proof missing; unit/native watchdogs remain bounded")
        time.sleep(30)
        report = command(arm, stage + "-status-" + str(time.time_ns()), "set -eu\n"
                         "/opt/caldova-bare/venv/bin/python /opt/caldova-bare/client.py "
                         "benchmark-status --run-id " + run_id)
    if (report.get("state") != "Succeeded" or report.get("runId") != run_id
            or report.get("nativeExit") != 0 or report.get("nativeExpired") is not False
            or report.get("nativeStopped") is not False
            or report.get("historyDelta") != report.get("summary", {}).get("transactions")
            or report.get("summary", {}).get("errors") != 0
            or report.get("peerAddress") != "10.74.1.4"
            or report.get("sourceAddress") != "10.74.3.4"):
        raise RuntimeError("Owned benchmark failed validation; inspect retained result/log, never replay")
    samples.append({"observedAt": time.time(), "context": benchmark_readiness()})
    save(stage + "-ha", {"scope": link.PREFIX, "samples": samples})
    save(stage + "-verified", {"scope": link.PREFIX, "report": report, "observedAt": time.time(),
                             "haSamples": len(samples)})
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "provision", "observe", "repair-client",
                                        "create-database", "initialize", "verify-data", "status", "run"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    if args.phase not in ("validate", "status") and not args.approve:
        raise ValueError("Exact private eight-core native-client/empty-database approval required")
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=link.SUBSCRIPTION))
    if args.phase == "run":
        run_benchmark(secure.Arm(), args.run_id)
        return
    {"validate": validate, "provision": provision, "observe": observe,
     "repair-client": repair_client, "create-database": create_database,
     "initialize": initialize, "verify-data": verify_data, "status": status}[args.phase](secure.Arm())


if __name__ == "__main__":
    main()
