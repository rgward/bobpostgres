"""Approved one-time credential bootstrap; secret values never leave Key Vault."""
import argparse
import datetime
import re
import secrets
import sys

from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"


def certificates():
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Caldova Bank Demo CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-datetime.timedelta(minutes=5))
          .not_valid_after(now+datetime.timedelta(days=730))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "database.caldova.internal")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(ca.subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-datetime.timedelta(minutes=5))
            .not_valid_after(now+datetime.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("database.caldova.internal")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return {
        "db-tls-ca": ca.public_bytes(pem).decode(),
        "db-tls-cert": cert.public_bytes(pem).decode(),
        "db-tls-key": key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()).decode(),
    }


def provision(client):
    names = ("db-password", "horizon-db-password", "db-tls-ca", "db-tls-cert", "db-tls-key")
    existing = {}
    for name in names:
        try:
            existing[name] = client.get_secret(name).value
        except ResourceNotFoundError:
            pass
    tls_names = {"db-tls-ca", "db-tls-cert", "db-tls-key"}
    if tls_names & existing.keys() and not tls_names <= existing.keys():
        raise RuntimeError("Incomplete TLS secret bundle; inspect vault before explicit repair")
    generated = certificates() if not tls_names <= existing.keys() else {}
    for name in ("db-password", "horizon-db-password"):
        if name not in existing:
            generated[name] = secrets.token_urlsafe(48)
    for name, value in generated.items():
        client.set_secret(name, value, tags={"demo": "caldovabank"})
    return {"created": sorted(generated), "retained": sorted(existing)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vault-url", required=True)
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    if not args.approve or not re.fullmatch(r"https://cdb-[a-z0-9]+\.vault\.azure\.net/?", args.vault_url):
        raise ValueError("Approval and the isolated bank vault URL are required")
    with AzureCliCredential(tenant_id=TENANT) as credential:
        with SecretClient(args.vault_url, credential) as client:
            result = provision(client)
    print(f"Credential bootstrap: {len(result['created'])} created, "
          f"{len(result['retained'])} retained. No values exported.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Credential bootstrap failed ({type(exc).__name__}); no values exported.",
              file=sys.stderr)
        sys.exit(1)
