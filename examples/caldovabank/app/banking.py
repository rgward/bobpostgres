"""Backend banking workers; neither HTTP nor pgbench is in the measured path."""
import concurrent.futures
import contextlib
import logging
import random
import threading
import time

from app.metrics import Metrics
from app.protocol import ROOT

logger = logging.getLogger(__name__)

STATEMENTS = tuple(
    statement.strip()
    for statement in "\n".join(
        line for line in (ROOT / "workloads/banking.sql").read_text().splitlines()
        if not line.lstrip().startswith("--")
    ).split(";") if statement.strip()
)


def transaction(connection, parameters):
    """An explicit balance read is intentional; UPDATE RETURNING is not equivalent."""
    for index, statement in enumerate(STATEMENTS):
        cursor = connection.execute(statement, parameters)
        if index == 1:
            if cursor.fetchone() is None:
                raise ValueError("Selected account is missing")
        elif cursor.rowcount != 1:
            raise ValueError("Banking statement did not affect exactly one row")


def run(connect, run_id, scale, clients, duration, stop, publish, warmup=False, seed=0):
    metrics = Metrics()
    connections, mutex = [], threading.Lock()
    deadline = [None]
    def start_clock():
        metrics.started = time.monotonic()
        deadline[0] = metrics.started+duration
    gate = threading.Barrier(clients+1, action=start_clock)

    def cancel_owned():
        with mutex:
            owned = list(connections)
        for connection in owned:
            with contextlib.suppress(Exception):
                connection.cancel_safe(timeout=2)

    def client(index):
        rng = random.Random(seed+index)
        connection = None
        try:
            acquiring = time.perf_counter()
            connection = connect()
            metrics.acquire((time.perf_counter()-acquiring)*1000)
            with mutex:
                connections.append(connection)
            connection.execute("SET statement_timeout='15s'")
            connection.execute("SET lock_timeout='10s'")
            connection.execute("SET idle_in_transaction_session_timeout='20s'")
            connection.commit()
            gate.wait(timeout=45)
            while not stop.is_set() and time.monotonic() < deadline[0]:
                parameters = {
                    "aid": rng.randint(1, 100000*scale), "tid": rng.randint(1, 10*scale),
                    "bid": rng.randint(1, scale), "delta": rng.randint(-5000, 5000),
                    "run_id": run_id, "warmup": warmup,
                }
                committing = False
                metrics.begin()
                started = time.perf_counter()
                try:
                    transaction(connection, parameters)
                    # An externally requested stop never deliberately commits new work.
                    if stop.is_set():
                        connection.rollback()
                        break
                    committing = True
                    connection.commit()
                    metrics.commit((time.perf_counter()-started)*1000)
                except Exception as exc:
                    logger.warning("Banking transaction failed (%s); commit outcome uncertain=%s",
                                   type(exc).__name__, committing)
                    rolled_back = False
                    with contextlib.suppress(Exception):
                        connection.rollback()
                        rolled_back = True
                    # No replay: a transport error during COMMIT may have committed.
                    metrics.error(rolled_back, uncertain=committing)
                    if committing or connection.closed:
                        stop.set()
                        break
        except Exception as exc:
            logger.error("Banking session failed (%s)", type(exc).__name__)
            metrics.error(False)
            stop.set()
            gate.abort()
        finally:
            if connection is not None:
                with mutex:
                    connections.remove(connection)
                connection.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as executor:
        futures = [executor.submit(client, index) for index in range(clients)]
        try:
            gate.wait(timeout=45)
        except threading.BrokenBarrierError:
            stop.set()
        while not all(f.done() for f in futures):
            concurrent.futures.wait(futures, timeout=1)
            if stop.is_set():
                cancel_owned()
            try:
                publish(metrics.snapshot())
            except BaseException:
                stop.set()
                cancel_owned()
                raise
        for future in futures:
            future.result()
    return metrics.snapshot()
