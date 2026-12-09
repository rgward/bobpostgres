"""Opt-in local real PostgreSQL smoke, isolated in a uniquely owned schema."""
import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from app.banking import transaction
from app.protocol import ROOT


def test_local_postgres_real_banking_commit_and_rollback_atomicity():
    dsn = os.environ.get("BANK_TEST_DSN")
    if not dsn:
        pytest.skip("BANK_TEST_DSN unset; no live PostgreSQL smoke claimed")
    assert conninfo_to_dict(dsn).get("host") in ("localhost", "127.0.0.1", "::1")
    schema = "bank_test_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert int(conn.execute("SHOW server_version_num").fetchone()[0]) >= 170000
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            conn.execute((ROOT / "workloads/schema.sql").read_text())
            with psycopg.ClientCursor(conn) as cursor:
                cursor.execute((ROOT / "workloads/seed.sql").read_text(), {"scale": 1})
            params = {"aid": 1, "tid": 1, "bid": 1, "delta": 50,
                      "run_id": str(uuid.uuid4()), "warmup": False}
            with conn.transaction():
                transaction(conn, params)
            assert conn.execute("SELECT count(*) FROM pgbench_history").fetchone()[0] == 1
            assert conn.execute("SELECT abalance FROM pgbench_accounts WHERE aid=1").fetchone()[0] == 50
            with pytest.raises(RuntimeError), conn.transaction():
                transaction(conn, params)
                raise RuntimeError("test forced rollback")
            assert conn.execute("SELECT count(*) FROM pgbench_history").fetchone()[0] == 1
            assert conn.execute("SELECT bbalance FROM pgbench_branches WHERE bid=1").fetchone()[0] == 50
            assert conn.execute("SELECT tbalance FROM pgbench_tellers WHERE tid=1").fetchone()[0] == 50
        finally:
            conn.execute("RESET search_path")
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
