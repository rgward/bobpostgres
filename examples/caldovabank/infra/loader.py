"""Cloud-init loader: IMDS + Blob RBAC, bounded, no SAS/SSH/public worker API."""
import base64
import json
import subprocess
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

CONFIG = json.loads(base64.b64decode("__CONFIG64__"))
CONFIG["BLOB_URL"] = CONFIG["BLOB_URL"].rstrip("/")


def token():
    request = urllib.request.Request(
        "http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01"
        "&resource=https%3A%2F%2Fstorage.azure.com%2F"
        "&client_id=" + urllib.parse.quote(CONFIG["AZURE_CLIENT_ID"]),
        headers={"Metadata": "true"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)["access_token"]


def report(phase, error=None):
    name = CONFIG.get("TARGET", "database")
    body = json.dumps({"phase": phase, "error": error, "observed_at": time.time()}).encode()
    request = urllib.request.Request(
        CONFIG["BLOB_URL"] + f"/control/bootstrap/{name}.json", method="PUT", data=body,
        headers={"Authorization": "Bearer " + token(), "x-ms-version": "2023-11-03",
                 "x-ms-blob-type": "BlockBlob"},
    )
    with urllib.request.urlopen(request, timeout=20):
        pass


try:
    deadline = time.time() + 1800
    while True:
        try:
            request = urllib.request.Request(
                CONFIG["BLOB_URL"] + "/packages/" + CONFIG["PACKAGE_BLOB"],
                headers={"Authorization": "Bearer " + token(), "x-ms-version": "2023-11-03"},
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                archive = response.read()
            import hashlib
            if hashlib.sha256(archive).hexdigest() != CONFIG["PACKAGE_SHA256"]:
                raise ValueError("Artifact hash mismatch")
            break
        except Exception:
            if time.time() > deadline:
                raise TimeoutError("Artifact/RBAC unavailable after 30 minutes") from None
            time.sleep(15)
    Path("/opt/caldovabank").mkdir(parents=True, exist_ok=True)
    Path("/etc/caldovabank").mkdir(parents=True, exist_ok=True)
    Path("/etc/caldovabank/config.json").write_text(json.dumps(CONFIG))
    Path("/opt/caldovabank/package.zip").write_bytes(archive)
    with zipfile.ZipFile("/opt/caldovabank/package.zip") as zipped:
        zipped.extractall("/opt/caldovabank")
    subprocess.run(["python3", "-m", "venv", "/opt/caldovabank/venv"], check=True, timeout=120)
    subprocess.run(
        ["/opt/caldovabank/venv/bin/pip", "install", "-r", "/opt/caldovabank/requirements.txt"],
        cwd="/opt/caldovabank", check=True, timeout=900,
    )
    topology = CONFIG.get("COMPARISON_TOPOLOGY", "single-primary")
    if topology not in ("single-primary", "multi-zone-ha"):
        raise ValueError("Unknown comparison topology")
    Path("/etc/systemd/system/caldova.service").write_text(
        "[Unit]\nDescription=Caldova private agent\nAfter=network-online.target\n"
        "[Service]\nWorkingDirectory=/opt/caldovabank\n"
        f"Environment=COMPARISON_TOPOLOGY={topology}\n"
        "ExecStart=/opt/caldovabank/venv/bin/python -m app.bootstrap\n"
        "Restart=on-failure\nRestartSec=30\nKillMode=control-group\nTimeoutStopSec=20\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
    subprocess.run(["systemctl", "enable", "--now", "caldova"], check=True, timeout=30)
except Exception as exc:
    try:
        report("failed", type(exc).__name__)
    finally:
        raise SystemExit(1) from None
