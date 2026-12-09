import pytest

from app.metrics import Metrics, verified


def test_commit_histogram_and_history_reconciliation():
    metrics = Metrics()
    metrics.acquire(2)
    metrics.begin()
    for latency in range(1, 101):
        metrics.commit(latency)
    metrics.error(True)
    result = metrics.snapshot(elapsed=10)
    assert result["transactions"] == 100 and result["tps"] == 10
    assert 50 <= result["p50_ms"] < 50.5
    assert 95 <= result["p95_ms"] < 95.95
    assert 99 <= result["p99_ms"] < 99.99
    assert result["errors"] == result["rollbacks"] == 1
    assert result["pool_wait_ms"] == 2
    assert result["first_transaction_at"] > 0
    assert verified(result, 100)["verified"]


@pytest.mark.parametrize("count,unknown", [(99, 0), (101, 0), (100, 1), (0, 0)])
def test_inconsistent_or_uncertain_commits_fail(count, unknown):
    with pytest.raises(ValueError):
        verified({"transactions": 100, "unknown": unknown}, count)


def test_zero_latency_and_no_traffic_are_explicit():
    metrics = Metrics()
    assert metrics.snapshot()["p95_ms"] is None
    assert metrics.snapshot()["tps"] == 0
    metrics.commit(0)
    assert metrics.snapshot()["p95_ms"] == .001
