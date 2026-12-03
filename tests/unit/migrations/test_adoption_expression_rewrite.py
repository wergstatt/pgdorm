import pytest

import pgdorm.migrate as pgm


def _make_check_table(
    expr_sql: str, *, name: str = "orders", cols: tuple[str, ...] = ("legacy_col",)
) -> pgm.SchemaSnapshot:
    columns = tuple(pgm.ColumnSnapshot(name=c, pg_type="text", nullable=False) for c in cols)
    tbl = pgm.TableSnapshot(
        name=name,
        columns=columns,
        checks=(pgm.CheckSnapshot(name="chk_expr", expr_sql=expr_sql),),
    )
    return pgm.SchemaSnapshot(schema="public", tables={name: tbl})


def _rewrite_via_rename(
    expr_sql: str,
    old_col: str,
    new_col: str,
    *,
    table: str = "orders",
    extra_cols: tuple[str, ...] = (),
) -> str:
    snap = _make_check_table(expr_sql, name=table, cols=(old_col, *extra_cols))
    after = pgm.apply_ops(
        snap, (pgm.RenameColumn(table=table, old_name=old_col, new_name=new_col),)
    )
    return after.tables[table].checks[0].expr_sql


@pytest.mark.unit
def test_rewrite_basic_unqualified_and_quoted_identifiers() -> None:
    assert (
        _rewrite_via_rename("amount   >   0", "other", "other_new", extra_cols=("amount",))
        == "amount   >   0"
    )
    assert (
        _rewrite_via_rename("priceCents * qty", "pricecents", "price_cents", extra_cols=("qty",))
        == "price_cents * qty"
    )
    assert (
        _rewrite_via_rename(
            '"priceCents" > 0 AND "qty" >= 1', "priceCents", "price_cents", extra_cols=("qty",)
        )
        == 'price_cents > 0 AND "qty" >= 1'
    )
    assert _rewrite_via_rename("old_col > 0", "old_col", "MixedCase") == '"MixedCase" > 0'


@pytest.mark.unit
def test_rewrite_preserves_strings_comments_casts_and_functions() -> None:
    expr = (
        "legacy_col IS NOT NULL "
        "AND legacy_col <> 'legacy_col''s value' "
        "AND legacy_col <> E'legacy_col\\'escaped' "
        "AND legacy_col <> $tag$legacy_col$tag$ "
        "AND legacy_col <> $$legacy_col$$ "
        "-- legacy_col in line comment\n"
        "/* legacy_col /* nested legacy_col */ */ "
        "AND lower(legacy_col::text) <> ''"
    )
    rewritten = _rewrite_via_rename(expr, "legacy_col", "status_code")
    assert "status_code IS NOT NULL" in rewritten
    assert "'legacy_col''s value'" in rewritten
    assert "E'legacy_col\\'escaped'" in rewritten
    assert "$tag$legacy_col$tag$" in rewritten
    assert "$$legacy_col$$" in rewritten
    assert "-- legacy_col in line comment\n" in rewritten
    assert "/* legacy_col /* nested legacy_col */ */" in rewritten
    assert "lower(status_code::text)" in rewritten
    # Function name and cast type matching a renamed column must NOT be rewritten.
    assert (
        _rewrite_via_rename("lower(x::lower)", "lower", "renamed_lower", extra_cols=("x",))
        == "lower(x::lower)"
    )


@pytest.mark.unit
def test_rewrite_handles_unterminated_literals_and_dollar_sign() -> None:
    assert _rewrite_via_rename("a = 'unterminated", "a", "b") == "b = 'unterminated"
    assert _rewrite_via_rename('a = "unterminated', "a", "b") == 'b = "unterminated'
    assert _rewrite_via_rename("a = $tag$unterminated", "a", "b") == "b = $tag$unterminated"
    assert _rewrite_via_rename("a = $1", "a", "b") == "b = $1"
    assert _rewrite_via_rename("a > 0 -- eof comment", "a", "b") == "b > 0 -- eof comment"
    assert _rewrite_via_rename('"a""b" > 0', 'a"b', "c") == "c > 0"
    assert _rewrite_via_rename("orders.", "orders", "booking") == "orders."


@pytest.mark.unit
def test_rename_column_and_table_replay_rewrite_expressions() -> None:
    tbl = pgm.TableSnapshot(
        name="legacy_orders",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
            pgm.ColumnSnapshot(name="price_cents", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(name="qty", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(
                name="total_cents",
                pg_type="integer",
                nullable=False,
                generated_expr="(legacy_orders.price_cents * qty)",
                generated_stored=True,
            ),
        ),
        primary_key_columns=("id",),
        checks=(
            pgm.CheckSnapshot(
                name="chk_pos",
                expr_sql="price_cents > 0 AND id > 0 AND other.price_cents > 0",
            ),
        ),
        indexes=(
            pgm.IndexSnapshot(
                name="idx_active",
                columns=("price_cents",),
                where_sql="price_cents > 0 AND legacy_orders.qty > 0",
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="public", tables={"legacy_orders": tbl})
    after = pgm.apply_ops(
        snap,
        (
            pgm.RenameTable(old_name="legacy_orders", new_name="booking"),
            pgm.RenameColumn(table="booking", old_name="id", new_name="booking_id"),
            pgm.RenameColumn(table="booking", old_name="price_cents", new_name="unit_cents"),
        ),
    )
    bt = after.tables["booking"]
    assert bt.column_map()["total_cents"].generated_expr == "(booking.unit_cents * qty)"
    assert bt.checks[0].expr_sql == "unit_cents > 0 AND booking_id > 0 AND other.price_cents > 0"
    assert bt.indexes[0].where_sql == "unit_cents > 0 AND booking.qty > 0"


@pytest.mark.unit
def test_scaffold_and_build_adoption_ops_rewrite_expressions() -> None:
    tbl = pgm.TableSnapshot(
        name="legacy_items",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
            pgm.ColumnSnapshot(name="priceCents", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(name="qty", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(
                name="total",
                pg_type="integer",
                nullable=False,
                generated_expr='("priceCents" * qty)',
                generated_stored=True,
            ),
        ),
        primary_key_columns=("id",),
        checks=(pgm.CheckSnapshot(name="chk_price", expr_sql='"priceCents" > 0'),),
        indexes=(
            pgm.IndexSnapshot(
                name="idx_nonzero",
                columns=("priceCents",),
                where_sql='"priceCents" > 0',
            ),
        ),
    )
    live = pgm.SchemaSnapshot(schema="public", tables={"legacy_items": tbl})
    adoption = pgm.AdoptionMap(
        tables={
            "legacy_items": pgm.TableMapping(
                target="legacy_item",
                columns={"id": "legacy_item_id", "priceCents": "price_cents"},
            )
        }
    )
    scaf = pgm.scaffold_models(live, adoption=adoption)
    assert "total: pg.Col[pg.Int4] = pg.generated(mode=pg.enums.GeneratedMode.STORED)" in scaf.code
    assert "pg.Generated(cls.total, cls.price_cents * cls.qty)" in scaf.code
    assert "pg.Check(cls.price_cents > 0)" in scaf.code
    assert "where=cls.price_cents > 0" in scaf.code

    desired_tbl = pgm.TableSnapshot(
        name="legacy_item",
        columns=(
            pgm.ColumnSnapshot(
                name="legacy_item_id", pg_type="bigint", nullable=False, primary_key=True
            ),
            pgm.ColumnSnapshot(name="price_cents", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(name="qty", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(
                name="total",
                pg_type="integer",
                nullable=False,
                generated_expr="(price_cents * qty)",
                generated_stored=True,
            ),
        ),
        primary_key_columns=("legacy_item_id",),
        checks=(pgm.CheckSnapshot(name="chk_price", expr_sql="price_cents > 0"),),
        indexes=(
            pgm.IndexSnapshot(
                name="idx_nonzero",
                columns=("price_cents",),
                where_sql="price_cents > 0",
            ),
        ),
    )
    desired = pgm.SchemaSnapshot(schema="public", tables={"legacy_item": desired_tbl})
    ops = pgm.build_adoption_ops(live, desired, adoption)
    assert [type(op).__name__ for op in ops] == ["RenameTable", "RenameColumn", "RenameColumn"]
