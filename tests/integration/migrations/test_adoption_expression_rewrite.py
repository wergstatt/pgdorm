import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql


@pytest.mark.integration
async def test_adoption_rewrites_check_partial_index_and_generated_expressions(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Assimilating renamed columns rewrites CHECK, partial index, and GENERATED expressions."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE legacy_invoices (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                price_cents integer NOT NULL,
                qty integer NOT NULL,
                legacy_status text NOT NULL,
                total_cents integer GENERATED ALWAYS AS (price_cents * qty) STORED,
                CONSTRAINT chk_positive_price CHECK (price_cents > 0 AND legacy_status <> '')
            );
            CREATE INDEX idx_active_status
                ON legacy_invoices (legacy_status)
                WHERE legacy_status IS NOT NULL;
            """
        ),
    )

    live = await pgm.introspect_schema(pg_db, pg_db.schema)
    adoption = pgm.AdoptionMap(
        tables={
            "legacy_invoices": pgm.TableMapping(
                target="legacy_invoice",
                columns={
                    "id": "legacy_invoice_id",
                    "price_cents": "unit_cents",
                    "legacy_status": "status_code",
                },
            )
        }
    )

    scaf = pgm.scaffold_models(live, adoption=adoption)
    class_code = scaf.code.split("ADOPTION_MAP")[0]
    assert "cls.unit_cents * cls.qty" in class_code
    assert "cls.unit_cents > 0" in class_code
    assert "status_code" in class_code
    assert "legacy_status" not in class_code

    ns: dict[str, object] = {}
    exec(compile(scaf.code, "<adopt-expr-rewrite>", "exec"), ns)
    app = ns["APP"]
    assert isinstance(app, pgm.MigrationApp)
    pg.Registry(*app.tables).freeze()

    adopt_plan = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
    )
    mig = pgm.Migration(
        version=adopt_plan.plan.version, title=adopt_plan.plan.title, ops=adopt_plan.plan.ops
    )
    await pgm.upgrade_schema(
        pg_db,
        (mig,),
        schema=pg_db.schema,
        tables=app.tables,
        allow_breaking=True,
    )

    follow_up = await pgm.plan_migration(pg_db, app.tables, schema=pg_db.schema)
    assert follow_up.ops == (), f"Expected 0 follow-up ops after adoption, got: {follow_up.ops}"
