from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm import Col
from tests.test_support.dorm import Guest, Room, StageGuestFeed


def test_by_name_matches_explicit_sql_and_shape_hash() -> None:
    explicit = pgd.compile(
        pgd.merge(Guest)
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
    by_name = pgd.compile(
        pgd.merge(Guest)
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
        pgd.merge(Guest)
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
    sql = pgd.compile(stmt).sql
    assert "first_name = s.first_name" in sql
    assert "phone = s.country" in sql
    assert "marketing_opt_in" not in sql

    # Same-name column explicitly overridden by another source column via Select source
    alt_src = pgd.select(Guest).columns(
        Guest.email,
        Guest.first_name,
        Guest.last_name,
        Guest.country,
        Guest.phone,
    )
    overridden = pgd.compile(
        pgd.merge(Guest)
        .using(alt_src)
        .on(Guest.email)
        .when_matched_update(by_name=True, country=Guest.phone)
        .when_not_matched_insert(by_name=True, country=Guest.phone)
    )
    assert "country = s.phone" in overridden.sql


def test_by_name_insert_before_on_and_smart_update_auto_skip() -> None:
    full_src = pgd.select(Guest).columns(
        Guest.guest_id,
        Guest.email,
        Guest.first_name,
        Guest.last_name,
        Guest.created_at,
    )
    # Insert by_name=True works before .on(...)
    ins_first = (
        pgd.merge(Guest)
        .using(full_src)
        .when_not_matched_insert(by_name=True)
        .on(Guest.email)
        .when_matched_update(by_name=True)
    )
    sql = pgd.compile(ins_first).sql
    # Update skips guest_id (PK+identity), email (_on), and created_at (server_managed)
    upd_part = sql.split("WHEN MATCHED THEN")[1]
    assert "guest_id" not in upd_part
    assert "email" not in upd_part
    assert "created_at" not in upd_part
    assert "first_name = s.first_name" in upd_part
    assert "last_name = s.last_name" in upd_part


def test_by_name_self_merge_and_unnest_rows() -> None:
    # Self-merge skips generated, identity, and server_managed automatically
    self_sql = pgd.compile(
        pgd.merge(Guest)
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
    unnest_sql = pgd.compile(
        pgd.merge(Guest)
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
    q_all = pgd.select(StageGuestFeed).where(StageGuestFeed.peanut_points > 0)
    sql_all = pgd.compile(
        pgd.merge(Guest)
        .using(q_all)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "first_name = s.first_name" in sql_all
    assert "country = s.country" in sql_all

    # 2. SelectedCols
    q_cols = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name, StageGuestFeed.last_name
    )
    sql_cols = pgd.compile(
        pgd.merge(Guest)
        .using(q_cols)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "INSERT (email, first_name, last_name)" in sql_cols

    # 3. SelectedExprs (mix of ColBase, typed aliased Expr, untyped func alias)
    q_exprs = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        pgd.func("upper", StageGuestFeed.first_name).alias("first_name"),
        StageGuestFeed.last_name,
        (StageGuestFeed.peanut_points * 2).alias("peanut_points"),
    )
    sql_exprs = pgd.compile(
        pgd.merge(Guest)
        .using(q_exprs)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
    ).sql
    assert "INSERT (email, first_name, last_name, peanut_points)" in sql_exprs

    # 4. CTE/scalar Select without .columns(...) fails
    cte = pgd.cte("stage_cte", pgd.select(StageGuestFeed))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"needs \.columns"):
        pgd.merge(Guest).using(pgd.select(cte)).on(Guest.email).when_not_matched_insert(
            by_name=True
        )

    # 5. Unaliased expression in Select.columns(...) fails
    q_unaliased = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.peanut_points * 2
    )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires \.alias"):
        pgd.merge(Guest).using(q_unaliased).on(Guest.email).when_not_matched_insert(by_name=True)

    # 6. Duplicate projected column names fail
    q_dup = pgd.select(StageGuestFeed).columns(StageGuestFeed.email, StageGuestFeed.email)
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate source column"):
        pgd.merge(Guest).using(q_dup).on(Guest.email).when_not_matched_insert(by_name=True)


def test_by_name_custom_types_and_type_compatibility_guards() -> None:
    class CustomTarget(pgd.Table, schema="public"):
        custom_target_id: Col[int] = pgd.pk()
        code: Col[str] = pgd.col(unique=True)
        mood: Col[Annotated[str, pgd.types.CustomType(pg_type="mood_enum")]] = pgd.col()
        flag: Col[bool] = pgd.col()
        ext_id: Col[UUID] = pgd.col()
        tags: Col[list[str]] = pgd.col()

    class MatchingCustomStage(pgd.Table, temp=pgd.enums.OnCommit.DROP):
        code: Col[str] = pgd.col()
        mood: Col[Annotated[str, pgd.types.CustomType(pg_type="mood_enum")]] = pgd.col()
        flag: Col[bool] = pgd.col()
        ext_id: Col[UUID] = pgd.col()
        tags: Col[list[str]] = pgd.col()

    assert (
        "MERGE INTO"
        in pgd.compile(
            pgd.merge(CustomTarget)
            .using(MatchingCustomStage)
            .on(CustomTarget.code)
            .when_matched_update(by_name=True)
            .when_not_matched_insert(by_name=True)
        ).sql
    )

    bad_text_to_int = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.first_name.alias("peanut_points"),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="Incompatible column type"):
        pgd.merge(Guest).using(bad_text_to_int).on(Guest.email).when_not_matched_insert(
            by_name=True
        )

    bad_bool_to_int = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.marketing_opt_in.alias("peanut_points"),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="Incompatible column type"):
        pgd.merge(Guest).using(bad_bool_to_int).on(Guest.email).when_matched_update(by_name=True)

    class BadCustomStage(pgd.Table, temp=pgd.enums.OnCommit.DROP):
        code: Col[str] = pgd.col()
        mood: Col[Annotated[str, pgd.types.CustomType(pg_type="other_enum")]] = pgd.col()
        flag: Col[bool] = pgd.col()
        ext_id: Col[UUID] = pgd.col()
        tags: Col[list[str]] = pgd.col()

    with pytest.raises(pgd.errors.QueryBuildError, match="Incompatible column type"):
        pgd.merge(CustomTarget).using(BadCustomStage).on(CustomTarget.code).when_matched_update(
            by_name=True
        )

    bad_array_src = pgd.select(Room).columns(
        Room.dormitory_id,
        Room.number,
        pgd.cast(pgd.lit([1, 2]), list[int]).alias("amenities"),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="Incompatible column type"):
        pgd.merge(Room).using(bad_array_src).on(Room.dormitory_id, Room.number).when_matched_update(
            by_name=True
        )


def test_by_name_error_guards() -> None:
    # 1. Ordering & flag guards
    with pytest.raises(pgd.errors.QueryBuildError, match="requires by_name=True"):
        pgd.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            exclude=("country",), first_name=StageGuestFeed.first_name
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="requires by_name=True"):
        pgd.merge(Guest).using(StageGuestFeed).when_not_matched_insert(
            exclude=("country",), email=StageGuestFeed.email
        )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires \.using"):
        pgd.merge(Guest).when_not_matched_insert(by_name=True)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires \.on"):
        pgd.merge(Guest).using(StageGuestFeed).when_matched_update(by_name=True)
    with pytest.raises(pgd.errors.QueryBuildError, match="not a bare str"):
        pgd.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            by_name=True, exclude="country"
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown exclude column"):
        pgd.merge(Guest).using(StageGuestFeed).on(Guest.email).when_matched_update(
            by_name=True, exclude=("nonexistent",)
        )

    # 2. Unmapped source column (typo or generated target)
    typo_src = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name.alias("frst_name")
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="does not match a writable column"):
        pgd.merge(Guest).using(typo_src).on(Guest.email).when_matched_update(by_name=True)

    gen_hit_src = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.first_name.alias("full_name"),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="does not match a writable column"):
        pgd.merge(Guest).using(gen_hit_src).on(Guest.email).when_not_matched_insert(by_name=True)

    # 3. 0 update assignments remaining
    key_only_src = pgd.select(StageGuestFeed).columns(StageGuestFeed.email)
    with pytest.raises(pgd.errors.QueryBuildError, match="matched 0 columns"):
        pgd.merge(Guest).using(key_only_src).on(Guest.email).when_matched_update(by_name=True)

    # 4. Missing required target column on insert
    missing_req_src = pgd.select(StageGuestFeed).columns(
        StageGuestFeed.email, StageGuestFeed.first_name
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="missing required cols"):
        pgd.merge(Guest).using(missing_req_src).on(Guest.email).when_not_matched_insert(
            by_name=True
        )

    # 5. Optional column auto-propagates on schema evolution
    evolved_sql = pgd.compile(
        pgd.merge(Guest)
        .using(
            pgd.select(StageGuestFeed).columns(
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
