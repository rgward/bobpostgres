"""Publish explicitly selected Korea/Japan Azure-services routes; never initialize data."""
import argparse
import json

from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.storage.blob import BlobServiceClient

from app.environment import ENVIRONMENTS
from tools import ha_activate, japan, japan_foundation, korea, korea_foundation

ROOT, SCOPE = korea.ROOT, korea.SCOPE
STEM = "korea-v6"


def select_environment(environment):
    global SCOPE, STEM
    if environment not in ("koreacentral", "japaneast"):
        raise ValueError("Runtime publication supports only approved Korea/Japan routes")
    SCOPE = ENVIRONMENTS[environment]
    STEM = "korea-v6" if environment == "koreacentral" else "japan"


def verify_foundation():
    if SCOPE.region == "koreacentral":
        return korea_foundation.outputs()
    result = japan.cli(["deployment", "group", "show", "--subscription", SCOPE.subscription,
                        "-g", SCOPE.resource_group, "-n", japan_foundation.DEPLOYMENT, "-o", "json"])
    outputs = {key: item["value"] for key, item in result["properties"]["outputs"].items()}
    expected_horizon = SCOPE.resource_prefix + "/providers/Microsoft.HorizonDB/clusters/" + SCOPE.cluster
    if (result["properties"]["provisioningState"] != "Succeeded"
            or outputs["storageName"] != SCOPE.storage_name
            or outputs["vaultName"] != SCOPE.vault_name
            or outputs["horizonId"].lower() != expected_horizon.lower()
            or outputs["appName"] or outputs["appUrl"]):
        raise RuntimeError("Japan benchmark foundation is not the approved headless scope")
    return outputs


def read(container, name):
    try:
        return json.loads(container.get_blob_client(name).download_blob().readall())
    except ResourceNotFoundError:
        return None


def require_pending(container):
    active = read(container, "active.json")
    maintenance = read(container, "maintenance.json")
    if (active and active.get("phase") not in ("completed", "failed", "cancelled")
            or maintenance and not maintenance.get("done")
            or read(container, "bootstrap/pin.json")):
        raise RuntimeError(f"{SCOPE.region} runtime is not fresh/idle; inspect instead of replaying publication")
    for node in ("database", "selfhost", "horizon"):
        state = read(container, f"bootstrap/{node}.json")
        if (not state or state.get("phase") != "awaiting_explicit_bootstrap"
                or read(container, f"bootstrap/initialized-{node}.json")):
            raise RuntimeError(f"{SCOPE.region} agents are not awaiting their first explicit bootstrap")


def verify_route():
    verify_foundation()
    japan_foundation.verify_primary(SCOPE)
    base = "https://management.azure.com" + SCOPE.resource_prefix
    base += "/providers/Microsoft.HorizonDB/clusters/" + SCOPE.cluster
    cluster = japan.cli(["rest", "--method", "get", "--url",
                         base + "?api-version=" + korea.API, "-o", "json"])
    rules = japan.cli(["rest", "--method", "get", "--url",
                       base + "/pools/DefaultPool/firewallRules?api-version=" + korea.API,
                       "-o", "json"])["value"]
    if (not SCOPE.horizon_public_host
            or cluster["properties"]["network"].get("publicAccess") != "Enabled"
            or len(rules) != 1
            or any(rules[0]["properties"].get(field) != "0.0.0.0"
                   for field in ("startIpAddress", "endIpAddress"))):
        raise RuntimeError(f"Explicit {SCOPE.region} public Azure-services route is not verified")


def publish():
    if SCOPE.horizon_private_link:
        raise RuntimeError("Private Link scope requires the staged migration; do not replay public publication")
    metadata = japan_foundation.verify_build()
    verify_route()
    configs = {}
    for node in ("database", "selfhost", "horizon"):
        deployment = japan.cli(["deployment", "group", "show", "--subscription", SCOPE.subscription,
                                "-g", SCOPE.resource_group, "-n", "caldova-vm-" + node, "-o", "json"])
        config = deployment["properties"]["parameters"]["config"]["value"]
        if (config.get("BANK_ENVIRONMENT") != SCOPE.region
                or config.get("BLOB_URL", "").rstrip("/") != SCOPE.blob_url
                or config.get("VAULT_URL", "").rstrip("/") != SCOPE.vault_url):
            raise RuntimeError("Foundation agent configuration references a foreign environment")
        configs[node] = config
    capabilities = japan.cli(["rest", "--method", "get", "--url",
                              "https://management.azure.com/subscriptions/" + SCOPE.subscription
                              + "/providers/Microsoft.HorizonDB/locations/" + SCOPE.region
                              + "/capabilities?api-version=" + korea.API, "-o", "json"])
    with AzureCliCredential(tenant_id=korea_foundation.CONFIG["tenantId"]) as credential:
        with BlobServiceClient(SCOPE.blob_url, credential=credential) as service:
            container = service.get_container_client("control")
            require_pending(container)
            package = service.get_blob_client("packages", metadata["workers.zip"] + ".zip")
            if not package.exists():
                with (ROOT / "dist/workers.zip").open("rb") as archive:
                    package.upload_blob(archive, overwrite=False)
            for name, value in (
                ("bootstrap/network.json", {"host": SCOPE.horizon_public_host,
                                           "access": "azure-services"}),
                ("bootstrap/capabilities.json", capabilities),
            ):
                container.get_blob_client(name).upload_blob(json.dumps(value), overwrite=True)
    for node, config in configs.items():
        ha_activate.refresh_agent(node, config, metadata["workers.zip"],
                                  scope=SCOPE, topology="single-primary")
    print(f"{SCOPE.region} agents refreshed with explicit Azure-services routing; no bootstrap or seed.", flush=True)


def probe():
    verify_route()
    script = """set -eu
cd /opt/caldovabank
/opt/caldovabank/venv/bin/python - <<'CALDOVA_PROBE'
import json,os,time
from pathlib import Path
config=json.loads(Path('/etc/caldovabank/config.json').read_text())
if config.get('BANK_ENVIRONMENT')!='__ENVIRONMENT__' or config.get('TARGET')!='horizon':
    raise RuntimeError('Wrong worker environment')
os.environ.update({k:str(v) for k,v in config.items()})
from app.environment import current
from app import database
from app.store import Store
store=Store()
network=store.read('bootstrap/network.json')
if network!={'host':current().horizon_public_host,'access':'azure-services'}:
    raise RuntimeError('Wrong approved network manifest')
os.environ['DB_HOST']=network['host']
with database.connect(store.credential,admin=True) as conn:
    conn.execute('SET TRANSACTION READ ONLY')
    conn.execute("SET LOCAL statement_timeout='10s'")
    version,recovery=conn.execute("SELECT current_setting('server_version_num')::int,pg_is_in_recovery()").fetchone()
    if version!=170011 or recovery or not conn.pgconn.ssl_in_use:
        raise RuntimeError('Exact PostgreSQL17.11 TLS writer proof failed')
    proof={'host':conn.info.host,'server_version_num':version,'writer':not recovery,
           'tls_verified':True,'sslmode':'verify-full','route':'azure-services',
           'scope':current().resource_prefix,'observed_at':time.time()}
store.write('bootstrap/public-sql-proof.json',proof)
print(json.dumps(proof))
print('__MARKER__')
CALDOVA_PROBE
"""
    marker = f"CALDOVA_{STEM.upper()}_PUBLIC_TLS_SQL_VERIFIED"
    script = script.replace("__ENVIRONMENT__", SCOPE.region).replace("__MARKER__", marker)
    path = ROOT / "dist" / f"{STEM}-public-probe.local.sh"
    try:
        path.write_text(script, newline="\n")
        result = japan.cli(["vm", "run-command", "invoke", "--subscription", SCOPE.subscription,
                            "-g", SCOPE.resource_group, "-n", "caldova-horizon",
                            "--command-id", "RunShellScript", "--scripts", "@" + str(path),
                            "-o", "json"])
        output = "\n".join(item.get("message", "") for item in result["value"])
        if marker not in output:
            raise RuntimeError(f"{SCOPE.region} worker did not verify public TLS SQL; inspect remote operation")
        print(output, flush=True)
    finally:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("publish", "probe"))
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--environment", choices=("koreacentral", "japaneast"),
                        default="koreacentral")
    args = parser.parse_args()
    select_environment(args.environment)
    japan.operator(korea_foundation.CONFIG, SCOPE)
    if not args.approve:
        raise ValueError("Regional agent publication/remote probe requires explicit approval")
    {"publish": publish, "probe": probe}[args.phase]()


if __name__ == "__main__":
    main()
