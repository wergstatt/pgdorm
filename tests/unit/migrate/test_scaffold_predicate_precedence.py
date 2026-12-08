import pytest

import pgdorm.migrate as pgm


@pytest.mark.xfail(
    strict=True,
    reason=(
        "translate_pg_predicate splits on AND before OR, inverting SQL boolean precedence "
        "from a = 1 OR (b = 2 AND c = 3) into ((a == 1) | (b == 2)) & (c == 3)"
    ),
)
def test_scaffold_models_preserves_sql_and_or_precedence_in_check_predicates() -> None:
    tbl = pgm.TableSnapshot(
        name="item",
        schema="public",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="a", pg_type="integer"),
            pgm.ColumnSnapshot(name="b", pg_type="integer"),
            pgm.ColumnSnapshot(name="c", pg_type="integer"),
        ),
        checks=(pgm.CheckSnapshot(name="ck_logic", expr_sql="a = 1 OR b = 2 AND c = 3"),),
    )
    snap = pgm.SchemaSnapshot(schema="public", tables={"item": tbl})

    result = pgm.scaffold_models(snap)
    assert "pg.Check((cls.a == 1) | ((cls.b == 2) & (cls.c == 3)))" in result.code
