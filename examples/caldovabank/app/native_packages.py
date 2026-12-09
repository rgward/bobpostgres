"""Exact PostgreSQL package selection shared by managed and standalone clients."""
import re


def exact_package(version_num, listing):
    major, minor = divmod(version_num, 10000)
    if major < 17 or not 0 <= minor < 10000:
        raise ValueError("Unsupported version")
    prefix = f"{major}.{minor}-"
    candidates = [v.strip() for v in re.findall(r"\|\s*([^|]+)\s*\|", listing)
                  if v.strip().startswith(prefix)]
    if not candidates:
        raise ValueError("Exact observed HorizonDB minor is unavailable from configured PGDG repository")
    return sorted(set(candidates))[-1]
