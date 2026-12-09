"""Approved HA activation; preserves original databases and fences all benchmark work."""
import argparse
import base64
import concurrent.futures
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from azure.storage.blob import BlobLeaseClient, BlobServiceClient
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.ha import CLUSTER, NODES
from app.discovery import validate_horizon_replicas
from app.environment import ENVIRONMENTS, current

ROOT = Path(__file__).resolve().parent.parent
SUBSCRIPTION = "0efc44aa-c965-420f-aac4-fff305dbcc97"
GROUP = "caldovabank-rg"
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}"
VAULT = "https://cdb-dcsdempcnmyig.vault.azure.net"
BLOB = "https://cdbdcsdempcnmyig.blob.core.windows.net"
AZ = shutil.which("az")


def cli(args, timeout=1800):
    result = subprocess.run([AZ, *args, "--only-show-errors"], capture_output=True,
                            text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Azure command failed: {' '.join(args[:3])}; no secret output exported")
    return json.loads(result.stdout) if result.stdout.strip() else None


def arm(credential, resource, version, method="GET", body=None, etag=None):
    token = credential.get_token("https://management.azure.com/.default").token
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if etag:
        headers["If-Match"] = etag
    request = urllib.request.Request(
        f"https://management.azure.com{resource}?api-version={version}",
        method=method, data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def create_bundles(vault):
    existing = {}
    for node in NODES:
        try:
            existing[node] = json.loads(vault.get_secret(f"ha-{node}").value)
        except ResourceNotFoundError:
            pass
    if existing:
        if set(existing) != set(NODES) or any(
            value.get("node") != node or value.get("cluster") != CLUSTER
            for node, value in existing.items()
        ):
            raise RuntimeError("Incomplete or foreign HA secret bundle set; refusing automatic rotation")
        return
    db_tls = {key: vault.get_secret(key).value for key in ("db-tls-ca", "db-tls-cert", "db-tls-key")}
    for node, value in certificate_bundles(NODES, db_tls).items():
        vault.set_secret(f"ha-{node}", json.dumps(value), tags={"demo": "caldovabank", "cluster": CLUSTER})


def certificate_bundles(nodes, db_tls, cluster=CLUSTER):
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cluster)])
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-datetime.timedelta(minutes=5))
          .not_valid_after(now+datetime.timedelta(days=730))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    replication_password, api_password = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    bundles = {}
    for node, observed in nodes.items():
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node)])
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca.subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now-datetime.timedelta(minutes=5))
                .not_valid_after(now+datetime.timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([
                    x509.IPAddress(ipaddress.ip_address(observed["ip"])),
                ]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([
                    ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH,
                ]), critical=False).sign(ca_key, hashes.SHA256()))
        value = {
            "node": node, "cluster": cluster,
            "ca.crt": ca.public_bytes(serialization.Encoding.PEM).decode(),
            "node.crt": cert.public_bytes(serialization.Encoding.PEM).decode(),
            "node.key": key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()).decode(),
        }
        if node != "quorum":
            value.update(db_tls, replication_password=replication_password, api_password=api_password,
                         package="17.11-1.pgdg24.04+2")
        bundles[node] = value
    return bundles


def remote(node, client_id, stage, package_hash, install=False, scope=None,
           baseline_mode="existing-scale16000"):
    scope = scope or ENVIRONMENTS["centralus"]
    if baseline_mode not in ("existing-scale16000", "fresh-empty"):
        raise ValueError("Unknown HA baseline mode")
    if baseline_mode == "fresh-empty" and scope.region not in ("koreacentral", "japaneast"):
        raise ValueError("Fresh HA baseline is scoped to approved Korea/Japan builds")
    config = {"node": node, "client_id": client_id, "hash": package_hash,
              "blob_url": scope.blob_url}
    encoded = base64.b64encode(json.dumps(config).encode()).decode()
    installer = r'''
import base64,hashlib,json,pathlib,subprocess,time,urllib.request,urllib.error,zipfile,io
c=json.loads(base64.b64decode("__CONFIG__"))
deadline=time.monotonic()+900
while True:
    try:
        req=urllib.request.Request("http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fstorage.azure.com%2F&client_id="+c["client_id"],headers={"Metadata":"true"})
        with urllib.request.urlopen(req,timeout=10) as r: token=json.load(r)["access_token"]
        req=urllib.request.Request(c["blob_url"]+"/packages/"+c["hash"]+".zip",headers={"Authorization":"Bearer "+token,"x-ms-version":"2023-11-03"})
        with urllib.request.urlopen(req,timeout=30) as r: data=r.read()
        if hashlib.sha256(data).hexdigest()!=c["hash"]: raise ValueError("HA artifact hash mismatch")
        break
    except urllib.error.HTTPError as e:
        if e.code not in (400,401,403,404) or time.monotonic()>deadline: raise
        time.sleep(15)
root=pathlib.Path("/opt/caldova-ha/src");root.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(io.BytesIO(data)) as z: z.extractall(root)
subprocess.run(["python3","-m","venv","/opt/caldova-ha/venv"],check=True,timeout=120)
subprocess.run(["/opt/caldova-ha/venv/bin/pip","install","-q","-r",str(root/"requirements.txt")],check=True,timeout=900)
if c["node"]!="quorum":
    subprocess.run(["/opt/caldova-ha/venv/bin/pip","install","-q","-r",str(root/"app/ha-requirements.txt")],check=True,timeout=900)
'''.replace("__CONFIG__", encoded)
    shell = f"set -eu\nexport BANK_ENVIRONMENT={scope.region}\n"
    if install:
        shell += ("export DEBIAN_FRONTEND=noninteractive\napt-get update -qq\n"
                  "apt-get install -y -qq python3-venv ca-certificates >/dev/null\n"
                  "python3 - <<'CALDOVA_INSTALL'\n" + installer + "\nCALDOVA_INSTALL\n")
    shell += (f"cd /opt/caldova-ha/src\n"
              f"/opt/caldova-ha/venv/bin/python -m app.ha_bootstrap {stage}"
              f" --node {node} --client-id {client_id} --baseline-mode {baseline_mode}\n")
    path = ROOT / "dist" / f"ha-{node}-{stage}.local.sh"
    try:
        path.write_text(shell, newline="\n")
        result = cli(["vm", "run-command", "invoke", "--subscription", scope.subscription,
                      "-g", scope.resource_group,
                      "-n", NODES[node]["vm"], "--command-id", "RunShellScript",
                      "--scripts", "@" + str(path), "-o", "json"],
                     timeout=15000 if stage == "wait" else 4000)
        output = "\n".join(item.get("message", "") for item in result["value"])
        if f"CALDOVA_HA_{stage.upper()}_COMPLETE" not in output:
            raise RuntimeError(f"{node} HA stage {stage} did not confirm completion; inspect private VM logs")
        print(f"HA {node}: {stage} complete.", flush=True)
        return output
    finally:
        path.unlink(missing_ok=True)


def attach_identity(credential, node, identity_id, scope=None):
    scope = scope or ENVIRONMENTS["centralus"]
    scope.check_resource(identity_id)
    resource = scope.resource_prefix + "/providers/Microsoft.Compute/virtualMachines/" + NODES[node]["vm"]
    vm = arm(credential, resource, "2024-11-01")
    current = vm.get("identity", {})
    identities = {key: {} for key in current.get("userAssignedIdentities", {})}
    identities[identity_id] = {}
    kind = "SystemAssigned, UserAssigned" if "SystemAssigned" in current.get("type", "") else "UserAssigned"
    arm(credential, resource, "2024-11-01", "PATCH",
        {"identity": {"type": kind, "userAssignedIdentities": identities}}, vm.get("etag"))


def refresh_agent(node, config, package_hash, scope=None, topology="multi-zone-ha"):
    scope = scope or ENVIRONMENTS["centralus"]
    if topology not in ("single-primary", "multi-zone-ha"):
        raise ValueError("Unknown agent comparison topology")
    if (config.get("BANK_ENVIRONMENT", "centralus") != scope.region
            or config.get("BLOB_URL", "").rstrip("/") != scope.blob_url
            or config.get("VAULT_URL", "").rstrip("/") != scope.vault_url):
        raise RuntimeError("Agent configuration is outside the selected banking environment")
    config = dict(config, COMPARISON_TOPOLOGY=topology,
                  PACKAGE_SHA256=package_hash, PACKAGE_BLOB=package_hash+".zip")
    encoded = base64.b64encode(json.dumps(config).encode()).decode()
    loader = (ROOT / "infra/loader.py").read_text().replace("__CONFIG64__", encoded)
    loader64 = base64.b64encode(loader.encode()).decode()
    shell = (
        "set -eu\nsystemctl stop caldova.service\n"
        f"printf '%s' '{loader64}' | base64 --decode > /opt/caldova-loader.py\n"
        "chmod 700 /opt/caldova-loader.py\n"
        "timeout 1500 python3 /opt/caldova-loader.py\n"
        "systemctl is-active --quiet caldova.service\necho CALDOVA_HA_AGENT_COMPLETE\n"
    )
    path = ROOT / "dist" / f"ha-refresh-{node}.local.sh"
    try:
        path.write_text(shell, newline="\n")
        result = cli(["vm", "run-command", "invoke", "--subscription", scope.subscription,
                      "-g", scope.resource_group,
                      "-n", "caldova-"+node, "--command-id", "RunShellScript",
                      "--scripts", "@"+str(path), "-o", "json"])
        if "CALDOVA_HA_AGENT_COMPLETE" not in "\n".join(v.get("message", "") for v in result["value"]):
            raise RuntimeError(f"HA agent publication did not confirm completion: {node}")
    finally:
        path.unlink(missing_ok=True)


def validate_preserved_data(counts, baseline):
    expected = {"accounts": 1600000000, "branches": 16000, "tellers": 160000, "scale": 16000,
                "version": "170011"}
    if (set(baseline) != {"history", "sample", "scale", "version", "system_identifier"}
            or any(value is None for value in baseline.values())):
        raise RuntimeError("Original HA preservation baseline is incomplete")
    if set(counts) != {"primary", "standby"} or any(
        any(value.get(key) != wanted for key, wanted in expected.items()) for value in counts.values()
    ):
        raise RuntimeError("HA copied dataset exact counts/version mismatch")
    if counts["primary"] != counts["standby"]:
        raise RuntimeError("HA primary/standby counts or physical system identifier differ")
    if any(counts["primary"].get(key) != value for key, value in baseline.items()):
        raise RuntimeError("HA activation changed existing benchmark history, sample balances or system identifier")


def ensure_horizon_standby(credential):
    pool_id = PREFIX + "/providers/Microsoft.HorizonDB/clusters/caldova-bank-database/pools/DefaultPool"
    compute = arm(credential, pool_id, "2026-10-01-preview")["properties"]["computeModel"]
    if (compute.get("vCores") != 8 or compute.get("computeProcessor") != "Intel"
            or compute.get("type") != "Provisioned"):
        raise RuntimeError("Existing Horizon pool no longer matches approved Intel eight-core compute")
    replicas = arm(credential, pool_id + "/replicas", "2026-05-01-preview")["value"]
    expected = {"caldova-bank-database-replica-1", "caldova-bank-database-standby"}
    if len(replicas) == 2:
        validate_horizon_replicas(replicas, True)
        if {item["name"] for item in replicas} != expected:
            raise RuntimeError("Existing Horizon HA replica names differ from approved resources")
        print("Existing healthy cross-zone Horizon standby verified; creation not replayed.", flush=True)
        return
    validate_horizon_replicas(replicas, False)
    if replicas[0]["name"] != "caldova-bank-database-replica-1":
        raise RuntimeError("Unexpected Horizon primary; refusing standby creation")
    cli(["deployment", "group", "create", "--subscription", SUBSCRIPTION, "-g", GROUP,
         "-n", "caldova-horizon-ha", "--template-file", str(ROOT / "infra/horizon-ha.bicep"), "-o", "json"])
    replicas = arm(credential, pool_id + "/replicas", "2026-05-01-preview")["value"]
    validate_horizon_replicas(replicas, True)
    if {item["name"] for item in replicas} != expected:
        raise RuntimeError("Created Horizon HA replica names differ from approved resources")


def activate(credential, resume_after_primary=False, resume_after_data=False):
    if current().region != "centralus":
        raise RuntimeError("Legacy HA activation is restricted to Central US; do not use it for Japan")
    recovering = resume_after_primary or resume_after_data
    meta = json.loads((ROOT / "dist/build.json").read_text())
    for relative, expected in meta["sourceFiles"].items():
        if hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() != expected:
            raise RuntimeError("HA source differs from validated build")
    for archive in ("workers.zip", "app.zip"):
        if hashlib.sha256((ROOT / "dist" / archive).read_bytes()).hexdigest() != meta[archive]:
            raise RuntimeError("HA package differs from validated build")
    if "Status: Validated" not in (ROOT / ".azure/deployment-plan.md").read_text():
        raise RuntimeError("Complete azure-validate before HA activation")
    service = BlobServiceClient(BLOB, credential=credential)
    control = service.get_container_client("control")
    lease_path = ROOT / "dist/ha-activation-leases.local.json"
    if lease_path.exists() and not recovering:
        raise RuntimeError("Prior activation leases require inspection; never automatically break them")
    retained = json.loads(lease_path.read_text()) if recovering else []
    if recovering and (
        len(retained) != 2 or {item["blob"] for item in retained} != {"maintenance.json", "active.json"}
    ):
        raise RuntimeError("Recovery requires exactly the two original owned exclusion leases")
    leases, started, completed, acquisition_uncertain = [], False, False, False
    try:
        for name in ("maintenance.json", "active.json"):
            if recovering:
                lease = BlobLeaseClient(control.get_blob_client(name),
                                        lease_id=next(item["id"] for item in retained if item["blob"] == name))
                lease.renew()
            else:
                proposed = str(uuid.uuid4())
                lease_path.write_text(json.dumps([*({"blob": n, "id": item.id} for n, item in leases),
                                                 {"blob": name, "id": proposed}]))
                acquisition_uncertain = True
                lease = control.get_blob_client(name).acquire_lease(lease_duration=-1, lease_id=proposed)
                acquisition_uncertain = False
            leases.append((name, lease))
        maintenance = json.loads(control.get_blob_client("maintenance.json").download_blob().readall())
        active = json.loads(control.get_blob_client("active.json").download_blob().readall())
        if ((maintenance and not maintenance.get("done")) or
                (active and active.get("phase") not in ("completed", "failed", "cancelled", "idle"))):
            raise RuntimeError("Active benchmark or unfinished maintenance blocks HA activation")
        started = True
        if recovering:
            operation = json.loads(control.get_blob_client("ha/activation.json").download_blob().readall())
            if operation.get("phase") != "activating" or operation.get("benchmark_authorized") is not False:
                raise RuntimeError("Recovery requires the original unfinished HA activation")
            baseline = json.loads(control.get_blob_client("ha/pre-activation-data.json").download_blob().readall())
        else:
            control.get_blob_client("ha/activation.json").upload_blob(json.dumps({
                "phase": "activating", "started_at": time.time(), "benchmark_authorized": False,
            }), overwrite=True)
        create_bundles(SecretClient(VAULT, credential))
        if not recovering:
            cli(["deployment", "group", "create", "--subscription", SUBSCRIPTION, "-g", GROUP,
                 "-n", "caldova-ha-access", "--template-file", str(ROOT / "infra/ha-access.bicep"), "-o", "json"])
        clients = {}
        for node, name in (("primary", "caldova-database"), ("standby", "caldova-ha-standby"),
                           ("quorum", "caldova-ha-quorum")):
            identity = arm(credential, PREFIX+"/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"+name,
                           "2023-01-31")
            clients[node] = identity["properties"]["clientId"]
            if node != "primary" and not recovering:
                attach_identity(credential, node, identity["id"])
        package_hash = meta["workers.zip"]
        blob = service.get_blob_client("packages", package_hash+".zip")
        if not blob.exists():
            with (ROOT / "dist/workers.zip").open("rb") as file:
                blob.upload_blob(file)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            stage = "quorum" if recovering else "prepare"
            futures = [executor.submit(remote, n, clients[n], stage, package_hash, True) for n in NODES]
            for future in futures:
                future.result()
        remote("primary", clients["primary"], "quorum", package_hash)
        baseline_output = remote("primary", clients["primary"], "baseline", package_hash)
        baseline = json.loads(next(line.split(":", 1)[1] for line in baseline_output.splitlines()
                                   if line.startswith("CALDOVA_HA_COUNTS:")))
        if recovering:
            original = json.loads(control.get_blob_client("ha/pre-activation-data.json").download_blob().readall())
            if baseline != original:
                raise RuntimeError("Original benchmark data changed during HA recovery")
        else:
            control.get_blob_client("ha/pre-activation-data.json").upload_blob(json.dumps(baseline), overwrite=True)
            remote("primary", clients["primary"], "postgres", package_hash)
        if resume_after_data:
            counts = json.loads(control.get_blob_client("ha/preserved-data.json").download_blob().readall())
            validate_preserved_data(counts, baseline)
            remote("primary", clients["primary"], "wait", package_hash)
        else:
            remote("standby", clients["standby"], "postgres", package_hash)
            remote("primary", clients["primary"], "wait", package_hash)
            remote("primary", clients["primary"], "restart", package_hash)
            remote("primary", clients["primary"], "wait", package_hash)
            counts = {}
            for node in ("primary", "standby"):
                output = remote(node, clients[node], "counts", package_hash)
                line = next(line for line in output.splitlines() if line.startswith("CALDOVA_HA_COUNTS:"))
                counts[node] = json.loads(line.split(":", 1)[1])
            validate_preserved_data(counts, baseline)
            control.get_blob_client("ha/preserved-data.json").upload_blob(json.dumps(counts), overwrite=True)
        ensure_horizon_standby(credential)
        cli(["deployment", "group", "create", "--subscription", SUBSCRIPTION, "-g", GROUP,
             "-n", "caldova-ha-routing", "--template-file", str(ROOT / "infra/ha-routing.bicep"), "-o", "json"])
        backend = arm(credential, PREFIX+"/providers/Microsoft.Network/loadBalancers/caldova-postgres-ha/"
                      "backendAddressPools/databases", "2024-05-01")
        addresses = backend["properties"].get("loadBalancerBackendAddresses", [])
        if {item["properties"]["ipAddress"] for item in addresses} != {"10.42.1.4", "10.42.1.5"}:
            raise RuntimeError("Private primary routing backend membership is not verified")
        # The existing hostname/certificate stays unchanged; only its private A record moves.
        arm(credential, PREFIX+"/providers/Microsoft.Network/privateDnsZones/caldova.internal/A/database",
            "2020-06-01", "PUT", {"properties": {"ttl": 30, "aRecords": [{"ipv4Address": "10.42.1.10"}]}})
        for node in ("database", "selfhost", "horizon"):
            deployment = arm(credential, PREFIX+"/providers/Microsoft.Resources/deployments/caldova-vm-"+node,
                             "2022-09-01")
            refresh_agent(node, deployment["properties"]["parameters"]["config"]["value"], package_hash)
        configure_reporter(clients["standby"], package_hash)
        cli(["webapp", "config", "appsettings", "set", "--subscription", SUBSCRIPTION, "-g", GROUP,
             "-n", "caldova-dcsdempcnmyig", "--settings", "COMPARISON_TOPOLOGY=multi-zone-ha", "-o", "none"])
        cli(["webapp", "deploy", "--subscription", SUBSCRIPTION, "-g", GROUP, "-n", "caldova-dcsdempcnmyig",
             "--src-path", str(ROOT / "dist/app.zip"), "--type", "zip", "-o", "json"])
        deadline = time.monotonic()+900
        while True:
            inventories = {
                target: json.loads(control.get_blob_client(f"health/{target}.json").download_blob().readall())
                for target in ("selfhost", "horizon")
            }
            os.environ["COMPARISON_TOPOLOGY"] = "multi-zone-ha"
            from app import protocol
            import importlib
            importlib.reload(protocol)
            errors = protocol.validate_pair(inventories)
            if not errors:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("HA runtime readiness failed: "+ "; ".join(errors))
            time.sleep(15)
        control.get_blob_client("ha/activation.json").upload_blob(json.dumps({
            "phase": "completed", "completed_at": time.time(), "inventories": inventories,
            "data_verified": True, "benchmark_started": False,
        }), overwrite=True)
        completed = True
        print("Both multi-zone HA targets verified; existing data preserved. No benchmark started.", flush=True)
    finally:
        if completed or (not started and not recovering and not acquisition_uncertain):
            for _, lease in leases:
                lease.release()
            lease_path.unlink(missing_ok=True)
        else:
            print("Activation incomplete: benchmark exclusion leases retained for safe recovery.",
                  file=sys.stderr, flush=True)


def configure_reporter(client_id, package_hash, scope=None):
    scope = scope or ENVIRONMENTS["centralus"]
    config = {
        "AZURE_CLIENT_ID": client_id, "BLOB_URL": scope.blob_url,
        "BANK_ENVIRONMENT": scope.region,
        "COMPARISON_TOPOLOGY": "multi-zone-ha",
        "DATABASE_VM_ID": scope.resource_prefix+"/providers/Microsoft.Compute/virtualMachines/caldova-database-standby",
    }
    encoded = base64.b64encode(json.dumps(config).encode()).decode()
    shell = (
        "set -eu\n"
        f"printf '%s' '{encoded}' | base64 --decode > /etc/caldova-ha/agent.json\n"
        "chmod 600 /etc/caldova-ha/agent.json\n"
        "printf '%s\\n' '[Unit]' 'Description=Caldova HA standby reporter' "
        "'After=network-online.target caldova-patroni.service' '[Service]' "
        f"'Environment=BANK_ENVIRONMENT={scope.region}' "
        "'WorkingDirectory=/opt/caldova-ha/src' "
        f"'ExecStart=/opt/caldova-ha/venv/bin/python -m app.ha_bootstrap report --node standby --client-id {client_id}' "
        "'Restart=on-failure' 'RestartSec=15' '[Install]' 'WantedBy=multi-user.target' "
        "> /etc/systemd/system/caldova-ha-report.service\n"
        "systemctl daemon-reload\nsystemctl enable --now caldova-ha-report\n"
        "echo CALDOVA_HA_REPORTER_COMPLETE\n"
    )
    path = ROOT / "dist/ha-reporter.local.sh"
    try:
        path.write_text(shell, newline="\n")
        result = cli(["vm", "run-command", "invoke", "--subscription", scope.subscription,
                      "-g", scope.resource_group,
                      "-n", NODES["standby"]["vm"], "--command-id", "RunShellScript",
                      "--scripts", "@"+str(path), "-o", "json"])
        if "CALDOVA_HA_REPORTER_COMPLETE" not in "\n".join(v.get("message", "") for v in result["value"]):
            raise RuntimeError("Standby HA reporter did not confirm completion")
    finally:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--approve", action="store_true")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--resume-after-primary-adoption", action="store_true",
                          help="Only after inspecting a failed standby-start stage; retain original leases/baseline")
    recovery.add_argument("--resume-after-data-verification", action="store_true",
                          help="Only after an inspected Horizon-create failure with saved exact-count proof")
    args = parser.parse_args()
    if not args.approve or not AZ:
        raise ValueError("Explicit HA activation approval and Azure CLI are required")
    account = cli(["account", "show", "--subscription", SUBSCRIPTION, "-o", "json"])
    operator = cli(["ad", "signed-in-user", "show", "--query", "id", "-o", "json"])
    if (account["id"] != SUBSCRIPTION or account["tenantId"] != "72f988bf-86f1-41af-91ab-2d7cd011db47"
            or operator != "6da7c2dd-8e2e-469f-a216-c384312e2a2d"):
        raise RuntimeError("HA activation requires the approved AzureSQL operator")
    activate(AzureCliCredential(tenant_id=account["tenantId"]),
             args.resume_after_primary_adoption, args.resume_after_data_verification)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"HA activation failed: {type(exc).__name__}: "
              + (str(exc) if type(exc) in (RuntimeError, ValueError) else "Inspect private operation state"),
              file=sys.stderr)
        sys.exit(1)
