"""Native pgbench execution; Python only controls the process and reports its output."""
import collections
import ctypes
import hashlib
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

BINARY = Path("/opt/caldova-orcas-dashboard/native/pgbench"
              if os.environ.get("BANK_ENVIRONMENT") == "orcas-pmteam"
              else "/opt/caldovabank/native/pgbench")
PROGRESS = re.compile(
    r"^progress: ([\d.]+) s, ([\d.]+) tps, lat ([\d.]+) ms stddev [\d.]+"
    r"(?:, (\d+) failed)?"
)


def inspect_binary(server_version_num):
    from app.protocol import workload_hash

    output = subprocess.check_output(
        [str(BINARY), "--version"], stdin=subprocess.DEVNULL, text=True, timeout=10,
    ).strip()
    version = re.fullmatch(r"pgbench \(PostgreSQL\) (\d+)\.(\d+)(?:\s.*)?", output)
    if not version or int(version[1])*10000+int(version[2]) != server_version_num:
        raise ValueError("Native pgbench must exactly match the observed PostgreSQL version")
    builtin = subprocess.check_output(
        [str(BINARY), "--show-script=tpcb-like"], stdin=subprocess.DEVNULL,
        stderr=subprocess.STDOUT, text=True, timeout=10,
    )
    builtin = builtin[builtin.index("\\set aid"):].replace("\r\n", "\n").rstrip()+"\n"
    if hashlib.sha256(builtin.encode()).hexdigest() != workload_hash():
        raise ValueError("Native built-in tpcb-like script differs from the approved workload")
    return {
        "pgbench_version": output,
        "pgbench_binary_hash": hashlib.sha256(BINARY.read_bytes()).hexdigest(),
        "pgbench_libpq_version": ctypes.CDLL("libpq.so.5").PQlibVersion(),
        "pgbench_workload_hash": workload_hash(),
    }


def progress(line):
    match = PROGRESS.match(line)
    if not match:
        return None
    elapsed, tps, latency = map(float, match.group(1, 2, 3))
    if not all(math.isfinite(value) and value >= 0 for value in (elapsed, tps, latency)):
        raise ValueError("Invalid native pgbench progress")
    return {
        "elapsed": elapsed, "tps": tps, "latency_ms": latency,
        "errors": int(match[4] or 0), "transactions": None, "unknown": 0,
        "latency_method": "native pgbench interval average; commit total available at completion",
    }


def summary(text):
    patterns = {
        "transactions": r"^number of transactions actually processed:\s*(\d+)",
        "errors": r"^number of failed transactions:\s*(\d+)",
        "latency_ms": r"^latency average = ([\d.]+) ms",
        "initial_connection_time_ms": r"^initial connection time = ([\d.]+) ms",
        "tps": r"^tps = ([\d.]+) \(without initial connection time\)",
    }
    result = {}
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.MULTILINE)
        if not match:
            raise ValueError(f"Missing native pgbench summary field: {key}")
        result[key] = int(match[1]) if key in ("transactions", "errors") else float(match[1])
    if (result["transactions"] <= 0 or result["tps"] <= 0
            or not all(math.isfinite(value) and value >= 0 for value in result.values())):
        raise ValueError("Invalid native pgbench summary")
    result.update(
        elapsed=result["transactions"]/result["tps"], unknown=0,
        latency_method="native pgbench final average; initial connection time excluded from TPS",
    )
    result["benchmark_elapsed"] = result["elapsed"]+result["initial_connection_time_ms"]/1000
    return result


@contextmanager
def private_environment(info):
    if info["sslmode"] != "verify-full" or not info["password"]:
        raise ValueError("Native pgbench requires verified TLS and a nonempty private credential")
    with tempfile.TemporaryDirectory(prefix="caldova-pgbench-") as directory:
        directory = Path(directory)
        password_file = directory / "pgpass"
        def escape(value):
            return str(value).replace("\\", "\\\\").replace(":", "\\:")
        password_file.touch(mode=0o600)
        password_file.write_text(":".join(escape(info[key]) for key in
                                        ("host", "port", "dbname", "user", "password"))+"\n")
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("PG")}
        for key, value in {
            "PGHOST": info["host"], "PGPORT": info["port"], "PGDATABASE": info["dbname"],
            "PGUSER": info["user"], "PGSSLMODE": info["sslmode"],
            "PGSSLROOTCERT": info["sslrootcert"], "PGCONNECT_TIMEOUT": 15,
            "PGPASSFILE": password_file, "PGAPPNAME": "caldovabank-pgbench",
            "LC_ALL": "C",
        }.items():
            environment[key] = str(value)
        yield environment


def native_process(info, args, stop, timeout, receive, options):
    output = collections.deque(maxlen=1000)
    finished = threading.Event()
    expired = threading.Event()
    with private_environment(info) as environment:
        if options is not None:
            environment["PGOPTIONS"] = options
        deadline = time.monotonic()+timeout
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", env=environment,
        )

        def terminate():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

        def watchdog():
            while not finished.wait(.1):
                if stop.is_set() or time.monotonic() >= deadline:
                    if not stop.is_set():
                        expired.set()
                    terminate()
                    return

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        try:
            for line in process.stdout:
                line = line.replace(str(info["password"]), "[redacted]").rstrip()
                output.append(line[:4096])
                receive(line)
            code = process.wait(timeout=5)
        finally:
            finished.set()
            terminate()
            watcher.join(timeout=6)
            process.stdout.close()
    return code, "\n".join(output), expired.is_set()


def initialize(info, scale, guard, publish):
    if type(scale) is not int or not 1 <= scale <= 21474 or info["dbname"] != "caldova_bank":
        raise ValueError("Invalid scoped native initialization")
    stop = threading.Event()
    guard.on_lost(stop.set)
    args = [
        str(BINARY), "--initialize", "--init-steps=dtgvp", "--fillfactor=100",
        "--quiet", f"--scale={scale}",
    ]
    code, text, expired = native_process(
        info, args, stop, 21600, publish,
        "-c statement_timeout=21600000 -c lock_timeout=10000",
    )
    guard.check()
    if code or expired or stop.is_set():
        raise RuntimeError(
            f"Native initialization failed (exit {code}, deadline={expired}); not replayed\n{text[-8192:]}"
        )
    return {"driver": "pgbench", "scale": scale, "native_exit_code": code,
            "arguments": args[1:], "native_output": text}


def run(info, run_id, scale, clients, threads, duration, stop, publish, warmup=False, seed=0):
    uuid.UUID(run_id)
    if (type(scale) is not int or scale < 1 or type(clients) is not int
            or type(threads) is not int or not 1 <= threads <= min(64, clients)
            or clients % threads or type(duration) is not int or duration < 1):
        raise ValueError("Invalid native pgbench configuration")
    args = [
        str(BINARY), "--no-vacuum", "--progress=1",
        "--max-tries=1", "--protocol=simple", f"--random-seed={seed}",
        f"--client={clients}", f"--jobs={threads}", f"--time={duration}",
        f"--scale={scale}", "--builtin=tpcb-like",
    ]
    launched_at = time.time()
    clock_start = None
    failures = 0

    def receive(line):
        nonlocal clock_start, failures
        sample = progress(line)
        if sample is not None:
            if clock_start is None:
                clock_start = time.time()-sample["elapsed"]
            failures += sample["errors"]
            sample.update(errors=failures, observed_at=time.time(),
                          first_transaction_at=clock_start if sample["tps"] > 0 else None)
            publish(sample)

    code, text, expired = native_process(
        info, args, stop, duration+60, receive,
        "-c statement_timeout=15000 -c lock_timeout=10000 "
        "-c idle_in_transaction_session_timeout=20000",
    )
    if expired:
        failure = "Native pgbench exceeded its bounded execution deadline"
    elif code:
        failure = f"Native pgbench exited with code {code}; outcome is not verified"
    else:
        failure = None
    try:
        result = summary(text)
    except ValueError as exc:
        failure = failure or str(exc)
        result = {"transactions": 0, "errors": failures, "elapsed": time.time()-launched_at,
                  "tps": None, "latency_ms": None}
    initial = result.get("initial_connection_time_ms", 0)/1000
    result.update(
        driver="pgbench", workload="tpcb-like", native_exit_code=code, native_output=text,
        process_started_at=launched_at, process_finished_at=time.time(),
        first_transaction_at=(clock_start or launched_at)+initial,
        start_time_source="native progress clock estimate plus reported initial connection time",
        unknown=1 if failure else 0,
    )
    if failure:
        result["native_error"] = failure
    return result
