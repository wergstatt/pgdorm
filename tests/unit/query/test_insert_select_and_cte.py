import pytest

import pgdorm as pg
from pgdorm.query import compile_statement, hydration_target


class SourceItem(pg.Table):
    source_item_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col(unique=True)
    name: pg.Col[str] = pg.col()
    qty: pg.Col[int] = pg.col()
    price: pg.Col[int] = pg.col()
    flag: pg.Col[bool] = pg.col()
    note: pg.Col[str] = pg.col()
    tag: pg.Col[str] = pg.col()
    group_key: pg.Col[str] = pg.col()


class TargetItem(pg.Table):
    target_item_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col(unique=True)
    name: pg.Col[str] = pg.col()
    qty: pg.Col[int] = pg.col()
    upper_code: pg.Col[str] = pg.generated()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.upper_code, pg.func("upper", cls.code, returns=str)),)


class IdentityOnly(pg.Table):
    identity_only_id: pg.Col[int] = pg.pk(default=pg.identity())


def test_insert_from_select_variants_and_validations() -> None:
    src = (
        pg.select(SourceItem)
        .columns(SourceItem.code, SourceItem.name, SourceItem.qty)
        .where(SourceItem.qty > 0)
    )

    # Default columns skip identity and generated columns
    q_def = pg.compile(pg.insert(TargetItem).from_select(src))
    assert q_def.sql.startswith(
        'INSERT INTO "target_item" ("code", "name", "qty")\n'
        'SELECT "code", "name", "qty"\nFROM "source_item"\nWHERE "qty" > $1'
    )

    # Explicit columns + ON CONFLICT DO UPDATE (by_name & explicit where) + RETURNING + tag
    stmt_upsert = (
        pg.insert(TargetItem)
        .from_select(src, columns=[TargetItem.code, TargetItem.name, TargetItem.qty])
        .on_conflict_do_update(
            TargetItem.code,
            by_name=True,
            where=TargetItem.qty < 100,
        )
        .returning(TargetItem)
        .tag("target.sync")
    )
    q_up = pg.compile(stmt_upsert)
    assert 'ON CONFLICT ("code") DO UPDATE SET' in q_up.sql
    assert 'WHERE "target_item"."qty" < $2' in q_up.sql
    assert 'RETURNING "target_item_id", "code", "name", "qty", "upper_code"' in q_up.sql
    assert q_up.sql.endswith("\n/* op:target.sync */")
    assert hydration_target(stmt_upsert) is TargetItem

    # SetOp and WithQuery sources
    set_src = pg.union_all(src, src)
    q_set = pg.compile(pg.insert(TargetItem).from_select(set_src).on_conflict_do_nothing())
    assert "UNION ALL" in q_set.sql
    assert "ON CONFLICT DO NOTHING" in q_set.sql

    c = pg.cte("pending", src)
    with_src = pg.with_(c, query=pg.select(c).columns(c.col("code"), c.col("name"), c.col("qty")))
    q_with = pg.compile(
        pg.insert(TargetItem).from_select(with_src).returning(TargetItem.target_item_id)
    )
    assert 'INSERT INTO "target_item" ("code", "name", "qty")\nWITH "pending" AS' in q_with.sql
    assert 'RETURNING "target_item_id"' in q_with.sql

    # Validation errors
    with pytest.raises(pg.QueryBuildError, match="Cannot combine"):
        pg.insert(TargetItem).values(TargetItem(code="a", name="b", qty=1)).from_select(src)
    with pytest.raises(pg.QueryBuildError, match="at least one column"):
        pg.insert(TargetItem).from_select(src, columns=[])
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.insert(TargetItem).from_select(src, columns=[SourceItem.code])
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.insert(TargetItem).from_select(src, columns=[TargetItem.upper_code])
    with pytest.raises(pg.QueryBuildError, match="Duplicate target column"):
        pg.insert(TargetItem).from_select(src, columns=[TargetItem.code, TargetItem.code])
    with pytest.raises(pg.QueryBuildError, match="no writable columns"):
        pg.insert(IdentityOnly).from_select(pg.select(SourceItem).columns(SourceItem.qty))


def test_multi_column_join_cte_and_validation() -> None:
    counts = pg.cte(
        "counts",
        pg.select(SourceItem)
        .columns(SourceItem.code, SourceItem.group_key, pg.count().alias("n"))
        .group_by(SourceItem.code, SourceItem.group_key),
    )

    # Tuple pair form
    q_tuple = pg.compile(
        pg.with_(
            counts,
            query=pg.select(SourceItem).join_cte(
                counts,
                (SourceItem.code, SourceItem.group_key),
                (counts.col("code"), "group_key"),
            ),
        )
    )
    assert (
        'INNER JOIN "counts" ON "source_item"."code" = "counts"."code" '
        'AND "source_item"."group_key" = "counts"."group_key"'
    ) in q_tuple.sql

    # Explicit on=[...] form with LEFT JOIN
    q_on = pg.compile(
        pg.with_(
            counts,
            query=pg.select(SourceItem).join_cte(
                counts,
                on=[(SourceItem.code, counts.col("code")), (SourceItem.group_key, "group_key")],
                kind=pg.enums.JoinKind.LEFT,
            ),
        )
    )
    assert (
        'LEFT JOIN "counts" ON "source_item"."code" = "counts"."code" '
        'AND "source_item"."group_key" = "counts"."group_key"'
    ) in q_on.sql

    # Error cases
    q_src = pg.select(SourceItem)
    with pytest.raises(pg.QueryBuildError, match="not both"):
        q_src.join_cte(counts, SourceItem.code, "code", on=[(SourceItem.code, "code")])  # type: ignore[call-overload]  # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="at least one column pair"):
        pg.select(SourceItem).join_cte(counts, on=[])
    with pytest.raises(pg.QueryBuildError, match="requires"):
        pg.select(SourceItem).join_cte(counts)  # type: ignore[call-overload]  # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="non-empty and equal"):
        pg.select(SourceItem).join_cte(
            counts, (SourceItem.code,), (counts.col("code"), "group_key")
        )
    with pytest.raises(TypeError, match="Unsupported right join column"):
        pg.select(SourceItem).join_cte(counts, SourceItem.code, "")


def test_eight_column_select_and_server_json_wrapping() -> None:
    q8 = pg.select(SourceItem).columns(
        SourceItem.source_item_id,
        SourceItem.code,
        SourceItem.name,
        SourceItem.qty,
        SourceItem.price,
        SourceItem.flag,
        SourceItem.note,
        SourceItem.tag,
    )
    compiled = compile_statement(q8.tag("items.list"))
    wrapped_arr = compiled.wrap_server_json(False)
    assert wrapped_arr.sql.startswith(
        "SELECT COALESCE(json_agg(row_to_json(\"_pgdorm_j\")), '[]'::json)\nFROM ("
    )
    assert wrapped_arr.sql.endswith("\n/* op:items.list */")

    wrapped_one = compiled.wrap_server_json(True)
    assert wrapped_one.sql.startswith('SELECT row_to_json("_pgdorm_j")\nFROM (')

    # DML without RETURNING fails wrap_server_json
    del_q = compile_statement(pg.delete(SourceItem).where(SourceItem.qty == 0))
    with pytest.raises(ValueError, match="returning"):
        del_q.wrap_server_json(False)
