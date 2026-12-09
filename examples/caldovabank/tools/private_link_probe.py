"""One-shot private DNS and PostgreSQL verified-TLS proof; no SQL or credentials."""
import ipaddress
import json
import os
import socket
import ssl
import struct

MARKER = "CALDOVA_PRIVATE_LINK_PROOF="


def probe(host, expected):
    if ipaddress.ip_address(expected) not in ipaddress.ip_network("10.74.1.0/24"):
        raise RuntimeError("Expected writer IP is outside the isolated endpoint subnet")
    addresses = {entry[4][0] for entry in socket.getaddrinfo(
        host, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)}
    if addresses != {expected}:
        raise RuntimeError(f"Private DNS mismatch: expected {expected}, observed {sorted(addresses)}")
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection((host, 5432), timeout=15) as connection:
        if connection.getpeername()[0] != expected:
            raise RuntimeError("Connected peer differs from the ARM-verified private writer")
        source = connection.getsockname()[0]
        if ipaddress.ip_address(source) not in ipaddress.ip_network("10.74.2.0/24"):
            raise RuntimeError("Client source is outside the isolated probe subnet")
        connection.sendall(struct.pack("!II", 8, 80877103))
        if connection.recv(1) != b"S":
            raise RuntimeError("Private writer refused PostgreSQL SSLRequest")
        with context.wrap_socket(connection, server_hostname=host) as secured:
            return {
                "host": host, "resolvedAddresses": sorted(addresses),
                "peerAddress": secured.getpeername()[0], "sourceAddress": source,
                "tlsVersion": secured.version(), "cipher": secured.cipher()[0],
                "certificateVerified": True, "postgresSslRequestAccepted": True,
                "sqlConnectivity": "not tested",
            }


if __name__ == "__main__":
    print(MARKER + json.dumps(probe(os.environ["PROBE_HOST"], os.environ["PROBE_EXPECTED_IP"])),
          flush=True)
