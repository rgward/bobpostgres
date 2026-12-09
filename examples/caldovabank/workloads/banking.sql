-- Business statement order from PostgreSQL pgbench's default tpcb-like script.
-- IDs are independently uniformly selected; do not derive teller/branch from aid.
UPDATE pgbench_accounts SET abalance = abalance + %(delta)s WHERE aid = %(aid)s;
SELECT abalance FROM pgbench_accounts WHERE aid = %(aid)s;
UPDATE pgbench_tellers SET tbalance = tbalance + %(delta)s WHERE tid = %(tid)s;
UPDATE pgbench_branches SET bbalance = bbalance + %(delta)s WHERE bid = %(bid)s;
INSERT INTO pgbench_history (tid, bid, aid, delta, mtime)
VALUES (%(tid)s, %(bid)s, %(aid)s, %(delta)s, CURRENT_TIMESTAMP);
