"""Same-job established-connection SELECT1 route latency; never a TPS benchmark."""
from contextlib import ExitStack, contextmanager
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import ssl
import statistics
import signal
import time

HOST = "rw.e29a367db587.koreacentral.horizondb.azure.com"
DISCOVERY_HOST = "caldova-bank-krc-orcas-pl." + HOST
BLOCK = "CALDOVA_ROUTE_BLOCK="
FINAL = "CALDOVA_ROUTE_SUMMARY="
PAIRS = 20
QUERIES = 1000


@contextmanager
def measurement_budget():
    def expired(_signal, _frame):
        raise TimeoutError("Three-minute route measurement limit exceeded")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, 180)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def distribution(samples):
    if not samples or any(type(value) is not int or value <= 0 for value in samples):
        raise RuntimeError("Complete positive integer nanosecond samples are required")
    ordered = sorted(samples)
    return {"count": len(samples), "medianMs": statistics.median(samples) / 1e6,
            "meanMs": statistics.mean(samples) / 1e6,
            "p95Ms": ordered[math.ceil(0.95 * len(samples)) - 1] / 1e6}


def measure(driver, password, private, public):
    if (ipaddress.ip_address(private) not in ipaddress.ip_network("10.74.1.0/24")
            or not ipaddress.ip_address(public).is_global):
        raise RuntimeError("Routes must be the exact private writer and published global IPv4")
    resolved = {item[4][0] for item in socket.getaddrinfo(
        DISCOVERY_HOST, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)}
    if resolved != {private}:
        raise RuntimeError("Generated writer DNS is not bound to the exact private endpoint")
    root = ssl.get_default_verify_paths().cafile
    if not root or not Path(root).is_file():
        raise RuntimeError("System CA bundle unavailable; hostname verification is mandatory")
    identities, samples = {}, {"private": [], "public": []}
    try:
        with ExitStack() as stack:
            connections = {}
            for route, address in (("private", private), ("public", public)):
                connection = stack.enter_context(driver.connect(
                    host=HOST, hostaddr=address, port=5432, dbname="postgres", user="caldovaadmin",
                    password=password, sslmode="verify-full", sslrootcert=root,
                    connect_timeout=15, autocommit=True, prepare_threshold=None,
                    application_name="caldova-route-latency-" + route,
                ))
                if connection.pgconn.ssl_in_use is not True:
                    raise RuntimeError("Route connection is not encrypted")
                with socket.socket(fileno=os.dup(connection.pgconn.socket)) as network:
                    peer, source = network.getpeername()[0], network.getsockname()[0]
                if (peer != address or ipaddress.ip_address(source) not in ipaddress.ip_network(
                        "10.74.2.0/24")):
                    raise RuntimeError("Observed socket does not match the approved route/client subnet")
                connection.execute("BEGIN READ ONLY")
                connection.execute("SET LOCAL statement_timeout = '15s'")
                row = connection.execute(
                    "SELECT current_database(), current_user, current_setting('server_version_num')::int,"
                    "current_setting('transaction_read_only'), pg_is_in_recovery(),"
                    "pg_postmaster_start_time()::text"
                ).fetchone()
                if (row[:5] != ("postgres", "caldovaadmin", 170011, "on", False)):
                    raise RuntimeError("Route does not identify the approved read-only PG17.11 writer")
                identities[route] = {
                    "peerAddress": peer, "sourceAddress": source, "postmasterStart": row[5],
                    "sslmode": "verify-full", "certificateVerified": True,
                }
                connections[route] = connection
            if identities["private"]["postmasterStart"] != identities["public"]["postmasterStart"]:
                raise RuntimeError("Public and private sessions do not identify the same writer process")
            stack.enter_context(measurement_budget())
            started = time.monotonic()
            deadline = started + 180
            for pair in range(PAIRS):
                order = ("public", "private") if pair % 2 == 0 else ("private", "public")
                for position, route in enumerate(order):
                    values = []
                    for _ in range(QUERIES):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Three-minute route measurement limit exceeded")
                        start = time.perf_counter_ns()
                        row = connections[route].execute("SELECT 1").fetchone()
                        elapsed = time.perf_counter_ns() - start
                        if row != (1,):
                            raise RuntimeError("Read-only route query returned an invalid result")
                        values.append(elapsed)
                    samples[route].extend(values)
                    print(BLOCK + json.dumps({"pair": pair, "position": position, "route": route,
                                              "durationsNs": values}), flush=True)
            measurement_seconds = time.monotonic() - started
            if not 0 < measurement_seconds <= 180:
                raise TimeoutError("Three-minute route measurement limit exceeded")
            for connection in connections.values():
                connection.execute("ROLLBACK")
    except driver.Error as error:
        raise RuntimeError(f"Route SQL failed: {type(error).__name__}; SQLSTATE={error.sqlstate}") from None
    return {"host": HOST, "discoveryHost": DISCOVERY_HOST,
            "queriesPerRoute": PAIRS * QUERIES, "pairs": PAIRS,
            "measurementSeconds": measurement_seconds,
            "database": "postgres", "user": "caldovaadmin", "serverVersionNum": 170011,
            "transactionReadOnly": "on", "inRecovery": False, "identities": identities,
            "latency": {route: distribution(values) for route, values in samples.items()},
            "metric": "established-connection SELECT1 round-trip latency; not TPS"}


def main():
    password = os.environ.pop("SQL_PROBE_PASSWORD")
    library = {"__name__": "_caldova_sql_dependencies"}
    exec(compile(os.environ["SQL_PROBE_LIBRARY"], "<sql-dependencies>", "exec"), library)
    with library["installed_driver"]() as driver:
        report = measure(driver, password, os.environ["ROUTE_PRIVATE_ADDRESS"],
                         os.environ["ROUTE_PUBLIC_ADDRESS"])
    print(FINAL + json.dumps(report), flush=True)
    # ACI truncates stopped logs to 16KB; allow the controller to retain all raw blocks live.
    time.sleep(90)


if __name__ == "__main__":
    main()
