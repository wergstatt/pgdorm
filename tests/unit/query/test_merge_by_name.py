from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm import Col


class Item(pg.Table):
    item_id: Col[int] = pg.pk(default=pg.identity())
    sku: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()
    country: Col[Annotated[str, pg.MaxLen(length=2)] | None] = pg.col(default=None)
    qty: Col[int] = pg.col(default=0)
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    tags: Col[list[str]] = pg.col(default_factory=list)
    full_label: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_label, cls.sku.concat(": ").concat(cls.name)),)


class StageItem(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    country: Col[str | None] = pg.col(default=None)
    qty: Col[pg.Int4] = pg.col(default=0)
    price: Col[float] = pg.col()
    tags: Col[list[Annotated[str, pg.MaxLen(length=16)]]] = pg.col(default_factory=list)


def test_by_name_matches_explicit_sql_and_shape_hash() -> None:
    explicit = pg.compile(
        pg.merge(Item)
        .using(StageItem)
        .on(Item.sku)
        .when_matched_update(
            name=StageItem.name,
            country=StageItem.country,
            qty=StageItem.qty,
            price=StageItem.price,
            tags=StageItem.tags,
        )
        .when_not_matched_insert(
            sku=StageItem.sku,
            name=StageItem.name,
            country=StageItem.country,
            qty=StageItem.qty,
            price=StageItem.price,
            tags=StageItem.tags,
        )
    )
    by_name = pg.compile(
        pg.merge(Item)
        .using(StageItem)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    )
    assert by_name.sql == explicit.sql
    assert by_name.shape_hash == explicit.shape_hash


def test_by_name_exclude_overrides_and_asymmetric_on() -> None:
    class RenamedStage(pg.Table, temp=True):
        ext_sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        cost: Col[Decimal] = pg.col()
        scratch: Col[str] = pg.col()

    stmt = (
        pg.merge(Item)
        .using(RenamedStage)
        .on((Item.sku, RenamedStage.ext_sku))
        .when_matched_update(
            Item.price.to(RenamedStage.cost),
            by_name=True,
            exclude=(RenamedStage.scratch,),
        )
        .when_not_matched_insert(
            by_name=True,
            exclude=["scratch"],
            sku=RenamedStage.ext_sku,
            price=RenamedStage.cost,
        )
    )
    sql = pg.compile(stmt).sql
    assert '"name" = s."name"' in sql
    assert '"price" = s."cost"' in sql
    assert 'INSERT ("name", "sku", "price")' in sql
    assert 'VALUES (s."name", s."ext_sku", s."cost")' in sql
    assert "scratch" not in sql

    # Same-name column explicitly overridden by another source column
    class AltPriceStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        price: Col[Decimal] = pg.col()
        alt_price: Col[Decimal] = pg.col()

    overridden = pg.compile(
        pg.merge(Item)
        .using(AltPriceStage)
        .on(Item.sku)
        .when_matched_update(by_name=True, price=AltPriceStage.alt_price)
        .when_not_matched_insert(by_name=True, price=AltPriceStage.alt_price)
    )
    assert '"price" = s."alt_price"' in overridden.sql


def test_by_name_insert_before_on_and_smart_update_auto_skip() -> None:
    class FullStage(pg.Table, temp=True):
        item_id: Col[int] = pg.col()
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        price: Col[Decimal] = pg.col()
        created_at: Col[pg.Timestamp] = pg.col()

    # Insert by_name=True works before .on(...)
    ins_first = (
        pg.merge(Item)
        .using(FullStage)
        .when_not_matched_insert(by_name=True)
        .on(Item.sku)
        .when_matched_update(by_name=True)
    )
    sql = pg.compile(ins_first).sql
    # Update skips item_id (PK+identity), sku (_on), and created_at (server_managed)
    upd_part = sql.split("WHEN MATCHED THEN")[1]
    assert '"item_id"' not in upd_part
    assert '"sku"' not in upd_part
    assert '"created_at"' not in upd_part
    assert '"name" = s."name"' in upd_part
    assert '"price" = s."price"' in upd_part


def test_by_name_self_merge_and_unnest_rows() -> None:
    # Self-merge skips generated, identity, and server_managed automatically
    self_sql = pg.compile(
        pg.merge(Item)
        .using(Item)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert '"item_id"' not in self_sql
    assert '"full_label"' not in self_sql
    assert '"created_at"' not in self_sql
    assert 'INSERT ("sku", "name", "country", "qty", "price", "tags")' in self_sql

    # using_rows omits unset identity/server_managed columns matching UNNEST
    rows = [Item(sku="A1", name="Alpha", price=Decimal("9.99"))]
    unnest_sql = pg.compile(
        pg.merge(Item)
        .using_rows(rows)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert '"item_id"' not in unnest_sql
    assert '"created_at"' not in unnest_sql
    assert '"full_label"' not in unnest_sql
    assert '"sku"' in unnest_sql
    assert '"price"' in unnest_sql


def test_by_name_select_sources_all_projections() -> None:
    # 1. AllTableCols on TableSource
    q_all = pg.select(StageItem).where(StageItem.qty > 0)
    sql_all = pg.compile(
        pg.merge(Item)
        .using(q_all)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert 'INSERT ("sku", "name", "country", "qty", "price", "tags")' in sql_all

    # 2. SelectedCols
    q_cols = pg.select(StageItem).columns(StageItem.sku, StageItem.name, StageItem.price)
    sql_cols = pg.compile(
        pg.merge(Item)
        .using(q_cols)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert 'INSERT ("sku", "name", "price")' in sql_cols

    # 3. SelectedExprs (mix of ColBase, typed aliased Expr, untyped func alias)
    q_exprs = pg.select(StageItem).columns(
        StageItem.sku,
        pg.func("upper", StageItem.name).alias("name"),
        (StageItem.price * 2.0).alias("price"),
    )
    sql_exprs = pg.compile(
        pg.merge(Item)
        .using(q_exprs)
        .on(Item.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert 'INSERT ("sku", "name", "price")' in sql_exprs

    # 4. CTE/scalar Select without .columns(...) fails
    cte = pg.cte("stage_cte", pg.select(StageItem))
    with pytest.raises(pg.QueryBuildError, match=r"needs \.columns"):
        pg.merge(Item).using(pg.select(cte)).on(Item.sku).when_not_matched_insert(by_name=True)

    # 5. Unaliased expression in Select.columns(...) fails
    q_unaliased = pg.select(StageItem).columns(StageItem.sku, StageItem.price * 2.0)
    with pytest.raises(pg.QueryBuildError, match=r"requires \.alias"):
        pg.merge(Item).using(q_unaliased).on(Item.sku).when_not_matched_insert(by_name=True)

    # 6. Duplicate projected column names fail
    q_dup = pg.select(StageItem).columns(StageItem.sku, StageItem.sku)
    with pytest.raises(pg.QueryBuildError, match="Duplicate source column"):
        pg.merge(Item).using(q_dup).on(Item.sku).when_not_matched_insert(by_name=True)


def test_by_name_custom_types_and_type_compatibility_guards() -> None:
    class CustomTarget(pg.Table):
        custom_target_id: Col[int] = pg.pk(default=pg.identity())
        code: Col[str] = pg.col(unique=True)
        mood: Col[Annotated[str, pg.CustomType(pg_type="mood_enum")]] = pg.col()
        flag: Col[bool] = pg.col()
        ext_id: Col[UUID] = pg.col()
        tags: Col[list[str]] = pg.col()

    class MatchingCustomStage(pg.Table, temp=True):
        code: Col[str] = pg.col()
        mood: Col[Annotated[str, pg.CustomType(pg_type="mood_enum")]] = pg.col()
        flag: Col[bool] = pg.col()
        ext_id: Col[UUID] = pg.col()
        tags: Col[list[str]] = pg.col()

    assert (
        "MERGE INTO"
        in pg.compile(
            pg.merge(CustomTarget)
            .using(MatchingCustomStage)
            .on(CustomTarget.code)
            .when_matched_update(by_name=True)
            .when_not_matched_insert(by_name=True)
        ).sql
    )

    class BadTextToInt(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        price: Col[Decimal] = pg.col()
        qty: Col[str] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(Item).using(BadTextToInt).on(Item.sku).when_not_matched_insert(by_name=True)

    class BadBoolToUuid(pg.Table, temp=True):
        code: Col[str] = pg.col()
        mood: Col[Annotated[str, pg.CustomType(pg_type="mood_enum")]] = pg.col()
        flag: Col[bool] = pg.col()
        ext_id: Col[bool] = pg.col()
        tags: Col[list[str]] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(CustomTarget).using(BadBoolToUuid).on(CustomTarget.code).when_matched_update(
            by_name=True
        )

    class BadCustomStage(pg.Table, temp=True):
        code: Col[str] = pg.col()
        mood: Col[Annotated[str, pg.CustomType(pg_type="other_enum")]] = pg.col()
        flag: Col[bool] = pg.col()
        ext_id: Col[UUID] = pg.col()
        tags: Col[list[str]] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(CustomTarget).using(BadCustomStage).on(CustomTarget.code).when_matched_update(
            by_name=True
        )

    class BadArrayStage(pg.Table, temp=True):
        code: Col[str] = pg.col()
        mood: Col[Annotated[str, pg.CustomType(pg_type="mood_enum")]] = pg.col()
        flag: Col[bool] = pg.col()
        ext_id: Col[UUID] = pg.col()
        tags: Col[list[int]] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(CustomTarget).using(BadArrayStage).on(CustomTarget.code).when_matched_update(
            by_name=True
        )


def test_by_name_error_guards() -> None:
    # 1. Ordering & flag guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.merge(Item).using(StageItem).on(Item.sku).when_matched_update(
            exclude=("country",), name=StageItem.name
        )
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.merge(Item).using(StageItem).when_not_matched_insert(
            exclude=("country",), sku=StageItem.sku
        )
    with pytest.raises(pg.QueryBuildError, match=r"requires \.using"):
        pg.merge(Item).when_not_matched_insert(by_name=True)
    with pytest.raises(pg.QueryBuildError, match=r"requires \.on"):
        pg.merge(Item).using(StageItem).when_matched_update(by_name=True)
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.merge(Item).using(StageItem).on(Item.sku).when_matched_update(
            by_name=True, exclude="country"
        )
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.merge(Item).using(StageItem).on(Item.sku).when_matched_update(
            by_name=True, exclude=("nonexistent",)
        )

    # 2. Unmapped source column (typo or generated target)
    class TypoStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        nmae: Col[str] = pg.col()
        price: Col[Decimal] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.merge(Item).using(TypoStage).on(Item.sku).when_matched_update(by_name=True)

    class GeneratedHitStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        price: Col[Decimal] = pg.col()
        full_label: Col[str] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.merge(Item).using(GeneratedHitStage).on(Item.sku).when_not_matched_insert(by_name=True)

    # 3. 0 update assignments remaining
    class KeyOnlyStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.merge(Item).using(KeyOnlyStage).on(Item.sku).when_matched_update(by_name=True)

    # 4. Missing required target column on insert
    class MissingPriceStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="missing required cols"):
        pg.merge(Item).using(MissingPriceStage).on(Item.sku).when_not_matched_insert(by_name=True)

    # 5. Schema-evolution propagation proof: new optional column auto-propagates
    class EvolvedTarget(pg.Table):
        evolved_target_id: Col[int] = pg.pk(default=pg.identity())
        sku: Col[str] = pg.col(unique=True)
        name: Col[str] = pg.col()
        category: Col[str | None] = pg.col(default=None)

    class EvolvedStage(pg.Table, temp=True):
        sku: Col[str] = pg.col()
        name: Col[str] = pg.col()
        category: Col[str | None] = pg.col(default=None)

    evolved_sql = pg.compile(
        pg.merge(EvolvedTarget)
        .using(EvolvedStage)
        .on(EvolvedTarget.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert '"category" = s."category"' in evolved_sql
    assert 'INSERT ("sku", "name", "category")' in evolved_sql
