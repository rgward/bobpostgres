"""Creation-only private PostgreSQL HA; no dataset load or measured run."""
import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import time
import uuid
from types import SimpleNamespace

from tools import bare_postgres_node as node
from tools import bare_postgres_data as data
from tools import bare_postgres_run as native_run
from tools.bare_pgbench_client import EXPECTED_COUNTS
from tools import japan, japan_foundation, korea_foundation
from tools import orcas_bare_benchmark as bare, orcas_private_link as link, orcas_private_sql as secure

ROOT = japan.ROOT
DEPLOYMENT = "bare-postgres"
TEMPLATE = "infra/korea-orcas-bare-postgres.bicep"
SOURCES = (TEMPLATE, "tools/orcas_bare_postgres.py", "tools/bare_postgres_node.py",
           "tools/ha_activate.py", "tools/credentials.py", "tools/orcas_bare_benchmark.py",
           "tools/orcas_private_sql.py", "app/__init__.py", "app/ha.py", "app/ha_bootstrap.py",
           "app/environment.py", "app/disks.py", "app/native_packages.py",
           "app/ha-requirements.txt", "app/bare-postgres-requirements.txt",
           "tools/bare_postgres_data.py", "tools/bare_pgbench_client.py",
           "tools/bare_postgres_run.py", "app/pgbench.py")
VM = {name: link.PREFIX + "/providers/Microsoft.Compute/virtualMachines/" + value["vm"]
      for name, value in node.NODES.items()}
SUBNET = link.VNET + "/subnets/bare-postgres"
LOAD_BALANCER = link.PREFIX + "/providers/Microsoft.Network/loadBalancers/caldova-bare-pg-lb"
BACKEND_POOL = LOAD_BALANCER + "/backendAddressPools/databases"
FILES = {"node.py": "tools/bare_postgres_node.py", **{
    "app/" + name: "app/" + name for name in (
        "__init__.py", "ha.py", "ha_bootstrap.py", "environment.py", "disks.py",
        "native_packages.py", "ha-requirements.txt", "bare-postgres-requirements.txt")}}
DATA_FILES = {**{name: source for name, source in FILES.items() if name.startswith("app/")},
              "app/pgbench.py": "app/pgbench.py",
              **{"tools/" + name: "tools/" + name for name in (
                  "bare_postgres_data.py", "bare_postgres_node.py", "bare_pgbench_client.py", "bare_postgres_run.py")}}


def path(kind):
    return ROOT / ".azure" / ("orcas-bare-postgres-" + kind + ".local.json")


def save(kind, value):
    path(kind).write_text(json.dumps(value, indent=2))


def get(arm, resource, version="2024-05-01"):
    if not resource.lower().startswith(link.PREFIX.lower() + "/"):
        raise RuntimeError("Standalone PostgreSQL read crosses the approved group")
    return arm.request("GET", "https://management.azure.com" + resource + "?api-version=" + version)[0]


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def expected_resources():
    return {
        SUBNET,
        link.NETWORK + "networkSecurityGroups/caldova-bare-pg-nsg",
        link.NETWORK + "loadBalancers/caldova-bare-pg-lb",
        link.NETWORK + "privateDnsZones/caldova.internal",
        link.NETWORK + "privateDnsZones/caldova.internal/virtualNetworkLinks/bare-postgres",
        link.NETWORK + "privateDnsZones/caldova.internal/A/database",
        *VM.values(),
        *(link.NETWORK + "networkInterfaces/" + value["vm"] + "-nic" for value in node.NODES.values()),
        *(link.PREFIX + "/providers/Microsoft.Compute/disks/" + node.NODES[name]["vm"] + "-data"
          for name in ("primary", "standby")),
    }


def check_changes(changes):
    expected = {value.lower() for value in expected_resources()}
    created = set()
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Creation-only PostgreSQL provider preview required")
    for change in changes:
        resource = change["resourceId"].lower()
        if not resource.startswith(link.PREFIX.lower() + "/"):
            raise RuntimeError("PostgreSQL provider preview crosses approved group")
        if change["changeType"] in ("Ignore", "NoChange"):
            continue
        if change["changeType"] != "Create" or resource not in expected or resource in created:
            raise RuntimeError("Preview includes unapproved existing-resource mutation or unexpected creation")
        created.add(resource)
    if created != expected:
        raise RuntimeError("Preview must create exactly the fourteen approved PostgreSQL resources")


def preview_changes(result):
    direct = result.get("changes")
    nested = result.get("properties", {}).get("changes")
    if direct is not None and nested is not None and direct != nested:
        raise RuntimeError("Conflicting provider what-if change lists")
    changes = direct if direct is not None else nested
    check_changes(changes)
    return changes


def require_unattempted():
    if path("owner").exists():
        raise RuntimeError("Original PostgreSQL deployment already submitted; never replay")
    resources = japan.cli(["resource", "list", "--subscription", link.SUBSCRIPTION,
                          "-g", link.GROUP, "--query", "[].id", "-o", "json"])
    if {value.lower() for value in resources}.intersection(value.lower() for value in expected_resources()):
        raise RuntimeError("Approved PostgreSQL resource names are not unused")
    deployments = japan.cli(["deployment", "group", "list", "--subscription", link.SUBSCRIPTION,
                            "-g", link.GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-" + DEPLOYMENT in deployments:
        raise RuntimeError("Original PostgreSQL deployment record exists; never replay")


def baseline(arm):
    horizon = bare.benchmark_readiness()
    if horizon["context"]["privateAddress"] != "10.74.1.4":
        raise RuntimeError("Existing private HorizonDB baseline changed")
    vnet = get(arm, link.VNET)
    proposed = ipaddress.ip_network("10.74.4.0/24")
    for subnet in vnet["properties"].get("subnets", []):
        properties = subnet["properties"]
        prefixes = properties.get("addressPrefixes", []) + (
            [properties["addressPrefix"]] if properties.get("addressPrefix") else [])
        if any(proposed.overlaps(ipaddress.ip_network(prefix)) for prefix in prefixes):
            raise RuntimeError("Approved new PostgreSQL subnet exists or overlaps")
    usage = japan.cli(["vm", "list-usage", "--subscription", link.SUBSCRIPTION,
                      "--location", "koreacentral", "-o", "json"])
    for family, cores in (("cores", 18), ("standardEsv6Family", 16), ("standardDSv5Family", 2)):
        values = [value for value in usage if value["name"]["value"].lower() == family.lower()]
        if len(values) != 1 or int(values[0]["limit"]) - int(values[0]["currentValue"]) < cores:
            raise RuntimeError("Insufficient/unknown approved PostgreSQL VM quota")
    for sku, zones in (("Standard_E8s_v6", {"2", "3"}), ("Standard_D2s_v5", {"1"})):
        values = japan.cli(["vm", "list-skus", "--subscription", link.SUBSCRIPTION,
                            "--location", "koreacentral", "--size", sku, "--all", "-o", "json"])
        values = [value for value in values if value["name"] == sku]
        if (len(values) != 1 or values[0].get("restrictions")
                or not any(zones.issubset(set(info.get("zones", [])))
                           for info in values[0].get("locationInfo", []))):
            raise RuntimeError("Approved PostgreSQL hardware/zone catalog not verified")
    return {"privateAddress": horizon["context"]["privateAddress"],
            "credentialFingerprint": horizon["context"]["credentialFingerprint"],
            "vnet": vnet["id"]}


def body():
    return {"properties": {"mode": "Incremental", "template": json.loads(
        (ROOT / "dist/korea-orcas-bare-postgres.json").read_text()),
        "parameters": {"sshPublicKey": {"value": bare.public_key()}}}}


def validate(arm):
    require_unattempted()
    source = fingerprints()
    context = baseline(arm)
    japan.cli(["bicep", "build", "--file", str(ROOT / TEMPLATE),
               "--outfile", str(ROOT / "dist/korea-orcas-bare-postgres.json")])
    payload = body()
    arm.deployment(DEPLOYMENT, "validate", payload)
    result = arm.deployment(DEPLOYMENT, "whatIf", {
        "properties": {**payload["properties"], "whatIfSettings": {"resultFormat": "FullResourcePayloads"}}})
    save("preview-shape", {"rootKeys": list(result), "status": result.get("status"),
                           "propertiesKeys": list(result.get("properties", {})),
                           "directCount": len(result.get("changes", [])),
                           "nestedCount": len(result.get("properties", {}).get("changes", []))})
    changes = preview_changes(result)
    if fingerprints() != source or baseline(arm) != context:
        raise RuntimeError("PostgreSQL source/private baseline changed during validation")
    save("validation", {"scope": link.PREFIX, "at": time.time(), "fingerprints": source,
                        "templateFingerprint": secure.template_fingerprint(payload), "context": context,
                        "publicKeySha256": hashlib.sha256(
                            payload["properties"]["parameters"]["sshPublicKey"]["value"].encode()).hexdigest(),
                        "changes": [{"resourceId": item["resourceId"], "changeType": item["changeType"]}
                                    for item in changes if item["changeType"] not in ("Ignore", "NoChange")]})
    print("Provider validation passed: exactly14new PostgreSQL resources; no existing-resource mutation.")


def deploy(arm):
    require_unattempted()
    proof = json.loads(path("validation").read_text())
    payload = body()
    if (proof.get("scope") != link.PREFIX or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 3600
            or proof.get("context") != baseline(arm)
            or proof.get("templateFingerprint") != secure.template_fingerprint(payload)
            or proof.get("publicKeySha256") != hashlib.sha256(
                payload["properties"]["parameters"]["sshPublicKey"]["value"].encode()).hexdigest()):
        raise RuntimeError("Fresh source/compiled/private-bound PostgreSQL validation required")
    check_changes(proof["changes"])
    owner = {"scope": link.PREFIX, "submittedAt": time.time(), "fingerprints": proof["fingerprints"]}
    with path("owner").open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    arm.deployment(DEPLOYMENT, "", payload)
    deadline = time.monotonic() + 1800
    while True:
        result = arm.deployment(DEPLOYMENT, "")
        properties = result["properties"]
        if properties["provisioningState"] in ("Succeeded", "Failed", "Canceled"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original PostgreSQL allocation incomplete; inspect, never replay")
        time.sleep(5)
    owner.update(state=properties["provisioningState"], correlationId=properties.get("correlationId"))
    save("owner", owner)
    if owner["state"] != "Succeeded":
        raise RuntimeError("Original PostgreSQL deployment failed; inspect, never replay")
    observe(arm)


def observe(arm):
    owner = json.loads(path("owner").read_text())
    if owner.get("scope") != link.PREFIX or owner.get("state") != "Succeeded":
        raise RuntimeError("Successful original PostgreSQL deployment ownership required")
    reports = {}
    for name, target in VM.items():
        vm = get(arm, target, "2024-11-01")
        deadline = time.monotonic() + 600
        while vm["properties"].get("provisioningState") != "Succeeded":
            if vm["properties"].get("provisioningState") in ("Failed", "Canceled"):
                raise RuntimeError("Owned PostgreSQL VM failed; inspect without recreating")
            if time.monotonic() >= deadline:
                raise TimeoutError("Owned PostgreSQL VM still updating; inspect without replay")
            time.sleep(5)
            vm = get(arm, target, "2024-11-01")
        expected = node.NODES[name]
        properties = vm["properties"]
        sku = "Standard_D2s_v5" if name == "quorum" else "Standard_E8s_v6"
        nic = get(arm, link.NETWORK + "networkInterfaces/" + expected["vm"] + "-nic")
        configs = nic["properties"]["ipConfigurations"]
        if (properties.get("provisioningState") != "Succeeded" or vm.get("zones") != [expected["zone"]]
                or properties["hardwareProfile"]["vmSize"] != sku or len(configs) != 1
                or configs[0]["properties"].get("publicIPAddress")
                or configs[0]["properties"].get("privateIPAddress") != expected["ip"]
                or configs[0]["properties"]["subnet"]["id"].lower() != SUBNET.lower()):
            raise RuntimeError("Actual PostgreSQL VM/network/zone differs from approval")
        disks = properties["storageProfile"].get("dataDisks", [])
        if name != "quorum":
            disk_id = link.PREFIX + "/providers/Microsoft.Compute/disks/" + expected["vm"] + "-data"
            if (properties["storageProfile"].get("diskControllerType") != "NVMe" or len(disks) != 1
                    or disks[0].get("lun") != 0 or disks[0].get("caching") != "None"
                    or disks[0]["managedDisk"]["id"].lower() != disk_id.lower()):
                raise RuntimeError("Actual PostgreSQL LUN0 is not the approved persistent disk")
            disk = get(arm, disk_id, "2024-03-02")
            if (disk["sku"]["name"] != "PremiumV2_LRS" or disk.get("zones") != [expected["zone"]]
                    or disk["properties"].get("diskSizeGB") != 1024
                    or disk["properties"].get("diskIOPSReadWrite") != 10000
                    or disk["properties"].get("diskMBpsReadWrite") != 600):
                raise RuntimeError("Actual PostgreSQL data storage differs from approval")
        elif disks:
            raise RuntimeError("Witness unexpectedly has a data disk")
        os_disk = properties["storageProfile"]["osDisk"]["managedDisk"]["id"]
        if not os_disk.lower().startswith(link.PREFIX.lower() + "/providers/microsoft.compute/disks/"):
            raise RuntimeError("Implicit PostgreSQL OS disk crosses approved scope")
        arm.request("PATCH", "https://management.azure.com" + os_disk +
                    "/providers/Microsoft.Resources/tags/default?api-version=2021-04-01",
                    {"operation": "Merge", "properties": {"tags": {"Contact": "Bob Ward", "demo": "caldovabank"}}})
        if get(arm, os_disk, "2024-03-02").get("tags", {}).get("Contact") != "Bob Ward":
            raise RuntimeError("Owned PostgreSQL OS disk contact tag not verified")
        reports[name] = {"vm": vm["id"], "sku": sku, "zone": expected["zone"],
                         "ip": expected["ip"], "osDisk": os_disk}
    bare.benchmark_readiness()
    save("infrastructure-verified", {"scope": link.PREFIX, "report": reports, "observedAt": time.time()})
    print(json.dumps(reports, indent=2))


def secret_path():
    return Path(os.environ["LOCALAPPDATA"]) / "CaldovaBank" / "orcas-bare-postgres.dpapi"


def bundles(create=False):
    target = secret_path()
    if target.exists():
        result = json.loads(secure.crypt(target.read_bytes(), False))
        if set(result) != set(node.NODES) or any(
                value.get("node") != name or value.get("cluster") != node.CLUSTER
                for name, value in result.items()):
            raise RuntimeError("Original protected PostgreSQL credentials cross scope")
        return result
    if not create:
        raise RuntimeError("Protected PostgreSQL credentials missing; never rotate implicitly")
    from tools.credentials import certificates
    from tools.ha_activate import certificate_bundles
    result = certificate_bundles(node.NODES, certificates(), node.CLUSTER)
    result["primary"]["db-password"] = secrets.token_urlsafe(48)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(secure.crypt(json.dumps(result).encode(), True))
    return result


def encrypt(value, public):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(12)
    wrapped = serialization.load_pem_public_key(public.encode()).encrypt(
        key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return json.dumps({name: base64.b64encode(data).decode() for name, data in {
        "key": wrapped, "nonce": nonce,
        "data": AESGCM(key).encrypt(nonce, json.dumps(value).encode(), node.CLUSTER.encode())}.items()})


def remote(arm, name, stage, script):
    if name not in VM:
        raise RuntimeError("Only the three approved new PostgreSQL VMs may be configured")
    protected = bundles() if secret_path().exists() else {}
    redact = tuple(value[key] for value in protected.values()
                   for key in ("db-password", "replication_password", "api_password") if key in value)
    return bare.command(arm, "postgres-" + name + "-" + stage, script, vm=VM[name],
                        marker=node.MARKER, redact_values=redact)


def source_script(root="/opt/caldova-pg", entry="node.py", *, files=None):
    files = {entry if name == "node.py" else name:
             base64.b64encode((ROOT / source).read_bytes()).decode()
             for name, source in (FILES if files is None else files).items()}
    return """python3 - <<'CALDOVA_POSTGRES_SOURCE'
import base64,json,os
from pathlib import Path
os.umask(0o077)
root=Path('""" + root + """')
root.mkdir(mode=0o755,exist_ok=True)
for name,value in json.loads('""" + json.dumps(files) + """').items():
 target=root/name
 target.parent.mkdir(exist_ok=True)
 target.write_bytes(base64.b64decode(value))
CALDOVA_POSTGRES_SOURCE
"""


def setup(arm):
    observe(arm)
    proof = json.loads(path("infrastructure-verified").read_text())
    if proof.get("scope") != link.PREFIX:
        raise RuntimeError("Exact original PostgreSQL infrastructure proof required")
    with path("setup-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    complete_setup(arm)


def resume_case_recovery(arm):
    original = json.loads(path("setup-owner").read_text())
    failed = json.loads(bare.path("postgres-primary-prepare-result").read_text())
    messages = "\n".join(item.get("message", "") for item in failed.get("result", {}).get("value", []))
    if (original.get("scope") != link.PREFIX or failed.get("scope") != link.PREFIX
            or "Owned PostgreSQL prepare failed: RuntimeError" not in messages
            or path("primary-prepared").exists() or path("empty-database").exists()
            or any(bare.path("postgres-" + name + "-prepare-owner").exists()
                   for name in ("standby", "quorum"))):
        raise RuntimeError("Continuation requires the inspected original pre-native primary metadata failure")
    observe(arm)
    with path("case-recovery-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    complete_setup(arm, recover_primary=True)


def complete_setup(arm, recover_primary=False):
    public = {}
    for name in node.NODES:
        phase = "prepare-case-recovery" if name == "primary" and recover_primary else "prepare"
        report = remote(arm, name, phase, "set -eu\n" + source_script() +
                        "python3 /opt/caldova-pg/node.py " + phase + " --node " + name)
        if report.get("prepare", {}).get("state") != "Succeeded" or not report.get("transportPublicKey"):
            raise RuntimeError("Owned PostgreSQL native preparation did not complete")
        public[name] = report["transportPublicKey"]
        save(name + "-prepared", {"scope": link.PREFIX, "report": report, "at": time.time()})
        print(name + ": native preparation verified.", flush=True)
    finish_setup(arm, public, bundles(create=True))


def resume_configure_readiness(arm):
    original = json.loads(path("case-recovery-owner").read_text())
    failed = json.loads(bare.path("postgres-primary-configure-result").read_text())
    messages = "\n".join(item.get("message", "") for item in failed.get("result", {}).get("value", []))
    if (original.get("scope") != link.PREFIX or failed.get("scope") != link.PREFIX
            or "Owned PostgreSQL configure failed: RuntimeError" not in messages
            or path("empty-database").exists()
            or bare.path("postgres-standby-configure-owner").exists()
            or any(bare.path("postgres-" + name + "-start-owner").exists() for name in ("primary", "standby"))):
        raise RuntimeError("Continuation requires the inspected original pre-format readiness failure")
    public = {}
    for name in node.NODES:
        proof = json.loads(path(name + "-prepared").read_text())
        report = proof.get("report", {})
        if (proof.get("scope") != link.PREFIX or report.get("node") != name
                or report.get("prepare", {}).get("state") != "Succeeded"
                or not report.get("transportPublicKey")):
            raise RuntimeError("All three original successful preparations are required; no reinstallation")
        public[name] = report["transportPublicKey"]
    observe(arm)
    with path("configure-readiness-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    finish_setup(arm, public, bundles(), recover_primary_config=True)


def finish_setup(arm, public, values, recover_primary_config=False):
    for name in node.NODES:
        phase = "configure-ready-recovery" if name == "primary" and recover_primary_config else "configure"
        payload = base64.b64encode(encrypt(values[name], public[name]).encode()).decode()
        script = ("set -eu\n" + (source_script() if phase != "configure" else "") +
                  "printf '%s' '" + payload + "' | base64 -d | "
                  "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py " + phase + " --node " + name)
        report = remote(arm, name, phase, script)
        if report.get("configure", {}).get("state") != "Succeeded":
            raise RuntimeError("Owned PostgreSQL quorum/storage/TLS configuration not verified")
        print(name + ": private quorum/storage/TLS configured.", flush=True)
    activate_empty(arm)


def resume_config_path(arm):
    original = json.loads(path("configure-readiness-owner").read_text())
    if (original.get("scope") != link.PREFIX or path("empty-database").exists()
            or bare.path("postgres-standby-start-owner").exists()):
        raise RuntimeError("Public-path repair requires the original uncompleted empty HA activation")
    for name in node.NODES:
        stage = "configure-ready-recovery" if name == "primary" else "configure"
        result = json.loads(bare.path("postgres-" + name + "-" + stage + "-result").read_text())
        messages = "\n".join(item.get("message", "") for item in result.get("result", {}).get("value", []))
        markers = [json.loads(line[len(node.MARKER):]) for line in messages.splitlines()
                   if line.startswith(node.MARKER)]
        if (result.get("scope") != link.PREFIX or len(markers) != 1
                or markers[0].get("configure", {}).get("state") != "Succeeded"):
            raise RuntimeError("All three original successful node configurations required")
    observe(arm)
    with path("config-path-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    script = """python3 - <<'CALDOVA_PUBLIC_PATH'
import sys,json,stat
from pathlib import Path
sys.path.insert(0,'/opt/caldova-pg')
import node
node.hardware('primary')
directory=Path('/etc/postgresql/17')
observed=directory.stat()
if (observed.st_uid!=0 or stat.S_IMODE(observed.st_mode)!=0o700
    or (node.ROOT/'create-empty-owner.json').exists()
    or node.phase_result('configure').get('state')!='Succeeded'
    or json.loads((node.ROOT/'start-result.json').read_text()).get('state')!='Succeeded'
    or node.ha.quorum_health(nodes=node.NODES)!=3):
 raise RuntimeError('Repair is limited to the inspected public config-parent permission failure')
directory.chmod(0o755)
print(node.MARKER+json.dumps({'state':'Succeeded','directory':str(directory),'mode':'0755'}))
CALDOVA_PUBLIC_PATH
"""
    report = remote(arm, "primary", "config-path-repair", script)
    if report.get("state") != "Succeeded" or report.get("mode") != "0755":
        raise RuntimeError("Public PostgreSQL config-parent repair not verified")
    activate_empty(arm, primary_already_started=True)


def resume_config_location(arm):
    original = json.loads(path("config-path-owner").read_text())
    failure = json.loads(bare.path("postgres-primary-wait-primary-path-repair-result").read_text())
    messages = "\n".join(item.get("message", "") for item in failure.get("result", {}).get("value", []))
    if (original.get("scope") != link.PREFIX or failure.get("scope") != link.PREFIX
            or "Original primary start not verified" not in messages
            or path("empty-database").exists() or bare.path("postgres-standby-start-owner").exists()):
        raise RuntimeError("Configuration-location repair requires the inspected original empty HA startup failure")
    observe(arm)
    with path("config-location-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    report = remote(arm, "primary", "repair-config-location", "set -eu\n" + source_script() +
                    "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py repair-config-location --node primary")
    if (report.get("state") != "Succeeded" or report.get("dataDeleted") is not False
            or report.get("configurationDirectory") != "/pgdata/17/main"):
        raise RuntimeError("Targeted PostgreSQL configuration-location repair not verified")
    print("Primary configuration location corrected; verifying actual readiness.", flush=True)
    activate_empty(arm, primary_already_started=True, primary_wait_stage="wait-primary-config-location")


def activate_empty(arm, primary_already_started=False, primary_wait_stage=None):
    for name in ("primary", "standby"):
        if not (name == "primary" and primary_already_started):
            remote(arm, name, "start", "set -eu\n" +
                   (source_script() if primary_already_started else "") +
                   "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py start --node " + name)
            print(name + ": owned Patroni start submitted.", flush=True)
        if name == "primary":
            script = """/opt/caldova-pg/venv/bin/python - <<'CALDOVA_PRIMARY'
import sys,time,json,urllib.error
sys.path.insert(0,'/opt/caldova-pg')
import node
for _ in range(90):
 try:
  report=node.ha.patroni_status('primary',nodes=node.NODES)
  if report.get('role')=='primary' and report.get('state')=='running':
   print(node.MARKER+json.dumps({'primaryReady':True}))
   break
 except OSError:
  pass
 time.sleep(5)
else:
 raise RuntimeError('Original primary start not verified; no replay')
CALDOVA_PRIMARY
"""
            stage = primary_wait_stage or ("wait-primary-path-repair" if primary_already_started else "wait-primary")
            remote(arm, name, stage, script)
            print("Primary is running and owns the HA cluster.", flush=True)
    script = """/opt/caldova-pg/venv/bin/python - <<'CALDOVA_SYNC'
import sys,time,json,urllib.error
sys.path.insert(0,'/opt/caldova-pg')
import node
for _ in range(90):
 try:
  report=node.health('primary')
  print(node.MARKER+json.dumps(report))
  break
 except (RuntimeError,OSError):
  pass
 time.sleep(5)
else:
 raise RuntimeError('Strict synchronous HA did not become ready; inspect original nodes')
CALDOVA_SYNC
"""
    health = remote(arm, "primary", "wait-sync", script)
    complete_empty(arm, health)


def resume_health_verification(arm):
    original = json.loads(path("config-location-owner").read_text())
    failure = json.loads(bare.path("postgres-primary-wait-sync-result").read_text())
    messages = "\n".join(item.get("message", "") for item in failure.get("result", {}).get("value", []))
    if (original.get("scope") != link.PREFIX or failure.get("scope") != link.PREFIX
            or "Strict synchronous HA did not become ready" not in messages
            or path("empty-database").exists() or bare.path("postgres-primary-create-empty-owner").exists()
            or not bare.path("postgres-standby-start-result").exists()):
        raise RuntimeError("Address-verification continuation requires the inspected initialized empty HA pair")
    observe(arm)
    with path("health-verification-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "fingerprints": fingerprints(), "at": time.time()}))
    health = remote(arm, "primary", "verify-sync-address", "set -eu\n" + source_script() +
                    "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py health --node primary")
    if health.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Fresh strict synchronous HA verification failed; no empty database creation")
    complete_empty(arm, health)


def complete_empty(arm, health):
    print("Strict synchronous streaming and three healthy quorum voters verified.", flush=True)
    report = remote(arm, "primary", "create-empty", "set -eu\n/opt/caldova-pg/venv/bin/python "
                    "/opt/caldova-pg/node.py create-empty --node primary")
    if report.get("empty") is not True or report.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Approved empty synchronous database not verified")
    save("empty-database", {"scope": link.PREFIX, "health": health, "report": report, "at": time.time()})
    verify_client(arm)


def repair_backend_pool(arm):
    database = json.loads(path("empty-database").read_text())
    failure = json.loads(bare.path("postgres-client-verify-result").read_text())
    messages = "\n".join(item.get("message", "") for item in failure.get("result", {}).get("value", []))
    if (database.get("scope") != link.PREFIX or database.get("report", {}).get("empty") is not True
            or failure.get("scope") != link.PREFIX or "ConnectionTimeout" not in messages
            or path("ready-empty").exists()):
        raise RuntimeError("Pool repair requires the inspected empty-database client timeout")
    observe(arm)
    lb = get(arm, LOAD_BALANCER)
    pool = get(arm, BACKEND_POOL)
    properties = pool["properties"]
    probe = lb["properties"]["probes"]
    frontend = lb["properties"]["frontendIPConfigurations"]
    if (pool.get("id", "").lower() != BACKEND_POOL.lower()
            or properties.get("provisioningState") != "Succeeded"
            or properties.get("loadBalancerBackendAddresses") != []
            or properties.get("backendIPConfigurations")
            or len(probe) != 1 or probe[0]["properties"].get("protocol") != "Http"
            or probe[0]["properties"].get("port") != 8008
            or probe[0]["properties"].get("requestPath") != "/primary"
            or len(frontend) != 1 or frontend[0]["properties"].get("privateIPAddress") != node.FRONTEND):
        raise RuntimeError("Only the inspected empty private pool with its original primary probe may be repaired")
    addresses = [{"name": "database-" + str(index), "properties": {
        "ipAddress": node.NODES[name]["ip"], "virtualNetwork": {"id": link.VNET}}}
        for index, name in enumerate(("primary", "standby"))]
    with path("backend-pool-repair-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "pool": pool, "addresses": addresses, "at": time.time()}))
    health = remote(arm, "primary", "health-before-pool-repair",
                    "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py health --node primary")
    if health.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Fresh strict synchronous HA must pass before pool repair")
    arm.request("PUT", "https://management.azure.com" + BACKEND_POOL + "?api-version=2024-05-01",
                {"properties": {"loadBalancerBackendAddresses": addresses}})
    deadline = time.monotonic() + 300
    while True:
        actual = get(arm, BACKEND_POOL)["properties"]
        if actual.get("provisioningState") in ("Failed", "Canceled"):
            raise RuntimeError("Original backend-pool repair failed; no replay")
        observed = [{"name": value.get("name"), "properties": {
            "ipAddress": value.get("properties", {}).get("ipAddress"),
            "virtualNetwork": value.get("properties", {}).get("virtualNetwork")}}
            for value in actual.get("loadBalancerBackendAddresses", [])]
        observed.sort(key=lambda value: value["name"] or "")
        if actual.get("provisioningState") == "Succeeded" and observed == addresses:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original pool repair did not verify both approved addresses; no replay")
        time.sleep(5)
    current = get(arm, LOAD_BALANCER)["properties"]
    for key in ("frontendIPConfigurations", "probes", "loadBalancingRules"):
        before = [(value["name"], value["properties"]) for value in lb["properties"][key]]
        after = [(value["name"], value["properties"]) for value in current[key]]
        if before != after:
            raise RuntimeError("Existing private load-balancer routing/probe changed unexpectedly")
    save("backend-pool-repair-verified", {"scope": link.PREFIX, "state": "Succeeded",
                                       "addresses": addresses, "health": health, "at": time.time()})
    print("Both private PostgreSQL backends verified; existing primary-only routing retained.", flush=True)
    verify_client(arm, stage="postgres-client-verify-pool-repair")


def verify_client(arm, stage="postgres-client-verify"):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    value = bundles()["primary"]
    public = json.loads(bare.path("client-verified").read_text())["report"]["transportPublicKey"]
    credential = serialization.load_pem_public_key(public.encode()).encrypt(
        value["db-password"].encode(),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    request = {"node": "client", "cluster": node.CLUSTER, "db-tls-ca": value["db-tls-ca"],
               "credential": base64.b64encode(credential).decode()}
    payload = base64.b64encode(json.dumps(request).encode()).decode()
    report = bare.command(
        arm, stage, "set -eu\n" +
        source_script("/opt/caldova-bare", "postgres_node.py") +
        "printf '%s' '" + payload + "' | base64 -d | /opt/caldova-bare/venv/bin/python "
        "/opt/caldova-bare/postgres_node.py verify-client",
        marker=node.MARKER, redact_values=(value["db-password"],))
    if (report.get("state") != "Succeeded" or report.get("empty") is not True
            or report.get("peerAddress") != node.FRONTEND or report.get("sourceAddress") != node.CLIENT
            or report.get("certificateVerified") is not True):
        raise RuntimeError("Reused benchmark client private SQL verification failed")
    bare.benchmark_readiness()
    save("ready-empty", {"scope": link.PREFIX, "report": report, "at": time.time()})
    print(json.dumps(report, indent=2))


def initialize_data(arm):
    proof = json.loads(path("ready-empty").read_text())
    if (proof.get("scope") != link.PREFIX or proof.get("report", {}).get("empty") is not True
            or proof["report"].get("certificateVerified") is not True
            or proof["report"].get("peerAddress") != node.FRONTEND
            or path("data-initialize-owner").exists() or path("data-ready").exists()):
        raise RuntimeError("One specifically approved first load requires the original private empty-database proof")
    observe(arm)
    bare.inspect_client()
    request = {"runId": str(uuid.uuid4()), "environment": "koreacentral", "host": node.HOST,
               "address": node.FRONTEND, "database": node.DATABASE, "user": "caldova",
               "scale": 13333, "binarySha256": data.BINARY_HASH, "workloadSha256": data.WORKLOAD_HASH,
               "credential": bare.encrypted_credential(password=bundles()["primary"]["db-password"])}
    data.validate_request(request)
    with path("data-initialize-owner").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "request": {
            key: value for key, value in request.items() if key != "credential"},
            "fingerprints": fingerprints(), "at": time.time()}))
    health = remote(arm, "primary", "health-before-data-initialize",
                    "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py health --node primary")
    if health.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Fresh strict synchronous HA must pass before first data load")
    save("data-initialize-ha-before", {"scope": link.PREFIX, "report": health, "at": time.time()})
    payload = base64.b64encode(json.dumps(request).encode()).decode()
    script = """set -eu
test ! -e /opt/caldova-bare/postgres-data/initialize-owner.json
test ! -e /opt/caldova-bare/postgres-data/initialize-result.json
test ! -e /opt/caldova-bare/postgres-data/initialize-request.json
install -d -m 0700 /opt/caldova-bare/postgres-data
""" + source_script("/opt/caldova-bare/postgres-data/code", files=DATA_FILES) + """
python3 - <<'CALDOVA_POSTGRES_LOAD_REQUEST'
import base64,os
from pathlib import Path
os.umask(0o077)
with Path('/opt/caldova-bare/postgres-data/initialize-request.json').open('x') as stream:
 stream.write(base64.b64decode('""" + payload + """').decode()+'\\n')
CALDOVA_POSTGRES_LOAD_REQUEST
systemd-run --unit=caldova-bare-postgres-initialize --property=Type=exec --property=WorkingDirectory=/opt/caldova-bare/postgres-data/code --property=RuntimeMaxSec=32400 --property=TimeoutStopSec=30 --property=KillMode=control-group /bin/bash -c 'exec /opt/caldova-bare/venv/bin/python -m tools.bare_postgres_data initialize < /opt/caldova-bare/postgres-data/initialize-request.json'
""" + data_status_script(wait_start=True)
    report = bare.command(arm, "postgres-data-initialize-launch", script, marker=data.MARKER,
                          redact_values=(bundles()["primary"]["db-password"],))
    save("data-initialize-status", {"scope": link.PREFIX, "report": report, "at": time.time()})
    if (report.get("runId") != request["runId"] or report.get("state") not in ("Running", "Succeeded")
            or report.get("peerAddress") != node.FRONTEND or report.get("sourceAddress") != node.CLIENT
            or report.get("certificateVerified") is not True
            or report.get("state") == "Running" and (
                not report.get("nativePids") or report.get("systemd", {}).get("ActiveState") != "active")):
        raise RuntimeError("Original PostgreSQL first-load launch not verified; inspect, never replay")
    print(json.dumps(report, indent=2))


def data_status_script(wait_start=False):
    return """/opt/caldova-bare/venv/bin/python - <<'CALDOVA_POSTGRES_LOAD_STATUS'
import sys,time,json
sys.path.insert(0,'/opt/caldova-bare/postgres-data/code')
from tools import bare_postgres_data as data
for _ in range(""" + ("20" if wait_start else "1") + """):
 report=data.status()
 if report.get('nativePids') or report.get('state') in ('Failed','Succeeded','Unknown'):
  break
 time.sleep(""" + ("3" if wait_start else "0") + """)
print(data.MARKER+json.dumps(report))
CALDOVA_POSTGRES_LOAD_STATUS
"""


def data_status(arm):
    owner = json.loads(path("data-initialize-owner").read_text())
    if owner.get("scope") != link.PREFIX:
        raise RuntimeError("Original scoped PostgreSQL first-load owner required")
    report = bare.command(arm, "postgres-data-status-" + str(time.time_ns()), data_status_script(), marker=data.MARKER)
    report.update(data.generation_progress(report.get("recentNativeOutput", "")))
    if report.get("state") == "Running" and report.get("phase") == "NativeInitialization":
        report["nativeServerProgress"] = data_server_progress(arm)
    save("data-initialize-status", {"scope": link.PREFIX, "report": report, "at": time.time()})
    print(json.dumps(report, indent=2))
    if report.get("runId") != owner["request"]["runId"] or report.get("state") not in ("Running", "Succeeded"):
        raise RuntimeError("Original PostgreSQL data load is failed or unknown; no reset or replay")
    if report["state"] == "Succeeded" and not path("data-ready").exists():
        if (report.get("nativeExit") != 0 or report.get("nativeTimedOut") is not False
                or report.get("counts") != EXPECTED_COUNTS
                or report.get("primaryKeysVerified") is not True
                or report.get("systemd", {}).get("MainPID") != "0"
                or report["systemd"].get("ActiveState") != "inactive"):
            raise RuntimeError("Complete native/count/index/terminal proof required before data readiness")
        health = remote(arm, "primary", "health-after-data-initialize",
                        "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py health --node primary")
        if health.get("ha", {}).get("healthy") is not True:
            raise RuntimeError("Post-load strict synchronous HA not verified")
        save("data-ready", {"scope": link.PREFIX, "report": report, "health": health, "at": time.time()})
        print("Exact matched PostgreSQL dataset and post-load strict synchronous HA verified.", flush=True)


def data_server_progress(arm):
    statement = (
        "SELECT json_build_object('vacuum',coalesce((SELECT json_agg(json_build_object("
        "'phase',phase,'table',relid::regclass::text,'heapBlocksTotal',heap_blks_total,"
        "'heapBlocksScanned',heap_blks_scanned,'heapBlocksVacuumed',heap_blks_vacuumed)) "
        "FROM pg_stat_progress_vacuum WHERE datname='caldova_bare'),'[]'::json),"
        "'indexes',coalesce((SELECT json_agg(json_build_object('phase',phase,'table',relid::regclass::text,"
        "'blocksTotal',blocks_total,'blocksDone',blocks_done,'tuplesTotal',tuples_total,'tuplesDone',tuples_done)) "
        "FROM pg_stat_progress_create_index WHERE datname='caldova_bare'),'[]'::json));")
    script = ("/opt/caldova-pg/venv/bin/python - <<'CALDOVA_DATA_PROGRESS'\nimport sys,json\n"
              "sys.path.insert(0,'/opt/caldova-pg')\nimport node\nfrom app.ha_bootstrap import sql\n"
              "report=json.loads(sql(" + repr(statement) + ",node.DATABASE))\n"
              "print(node.MARKER+json.dumps(report))\nCALDOVA_DATA_PROGRESS\n")
    return remote(arm, "primary", "data-stage-progress-" + str(time.time_ns()), script)


def benchmark_request(run_id):
    request = {"runId": str(uuid.UUID(run_id)), "environment": "koreacentral", "host": node.HOST,
               "address": node.FRONTEND, "database": node.DATABASE, "user": "caldova",
               "scale": 13333, "binarySha256": data.BINARY_HASH, "workloadSha256": data.WORKLOAD_HASH,
               "credential": bare.encrypted_credential(password=bundles()["primary"]["db-password"]),
               "clients": 64, "threads": 64, "duration": 300}
    native_run.validate_request(request)
    return request


def ha_snapshot(arm, stage, sql=False):
    if sql:
        return remote(arm, "primary", stage,
                      "/opt/caldova-pg/venv/bin/python /opt/caldova-pg/node.py health --node primary")
    return remote(arm, "primary", stage, """/opt/caldova-pg/venv/bin/python - <<'CALDOVA_REST_HA'
import sys,json,time
sys.path.insert(0,'/opt/caldova-pg')
import node
primary=node.ha.patroni_status('primary','primary',nodes=node.NODES)
standby=node.ha.patroni_status('standby','synchronous',nodes=node.NODES)
config=node.ha.patroni_status('primary','config',nodes=node.NODES)
voters=node.ha.quorum_health(nodes=node.NODES)
if (primary.get('role')!='primary' or primary.get('state')!='running'
 or standby.get('role')!='replica' or standby.get('state')!='running'
 or config.get('synchronous_mode') is not True
 or config.get('synchronous_mode_strict') is not True
 or config.get('synchronous_node_count')!=1 or voters!=3):
 raise RuntimeError('Strict synchronous Patroni REST/quorum health failed')
print(node.MARKER+json.dumps({'ha':{'healthy':True,'strict_synchronous':True,
 'healthy_quorum_voters':voters,'synchronousStandbyEndpoint':True},
 'observedAt':time.time(),'probeMode':'Patroni REST and mTLS etcd only; no in-run SQL'}))
CALDOVA_REST_HA
""")


def benchmark_check(arm):
    proof = json.loads(path("data-ready").read_text())
    if (proof.get("scope") != link.PREFIX or proof.get("report", {}).get("counts") != EXPECTED_COUNTS
            or proof["report"].get("state") != "Succeeded" or proof.get("health", {}).get("ha", {}).get("healthy") is not True):
        raise RuntimeError("Completed exact PostgreSQL data and post-load HA proof required")
    observe(arm)
    bare.inspect_client()
    token = str(time.time_ns())
    health = ha_snapshot(arm, "benchmark-check-ha-" + token, sql=True)
    if health.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Live strict synchronous PostgreSQL HA not ready")
    request = benchmark_request(str(uuid.uuid4()))
    payload = base64.b64encode(json.dumps(request).encode()).decode()
    script = ("set -eu\n" + source_script("/opt/caldova-bare/postgres-data/code", files=DATA_FILES) +
              "printf '%s' '" + payload + "' | base64 -d | /opt/caldova-bare/venv/bin/python -c \""
              "import sys; sys.path.insert(0,'/opt/caldova-bare/postgres-data/code'); "
              "from tools.bare_postgres_run import main; main()\" preflight")
    report = bare.command(arm, "postgres-benchmark-check-" + token, script, marker=native_run.MARKER,
                          redact_values=(bundles()["primary"]["db-password"],))
    if (report.get("state") != "Ready" or report.get("availableConnections", 0) < 72
            or report.get("certificateVerified") is not True or report.get("peerAddress") != node.FRONTEND):
        raise RuntimeError("Fresh native/private TLS/headroom check did not pass")
    save("benchmark-readiness", {"scope": link.PREFIX, "report": report, "health": health, "at": time.time()})
    print(json.dumps(report, indent=2))
    return report, health


def benchmark_status_script(run_id):
    native_run.directory(run_id)
    return ("/opt/caldova-bare/venv/bin/python -c \"import sys; "
            "sys.path.insert(0,'/opt/caldova-bare/postgres-data/code'); "
            "from tools.bare_postgres_run import main; main()\" status --run-id " + run_id)


def run_benchmark(arm, run_id):
    run_id = str(uuid.UUID(run_id))
    stage = "run-" + run_id
    ready = json.loads(path("benchmark-readiness").read_text())
    if ready.get("scope") != link.PREFIX or ready.get("report", {}).get("state") != "Ready":
        raise RuntimeError("Passing live benchmark check and fresh exact run approval required")
    with path(stage + "-approval").open("x") as stream:
        stream.write(json.dumps({"scope": link.PREFIX, "runId": run_id, "clients": 64, "threads": 64,
                                 "duration": 300, "workload": "stock tpcb-like", "noWarmup": True,
                                 "noVacuum": True, "at": time.time()}))
    _, health = benchmark_check(arm)
    samples = [{"phase": "before", "observedAt": time.time(), "report": health}]
    request = benchmark_request(run_id)
    payload = base64.b64encode(json.dumps(request).encode()).decode()
    root = "/opt/caldova-bare/postgres-data/runs/" + run_id
    unit = native_run.unit(run_id)
    script = """set -eu
test ! -e """ + root + """/owner.json
test ! -e """ + root + """/result.json
test ! -e """ + root + """/request.json
install -d -m 0700 """ + root + """
python3 - <<'CALDOVA_POSTGRES_RUN_REQUEST'
import base64,os
from pathlib import Path
os.umask(0o077)
with Path('""" + root + """/request.json').open('x') as stream:
 stream.write(base64.b64decode('""" + payload + """').decode()+'\\n')
CALDOVA_POSTGRES_RUN_REQUEST
systemd-run --unit=""" + unit + """ --property=Type=exec --property=WorkingDirectory=/opt/caldova-bare/postgres-data/code --property=RuntimeMaxSec=900 --property=TimeoutStopSec=15 --property=KillMode=control-group /bin/bash -c 'exec /opt/caldova-bare/venv/bin/python -m tools.bare_postgres_run benchmark < """ + root + """/request.json'
/opt/caldova-bare/venv/bin/python - <<'CALDOVA_POSTGRES_RUN_START'
import sys,json,time
from pathlib import Path
sys.path.insert(0,'/opt/caldova-bare/postgres-data/code')
from tools import bare_postgres_run as worker
for _ in range(20):
 if (Path('""" + root + """')/'owner.json').exists():
  report=worker.status('""" + run_id + """')
  if report.get('nativeLaunchedAt') or report.get('state') in ('Failed','Succeeded','Unknown'):
   print(worker.MARKER+json.dumps(report))
   break
 time.sleep(3)
else:
 raise RuntimeError('Owned PostgreSQL benchmark start not verified; no replay')
CALDOVA_POSTGRES_RUN_START
"""
    report = bare.command(arm, "postgres-" + stage + "-launch", script, marker=native_run.MARKER,
                          redact_values=(bundles()["primary"]["db-password"],))
    deadline = time.monotonic() + 900
    while True:
        save(stage + "-status", {"scope": link.PREFIX, "report": report, "at": time.time()})
        if report.get("state") != "Running":
            break
        try:
            snapshot = ha_snapshot(arm, stage + "-ha-during-" + str(time.time_ns()))
            if snapshot.get("ha", {}).get("healthy") is not True:
                raise RuntimeError("During-run HA sample not healthy")
        except (RuntimeError, ValueError, OSError):
            bare.command(arm, "postgres-" + stage + "-ha-stop", "systemctl stop " + unit + "\n" +
                         benchmark_status_script(run_id), marker=native_run.MARKER)
            raise RuntimeError("During-run HA failed; stop requested for only the owned PostgreSQL run") from None
        samples.append({"phase": "during", "observedAt": snapshot["observedAt"], "report": snapshot})
        save(stage + "-ha", {"scope": link.PREFIX, "samples": samples})
        if time.monotonic() >= deadline:
            raise TimeoutError("Original benchmark remains unverified; native/unit watchdogs are bounded")
        time.sleep(20)
        report = bare.command(arm, "postgres-" + stage + "-status-" + str(time.time_ns()),
                              benchmark_status_script(run_id), marker=native_run.MARKER)
    if (report.get("state") != "Succeeded" or report.get("runId") != run_id or report.get("nativeExit") != 0
            or report.get("nativeExpired") is not False or report.get("nativeStopped") is not False
            or report.get("historyDelta") != report.get("summary", {}).get("transactions")
            or report.get("summary", {}).get("errors") != 0 or report["summary"].get("unknown") != 0
            or report.get("peerAddress") != node.FRONTEND or report.get("sourceAddress") != node.CLIENT
            or report.get("systemd", {}).get("ActiveState") != "inactive"
            or report["systemd"].get("MainPID") != "0"
            or not any(sample["phase"] == "during" and
                       report["nativeLaunchedAt"] <= sample["observedAt"] <= report["nativeCompletedAt"]
                       for sample in samples)):
        raise RuntimeError("Original PostgreSQL native/history/terminal/during-HA proof did not verify; no replay")
    after = ha_snapshot(arm, stage + "-ha-after", sql=True)
    if after.get("ha", {}).get("healthy") is not True:
        raise RuntimeError("Post-run strict synchronous HA failed")
    samples.append({"phase": "after", "observedAt": time.time(), "report": after})
    save(stage + "-ha", {"scope": link.PREFIX, "samples": samples})
    save(stage + "-verified", {"scope": link.PREFIX, "report": report, "ha": samples, "at": time.time()})
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "deploy", "observe", "setup", "resume-case-recovery",
                                         "resume-configure-readiness", "resume-config-path", "resume-config-location",
                                         "resume-health-verification", "repair-backend-pool",
                                         "initialize-data", "data-status", "benchmark-check", "run"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    if args.phase not in ("validate", "observe", "data-status", "benchmark-check") and not args.approve:
        raise ValueError("Exact scoped PostgreSQL operation approval required")
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=link.SUBSCRIPTION))
    if args.phase == "run":
        if not args.run_id:
            raise ValueError("A fresh approved benchmark UUID is required")
        run_benchmark(secure.Arm(), args.run_id)
        return
    {"validate": validate, "deploy": deploy, "observe": observe, "setup": setup,
     "resume-case-recovery": resume_case_recovery,
     "resume-configure-readiness": resume_configure_readiness,
     "resume-config-path": resume_config_path,
     "resume-config-location": resume_config_location,
     "resume-health-verification": resume_health_verification,
     "repair-backend-pool": repair_backend_pool,
     "initialize-data": initialize_data, "data-status": data_status,
     "benchmark-check": benchmark_check}[args.phase](secure.Arm())


if __name__ == "__main__":
    main()
