-- Deterministic pgbench initialization, equivalent to scale * 100000 accounts.
-- Accounts have non-NULL blank padding; branch/teller filler stays NULL.
INSERT INTO pgbench_branches (bid, bbalance)
SELECT bid, 0 FROM generate_series(1, %(scale)s) AS bid;
INSERT INTO pgbench_tellers (tid, bid, tbalance)
SELECT tid, (tid-1)/10+1, 0 FROM generate_series(1, 10*%(scale)s) AS tid;
INSERT INTO pgbench_accounts (aid, bid, abalance, filler)
SELECT aid, (aid-1)/100000+1, 0, ''
FROM generate_series(1, 100000*%(scale)s) AS aid;
