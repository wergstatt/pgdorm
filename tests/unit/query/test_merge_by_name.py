from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm import Col
from tests.test_support.dorm import Guest, Room, Species, StageGuestFeed


def test_by_name_matches_explicit_sql_and_shape_hash() -> None:
    explicit = pg.compile(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
            species_type_id=StageGuestFeed.species_type_id,
            country=StageGuestFeed.country,
            loyalty_tier_type_id=StageGuestFeed.loyalty_tier_type_id,
            peanut_points=StageGuestFeed.peanut_points,
            reinforced_floor=StageGuestFeed.reinforced_floor,
            extra_peanuts=StageGuestFeed.extra_peanuts,
            mud_bath_access=StageGuestFeed.mud_bath_access,
            pillow=StageGuestFeed.pillow,
            marketing_opt_in=StageGuestFeed.marketing_opt_in,
        )
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
            species_type_id=StageGuestFeed.species_type_id,
            country=StageGuestFeed.country,
            loyalty_tier_type_id=StageGuestFeed.loyalty_tier_type_id,
            peanut_points=StageGuestFeed.peanut_points,
            reinforced_floor=StageGuestFeed.reinforced_floor,
            extra_peanuts=StageGuestFeed.extra_peanuts,
            mud_bath_access=StageGuestFeed.mud_bath_access,
            pillow=StageGuestFeed.pillow,
            marketing_opt_in=StageGuestFeed.marketing_opt_in,
        )
    )
    by_name = pg.compile(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    )
    assert by_name.sql == explicit.sql
    assert by_name.shape_hash == explicit.shape_hash


def test_by_name_exclude_overrides_and_asymmetric_on() -> None:
    # Asymmetric .on(...) + exclude (Col and str) + explicit Assign / kwarg overrides
    stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on((Guest.email, StageGuestFeed.email))
        .when_matched_update(
            Guest.phone.to(StageGuestFeed.country),
            by_name=True,
            exclude=(StageGuestFeed.marketing_opt_in,),
        )
        .when_not_matched_insert(
            by_name=True,
            exclude=["marketing_opt_in"],
            phone=StageGuestFeed.country,
        )
    )
    sql = pg.compile(stmt).sql
    assert "first_name = s.first_name" in sql
    assert "phone = s.country" in sql
    assert "marketing_opt_in" not in sql

    # Same-name column explicitly overridden by another source column via Select source
    alt_src = pg.select(Guest).columns(
        Guest.email,
        Guest.first_name,
        Guest.last_name,
        Guest.country,
        Guest.phone,
    )
    overridden = pg.compile(
        pg.merge(Guest)
        .using(alt_src)
        .on(Guest.email)
        .when_matched_update(by_name=True, country=Guest.phone)
        .when_not_matched_insert(by_name=True, country=Guest.phone)
    )
    assert "country = s.phone" in overridden.sql


def test_by_name_insert_before_on_and_smart_update_auto_skip() -> None:
    full_src = pg.select(Guest).columns(
        Guest.guest_id,
        Guest.email,
        Guest.first_name,
        Guest.last_name,
        Guest.created_at,
    )
    # Insert by_name=True works before .on(...)
    ins_first = (
        pg.merge(Guest)
        .using(full_src)
        .when_not_matched_insert(by_name=True)
        .on(Guest.email)
        .when_matched_update(by_name=True)
    )
    sql = pg.compile(ins_first).sql
    # Update skips guest_id (PK+identity), email (_on), and created_at (server_managed)
    upd_part = sql.split("WHEN MATCHED THEN")[1]
    assert "guest_id" not in upd_part
    assert "email" not in upd_part
    assert "created_at" not in upd_part
    assert "first_name = s.first_name" in upd_part
    assert "last_name = s.last_name" in upd_part


def test_by_name_self_merge_and_unnest_rows() -> None:
    # Self-merge skips generated, identity, and server_managed automatically
    self_sql = pg.compile(
        pg.merge(Guest)
        .using(Guest)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "guest_id" not in self_sql
    assert "full_name" not in self_sql
    assert "created_at" not in self_sql
    assert "first_name = s.first_name" in self_sql

    # using_rows omits unset identity/server_managed columns matching UNNEST
    rows = [Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")]
    unnest_sql = pg.compile(
        pg.merge(Guest)
        .using_rows(rows)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "guest_id" not in unnest_sql
    assert "created_at" not in unnest_sql
    assert "full_name" not in unnest_sql
    assert "email" in unnest_sql
    assert "first_name" in unnest_sql


def test_by_name_select_sources_all_projections() -> None:
    # 1. AllTableCols on TableSource
    q_all = pg.select(StageGuestFeed).where(StageGuestFeed.peanut_points > 0)
    sql_all = pg.compile(
        pg.merge(Guest)
        .using(q_all)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "first_name = s.first_name" in sql_all
    assert "country = s.country" in sql_all

    # 2. SelectedCols
    q_cols = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name, StageGuestFeed.last_name
    )
    sql_cols = pg.compile(
        pg.merge(Guest)
        .using(q_cols)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "INSERT (email, first_name, last_name)" in sql_cols

    # 3. SelectedExprs (mix of ColBase, typed aliased Expr, untyped func alias)
    q_exprs = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        pg.func("upper", StageGuestFeed.first_name).alias("first_name"),
        StageGuestFeed.last_name,
        (StageGuestFeed.peanut_points * 2).alias("peanut_points"),
    )
    sql_exprs = pg.compile(
        pg.merge(Guest)
        .using(q_exprs)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "INSERT (email, first_name, last_name, peanut_points)" in sql_exprs

    # 4. CTE/scalar Select without .columns(...) fails
    cte = pg.cte("stage_cte", pg.select(StageGuestFeed))
    with pytest.raises(pg.QueryBuildError, match=r"needs \.columns"):
        pg.merge(Guest).using(pg.select(cte)).on(Guest.email).when_not_matched_insert(by_name=True)

    # 5. Unaliased expression in Select.columns(...) fails
    q_unaliased = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.peanut_points * 2
    )
    with pytest.raises(pg.QueryBuildError, match=r"requires \.alias"):
        pg.merge(Guest).using(q_unaliased).on(Guest.email).when_not_matched_insert(by_name=True)

    # 6. Duplicate projected column names fail
    q_dup = pg.select(StageGuestFeed).columns(StageGuestFeed.email, StageGuestFeed.email)
    with pytest.raises(pg.QueryBuildError, match="Duplicate source column"):
        pg.merge(Guest).using(q_dup).on(Guest.email).when_not_matched_insert(by_name=True)


def test_by_name_custom_types_and_type_compatibility_guards() -> None:
    class CustomTarget(pg.Table, schema="public"):
        custom_target_id: Col[int] = pg.pk()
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

    bad_text_to_int = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.first_name.alias("peanut_points"),
    )
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(Guest).using(bad_text_to_int).on(Guest.email).when_not_matched_insert(by_name=True)

    bad_bool_to_int = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.marketing_opt_in.alias("peanut_points"),
    )
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(Guest).using(bad_bool_to_int).on(Guest.email).when_matched_update(by_name=True)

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

    bad_array_src = pg.select(Room).columns(
        Room.dormitory_id,
        Room.number,
        pg.cast(pg.lit([1, 2]), "int8[]").alias("amenities"),
    )
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.merge(Room).using(bad_array_src).on(Room.dormitory_id, Room.number).when_matched_update(
            by_name=True
        )


def test_by_name_error_guards() -> None:
    # 1. Ordering & flag guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            exclude=("country",), first_name=StageGuestFeed.first_name
        )
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.merge(Guest).using(StageGuestFeed).when_not_matched_insert(
            exclude=("country",), email=StageGuestFeed.email
        )
    with pytest.raises(pg.QueryBuildError, match=r"requires \.using"):
        pg.merge(Guest).when_not_matched_insert(by_name=True)
    with pytest.raises(pg.QueryBuildError, match=r"requires \.on"):
        pg.merge(Guest).using(StageGuestFeed).when_matched_update(by_name=True)
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            by_name=True, exclude="country"
        )
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            by_name=True, exclude=("nonexistent",)
        )

    # 2. Unmapped source column (typo or generated target)
    typo_src = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name.alias("frst_name")
    )
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.merge(Guest).using(typo_src).on(Guest.email).when_matched_update(by_name=True)

    gen_hit_src = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.first_name.alias("full_name"),
    )
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.merge(Guest).using(gen_hit_src).on(Guest.email).when_not_matched_insert(by_name=True)

    # 3. 0 update assignments remaining
    key_only_src = pg.select(StageGuestFeed).columns(StageGuestFeed.email)
    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.merge(Guest).using(key_only_src).on(Guest.email).when_matched_update(by_name=True)

    # 4. Missing required target column on insert
    missing_req_src = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name
    )
    with pytest.raises(pg.QueryBuildError, match="missing required cols"):
        pg.merge(Guest).using(missing_req_src).on(Guest.email).when_not_matched_insert(by_name=True)

    # 5. Optional column auto-propagates on schema evolution
    evolved_sql = pg.compile(
        pg.merge(Guest)
        .using(
            pg.select(StageGuestFeed).columns(
                StageGuestFeed.email,
                StageGuestFeed.first_name,
                StageGuestFeed.last_name,
                StageGuestFeed.country,
            )
        )
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "country = s.country" in evolved_sql
    assert "INSERT (email, first_name, last_name, country)" in evolved_sql


def test_merge_expr_values_and_on_validation() -> None:
    # 1. SQL Expr in when_matched_update and when_not_matched_insert (kwargs + Assign + by_name)
    stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            Guest.first_name.to(pg.func("upper", StageGuestFeed.first_name, returns=str)),
            last_name=StageGuestFeed.last_name,
            country=pg.func("coalesce", StageGuestFeed.country, Guest.country),
        )
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=pg.func("upper", StageGuestFeed.first_name),
            last_name=StageGuestFeed.last_name,
        )
    )
    sql = pg.compile(stmt).sql
    assert "first_name = upper(s.first_name)" in sql
    assert "last_name = s.last_name" in sql
    assert "country = coalesce(s.country, t.country)" in sql
    assert "VALUES (s.email, upper(s.first_name), s.last_name)" in sql

    # 2. by_name=True with SQL Expr override
    bn_sql = pg.compile(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(by_name=True, first_name=pg.func("lower", StageGuestFeed.first_name))
        .when_not_matched_insert(
            by_name=True, first_name=pg.func("lower", StageGuestFeed.first_name)
        )
    ).sql
    assert "first_name = lower(s.first_name)" in bn_sql

    # 3. using_rows with SQL Expr referencing source table column
    unnest_sql = pg.compile(
        pg.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="a@herd.org",
                    first_name="Alpha",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                )
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=pg.func("upper", StageGuestFeed.first_name))
    ).sql
    assert "first_name = upper(s.first_name)" in unnest_sql

    # 4. Non-Col/Expr kwarg rejected in Merge.when_*
    bad_val: object = "literal"
    with pytest.raises(pg.QueryBuildError, match="requires a source column or SQL Expr"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            first_name=bad_val  # ty: ignore[invalid-argument-type]
        )

    # 5. Merge.on(...) validates Col or (TargetCol, SourceCol) pairs up front
    bad_on_expr: object = Guest.email == StageGuestFeed.email
    with pytest.raises(
        pg.QueryBuildError,
        match=r"use \.on\(Target\.col\) or \.on\(\(Target\.col, Source\.col\)\)",
    ):
        pg.merge(Guest).using(StageGuestFeed).on(bad_on_expr)  # ty: ignore[invalid-argument-type]

    bad_on_tuple: object = (Guest.email, "email")
    with pytest.raises(pg.QueryBuildError, match=r"Merge\.on"):
        pg.merge(Guest).using(StageGuestFeed).on(bad_on_tuple)  # ty: ignore[invalid-argument-type]

    bad_on_str: object = "email"
    with pytest.raises(pg.QueryBuildError, match=r"Merge\.on"):
        pg.merge(Guest).using(StageGuestFeed).on(bad_on_str)  # ty: ignore[invalid-argument-type]


def test_merge_not_matched_by_source_and_conditional_clauses() -> None:
    sql_all = pg.compile(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
            where=StageGuestFeed.peanut_points > 0,
        )
        .when_matched_delete(where=StageGuestFeed.peanut_points < 0)
        .when_matched_do_nothing()
        .when_matched_do_nothing(where=StageGuestFeed.peanut_points == 0)
        .when_not_matched_insert(
            by_name=True,
            where=StageGuestFeed.peanut_points >= 0,
        )
        .when_not_matched_do_nothing(where=StageGuestFeed.peanut_points < 0)
        .when_not_matched_by_source_delete(where=Guest.peanut_points == 0)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pg.lit(0)),
            first_name=Guest.last_name,
            where=Guest.peanut_points > 0,
        )
        .when_not_matched_by_source_do_nothing()
        .when_not_matched_by_source_do_nothing(where=Guest.peanut_points < 0)
        .returning(pg.merge_action(), Guest.email)
    ).sql
    assert "WHEN MATCHED AND s.peanut_points > $1 THEN" in sql_all
    assert "WHEN MATCHED AND s.peanut_points < $2 THEN\n  DELETE" in sql_all
    assert "WHEN MATCHED THEN\n  DO NOTHING" in sql_all
    assert "WHEN MATCHED AND s.peanut_points = $3 THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED AND s.peanut_points >= $4 THEN\n  INSERT" in sql_all
    assert "WHEN NOT MATCHED AND s.peanut_points < $5 THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED BY SOURCE AND t.peanut_points = $6 THEN\n  DELETE" in sql_all
    assert (
        "WHEN NOT MATCHED BY SOURCE AND t.peanut_points > $7 THEN\n"
        "  UPDATE SET\n"
        "    peanut_points = $8,\n"
        "    first_name = t.last_name" in sql_all
    )
    assert "WHEN NOT MATCHED BY SOURCE THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED BY SOURCE AND t.peanut_points < $9 THEN\n  DO NOTHING" in sql_all

    with pytest.raises(pg.UnsafeDmlError, match="WHEN NOT MATCHED BY SOURCE DELETE"):
        pg.compile(
            pg.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_not_matched_by_source_delete()
        )
    with pytest.raises(pg.UnsafeDmlError, match="WHEN NOT MATCHED BY SOURCE UPDATE"):
        pg.compile(
            pg.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_not_matched_by_source_update(Guest.peanut_points.to(0))
        )
    sql_uncond = pg.compile(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_not_matched_by_source_delete()
        .allow_full_table(reason="full feed sync")
    ).sql
    assert "WHEN NOT MATCHED BY SOURCE THEN\n  DELETE" in sql_uncond

    with pytest.raises(
        pg.QueryBuildError,
        match=r"when_not_matched_by_source_update cannot reference source column",
    ):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.email).when_not_matched_by_source_update(
            first_name=StageGuestFeed.first_name
        )
