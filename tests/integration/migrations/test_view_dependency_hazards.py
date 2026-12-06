import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql


@pytest.mark.integration
async def test_view_and_matview_dependencies_block_drop_and_retype_preflight(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Introspection captures view/matview deps and blocks column drop/retype and table drop."""
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            """
            CREATE TABLE invoice (
                invoice_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                amount integer NOT NULL,
                memo text
            );
            CREATE VIEW active_invoices_v AS
                SELECT invoice_id, amount FROM invoice WHERE amount > 0;
            CREATE MATERIALIZED VIEW invoice_totals_mv AS
                SELECT sum(amount) AS total_amount FROM invoice;
            """
        ),
    )

    live = await pgm.introspect_schema(pg_db, pg_db.schema)
    dep_triples = {
        (d.view_name, d.is_materialized, d.table_name, d.column_name)
        for d in live.view_dependencies
    }
    assert ("active_invoices_v", False, "invoice", "amount") in dep_triples
    assert ("invoice_totals_mv", True, "invoice", "amount") in dep_triples

    # 1. Dropping a column referenced by view & matview emits a blocking view_dependency hazard.
    class Invoice(pg.Table, schema="public"):
        invoice_id: pg.Col[int] = pg.pk()
        memo: pg.Col[str | None] = pg.col(default=None)

    drop_plan = await pgm.plan_migration(pg_db, (Invoice,), schema=pg_db.schema)
    drop_vh = [h for h in drop_plan.hazards if h.code == "view_dependency"]
    assert len(drop_vh) == 1
    assert "view 'active_invoices_v'" in drop_vh[0].message
    assert "materialized view 'invoice_totals_mv'" in drop_vh[0].message

    # 2. Retyping a dependent column also emits a blocking view_dependency hazard.
    class _Retype:
        class Invoice(pg.Table, schema="public"):
            invoice_id: pg.Col[int] = pg.pk()
            amount: pg.Col[pg.BigInt] = pg.col()
            memo: pg.Col[str | None] = pg.col(default=None)

    retype_plan = await pgm.plan_migration(pg_db, (_Retype.Invoice,), schema=pg_db.schema)
    retype_vh = [h for h in retype_plan.hazards if h.code == "view_dependency"]
    assert len(retype_vh) == 1
    assert "Retyping" in retype_vh[0].message

    # 3. Dropping an unrelated column (`memo`) is NOT blocked by view_dependency.
    class _DropMemo:
        class Invoice(pg.Table, schema="public"):
            invoice_id: pg.Col[int] = pg.pk()
            amount: pg.Col[pg.Int4] = pg.col()

    memo_plan = await pgm.plan_migration(pg_db, (_DropMemo.Invoice,), schema=pg_db.schema)
    assert not any(h.code == "view_dependency" for h in memo_plan.hazards)

    # 4. Dropping the table itself is blocked by both views.
    drop_tbl_plan = await pgm.plan_migration(pg_db, (), schema=pg_db.schema)
    tbl_vh = [h for h in drop_tbl_plan.hazards if h.code == "view_dependency"]
    assert len(tbl_vh) == 1
    assert "view 'active_invoices_v'" in tbl_vh[0].message
    assert "materialized view 'invoice_totals_mv'" in tbl_vh[0].message
