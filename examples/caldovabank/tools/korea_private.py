"""Staged, data-preserving Korea Private Link migration; never runs a benchmark."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
import os
import time
import uuid
import zlib

if __name__ == "__main__":
    os.environ.update(BANK_ENVIRONMENT="koreacentral", COMPARISON_TOPOLOGY="multi-zone-ha")

from azure.identity import AzureCliCredential
from azure.storage.blob import BlobLeaseClient, BlobServiceClient

from app.discovery import private_writer_endpoint
from app.environment import ENVIRONMENTS
from tools import japan, japan_foundation, korea, korea_foundation, non_app_benchmark

ROOT = japan.ROOT
SCOPE = ENVIRONMENTS["koreacentral"]
ENDPOINT_DEPLOYMENT = "caldova-krc-private-endpoint"
ROUTE_DEPLOYMENT = "caldova-krc-private-routing"
PROOF = ROOT / ".azure/korea-private-validation.local.json"
ZONE = SCOPE.horizon_public_host.split(".", 1)[1]
CLUSTER = SCOPE.resource_prefix + "/providers/Microsoft.HorizonDB/clusters/" + SCOPE.cluster
VNET = SCOPE.resource_prefix + "/providers/Microsoft.Network/virtualNetworks/caldova-vnet"
SUBNET = VNET + "/subnets/endpoints"
ENDPOINT = SCOPE.resource_prefix + "/providers/Microsoft.Network/privateEndpoints/caldova-horizon"


def get(resource, version="2024-05-01"):
    SCOPE.check_resource(resource)
    return japan.cli(["rest", "--method", "get", "--url",
                      "https://management.azure.com" + resource + "?api-version=" + version,
                      "--subscription", SCOPE.subscription, "-o", "json"])


def network_metadata():
    japan_foundation.verify_primary(SCOPE)
    cluster = get(CLUSTER, korea.API)["properties"]
    rules = get(CLUSTER + "/pools/DefaultPool/firewallRules", korea.API)["value"]
    if (cluster["network"].get("publicAccess") != "Enabled"
            or cluster["readWritePool"].get("designatedPoolResourceId", "").lower() != (
                CLUSTER + "/pools/DefaultPool").lower()
            or len(rules) != 1
            or any(rules[0]["properties"].get(key) != "0.0.0.0"
                   for key in ("startIpAddress", "endIpAddress"))):
        raise RuntimeError("Existing writer-pool binding and retained Azure-services access changed")
    entries = get(CLUSTER + "/privateLinkResources", korea.API)["value"]
    expected = {"groupId": "DefaultPool", "requiredMembers": ["rw", "ro"],
                "requiredZoneNames": ["privatelink.horizondb.azure.com"]}
    if len(entries) != 1 or any(entries[0]["properties"].get(key) != value
                                for key, value in expected.items()):
        raise RuntimeError("Observed Korea private-link contract changed; inspect, do not guess")
    subnet = get(SUBNET)["properties"]
    if (subnet.get("addressPrefix") != "10.42.3.0/24"
            or subnet.get("privateEndpointNetworkPolicies") != "Disabled"):
        raise RuntimeError("Existing isolated endpoint subnet is not verified")
    return expected


def endpoint_evidence():
    endpoint = get(ENDPOINT)
    nics = [get(item["id"]) for item in endpoint["properties"]["networkInterfaces"]]
    return private_writer_endpoint(endpoint, nics, SCOPE)


def arguments(stage, address=None):
    template = "private-endpoint.bicep" if stage == "endpoint" else "korea-private-routing.bicep"
    values = {"location": SCOPE.region, "horizonId": CLUSTER, "subnetId": SUBNET,
              "vnetId": VNET, "groupId": "DefaultPool",
              "zoneName": "privatelink.horizondb.azure.com", "linkVnet": False}
    if stage == "route":
        if not address:
            raise RuntimeError("Route validation requires the observed private writer address")
        values = {"zoneName": ZONE, "vnetId": VNET, "writerAddress": address}
    parameters = ROOT / "dist" / f"korea-private-{stage}.parameters.local.json"
    parameters.write_text(json.dumps({
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {key: {"value": value} for key, value in values.items()},
    }, indent=2))
    return ["--subscription", SCOPE.subscription, "-g", SCOPE.resource_group,
            "--template-file", str(ROOT / "infra" / template), "--parameters", "@" + str(parameters)]


def expected_creates(stage):
    prefix = SCOPE.resource_prefix + "/providers/Microsoft.Network/"
    zone = "privatelink.horizondb.azure.com" if stage == "endpoint" else ZONE
    names = {prefix + "privateDnsZones/" + zone}
    if stage == "endpoint":
        names |= {ENDPOINT, ENDPOINT + "/privateDnsZoneGroups/default"}
    else:
        names |= {prefix + "privateDnsZones/" + zone + "/A/rw",
                  prefix + "privateDnsZones/" + zone + "/virtualNetworkLinks/caldova-horizon"}
    return {name.lower() for name in names}


def check_changes(changes, stage):
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Private migration preview is missing")
    created = set()
    for change in changes:
        SCOPE.check_resource(change["resourceId"])
        kind = change["changeType"]
        if kind in ("Ignore", "NoChange"):
            continue
        resource = change["resourceId"].lower()
        if kind != "Create" or resource not in expected_creates(stage) or resource in created:
            raise RuntimeError("Private migration preview contains an unapproved resource or mutation")
        created.add(resource)
    if created != expected_creates(stage):
        raise RuntimeError("Private migration preview is incomplete or resources already exist")


def validate_stage(stage, address=None):
    args = arguments(stage, address)
    result = japan.cli(["deployment", "group", "validate", *args, "-o", "json"])
    if result.get("error"):
        raise RuntimeError("Provider validation failed for the exact private migration scope")
    preview = japan.cli(["deployment", "group", "what-if", *args,
                        "--no-pretty-print", "-o", "json"])
    changes = preview.get("changes")
    if not isinstance(changes, list):
        raise RuntimeError("Private migration preview is not inspectable")
    check_changes(changes, stage)
    return changes


def require_unattempted(name):
    deployments = japan.cli(["deployment", "group", "list", "--subscription", SCOPE.subscription,
                             "-g", SCOPE.resource_group, "-o", "json"])
    if any(item["name"] == name for item in deployments):
        raise RuntimeError("This private migration stage was already attempted; inspect, never replay")


def validate():
    metadata = japan_foundation.verify_build()
    if "tools/korea_private.py" not in metadata["sourceFiles"]:
        raise RuntimeError("Rebuild with the private migration controller before validation")
    network_metadata()
    require_unattempted(ENDPOINT_DEPLOYMENT)
    proof = {"scope": SCOPE.resource_prefix, "at": time.time(),
             "package": metadata["workers.zip"], "changes": validate_stage("endpoint")}
    PROOF.write_text(json.dumps(proof, indent=2))
    print("Korea private endpoint validated; no deployment or DNS cutover.", flush=True)


@contextmanager
def exclusions(container, stage):
    path = ROOT / ".azure" / f"korea-private-{stage}-owner.local.json"
    if path.exists() and json.loads(path.read_text()).get("released") is not True:
        raise RuntimeError("Original private migration ownership exists; inspect instead of replaying")
    owner = {"scope": SCOPE.resource_prefix, "stage": stage, "leases": {}, "started": False}
    leases, uncertain, complete = [], False, False
    try:
        for name in ("maintenance.json", "active.json"):
            proposed = str(uuid.uuid4())
            owner["leases"][name] = proposed
            path.write_text(json.dumps(owner, indent=2))
            lease = BlobLeaseClient(container.get_blob_client(name), lease_id=proposed)
            uncertain = True
            lease.acquire(lease_duration=-1)
            uncertain = False
            leases.append(lease)
        non_app_benchmark.ensure_idle(container)
        yield owner
        complete = True
    finally:
        if complete or (not owner["started"] and not uncertain):
            for lease in reversed(leases):
                lease.release()
            if any(container.get_blob_client(name).get_blob_properties().lease.status != "unlocked"
                   for name in ("maintenance.json", "active.json")):
                raise RuntimeError("Original private migration exclusions are not verified unlocked")
            owner["released"] = True
        else:
            print("Migration incomplete; original infinite exclusions retained. Do not break or replay.",
                  flush=True)
        path.write_text(json.dumps(owner, indent=2))


def stage_endpoint(container):
    metadata = japan_foundation.verify_build()
    proof = json.loads(PROOF.read_text())
    if (proof.get("scope") != SCOPE.resource_prefix
            or proof.get("package") != metadata["workers.zip"]
            or not 0 <= time.time() - proof.get("at", 0) <= 3600):
        raise RuntimeError("Fresh source-bound endpoint validation is required")
    check_changes(proof["changes"], "endpoint")
    require_unattempted(ENDPOINT_DEPLOYMENT)
    network_metadata()
    with exclusions(container, "endpoint") as owner:
        owner["started"] = True
        result = japan.cli(["deployment", "group", "create", *arguments("endpoint"),
                            "-n", ENDPOINT_DEPLOYMENT, "-o", "json"])
        if result["properties"]["provisioningState"] != "Succeeded":
            raise RuntimeError("Private endpoint deployment is not successful; do not replay")
        zone = SCOPE.resource_prefix + "/providers/Microsoft.Network/privateDnsZones/privatelink.horizondb.azure.com"
        if get(zone + "/virtualNetworkLinks", "2020-06-01")["value"]:
            raise RuntimeError("Staged private zone unexpectedly has a VNet link; inspect before cutover")
        evidence = endpoint_evidence()
        (ROOT / ".azure/korea-private-endpoint.local.json").write_text(json.dumps({
            "endpoint": evidence, "package": metadata["workers.zip"],
        }, indent=2))
    print(json.dumps(evidence), flush=True)
    print("Endpoint verified. Worker DNS remains unchanged; no benchmark.", flush=True)


def invoke_worker(target, body):
    if target not in ("horizon", "selfhost"):
        raise ValueError("Only the two Korea load workers may be refreshed")
    source = """
import base64,json,os,time,zlib
from pathlib import Path
config=json.loads(Path('/etc/caldovabank/config.json').read_text())
if (config.get('BANK_ENVIRONMENT')!='koreacentral' or config.get('TARGET')!='__TARGET__'
    or config.get('KIND')!='worker' or config.get('COMPARISON_TOPOLOGY')!='multi-zone-ha'
    or config.get('BLOB_URL','').rstrip('/')!='__BLOB__'
    or config.get('VAULT_URL','').rstrip('/')!='__VAULT__'):
    raise RuntimeError('Selected Korea HA worker configuration is not verified')
os.environ.update({key:str(value) for key,value in config.items()})
__BODY__
""".replace("__TARGET__", target).replace("__BLOB__", SCOPE.blob_url).replace(
        "__VAULT__", SCOPE.vault_url).replace("__BODY__", body)
    script = ("set -eu\ncd /opt/caldovabank\n/opt/caldovabank/venv/bin/python - <<'PRIVATE_ROUTE'\n"
              + source + "\nPRIVATE_ROUTE\n")
    path = ROOT / "dist" / f"korea-private-{target}.local.sh"
    try:
        path.write_text(script, newline="\n")
        result = japan.cli(["vm", "run-command", "invoke", "--subscription", SCOPE.subscription,
                            "-g", SCOPE.resource_group, "-n", "caldova-" + target,
                            "--command-id", "RunShellScript", "--scripts", "@" + str(path), "-o", "json"])
        for entry in result["value"]:
            for line in entry.get("message", "").splitlines():
                if line.startswith("PRIVATE_ROUTE_ZJSON="):
                    return json.loads(zlib.decompress(base64.b64decode(line.split("=", 1)[1])))
        raise RuntimeError(f"{target}: missing private migration completion evidence")
    finally:
        path.unlink(missing_ok=True)


def emit(expression):
    return ("\npayload=base64.b64encode(zlib.compress(json.dumps(" + expression
            + ",default=str).encode(),9)).decode()\n"
            "if len(payload)>3500: raise RuntimeError('Private evidence exceeds transport limit')\n"
            "print('PRIVATE_ROUTE_ZJSON='+payload)\n")


def snapshot(target):
    return invoke_worker(target, """
from app import database
from app.store import Store
store=Store()
if config['TARGET']=='horizon':
    os.environ['DB_HOST']=store.read('bootstrap/network.json')['host']
with database.connect(store.credential) as connection:
    connection.execute('SET TRANSACTION READ ONLY')
    connection.execute("SET LOCAL statement_timeout='30s'")
    version,recovery=connection.execute(
        "SELECT current_setting('server_version_num')::int,pg_is_in_recovery()").fetchone()
    if version!=170011 or recovery or not connection.pgconn.ssl_in_use:
        raise RuntimeError('Exact PostgreSQL17.11 verified-TLS writer proof failed')
    proof={'version':version,'writer':not recovery,'tls_verified':True}
    proof['database_oid']=connection.execute(
        'SELECT oid FROM pg_database WHERE datname=current_database()').fetchone()[0]
    proof['profile']=connection.execute('SELECT * FROM benchmark_profile').fetchall()
    proof['history']=connection.execute('SELECT count(*) FROM pgbench_history').fetchone()[0]
    proof['relations']=connection.execute(
        "SELECT relname,relfilenode,relpersistence FROM pg_class WHERE oid IN "
        "('pgbench_accounts'::regclass,'pgbench_history'::regclass,'pgbench_branches'::regclass,"
        "'pgbench_tellers'::regclass,'benchmark_profile'::regclass) ORDER BY relname").fetchall()
    proof['accounts']=connection.execute(
        'SELECT aid,abalance FROM pgbench_accounts WHERE aid IN (1,1000000000,1333300000) ORDER BY aid').fetchall()
    proof['branches']=connection.execute(
        'SELECT bid,bbalance FROM pgbench_branches WHERE bid IN (1,13333) ORDER BY bid').fetchall()
    proof['tellers']=connection.execute(
        'SELECT tid,tbalance FROM pgbench_tellers WHERE tid IN (1,133330) ORDER BY tid').fetchall()
""" + emit("proof"))


def pause_worker(target):
    return invoke_worker(target, """
import subprocess
from app.store import Store
store=Store()
if store.read('bootstrap/initialized-'+config['TARGET']+'.json',{}).get('phase')!='completed':
    raise RuntimeError('Completed worker initialization is required; no bootstrap replay')
subprocess.run(['systemctl','stop','caldova.service'],check=True,timeout=60)
if subprocess.run(['systemctl','is-active','--quiet','caldova.service']).returncode==0:
    raise RuntimeError('Worker service did not stop')
proof={'target':config['TARGET'],'stopped':True,'previous_package':config['PACKAGE_SHA256']}
""" + emit("proof"))


def refresh_worker(target, package):
    loader = (ROOT / "infra/loader.py").read_text()
    if loader.count("__CONFIG64__") != 1:
        raise RuntimeError("Loader configuration contract changed")
    encoded = base64.b64encode(loader.encode()).decode()
    return invoke_worker(target, """
import subprocess
config.update(PACKAGE_SHA256='__PACKAGE__',PACKAGE_BLOB='__PACKAGE__.zip')
encoded_config=base64.b64encode(json.dumps(config).encode()).decode()
loader=base64.b64decode('__LOADER__').decode().replace('__CONFIG64__',encoded_config)
subprocess.run(['systemctl','stop','caldova.service'],check=True,timeout=60)
Path('/opt/caldova-loader.py').write_text(loader)
subprocess.run(['timeout','1500','python3','/opt/caldova-loader.py'],check=True,timeout=1520)
subprocess.run(['systemctl','is-active','--quiet','caldova.service'],check=True,timeout=30)
proof={'target':config['TARGET'],'package':config['PACKAGE_SHA256'],'active':True}
""".replace("__PACKAGE__", package).replace("__LOADER__", encoded) + emit("proof"))


def latency():
    return invoke_worker("horizon", """
import statistics
import psycopg
from app import database
from app.store import Store
store=Store()
os.environ['DB_HOST']=store.read('bootstrap/network.json')['host']
with psycopg.connect(**database.connection_info(store.credential),autocommit=True,
                    cursor_factory=psycopg.ClientCursor) as connection:
    if not connection.pgconn.ssl_in_use:
        raise RuntimeError('Query latency probe requires verified TLS')
    connection.execute('SET default_transaction_read_only=on')
    connection.execute('SELECT 1').fetchone()
    medians=[]
    for trial in range(3):
        samples=[]
        for sample in range(100):
            start=time.perf_counter_ns()
            if connection.execute('SELECT 1').fetchone()!=(1,):
                raise RuntimeError('Unexpected read-only latency probe result')
            samples.append((time.perf_counter_ns()-start)/1000000)
        medians.append(statistics.median(samples))
    proof={'query':'SELECT 1','protocol':'simple','samples_per_trial':100,
           'median_ms':medians,'host':connection.info.host,'tls_verified':True}
""" + emit("proof"))


def verify(container):
    os.environ.update(BANK_ENVIRONMENT=SCOPE.region, COMPARISON_TOPOLOGY="multi-zone-ha")
    evidence = endpoint_evidence()
    network = non_app_benchmark.read(container, "bootstrap/network.json")
    if network != {"host": SCOPE.horizon_public_host, "access": "private-link",
                   "groupId": "DefaultPool", "zoneName": ZONE,
                   "endpointId": ENDPOINT, "addresses": evidence["addresses"]}:
        raise RuntimeError("Private writer network manifest is not verified")
    deadline = time.monotonic() + 300
    from app.protocol import application_hash, validate_pair
    while True:
        health = {target: non_app_benchmark.read(container, f"health/{target}.json")
                  for target in ("horizon", "selfhost")}
        errors = validate_pair(health)
        if any(value and value.get("client_code_hash") != application_hash()
               for value in health.values()):
            errors.append("Workers do not match the verified local release")
        if not errors:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Private worker readiness failed: " + "; ".join(errors))
        time.sleep(10)
    request = {"operation": "check", "environment": SCOPE.region, "id": str(uuid.uuid4()),
               "clients": 64, "threads": 64, "duration": 300, "progress": 1}
    checks = non_app_benchmark.paired(SCOPE, request)
    non_app_benchmark.validate_checks(checks)
    (ROOT / ".azure/korea-private-readiness.local.json").write_text(json.dumps(checks, indent=2))
    return checks


def cutover(container, packages):
    metadata = japan_foundation.verify_build()
    network_metadata()
    evidence = endpoint_evidence()
    staged = json.loads((ROOT / ".azure/korea-private-endpoint.local.json").read_text())
    if staged != {"endpoint": evidence, "package": metadata["workers.zip"]}:
        raise RuntimeError("Staged endpoint or source-bound package changed; inspect before cutover")
    require_unattempted(ROUTE_DEPLOYMENT)
    validate_stage("route", evidence["addresses"][0])
    with exclusions(container, "cutover") as owner:
        before = {target: snapshot(target) for target in ("horizon", "selfhost")}
        state = {"before": before, "old_network": non_app_benchmark.read(container, "bootstrap/network.json"),
                 "package": metadata["workers.zip"], "endpoint": evidence}
        path = ROOT / ".azure/korea-private-cutover.local.json"
        path.write_text(json.dumps(state, indent=2))
        package = packages.get_blob_client(metadata["workers.zip"] + ".zip")
        if package.exists():
            if hashlib.sha256(package.download_blob().readall()).hexdigest() != metadata["workers.zip"]:
                raise RuntimeError("Existing named package does not match its release hash")
        else:
            with (ROOT / "dist/workers.zip").open("rb") as archive:
                package.upload_blob(archive, overwrite=False)
        owner["started"] = True
        state["paused"] = {target: pause_worker(target) for target in ("horizon", "selfhost")}
        path.write_text(json.dumps(state, indent=2))
        deployment = japan.cli(["deployment", "group", "create",
                                *arguments("route", evidence["addresses"][0]),
                                "-n", ROUTE_DEPLOYMENT, "-o", "json"])
        if deployment["properties"]["provisioningState"] != "Succeeded":
            raise RuntimeError("Writer DNS cutover did not succeed; original exclusions retained")
        container.get_blob_client("bootstrap/network.json").upload_blob(json.dumps({
            "host": SCOPE.horizon_public_host, "access": "private-link", "groupId": "DefaultPool",
            "zoneName": ZONE, "endpointId": ENDPOINT, "addresses": evidence["addresses"],
        }), overwrite=True)
        state["refreshed"] = {
            target: refresh_worker(target, metadata["workers.zip"]) for target in ("horizon", "selfhost")
        }
        path.write_text(json.dumps(state, indent=2))
        state["after"] = {target: snapshot(target) for target in ("horizon", "selfhost")}
        if state["after"] != before:
            path.write_text(json.dumps(state, indent=2))
            raise RuntimeError("Preserved database/profile/history/sample proof changed; inspect")
        verify(container)
        state["latency"] = latency()
        state["verified"] = True
        path.write_text(json.dumps(state, indent=2))
    print("Private DNS, matched workers, preserved data and actual HA/TLS readiness verified. No benchmark.",
          flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("validate", "endpoint", "cutover", "verify"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    if args.phase in ("endpoint", "cutover") and not args.approve:
        raise ValueError("Exact Korea networking and matched-agent deployment approval required")
    os.environ.update(BANK_ENVIRONMENT=SCOPE.region, COMPARISON_TOPOLOGY="multi-zone-ha")
    japan.operator(korea_foundation.CONFIG, SCOPE)
    if args.phase == "validate":
        validate()
        return
    with AzureCliCredential(tenant_id=korea_foundation.CONFIG["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            container = service.get_container_client("control")
            if args.phase == "cutover":
                cutover(container, service.get_container_client("packages"))
            else:
                {"endpoint": stage_endpoint, "verify": verify}[args.phase](container)


if __name__ == "__main__":
    main()
