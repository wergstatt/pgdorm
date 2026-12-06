import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.ladder import bind_models
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql

pytestmark = pytest.mark.integration


def _dyn_table(
    name: str,
    pk_col: str,
    pk_default_src: str,
    *,
    schema: str,
) -> type[pg.Table]:
    src = (
        f"import pgdorm as pg\n"
        f"class {name}(pg.Table, schema={schema!r}):\n"
        f"    {pk_col}: pg.Col[int] = pg.pk(default={pk_default_src})\n"
        f"    label: pg.Col[str] = pg.col()\n"
    )
    ns: dict[str, object] = {}
    exec(compile(src, f"<test-{name}>", "exec"), ns)
    cls = ns[name]
    assert isinstance(cls, type)
    assert issubclass(cls, pg.Table)
    return cls


async def test_serial_bigserial_custom_increment_deleted_top_and_explicit_high_id(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE s_item (s_item_id serial PRIMARY KEY, label text NOT NULL);
            INSERT INTO s_item (label) VALUES ('a'), ('b'), ('c'), ('d'), ('e');
            DELETE FROM s_item WHERE s_item_id IN (4, 5);

            CREATE TABLE b_item (b_item_id bigserial PRIMARY KEY, label text NOT NULL);
            ALTER SEQUENCE b_item_b_item_id_seq INCREMENT BY 5;
            INSERT INTO b_item (label) VALUES ('x'), ('y');
            INSERT INTO b_item (b_item_id, label) VALUES (100, 'high');
            """
        ),
    )
    _code, app = await bind_models(pg_db, pg_db.schema)
    adoption = pgm.AdoptionMap(
        tables={
            "s_item": pgm.TableMapping(target="s_item", migrate_serial_to_identity=True),
            "b_item": pgm.TableMapping(target="b_item", migrate_serial_to_identity=True),
        }
    )
    ap = await pgm.plan_adoption(pg_db, app.tables, adoption=adoption, schema=pg_db.schema)
    sqls = [s.sql or "" for s in ap.plan.steps]
    assert any("START WITH 6" in s for s in sqls), sqls
    assert any("START WITH 101 INCREMENT BY 5" in s for s in sqls), sqls
    assert any("DROP SEQUENCE IF EXISTS" in s and "s_item_s_item_id_seq" in s for s in sqls), sqls
    assert any("DROP SEQUENCE IF EXISTS" in s and "b_item_b_item_id_seq" in s for s in sqls), sqls

    # Execute the adoption plan atomically against live PG 18.
    for step in ap.plan.steps:
        await pgm.execute_step(pg_db, step)

    # Old sequences must be gone.
    seqs = await pg_db.all(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .columns(pgm.PgClass.relname)
        .where(
            (pgm.PgNamespace.nspname == pg.lit(pg_db.schema)) & (pgm.PgClass.relkind == pg.lit("S"))
        )
        .allow_seq_scan(reason="test verification of sequence cleanup")
    )
    seq_names = {str(r[0]) for r in seqs}
    assert "s_item_s_item_id_seq" not in seq_names
    assert "b_item_b_item_id_seq" not in seq_names

    # Next inserts respect seq > max_pk (6) and max_pk > seq + INCREMENT BY 5 (101, 106).
    s_tbl = next(t for t in app.tables if t.__pg_table__ == "s_item")
    b_tbl = next(t for t in app.tables if t.__pg_table__ == "b_item")
    assert issubclass(s_tbl, pg.Table)
    assert issubclass(b_tbl, pg.Table)
    s_row = await pg_db.one(
        pg.insert(s_tbl).values(s_tbl(label="after")).returning(s_tbl.__pg_columns__["s_item_id"])
    )
    assert s_row[0] == 6
    b1 = await pg_db.one(
        pg.insert(b_tbl).values(b_tbl(label="after1")).returning(b_tbl.__pg_columns__["b_item_id"])
    )
    b2 = await pg_db.one(
        pg.insert(b_tbl).values(b_tbl(label="after2")).returning(b_tbl.__pg_columns__["b_item_id"])
    )
    assert (b1[0], b2[0]) == (101, 106)


async def test_shared_sequence_refused(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE SEQUENCE shared_pk_seq;
            CREATE TABLE alpha (
                alpha_id bigint PRIMARY KEY DEFAULT nextval('shared_pk_seq'::regclass),
                label text NOT NULL
            );
            CREATE TABLE beta (
                beta_id bigint PRIMARY KEY DEFAULT nextval('shared_pk_seq'::regclass),
                label text NOT NULL
            );
            """
        ),
    )
    alpha_cls = _dyn_table("Alpha", "alpha_id", "pg.identity()", schema=pg_db.schema)
    beta_cls = _dyn_table("Beta", "beta_id", "pg.identity()", schema=pg_db.schema)
    adoption = pgm.AdoptionMap(
        tables={
            "alpha": pgm.TableMapping(target="alpha", migrate_serial_to_identity=True),
            "beta": pgm.TableMapping(target="beta", migrate_serial_to_identity=True),
        }
    )
    with pytest.raises(pgm.AdoptionTargetError, match="shared by multiple columns"):
        await pgm.plan_adoption(
            pg_db, (alpha_cls, beta_cls), adoption=adoption, schema=pg_db.schema
        )


async def test_migrate_serial_to_server_default_and_unsafe_refusal(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE event_log (event_log_id bigserial PRIMARY KEY, label text NOT NULL);
            INSERT INTO event_log (label) VALUES ('a'), ('b'), ('c'), ('d'), ('e');
            """
        ),
    )
    tob = pg.time_ordered_bigint()
    unsafe_cls = _dyn_table(
        "EventLog", "event_log_id", "pg.server_default('1')", schema=pg_db.schema
    )
    with pytest.raises(pgm.AdoptionTargetError, match="refusing unsafe serial replacement"):
        await pgm.plan_adoption(
            pg_db,
            (unsafe_cls,),
            adoption=pgm.AdoptionMap(
                tables={
                    "event_log": pgm.TableMapping(
                        target="event_log", migrate_serial_to=pg.server_default("1")
                    )
                }
            ),
            schema=pg_db.schema,
        )

    safe_cls = _dyn_table(
        "EventLog", "event_log_id", "pg.time_ordered_bigint()", schema=pg_db.schema
    )
    ap = await pgm.plan_adoption(
        pg_db,
        (safe_cls,),
        adoption=pgm.AdoptionMap(
            tables={"event_log": pgm.TableMapping(target="event_log", migrate_serial_to=tob)}
        ),
        schema=pg_db.schema,
    )
    sqls = [s.sql or "" for s in ap.plan.steps]
    assert any("SET DEFAULT" in s for s in sqls), sqls
    assert any("DROP SEQUENCE IF EXISTS" in s for s in sqls), sqls
    for step in ap.plan.steps:
        await pgm.execute_step(pg_db, step)
    row = await pg_db.one(
        pg.insert(safe_cls)
        .values(safe_cls(label="tob"))
        .returning(safe_cls.__pg_columns__["event_log_id"])
    )
    assert isinstance(row[0], int)
    assert row[0] > 5


async def test_pk_volatility_refusal_and_client_factory_insert_many(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE FUNCTION bad_imm_id() RETURNS bigint LANGUAGE sql IMMUTABLE
            AS $$ SELECT 1::bigint $$;
            CREATE FUNCTION bad_stb_id() RETURNS bigint LANGUAGE sql STABLE
            AS $$ SELECT 2::bigint $$;
            """
        ),
    )
    imm_cls = _dyn_table(
        "ImmItem", "imm_item_id", "pg.server_default('bad_imm_id()')", schema=pg_db.schema
    )
    with pytest.raises(pg.SchemaLintError, match="IMMUTABLE"):
        await pgm.plan_migration(pg_db, (imm_cls,), schema=pg_db.schema)

    stb_cls = _dyn_table(
        "StbItem", "stb_item_id", "pg.server_default('bad_stb_id()')", schema=pg_db.schema
    )
    with pytest.raises(pg.SchemaLintError, match="STABLE"):
        await pgm.plan_migration(pg_db, (stb_cls,), schema=pg_db.schema)

    # Client-generated time_ordered_bigint in batch insert_many stays 1-RTT.
    tob_cls = _dyn_table(
        "TobBatch",
        "tob_batch_id",
        "pg.time_ordered_bigint(client_generated=True)",
        schema=pg_db.schema,
    )
    await pgm.sync_schema(pg_db, (tob_cls,), title="init_tob", schema=pg_db.schema)
    async with pg_db.trace() as tr:
        rows = await pg_db.all(
            pg.insert_many(
                tob_cls, [{"label": "r1"}, {"label": "r2"}, {"label": "r3"}], by_name=True
            ).returning(tob_cls.__pg_columns__["tob_batch_id"])
        )
    assert tr.rtts == 1
    ids = [r[0] for r in rows]
    assert len(set(ids)) == 3
    assert all(isinstance(i, int) and i > 0 for i in ids)
