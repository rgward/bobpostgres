"""Read-only runtime gate using Azure CLI's credential for Azure Storage."""
import argparse
import json
import sys
from pathlib import Path

from azure.identity import AzureCliCredential
from azure.storage.blob import BlobServiceClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.protocol import validate_pair  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blob-url", required=True)
    parser.add_argument("--subscription", required=True)
    args = parser.parse_args()
    service = BlobServiceClient(
        args.blob_url, credential=AzureCliCredential(subscription=args.subscription, process_timeout=20),
        connection_timeout=10, read_timeout=20, retry_total=0,
    )
    health = {}
    for target in ("selfhost", "horizon"):
        health[target] = json.loads(
            service.get_blob_client("control", f"health/{target}.json").download_blob().readall()
        )
    errors = validate_pair(health)
    print(json.dumps({"health": health, "preflight": {"ready": not errors, "errors": errors}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Credential/HTTP exception text is not an operator-facing diagnostic.
        print("Read-only Storage inventory unavailable; readiness unknown.", file=sys.stderr)
        sys.exit(1)
