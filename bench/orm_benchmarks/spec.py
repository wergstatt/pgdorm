"""Specification, DDL, deterministic seed data, and runner protocol for the A-K x 3-model suite."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

import psycopg

MODEL_ORDER: tuple[str, ...] = ("simple", "relations", "wide")

MODEL_LABELS: dict[str, str] = {
    "simple": "Simple (4 cols)",
    "relations": "Relations (FK + M2M)",
    "wide": "Wide (36 cols)",
}

OP_ORDER: tuple[str, ...] = (
    "A_insert_single",
    "B_insert_batch",
    "C_insert_bulk",
    "D_filter_large",
    "E_filter_small",
    "F_get_pk",
    "G_filter_dicts",
    "H_filter_tuples",
    "I_update_whole",
    "J_update_partial",
    "K_delete",
)

OP_LABELS: dict[str, tuple[str, str]] = {
    "A_insert_single": ("A", "Insert single"),
    "B_insert_batch": ("B", "Insert batch (tx)"),
    "C_insert_bulk": ("C", "Insert bulk"),
    "D_filter_large": ("D", "Filter large (200 rows)"),
    "E_filter_small": ("E", "Filter small (limit 20)"),
    "F_get_pk": ("F", "Get by PK"),
    "G_filter_dicts": ("G", "Filter dicts (200)"),
    "H_filter_tuples": ("H", "Filter tuples (200)"),
    "I_update_whole": ("I", "Update whole"),
    "J_update_partial": ("J", "Update partial"),
    "K_delete": ("K", "Delete"),
}

CONTENDER_ORDER: tuple[str, ...] = (
    "pgdorm",
    "pgdorm_prepared",
    "sqlalchemy",
    "sqlmodel",
    "django",
    "tortoise",
    "piccolo",
    "peewee",
    "asyncpg",
)

BASE_TS = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
BASE_DATE = date(2026, 6, 1)
SEED_ROWS = 2_000
BATCH_SIZE = 50
BULK_SIZE = 500
FILTER_LEVEL = 5  # 2000 rows mod 10 => 200 matching rows

WIDE_EXTRA_COLS: tuple[tuple[str, str, bool], ...] = (
    # 4 ints, 4 bigints, 4 floats, 4 strings, 4 bools, 4 decimals, 4 dates, 4 timestamps (32 cols)
    ("i1", "INTEGER", False),
    ("i2", "INTEGER", False),
    ("i3", "INTEGER", True),
    ("i4", "INTEGER", True),
    ("b1", "BIGINT", False),
    ("b2", "BIGINT", False),
    ("b3", "BIGINT", True),
    ("b4", "BIGINT", True),
    ("f1", "DOUBLE PRECISION", False),
    ("f2", "DOUBLE PRECISION", False),
    ("f3", "DOUBLE PRECISION", True),
    ("f4", "DOUBLE PRECISION", True),
    ("s1", "VARCHAR(64)", False),
    ("s2", "VARCHAR(64)", False),
    ("s3", "VARCHAR(64)", True),
    ("s4", "VARCHAR(64)", True),
    ("fl1", "BOOLEAN", False),
    ("fl2", "BOOLEAN", False),
    ("fl3", "BOOLEAN", True),
    ("fl4", "BOOLEAN", True),
    ("d1", "NUMERIC(12,2)", False),
    ("d2", "NUMERIC(12,2)", False),
    ("d3", "NUMERIC(12,2)", True),
    ("d4", "NUMERIC(12,2)", True),
    ("dt1", "DATE", False),
    ("dt2", "DATE", False),
    ("dt3", "DATE", True),
    ("dt4", "DATE", True),
    ("ts1", "TIMESTAMPTZ", False),
    ("ts2", "TIMESTAMPTZ", False),
    ("ts3", "TIMESTAMPTZ", True),
    ("ts4", "TIMESTAMPTZ", True),
)


@dataclass(frozen=True, slots=True)
class RowSpec:
    timestamp: datetime
    level: int
    text: str


def make_simple_row(seq: int) -> RowSpec:
    return RowSpec(
        timestamp=BASE_TS + timedelta(seconds=seq),
        level=seq % 10,
        text=f"entry-{seq:06d}",
    )


def make_wide_kwargs(seq: int) -> dict[str, Any]:
    r = make_simple_row(seq)
    ts = r.timestamp
    d = BASE_DATE + timedelta(days=seq % 365)
    dec = Decimal(f"{(seq % 9999) + 1}.{(seq * 7) % 100:02d}")
    even = seq % 2 == 0
    return {
        "timestamp": ts,
        "level": r.level,
        "text": r.text,
        "i1": seq,
        "i2": seq * 2,
        "i3": seq * 3 if even else None,
        "i4": seq * 4 if not even else None,
        "b1": seq * 1000,
        "b2": seq * 2000,
        "b3": seq * 3000 if even else None,
        "b4": None,
        "f1": float(seq) * 0.5,
        "f2": float(seq) * 1.25,
        "f3": float(seq) * 2.5 if even else None,
        "f4": None,
        "s1": f"s1-{seq}",
        "s2": f"s2-{seq % 100}",
        "s3": f"s3-{seq}" if even else None,
        "s4": None,
        "fl1": even,
        "fl2": not even,
        "fl3": even if seq % 3 == 0 else None,
        "fl4": None,
        "d1": dec,
        "d2": dec + Decimal("10.00"),
        "d3": dec if even else None,
        "d4": None,
        "dt1": d,
        "dt2": d,
        "dt3": d if even else None,
        "dt4": None,
        "ts1": ts,
        "ts2": ts,
        "ts3": ts if even else None,
        "ts4": None,
    }


WIDE_COL_NAMES: tuple[str, ...] = (
    "timestamp",
    "level",
    "text",
    *(c[0] for c in WIDE_EXTRA_COLS),
)


def setup_schema(dsn: str, schema: str) -> None:
    """Create fresh identical PG 18 tables & indexes for all 3 models inside `schema`."""
    wide_cols_sql = ",\n            ".join(
        f"{name} {pg_type} {'' if nullable else 'NOT NULL'}"
        for name, pg_type, nullable in WIDE_EXTRA_COLS
    )
    ddl = f"""
        DROP SCHEMA IF EXISTS {schema} CASCADE;
        CREATE SCHEMA {schema};
        SET search_path TO {schema};

        CREATE TABLE ob_journal (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            timestamp TIMESTAMPTZ NOT NULL,
            level SMALLINT NOT NULL,
            text VARCHAR(255) NOT NULL
        );
        CREATE INDEX idx_ob_journal_level ON ob_journal (level);
        CREATE INDEX idx_ob_journal_text ON ob_journal (text);

        CREATE TABLE ob_rel_node (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            timestamp TIMESTAMPTZ NOT NULL,
            level SMALLINT NOT NULL,
            text VARCHAR(255) NOT NULL,
            parent_id INTEGER REFERENCES ob_rel_node (id) ON DELETE SET NULL
        );
        CREATE INDEX idx_ob_rel_node_level ON ob_rel_node (level);
        CREATE INDEX idx_ob_rel_node_text ON ob_rel_node (text);
        CREATE INDEX idx_ob_rel_node_parent ON ob_rel_node (parent_id);

        CREATE TABLE ob_rel_tag (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            name VARCHAR(64) NOT NULL UNIQUE
        );

        CREATE TABLE ob_rel_node_tag (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            node_id INTEGER NOT NULL REFERENCES ob_rel_node (id) ON DELETE CASCADE,
            tag_id INTEGER NOT NULL REFERENCES ob_rel_tag (id) ON DELETE CASCADE,
            CONSTRAINT uq_ob_rel_node_tag UNIQUE (node_id, tag_id)
        );
        CREATE INDEX idx_ob_rel_node_tag_tag ON ob_rel_node_tag (tag_id);

        CREATE TABLE ob_wide (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            timestamp TIMESTAMPTZ NOT NULL,
            level SMALLINT NOT NULL,
            text VARCHAR(255) NOT NULL,
            {wide_cols_sql}
        );
        CREATE INDEX idx_ob_wide_level ON ob_wide (level);
        CREATE INDEX idx_ob_wide_text ON ob_wide (text);
    """
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(ddl)


def reset_and_seed(dsn: str, schema: str, model: str, n_rows: int = SEED_ROWS) -> list[int]:
    """Truncate `model` tables and seed `n_rows` deterministic rows, returning their PKs."""
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(f"SET search_path TO {schema}")
        if model == "simple":
            cur.execute("TRUNCATE ob_journal RESTART IDENTITY CASCADE")
            if n_rows <= 0:
                return []
            rows = [
                (r.timestamp, r.level, r.text) for r in (make_simple_row(i) for i in range(n_rows))
            ]
            with cur.copy("COPY ob_journal (timestamp, level, text) FROM STDIN") as cp:
                for row in rows:
                    cp.write_row(row)
            cur.execute("SELECT id FROM ob_journal ORDER BY id")
            return [int(r[0]) for r in cur.fetchall()]

        if model == "relations":
            cur.execute(
                "TRUNCATE ob_rel_node_tag, ob_rel_node, ob_rel_tag RESTART IDENTITY CASCADE"
            )
            cur.executemany(
                "INSERT INTO ob_rel_tag (name) VALUES (%s)", [(f"tag-{i}",) for i in range(20)]
            )
            if n_rows <= 0:
                return []
            # Insert root first, then children pointing to an earlier parent_id.
            cur.execute(
                "INSERT INTO ob_rel_node (timestamp, level, text, parent_id) "
                "VALUES (%s, %s, %s, NULL) RETURNING id",
                (BASE_TS, 0, "entry-000000"),
            )
            root_id = int(cur.fetchone()[0])  # type: ignore[index]
            with cur.copy("COPY ob_rel_node (timestamp, level, text, parent_id) FROM STDIN") as cp:
                for i in range(1, n_rows):
                    r = make_simple_row(i)
                    cp.write_row((r.timestamp, r.level, r.text, root_id))
            cur.execute("SELECT id FROM ob_rel_node ORDER BY id")
            ids = [int(r[0]) for r in cur.fetchall()]
            with cur.copy("COPY ob_rel_node_tag (node_id, tag_id) FROM STDIN") as cp:
                for idx, nid in enumerate(ids):
                    cp.write_row((nid, (idx % 20) + 1))
            return ids

        if model == "wide":
            cur.execute("TRUNCATE ob_wide RESTART IDENTITY CASCADE")
            if n_rows <= 0:
                return []
            cols = ", ".join(WIDE_COL_NAMES)
            with cur.copy(f"COPY ob_wide ({cols}) FROM STDIN") as cp:
                for i in range(n_rows):
                    kw = make_wide_kwargs(i)
                    cp.write_row(tuple(kw[c] for c in WIDE_COL_NAMES))
            cur.execute("SELECT id FROM ob_wide ORDER BY id")
            return [int(r[0]) for r in cur.fetchall()]

        raise ValueError(f"Unknown model: {model!r}")


class OrmOpsAdapter(Protocol):
    name: str
    label: str
    driver: str

    def version(self) -> str: ...
    async def connect(self, dsn: str, schema: str) -> None: ...
    async def close(self) -> None: ...

    async def op_a_insert_single(self, model: str, seq: int) -> int: ...
    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int: ...
    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int: ...
    async def op_d_filter_large(self, model: str, level: int) -> int: ...
    async def op_e_filter_small(self, model: str, level: int) -> int: ...
    async def op_f_get_pk(self, model: str, pk: int) -> int: ...
    async def op_g_filter_dicts(self, model: str, level: int) -> int: ...
    async def op_h_filter_tuples(self, model: str, level: int) -> int: ...
    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None: ...
    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None: ...
    async def op_k_delete(self, model: str, pk: int) -> None: ...
