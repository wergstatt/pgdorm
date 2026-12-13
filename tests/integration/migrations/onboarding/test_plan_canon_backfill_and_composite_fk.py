import ast

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql

pytestmark = pytest.mark.integration


def _exec_scaffold(code: str) -> tuple[pgm.MigrationApp, pgm.AdoptionMap]:
    ast.parse(code)
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    app = ns["APP"]
    adoption = ns["ADOPTION_MAP"]
    assert isinstance(app, pgm.MigrationApp)
    assert isinstance(adoption, pgm.AdoptionMap)
    pg.Registry(*app.tables).freeze()
    return app, adoption


async def _apply_adoption(pg_db: TestDB, app: pgm.MigrationApp, plan: pgm.AdoptionPlan) -> None:
    mig = pgm.Migration(
        version=plan.plan.version,
        title=plan.plan.title,
        ops=plan.plan.ops,
    )
    applied = await pgm.upgrade_schema(
        pg_db,
        (mig,),
        schema=pg_db.schema,
        tables=app.tables,
        allow_breaking=True,
        allow_destructive=True,
        policy=pgm.MigrationPolicy(online=True),
    )
    assert len(applied) == 1


async def test_partial_and_expr_index_canon_reaches_zero_pending_ops(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """1-RTT scratch-index canonicalization + timestamp(6) equality yield 0 pending ops."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE accounts (
                id BIGSERIAL PRIMARY KEY,
                email VARCHAR(255) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'active',
                created_at TIMESTAMP(6) WITH TIME ZONE NOT NULL DEFAULT now(),
                updated_at TIMESTAMP(6) WITHOUT TIME ZONE NOT NULL DEFAULT now(),
                cutoff_at TIME(6) WITHOUT TIME ZONE
            );
            CREATE INDEX ix_accounts_active ON accounts (email)
                WHERE status = 'active';
            CREATE INDEX ix_accounts_lower_email ON accounts (lower(email));
            """
        ),
    )

    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema)
    app, adoption = _exec_scaffold(scaf.code)

    plan = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
    )
    await _apply_adoption(pg_db, app, plan)

    follow_up = await pgm.plan_migration(
        pg_db, app.tables, title="check convergence", schema=pg_db.schema
    )
    assert follow_up.ops == ()


async def test_assimilate_enums_backfills_rows_losslessly(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """`--assimilate-enums` backfills existing rows from legacy PG enum into TypeTable FK."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TYPE user_role AS ENUM ('admin', 'member', 'viewer');
            CREATE TABLE members (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL,
                role user_role NOT NULL
            );
            INSERT INTO members (email, role) VALUES
                ('a@example.com', 'admin'),
                ('b@example.com', 'viewer');
            """
        ),
    )

    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema, assimilate_enums=True)
    app, adoption = _exec_scaffold(scaf.code)

    plan = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
    )
    assert any(op.op_kind == "backfill_enum_fk" for op in plan.plan.ops)
    await _apply_adoption(pg_db, app, plan)

    # Verify rows survived and match their TypeTable codes via typed ORM queries.
    member_tbl = next(t for t in app.tables if t.__pg_table__ == "member")
    role_tt = next(t for t in app.tables if t.__pg_table__ == "user_role_type")
    rows = await pg_db.all(
        pg.select(member_tbl)
        .join(role_tt)
        .columns(member_tbl.__pg_columns__["email"], role_tt.__pg_columns__["code"])
        .order_by(member_tbl.__pg_columns__["email"].asc())
    )
    assert [(str(r[0]), str(r[1])) for r in rows] == [
        ("a@example.com", "admin"),
        ("b@example.com", "viewer"),
    ]


async def test_composite_fk_reversed_order_demoted_pk_applies_cleanly(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Demoted composite PK with reversed-order child FK executes AddUnique before AddForeignKey."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE builds (
                id BIGINT NOT NULL,
                partition_id BIGINT NOT NULL,
                PRIMARY KEY (id, partition_id)
            );
            CREATE TABLE build_logs (
                id BIGSERIAL PRIMARY KEY,
                partition_id BIGINT NOT NULL,
                build_id BIGINT NOT NULL,
                FOREIGN KEY (partition_id, build_id) REFERENCES builds (partition_id, id)
            );
            INSERT INTO builds (id, partition_id) VALUES (10, 1);
            INSERT INTO build_logs (partition_id, build_id) VALUES (1, 10);
            """
        ),
    )

    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema)
    app, adoption = _exec_scaffold(scaf.code)

    plan = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
    )
    await _apply_adoption(pg_db, app, plan)

    follow_up = await pgm.plan_migration(
        pg_db, app.tables, title="check composite fk", schema=pg_db.schema
    )
    assert follow_up.ops == ()
