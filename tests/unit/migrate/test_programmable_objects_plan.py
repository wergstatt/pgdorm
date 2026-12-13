from pathlib import Path

import pytest
from examples.schema.desk import (
    Booking,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    Rate,
    immutable_unaccent,
    nightly_price,
)
from examples.schema.security import SecurityAlert, SecurityShift

import pgdorm as pg
import pgdorm.migrate as pgm


@pytest.mark.unit
def test_migration_app_plans_programmable_objects_in_order(tmp_path: Path) -> None:
    sql_file = tmp_path / "legacy.sql"
    sql_file.write_text(
        "CREATE OR REPLACE FUNCTION public.ping() RETURNS INT LANGUAGE SQL AS $$ SELECT 1 $$;"
    )
    legacy = pgm.legacy_routines(sql_file)

    assert Guest.__triggers__() == ()
    reg = pg.Registry(
        SecurityAlert,
        Guest,
        Rate,
        Booking,
        SecurityShift,
        views=(DormitoryHeadcount, DormitoryRevenue),
        routines=(immutable_unaccent, nightly_price, legacy),
    )
    app = pgm.MigrationApp(reg, schemas=("desk", "security", "public"))
    assert app.schemas == ("desk", "security", "public")

    desired = pgm.snapshot_from_tables(reg, schema="desk")
    empty = pgm.SchemaSnapshot(schema="desk", schemas=("desk", "security", "public"), tables={})
    ops = pgm.diff_snapshots(empty, desired)
    plan = pgm.compile_plan(ops, schema="desk", title="init_objects")
    assert not plan.has_destructive
    kinds = [op.op_kind for op in ops]
    table_idx = max(i for i, k in enumerate(kinds) if k == "create_table")
    idx_fn_idx = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateOrReplaceFunction) and op.name == "immutable_unaccent"
    )
    post_fn_idx = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateOrReplaceFunction) and op.name == "nightly_price"
    )
    view_idx = next(
        i
        for i, k in enumerate(kinds)
        if k in ("create_or_replace_view", "create_materialized_view")
    )
    tr_idx = next(i for i, k in enumerate(kinds) if k == "create_or_replace_trigger")
    assert idx_fn_idx < table_idx < post_fn_idx < view_idx < tr_idx
    assert any(isinstance(op, pgm.CreateOrReplaceFunction) and op.name == "ping" for op in ops)


@pytest.mark.unit
def test_migration_app_skips_canonical_matches_and_flags_rebuild_hazards() -> None:
    reg = pg.Registry(
        Booking,
        views=(DormitoryHeadcount, DormitoryRevenue),
        routines=(immutable_unaccent,),
    )
    app = pgm.MigrationApp(reg)
    assert app.schemas == ("desk",)

    desired = pgm.snapshot_from_tables(reg, schema="desk")
    # Identical canonical definitions -> zero ops
    canonical = pgm.SchemaSnapshot(
        schema="desk",
        schemas=("desk",),
        tables=desired.tables,
        extensions=desired.extensions,
        functions=tuple(
            pgm.FunctionSnapshot(
                schema=f.schema,
                name=f.name,
                identity_args=f.identity_args,
                definition=(
                    f"CREATE OR REPLACE FUNCTION {f.schema}.{f.name}({f.identity_args}) "
                    "RETURNS void LANGUAGE sql AS $$ SELECT 1 $$"
                ),
            )
            for f in desired.functions
        ),
        views=tuple(
            pgm.ViewSnapshot(
                schema=v.schema,
                name=v.name,
                definition=f"SELECT '{v.name}'",
                materialized=v.materialized,
            )
            for v in desired.views
        ),
        triggers=tuple(
            pgm.TriggerSnapshot(
                schema=t.schema,
                table=t.table,
                name=t.name,
                definition=f"CREATE TRIGGER {t.name}",
            )
            for t in desired.triggers
        ),
    )
    ops_noop = pgm.diff_snapshots(canonical, desired, canonical_desired=canonical)
    assert ops_noop == ()

    # Changed function and matview -> CreateOrReplaceFunction + DropMaterializedView + Create
    stale_live = pgm.SchemaSnapshot(
        schema="desk",
        schemas=("desk",),
        tables=desired.tables,
        extensions=desired.extensions,
        functions=tuple(
            pgm.FunctionSnapshot(
                schema=f.schema,
                name=f.name,
                identity_args=f.identity_args,
                definition="SELECT old_def;",
            )
            for f in desired.functions
        ),
        views=tuple(
            pgm.ViewSnapshot(
                schema=v.schema,
                name=v.name,
                definition="SELECT old_mat;" if v.materialized else f"SELECT '{v.name}'",
                materialized=v.materialized,
            )
            for v in desired.views
        ),
        triggers=canonical.triggers,
    )
    ops_chg = pgm.diff_snapshots(stale_live, desired, canonical_desired=canonical)
    plan_chg = pgm.compile_plan(ops_chg, schema="desk", title="rebuild_objects")
    assert any(isinstance(op, pgm.CreateOrReplaceFunction) for op in ops_chg)
    assert any(isinstance(op, pgm.DropMaterializedView) for op in ops_chg)
    assert any(isinstance(op, pgm.CreateMaterializedView) for op in ops_chg)
    assert any("DROP MATERIALIZED VIEW" in (s.sql or "") for s in plan_chg.steps)
