-- PostgreSQL pgbench schema (pgbench -i --foreign-keys).
-- Licence: PostgreSQL License (ships with PostgreSQL).
CREATE TABLE pgbench_branches (
    bid integer NOT NULL,
    bbalance integer,
    filler character(88),
    PRIMARY KEY (bid)
);

CREATE TABLE pgbench_tellers (
    tid integer NOT NULL,
    bid integer REFERENCES pgbench_branches(bid),
    tbalance integer,
    filler character(84),
    PRIMARY KEY (tid)
);

CREATE TABLE pgbench_accounts (
    aid integer NOT NULL,
    bid integer REFERENCES pgbench_branches(bid),
    abalance integer,
    filler character(84),
    PRIMARY KEY (aid)
);

CREATE TABLE pgbench_history (
    tid integer REFERENCES pgbench_tellers(tid),
    bid integer REFERENCES pgbench_branches(bid),
    aid integer REFERENCES pgbench_accounts(aid),
    delta integer,
    mtime timestamp without time zone,
    filler character(22)
);
