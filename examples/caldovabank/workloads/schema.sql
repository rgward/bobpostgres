-- Standard pgbench tables; all logged, fillfactor 100, no foreign keys.
CREATE TABLE IF NOT EXISTS pgbench_accounts (
    aid integer NOT NULL PRIMARY KEY,
    bid integer,
    abalance integer,
    filler character(84)
) WITH (fillfactor=100);
CREATE TABLE IF NOT EXISTS pgbench_branches (
    bid integer NOT NULL PRIMARY KEY,
    bbalance integer,
    filler character(88)
) WITH (fillfactor=100);
CREATE TABLE IF NOT EXISTS pgbench_tellers (
    tid integer NOT NULL PRIMARY KEY,
    bid integer,
    tbalance integer,
    filler character(84)
) WITH (fillfactor=100);
CREATE TABLE IF NOT EXISTS pgbench_history (
    tid integer,
    bid integer,
    aid integer,
    delta integer,
    mtime timestamp without time zone,
    filler character(22)
) WITH (fillfactor=100);
CREATE TABLE IF NOT EXISTS benchmark_profile (
    singleton boolean PRIMARY KEY CHECK (singleton),
    scale integer NOT NULL,
    seed_hash text NOT NULL,
    schema_hash text NOT NULL
);
