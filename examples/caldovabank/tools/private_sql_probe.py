"""One authenticated read-only SQL transaction; credentials never leave memory."""
import ipaddress
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile

MARKER = "CALDOVA_PRIVATE_SQL_PROOF="
QUERY = (
    "SELECT 1, current_database(), current_user, "
    "current_setting('server_version_num')::int, current_setting('server_version'), "
    "current_setting('transaction_read_only'), pg_is_in_recovery()"
)


def verify_result(row):
    if (not isinstance(row, (tuple, list)) or len(row) != 7
            or row[0] != 1 or row[1] != "postgres" or row[2] != "caldovaadmin"
            or not isinstance(row[3], int) or row[3] // 10000 != 17
            or not isinstance(row[4], str) or not row[4]
            or row[5] != "on" or row[6] is not False):
        raise RuntimeError("SQL result did not prove the expected database, role, PG17 writer and read-only transaction")


def run(driver, password, host, expected):
    if ipaddress.ip_address(expected) not in ipaddress.ip_network("10.74.1.0/24"):
        raise RuntimeError("SQL writer IP is outside the isolated endpoint subnet")
    addresses = {entry[4][0] for entry in socket.getaddrinfo(
        host, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)}
    if addresses != {expected}:
        raise RuntimeError("SQL DNS differs from the ARM-verified private writer")
    root = ssl.get_default_verify_paths().cafile
    if not root or not Path(root).is_file():
        raise RuntimeError("SQL client system CA bundle is unavailable")
    try:
        with driver.connect(
            host=host, hostaddr=expected, port=5432, dbname="postgres", user="caldovaadmin",
            password=password, sslmode="verify-full", sslrootcert=root, connect_timeout=15,
            application_name="caldova-private-sql-proof", autocommit=True,
        ) as connection:
            if connection.pgconn.ssl_in_use is not True:
                raise RuntimeError("Authenticated SQL connection is not using TLS")
            with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                peer, source = network.getpeername()[0], network.getsockname()[0]
            if (peer != expected or ipaddress.ip_address(source) not in ipaddress.ip_network(
                    "10.74.2.0/24")):
                raise RuntimeError("Authenticated SQL socket is not on the isolated private path")
            connection.execute("BEGIN READ ONLY")
            connection.execute("SET LOCAL statement_timeout = '15s'")
            row = connection.execute(QUERY).fetchone()
            verify_result(row)
            connection.execute("ROLLBACK")
    except driver.Error as error:
        raise RuntimeError(
            f"Authenticated SQL failed: {type(error).__name__}; SQLSTATE={error.sqlstate}"
        ) from None
    return {
        "host": host, "resolvedAddresses": sorted(addresses), "peerAddress": peer,
        "sourceAddress": source, "sslmode": "verify-full", "certificateVerified": True,
        "sqlConnectivity": "verified", "selectOne": row[0], "database": row[1], "user": row[2],
        "serverVersionNum": row[3], "serverVersion": row[4], "transactionReadOnly": row[5],
        "inRecovery": row[6],
    }


@contextmanager
def installed_driver():
    subprocess.run(["tdnf", "install", "-y", "python3-pip"], check=True)
    with tempfile.TemporaryDirectory(prefix="caldova-sql-") as directory:
        requirements = Path(directory) / "requirements.txt"
        requirements.write_text(os.environ["SQL_PROBE_REQUIREMENTS"])
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--target", directory,
            "--only-binary=:all:", "--disable-pip-version-check", "--no-input",
            "-r", str(requirements),
        ], check=True)
        sys.path.insert(0, directory)
        import psycopg
        yield psycopg


def main():
    password = os.environ.pop("SQL_PROBE_PASSWORD")
    with installed_driver() as driver:
        report = run(driver, password, os.environ["SQL_PROBE_HOST"],
                     os.environ["SQL_PROBE_EXPECTED_IP"])
    print(MARKER + json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
