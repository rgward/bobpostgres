import threading
import types
import uuid

import pytest

from app.banking import STATEMENTS, run, transaction


class Connection:
    def __init__(self, fail_commit=False, fail_statement=False):
        self.closed = False
        self.calls = []
        self.parameters = []
        self.commits = self.rollbacks = 0
        self.fail_commit, self.fail_statement = fail_commit, fail_statement

    def execute(self, statement, parameters=None):
        self.calls.append(statement)
        if parameters:
            self.parameters.append(parameters)
        if self.fail_statement and statement == STATEMENTS[2]:
            raise OSError("test statement failure")
        return types.SimpleNamespace(rowcount=1, fetchone=lambda: (0,))

    def commit(self):
        self.commits += 1
        if self.fail_commit and self.commits > 1:
            raise OSError("test commit response lost")

    def rollback(self):
        self.rollbacks += 1

    def cancel_safe(self, timeout):
        pass

    def close(self):
        self.closed = True


def test_transaction_has_five_ordered_statements_and_explicit_balance_read():
    connection = Connection()
    transaction(connection, {})
    assert connection.calls == list(STATEMENTS)
    assert len(STATEMENTS) == 5
    assert STATEMENTS[1].startswith("SELECT abalance")
    assert connection.commits == 0


def test_one_persistent_connection_per_generated_session_and_commit_accounting():
    connections = []
    mutex = threading.Lock()
    def connect():
        connection = Connection()
        with mutex:
            connections.append(connection)
        return connection
    run_id = str(uuid.uuid4())
    result = run(connect, run_id, 1, 4, .03, threading.Event(), lambda _: None)
    assert len(connections) == 4
    assert result["transactions"] == sum(c.commits-1 for c in connections)
    assert result["transactions"] > 0 and result["errors"] == 0
    assert all(c.closed for c in connections)
    assert result["elapsed"] >= .03
    for connection in connections:
        for params in connection.parameters:
            assert 1 <= params["aid"] <= 100000
            assert 1 <= params["tid"] <= 10
            assert params["bid"] == 1 and -5000 <= params["delta"] <= 5000
            assert params["run_id"] == run_id and params["warmup"] is False


def test_uncertain_commit_is_not_replayed_or_counted_as_success():
    connection = Connection(fail_commit=True)
    result = run(lambda: connection, str(uuid.uuid4()), 1, 1, .03,
                 threading.Event(), lambda _: None)
    assert result["transactions"] == 0
    assert result["unknown"] == result["errors"] == 1
    assert len(connection.parameters) == 5 and connection.commits == 2


def test_failed_statement_rolls_back_without_success():
    connection = Connection(fail_statement=True)
    with pytest.raises(OSError):
        transaction(connection, {})
    assert connection.commits == 0


def test_connection_failure_unblocks_the_barrier_and_is_visible():
    def connect():
        raise OSError("test connection failure")
    result = run(connect, str(uuid.uuid4()), 1, 2, .03,
                 threading.Event(), lambda _: None)
    assert result["errors"] == 2 and result["transactions"] == 0
