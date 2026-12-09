"""Commit metrics with bounded, merged logarithmic latency buckets."""
import collections
import math
import threading
import time


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.transactions = self.errors = self.rollbacks = self.unknown = 0
        self.histogram = collections.Counter()
        self.latency_sum = self.pool_wait_sum = 0.0
        self.acquisitions = 0
        self.previous = (0.0, 0)
        self.first_transaction_at = None

    def acquire(self, milliseconds):
        with self.lock:
            self.acquisitions += 1
            self.pool_wait_sum += milliseconds

    def begin(self):
        with self.lock:
            if self.first_transaction_at is None:
                self.first_transaction_at = time.time()

    def error(self, rolled_back, uncertain=False):
        with self.lock:
            self.errors += 1
            self.rollbacks += int(rolled_back)
            self.unknown += int(uncertain)

    def commit(self, milliseconds):
        with self.lock:
            self.transactions += 1
            self.latency_sum += milliseconds
            # Clamp to [0.001ms, 1 hour]: at most 2222 buckets, independent of TPS.
            bucket = math.ceil(math.log(max(.001, min(3_600_000, milliseconds))/.001, 1.01))
            self.histogram[bucket] += 1

    def snapshot(self, elapsed=None):
        with self.lock:
            elapsed = max(elapsed if elapsed is not None else time.monotonic()-self.started, .001)
            def percentile(q):
                threshold, total = math.ceil(self.transactions*q), 0
                for bucket, count in sorted(self.histogram.items()):
                    total += count
                    if total >= threshold:
                        return round(.001*1.01**bucket, 3)
                return None
            previous_elapsed, previous_count = self.previous
            rolling = (self.transactions-previous_count)/max(.001, elapsed-previous_elapsed)
            self.previous = elapsed, self.transactions
            return {
                "elapsed": elapsed, "transactions": self.transactions,
                "tps": self.transactions/elapsed, "rolling_tps": rolling,
                "errors": self.errors, "rollbacks": self.rollbacks, "unknown": self.unknown,
                "latency_ms": self.latency_sum/self.transactions if self.transactions else None,
                "p50_ms": percentile(.5), "p95_ms": percentile(.95), "p99_ms": percentile(.99),
                "pool_wait_ms": self.pool_wait_sum/self.acquisitions if self.acquisitions else None,
                "latency_method": "after connection acquisition through COMMIT; merged 1% histogram upper bounds",
                "first_transaction_at": self.first_transaction_at,
            }


def verified(result, count):
    if result.get("unknown", 0):
        raise ValueError("Uncertain COMMIT outcome; no retries or verified result")
    if count != result["transactions"] or count <= 0:
        raise ValueError("History count does not match authoritative backend commits")
    return {**result, "history_count": count, "verified": True}
