"""Approved new-cluster authentication and private read-only SQL proof."""
import argparse
import ctypes
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

from azure.identity import AzureCliCredential

from tools import japan, japan_foundation, korea_foundation, orcas_private_link as link
from tools.private_sql_probe import MARKER, verify_result

ROOT = japan.ROOT
AUTH = link.CLUSTER_ID + "/authentications/passwordMethod"
CLIENT = link.PREFIX + "/providers/Microsoft.ContainerInstance/containerGroups/caldova-private-sql-probe"
SOURCES = ("infra/korea-orcas-private-auth.bicep", "infra/korea-orcas-private-sql.bicep",
           "requirements-private-sql.txt", "tools/private_sql_probe.py", "tools/orcas_private_sql.py",
           *link.SOURCES)


def path(stage, kind):
    return ROOT / ".azure" / f"orcas-private-{stage}-{kind}.local.json"


def save(stage, kind, value):
    path(stage, kind).write_text(json.dumps(value, indent=2))


def fingerprints():
    return {name: japan_foundation.digest(ROOT / name) for name in SOURCES}


def credential_path():
    return Path(os.environ["LOCALAPPDATA"]) / "CaldovaBank" / "caldova-bank-krc-orcas-pl.dpapi"


def crypt(data, protect):
    if os.name != "nt":
        raise RuntimeError("This proof requires Windows user-scoped DPAPI credential protection")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    def blob(value):
        buffer = ctypes.create_string_buffer(value)
        return buffer, Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))

    _buffer, source = blob(data)
    _entropy_buffer, entropy = blob(link.CLUSTER_ID.encode())
    output = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(Blob)]
    function.restype = ctypes.c_int
    if not function(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1,
                    ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(output.data)


def password(create=False):
    target = credential_path()
    if not target.exists():
        if not create:
            raise RuntimeError("Original DPAPI credential is missing; never rotate implicitly")
        encrypted = crypt((secrets.token_urlsafe(48) + "aA9!").encode(), True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(encrypted)
    return crypt(target.read_bytes(), False).decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        raise RuntimeError("Secure ARM HTTP redirect refused; credential payload was not forwarded")


class Arm:
    def __init__(self):
        self.credential = AzureCliCredential(tenant_id=korea_foundation.CONFIG["tenantId"])
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, url, body=None):
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "management.azure.com"
                or not parsed.path.lower().startswith("/subscriptions/" + link.SUBSCRIPTION + "/")):
            raise RuntimeError("Secure ARM request crosses the approved subscription/host")
        token = self.credential.get_token("https://management.azure.com/.default").token
        request = urllib.request.Request(
            url, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=120) as response:
                raw = response.read()
                return (json.loads(raw) if raw else {}, dict(response.headers))
        except urllib.error.HTTPError as error:
            # ARM error messages can echo secure request properties; retain only the code.
            raw = error.read()
            try:
                details = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                raise RuntimeError(f"Secure ARM {method} failed: HTTP {error.code}, non-JSON body redacted") from None
            code = details.get("error", {}).get("code", "unknown")
            raise RuntimeError(f"Secure ARM {method} failed: HTTP {error.code}, code={code}") from None

    def deployment(self, stage, operation, body=None):
        base = "https://management.azure.com" + link.PREFIX + (
            "/providers/Microsoft.Resources/deployments/caldova-orcas-private-" + stage)
        suffix = "/" + operation if operation else ""
        method = "POST" if operation else ("PUT" if body is not None else "GET")
        result, headers = self.request(method, base + suffix + "?api-version=2022-09-01", body)
        if operation:
            location = headers.get("Location") or headers.get("location")
            if location:
                deadline = time.monotonic() + 1200
                while True:
                    time.sleep(5)
                    result, _ = self.request("GET", location)
                    if result and result.get("status") not in ("Accepted", "Running", "InProgress"):
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Original secure ARM operation timed out; do not replay")
            if (result.get("status") in ("Failed", "Canceled") or result.get("error")
                    or result.get("properties", {}).get("error")):
                raise RuntimeError("Secure ARM validation/preview failed; no response payload retained")
        return result


def require_unattempted(stage):
    if path(stage, "owner").exists():
        raise RuntimeError("Original secure stage ownership exists; inspect instead of replaying")
    names = japan.cli(["deployment", "group", "list", "--subscription", link.SUBSCRIPTION,
                       "-g", link.GROUP, "--query", "[].name", "-o", "json"])
    if "caldova-orcas-private-" + stage in names:
        raise RuntimeError("Secure stage deployment was already attempted; never replay")


def authentication():
    value = link.get(AUTH, "2026-10-01-preview")
    if value.get("id", "").lower() != AUTH.lower() or value["properties"].get("state") != "Enabled":
        raise RuntimeError("Exact new-cluster password authentication is not Enabled")
    return {"id": AUTH, "state": "Enabled"}


def context(stage):
    values = link.context("probe")
    authentication()
    if stage == "auth":
        allocation = json.loads((ROOT / ".azure/korea-private-proof-orcas-owner.local.json").read_text())
        if (allocation.get("scope") != link.PREFIX or allocation.get("state") != "Succeeded"
                or not 0 <= time.time() - allocation.get("submittedAt", 0) <= 21600):
            raise RuntimeError("Recent original allocation ownership is required for the inspected auth history")
        events = japan.cli(["monitor", "activity-log", "list", "--subscription", link.SUBSCRIPTION,
                            "--resource-group", link.GROUP, "--offset", "6h",
                            "--max-events", "1000", "-o", "json"])
        if len(events) >= 1000 or any(
            "/authentications/" in entry.get("resourceId", "").lower()
            and entry.get("operationName", {}).get("value", "").lower().endswith("/write")
            for entry in events
        ):
            raise RuntimeError("Authentication write history is present or incomplete; inspect before configuring")
    else:
        owner = json.loads(path("auth", "owner").read_text())
        if (owner.get("scope") != link.PREFIX or owner.get("state") != "Succeeded"
                or owner.get("context", {}).get("credentialFingerprint") != hashlib.sha256(
                    credential_path().read_bytes()).hexdigest()):
            raise RuntimeError("Original successful authentication and unchanged DPAPI credential are required")
        if stage == "sql-repair":
            original = json.loads(path("sql", "owner").read_text())
            actual = json.loads(path("sql", "actual").read_text())
            client = link.get(CLIENT, "2023-05-01")
            state = client["properties"]["containers"][0]["properties"]["instanceView"]["currentState"]
            original_state = actual["client"]["properties"]["containers"][0]["properties"][
                "instanceView"]["currentState"]
            if (original.get("scope") != link.PREFIX or original.get("state") != "Succeeded"
                    or client.get("id", "").lower() != CLIENT.lower()
                    or state != original_state or state.get("state") != "Terminated"
                    or state.get("exitCode") != 1
                    or "No module named pip" not in actual.get("logs", "")
                    or MARKER in actual.get("logs", "")):
                raise RuntimeError("Repair requires the original owned pre-connection missing-pip failure")
            values["repairOriginalCorrelation"] = original["correlationId"]
            values["repairOriginalState"] = state
    values["credentialFingerprint"] = hashlib.sha256(credential_path().read_bytes()).hexdigest()
    return values


def check_changes(changes, stage):
    resource = AUTH if stage == "auth" else CLIENT
    expected = "Create" if stage == "sql" else "Modify"
    if not isinstance(changes, list) or not changes:
        raise RuntimeError("Secure stage preview is missing")
    mutated = []
    for change in changes:
        name = change["resourceId"]
        if not name.lower().startswith(link.PREFIX.lower() + "/"):
            raise RuntimeError("Secure stage preview crosses the isolated proof group")
        if change["changeType"] in ("Ignore", "NoChange"):
            continue
        if name.lower() != resource.lower() or change["changeType"] != expected:
            raise RuntimeError("Secure stage contains an unapproved resource or mutation")
        mutated.append(name)
    if len(mutated) != 1:
        raise RuntimeError("Exactly one approved secure-stage resource change is required")


def body(stage, values):
    template_stage = "sql" if stage == "sql-repair" else stage
    template = json.loads((ROOT / "dist" / f"korea-orcas-private-{template_stage}.json").read_text())
    encrypted = credential_path().read_bytes()
    if hashlib.sha256(encrypted).hexdigest() != values["credentialFingerprint"]:
        raise RuntimeError("Protected credential changed after context validation")
    parameters = {"administratorPassword": {"value": crypt(encrypted, False).decode()}}
    if stage != "auth":
        parameters["writerAddress"] = {"value": values["writerAddress"]}
    return {"properties": {"mode": "Incremental", "template": template, "parameters": parameters}}


def template_fingerprint(payload):
    return hashlib.sha256(json.dumps(payload["properties"]["template"], sort_keys=True).encode()).hexdigest()


def validate(stage, arm):
    require_unattempted(stage)
    source = fingerprints()
    password(create=stage == "auth")
    values = context(stage)
    template_stage = "sql" if stage == "sql-repair" else stage
    japan.cli(["bicep", "build", "--file", str(ROOT / "infra" / f"korea-orcas-private-{template_stage}.bicep"),
               "--outfile", str(ROOT / "dist" / f"korea-orcas-private-{template_stage}.json")])
    payload = body(stage, values)
    result = arm.deployment(stage, "validate", payload)
    if result.get("properties", {}).get("error"):
        raise RuntimeError("Secure stage provider validation failed")
    payload["properties"]["whatIfSettings"] = {"resultFormat": "FullResourcePayloads"}
    preview = arm.deployment(stage, "whatIf", payload)
    changes = [{"resourceId": item["resourceId"], "changeType": item["changeType"]}
               for item in preview.get("properties", {}).get("changes", [])]
    check_changes(changes, stage)
    if fingerprints() != source or values != context(stage):
        raise RuntimeError("Secure stage source/contract changed during validation")
    save(stage, "validation", {"scope": link.PREFIX, "at": time.time(),
                              "fingerprints": source, "context": values, "changes": changes,
                              "templateFingerprint": template_fingerprint(payload)})
    print(f"{stage}: exact scoped secure-parameter provider validation passed.", flush=True)


def verify_report(content, address):
    lines = [line[len(MARKER):] for line in content.splitlines() if line.startswith(MARKER)]
    if len(lines) != 1:
        raise RuntimeError("One complete authenticated SQL proof is required")
    report = json.loads(lines[0])
    verify_result([report.get(name) for name in (
        "selectOne", "database", "user", "serverVersionNum", "serverVersion",
        "transactionReadOnly", "inRecovery")])
    if (report.get("host") != link.HOST or report.get("resolvedAddresses") != [address]
            or report.get("peerAddress") != address
            or ipaddress.ip_address(report.get("sourceAddress", "")) not in ipaddress.ip_network(
                "10.74.2.0/24")
            or report.get("sslmode") != "verify-full" or report.get("certificateVerified") is not True
            or report.get("sqlConnectivity") != "verified"):
        raise RuntimeError("Authenticated SQL private path or full certificate verification failed")
    return report


def observe(stage):
    if stage == "auth":
        authentication()
        link.contract()
        save("auth", "actual", {"scope": link.PREFIX, "state": "Enabled", "observedAt": time.time()})
        print("New-cluster password authentication Enabled; SQL remains untested.", flush=True)
        return
    values = context("sql")
    client = link.get(CLIENT, "2023-05-01")
    properties = client["properties"]
    containers = properties.get("containers", [])
    for container in containers:
        container["properties"].pop("environmentVariables", None)
    if (client.get("id", "").lower() != CLIENT.lower()
            or properties.get("provisioningState") != "Succeeded"
            or properties.get("restartPolicy") != "Never"
            or (properties.get("ipAddress") or {}).get("type") == "Public"
            or [entry["id"].lower() for entry in properties.get("subnetIds", [])] != [
                (link.VNET + "/subnets/probe").lower()]
            or len(containers) != 1 or containers[0].get("name") != "sql-probe"):
        raise RuntimeError("Exact private SQL client identity/state/subnet is not verified")
    save(stage, "actual", {"client": client, "observedAt": time.time()})
    state = containers[0]["properties"]["instanceView"]["currentState"]
    if state.get("state") != "Terminated":
        raise RuntimeError("SQL probe is not terminated; inspect the original job, never replay")
    logs = link.get(CLIENT + "/containers/sql-probe/logs", "2023-05-01")["content"]
    if password() in logs:
        raise RuntimeError("SQL probe log contains credential material; output was not retained")
    save(stage, "actual", {"client": client, "logs": logs, "observedAt": time.time()})
    if state.get("exitCode") != 0:
        raise RuntimeError("Original SQL probe failed; inspect retained sanitized logs, never replay")
    report = verify_report(logs, values["writerAddress"])
    save(stage, "verified", {"scope": link.PREFIX, "observedAt": time.time(),
                            "publicAccess": "Disabled", "report": report})
    print(json.dumps(report, indent=2), flush=True)


def provision(stage, arm):
    require_unattempted(stage)
    proof = json.loads(path(stage, "validation").read_text())
    if (proof.get("scope") != link.PREFIX or proof.get("fingerprints") != fingerprints()
            or not 0 <= time.time() - proof.get("at", 0) <= 3600
            or proof.get("context") != context(stage)):
        raise RuntimeError("Fresh source-bound secure-stage validation is required")
    check_changes(proof.get("changes"), stage)
    payload = body(stage, proof["context"])
    if proof.get("templateFingerprint") != template_fingerprint(payload):
        raise RuntimeError("Compiled secure template differs from the validated payload")
    owner = {"scope": link.PREFIX, "context": proof["context"],
             "fingerprints": proof["fingerprints"], "submittedAt": time.time()}
    with path(stage, "owner").open("x") as stream:
        stream.write(json.dumps(owner, indent=2))
    arm.deployment(stage, "", payload)
    deadline = time.monotonic() + 1200
    while True:
        result = arm.deployment(stage, "")
        state = result["properties"]["provisioningState"]
        if state in ("Succeeded", "Failed", "Canceled"):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Original secure deployment timed out; inspect, never replay")
        time.sleep(10)
    owner.update(state=state, correlationId=result["properties"].get("correlationId"))
    save(stage, "owner", owner)
    if state != "Succeeded":
        raise RuntimeError("Original secure deployment failed; inspect its scoped error, never replay")
    observe(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "provision", "observe"))
    parser.add_argument("stage", choices=("auth", "sql", "sql-repair"))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    if args.phase == "provision" and not args.approve:
        raise ValueError("Exact new-cluster authentication/read-only SQL approval is required")
    japan.operator(korea_foundation.CONFIG, SimpleNamespace(subscription=link.SUBSCRIPTION))
    if args.phase == "observe":
        observe(args.stage)
    else:
        {"validate": validate, "provision": provision}[args.phase](args.stage, Arm())


if __name__ == "__main__":
    main()
