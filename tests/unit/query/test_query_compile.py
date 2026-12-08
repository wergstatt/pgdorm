import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import assert_compiles
from tests.test_support.dorm import (
    Bath,
    Booking,
    BookingStatusType,
    CardPayment,
    Charge,
    ChargeKindType,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
    GuestReview,
    Region,
    Room,
    RoomAssignment,
    SecurityShift,
    Task,
    TaskKindType,
)


class GenCtiParent(pg.Table, schema="public"):
    gen_cti_parent_id: pg.Col[int] = pg.pk(default=pg.identity())
    x: pg.Col[int] = pg.col()
    x2: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.x2, cls.x * 2),)


class GenCtiChild(GenCtiParent, joined=True):
    y: pg.Col[int] = pg.col()
    y2: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    created_at: pg.Col[datetime] = pg.col(default=pg.now())

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.y2, cls.y * 2),)


class JoinCovSample(pg.Table, temp=True):
    region_id: pg.Col[int] = pg.fk(
        Region.region_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    dormitory_id: pg.Col[int] = pg.fk(
        Dormitory.dormitory_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    room_id: pg.Col[int] = pg.fk(
        Room.room_id, auto_index=False, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    extra_id: pg.Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.PrimaryKey(cls.region_id),
            pg.Unique(cls.extra_id),
            pg.Unique(cls.dormitory_id, cls.extra_id),
            pg.Index(cls.extra_id),
            pg.Index(cls.room_id),
        )


_CTE_REGION = pg.cte("c_region", pg.select(Region))
_REG_ALIAS = Region.alias("rg")


@pytest.mark.parametrize(
    ("stmt", "expected_sql"),
    [
        pytest.param(
            pg.select(Region),
            "SELECT region_id, code, name, parent_region_id\nFROM core.region",
            id="simple-select",
        ),
        pytest.param(
            pg.select_expr(pg.lit(TaskKindType.CLEANING)),
            "SELECT $1",
            id="select-expr-enum-lit",
        ),
        pytest.param(
            pg.select_expr(Region.name),
            "SELECT name",
            id="select-expr-col",
        ),
        pytest.param(
            pg.select(Region).columns(pg.lead(Region.name)),
            "SELECT lead(name)\nFROM core.region",
            id="lead-no-offset",
        ),
        pytest.param(
            pg.select(Region).columns(pg.lead(Region.name, offset=2)),
            "SELECT lead(name, $1)\nFROM core.region",
            id="lead-int4-offset",
        ),
        pytest.param(
            pg.insert_many(
                Charge,
                [
                    Charge(
                        booking_id=1,
                        charge_kind_type_id=ChargeKindType.NIGHTLY_RATE,
                        description="Night",
                        unit_price=Decimal("50.00"),
                    )
                ],
            ),
            "INSERT INTO desk.charge "
            "(booking_id, charge_kind_type_id, description, quantity, unit_price)\n"
            "SELECT u.c0, u.c1, u.c2, u.c3, u.c4\n"
            "FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)\n"
            "ORDER BY u.ord",
            id="insert-many-skips-generated",
        ),
        pytest.param(
            pg.insert(GenCtiChild).values(GenCtiChild(x=1, y=2)),
            "WITH _pgdorm_cti_0 AS (\n"
            "  INSERT INTO public.gen_cti_parent (x)\n"
            "  VALUES ($1)\n"
            "  RETURNING gen_cti_parent_id, x, x2\n"
            ")\n"
            "INSERT INTO public.gen_cti_child (gen_cti_parent_id, y)\n"
            "SELECT gen_cti_parent_id, $2\n"
            "FROM _pgdorm_cti_0",
            id="cti-insert-skips-generated",
        ),
        pytest.param(
            pg.insert(Bath)
            .values(Bath(room_id=1, installed_on=date(2026, 1, 1), capacity_liters=500))
            .returning(Bath.installed_on),
            "WITH _pgdorm_cti_0 AS (\n"
            "  INSERT INTO ops.room_fixture (room_id, installed_on)\n"
            "  VALUES ($1, $2)\n"
            "  RETURNING room_fixture_id, room_id, installed_on\n"
            "), _pgdorm_cti_1 AS (\n"
            "  INSERT INTO ops.bath (room_fixture_id, capacity_liters)\n"
            "  SELECT room_fixture_id, $3\n"
            "  FROM _pgdorm_cti_0\n"
            "  RETURNING room_fixture_id, capacity_liters\n"
            ")\n"
            "SELECT _pgdorm_cti_0.installed_on\n"
            "FROM _pgdorm_cti_0\n"
            "JOIN _pgdorm_cti_1 USING (room_fixture_id)",
            id="cti-insert-returning-parent-col",
        ),
        pytest.param(
            pg.insert_subtype(Bath, room_fixture_id=1, capacity_liters=500),
            "INSERT INTO ops.bath (room_fixture_id, capacity_liters)\nVALUES ($1, $2)",
            id="cti-insert-subtype",
        ),
        pytest.param(
            pg.insert_subtype(GenCtiChild, gen_cti_parent_id=1, y=2),
            "INSERT INTO public.gen_cti_child (gen_cti_parent_id, y)\nVALUES ($1, $2)",
            id="cti-insert-subtype-skips-generated",
        ),
        pytest.param(
            pg.insert_subtype(CleaningTask, task_id=1, extra_towels=3, peanut_refill_kg=5),
            "INSERT INTO ops.cleaning_task "
            "(task_id, task_kind_type_id, extra_towels, peanut_refill_kg)\n"
            "VALUES ($1, $2, $3, $4)",
            id="cti-insert-subtype-injects-discriminator",
        ),
        pytest.param(
            pg.select(Region).join(JoinCovSample),
            "SELECT region.region_id, region.code, region.name, region.parent_region_id\n"
            "FROM core.region\n"
            "JOIN pg_temp.join_cov_sample USING (region_id)",
            id="join-pk-covered-fk",
        ),
        pytest.param(
            pg.select(Dormitory).join(JoinCovSample),
            "SELECT dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, "
            "dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, "
            "dormitory.check_out, dormitory.city_tax, dormitory.opened_on\n"
            "FROM core.dormitory\n"
            "JOIN pg_temp.join_cov_sample USING (dormitory_id)",
            id="join-unique-covered-fk",
        ),
        pytest.param(
            pg.select(Dormitory).join(_REG_ALIAS, via=Dormitory.region_id),
            "SELECT dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, "
            "dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, "
            "dormitory.check_out, dormitory.city_tax, dormitory.opened_on\n"
            "FROM core.dormitory\n"
            "JOIN core.region AS rg ON dormitory.region_id = rg.region_id",
            id="join-aliased-via-fk",
        ),
        pytest.param(
            pg.select(Region).join_cte(_CTE_REGION, _CTE_REGION.col("region_id"), Region.region_id),
            "WITH c_region AS (\n"
            "  SELECT region_id, code, name, parent_region_id\n"
            "  FROM core.region\n"
            ")\n"
            "SELECT region.region_id, region.code, region.name, region.parent_region_id\n"
            "FROM core.region\n"
            "JOIN c_region ON c_region.region_id = region.region_id",
            id="join-cte-from-table",
        ),
        pytest.param(
            pg.select(_CTE_REGION)
            .columns(_CTE_REGION.col("region_id"))
            .join_cte(_CTE_REGION, _CTE_REGION.col("region_id"), _CTE_REGION.col("region_id")),
            "WITH c_region AS (\n"
            "  SELECT region_id, code, name, parent_region_id\n"
            "  FROM core.region\n"
            ")\n"
            "SELECT c_region.region_id\n"
            "FROM c_region\n"
            "JOIN c_region ON c_region.region_id = c_region.region_id",
            id="join-cte-from-cte",
        ),
    ],
)
def test_canonical_query_compilation(stmt: Any, expected_sql: str) -> None:
    assert_compiles(stmt, expected_sql)


_CAST_EXPR = Region.name.cast("text")
_BAD_DELETE: Any = pg.delete(Region).where(Region.region_id == 1)
_WRONG_PATCH: Any = pg.Patch(Dormitory, name="x")


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(lambda: _CAST_EXPR == None, TypeError, "is_null", id="eq-none"),  # noqa: E711
        pytest.param(lambda: _CAST_EXPR != None, TypeError, "is_not_null", id="ne-none"),  # noqa: E711
        pytest.param(
            lambda: _CAST_EXPR.filter(Region.name == "a"),
            TypeError,
            "aggregate",
            id="filter-non-agg",
        ),
        pytest.param(_CAST_EXPR.over, TypeError, "window", id="over-non-win"),
        pytest.param(
            lambda: _CAST_EXPR.asc(nulls_first=True, nulls_last=True),
            ValueError,
            "nulls_first",
            id="asc-nulls-conflict",
        ),
        pytest.param(
            lambda: _CAST_EXPR.desc(nulls_first=True, nulls_last=True),
            ValueError,
            "nulls_first",
            id="desc-nulls-conflict",
        ),
        pytest.param(
            lambda: pg.tuple_(Region.region_id, Region.name) == (1,),
            ValueError,
            "arity mismatch",
            id="tuple-arity",
        ),
        pytest.param(
            lambda: pg.cte("c", _BAD_DELETE),
            pg.QueryBuildError,
            "returning",
            id="write-cte-missing-returning",
        ),
        pytest.param(
            lambda: pg.select(Region).for_update(nowait=True, skip_locked=True),
            ValueError,
            "nowait=True and skip_locked=True",
            id="lock-nowait-skip-locked",
        ),
        pytest.param(
            lambda: pg.select(Region).allow_seq_scan(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-seq-scan-reason",
        ),
        pytest.param(
            lambda: pg.delete(Region).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-delete-reason",
        ),
        pytest.param(
            lambda: pg.update(Region).allow_full_table(reason=""),
            ValueError,
            "non-empty reason",
            id="empty-update-reason",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert(Region)),
            ValueError,
            r"no \.values",
            id="insert-no-values",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert_many(Region, [])),
            ValueError,
            "at least 1 row",
            id="insert-many-empty",
        ),
        pytest.param(
            lambda: pg.compile(pg.update(Region).where(Region.region_id == 1)),
            ValueError,
            r"at least one \.set",
            id="update-no-set",
        ),
        pytest.param(
            lambda: pg.update(Region).patch(_WRONG_PATCH),
            TypeError,
            "Cannot apply Patch",
            id="update-wrong-patch",
        ),
        pytest.param(
            lambda: pg.compile(pg.merge(Region)),
            ValueError,
            r"requires \.using",
            id="merge-no-using",
        ),
        pytest.param(
            lambda: pg.compile(pg.merge(Region).using(Dormitory)),
            ValueError,
            r"requires \.on",
            id="merge-no-on",
        ),
        pytest.param(
            lambda: pg.insert_subtype(Region, name="x"),
            ValueError,
            "not a joined=True CTI subtype",
            id="insert-subtype-non-cti",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert(Bath)),
            ValueError,
            r"no \.values",
            id="cti-insert-no-values",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.insert(Bath)
                .values(Bath(room_id=1, installed_on=date(2026, 1, 1), capacity_liters=500))
                .on_conflict_do_nothing()
            ),
            ValueError,
            "ON CONFLICT",
            id="cti-insert-on-conflict",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.insert(Bath)
                .values(Bath(room_id=1, installed_on=date(2026, 1, 1), capacity_liters=500))
                .returning(pg.old(Bath.installed_on))
            ),
            ValueError,
            "OLD",
            id="cti-insert-returning-old",
        ),
        pytest.param(
            lambda: pg.insert_subtype(Bath, installed_on=date(2026, 1, 1)),
            pg.QueryBuildError,
            "Unknown or parent-owned",
            id="cti-insert-subtype-parent-col",
        ),
        pytest.param(
            lambda: pg.compile(pg.insert_subtype(Bath, room_fixture_id=1)),
            TypeError,
            "missing required",
            id="cti-insert-subtype-missing-col",
        ),
        pytest.param(
            lambda: pg.compile(
                pg.update(Bath)
                .set(capacity_liters=10)
                .where(Bath.room_fixture_id == 1)
                .returning(pg.new(Bath.installed_on))
            ),
            pg.QueryBuildError,
            r"RETURNING NEW\.installed_on must name a column of 'bath'",
            id="cti-update-returning-new-parent",
        ),
    ],
)
def test_expr_and_statement_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


_BAD_CTE_AS_TBL: Any = _CTE_REGION
_BAD_TBL_AS_CTE: Any = Region


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(
            lambda: pg.select(Dormitory).join(Region, via=(Dormitory.region_id, Region.region_id)),
            pg.JoinLintError,
            "single table",
            id="via-multi-table",
        ),
        pytest.param(
            lambda: pg.select(Dormitory).join(Region, via=()),
            TypeError,
            "Col or non-empty tuple",
            id="via-empty-tuple",
        ),
        pytest.param(
            lambda: pg.select(Dormitory).join(Region, via=Dormitory.name),
            pg.JoinLintError,
            "No foreign key matching",
            id="via-non-fk-col",
        ),
        pytest.param(
            lambda: pg.select(Dormitory).join(_REG_ALIAS, via=Dormitory.name),
            pg.JoinLintError,
            "No foreign key matching",
            id="aliased-non-fk-rejected",
        ),
        pytest.param(
            lambda: pg.select(Dormitory).join(
                _REG_ALIAS, via=Dormitory.region_id, require_using=True
            ),
            pg.JoinLintError,
            "cannot use USING",
            id="aliased-require-using",
        ),
        pytest.param(
            lambda: pg.compile(pg.select(Task).join(CleaningTask)),
            pg.JoinLintError,
            "unindexed FK",
            id="unindexed-fk-lint",
        ),
        pytest.param(
            lambda: pg.select(Room).join(Dormitory).join(DoorEvent),
            pg.JoinLintError,
            r"ambiguous join.*door_event\(room_id\) -> room\(room_id\)",
            id="ambiguous-reverse-fk",
        ),
        pytest.param(
            lambda: pg.select(Region).join(SecurityShift),
            pg.JoinLintError,
            "No foreign key relationship",
            id="unrelated-tables",
        ),
        pytest.param(
            lambda: pg.select(Region).join(_BAD_CTE_AS_TBL),
            TypeError,
            "join_cte",
            id="join-rejects-cte",
        ),
        pytest.param(
            lambda: pg.select(Region).join_cte(_BAD_TBL_AS_CTE, Region.region_id, Region.region_id),
            TypeError,
            "Cte or CteRef",
            id="join-cte-rejects-table",
        ),
        pytest.param(
            lambda: pg.select(Region).join_cte(
                _CTE_REGION, pg.lit(1), _CTE_REGION.col("region_id")
            ),
            TypeError,
            "Unsupported left join column",
            id="join-cte-bad-left",
        ),
        pytest.param(
            lambda: pg.select(Region).join_cte(_CTE_REGION, Region.region_id, pg.lit(1)),
            TypeError,
            "Unsupported right join column",
            id="join-cte-bad-right",
        ),
        pytest.param(
            lambda: pg.select(_CTE_REGION).join(Region),
            TypeError,
            "Cannot join a Table",
            id="select-cte-join-table",
        ),
        pytest.param(
            lambda: pg.compile(pg.with_(_CTE_REGION, query=pg.select(_CTE_REGION))),
            pg.QueryBuildError,
            r"requires \.columns\(",
            id="select-cte-requires-columns",
        ),
        pytest.param(
            lambda: pg.select(Dormitory).join(Region, via=Region.region_id),
            pg.JoinLintError,
            r"expects the child FK column.*try omitting via= or passing via=dormitory\.region_id",
            id="via-parent-pk-hint",
        ),
    ],
)
def test_join_and_cte_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


_CARD_SCOPE = "payment_method_type_id = $"


def test_sti_variant_select_is_scoped_to_its_discriminator() -> None:
    assert _CARD_SCOPE in pg.compile(pg.select(CardPayment).where(CardPayment.amount > 1)).sql


def test_sti_variant_delete_is_scoped_to_its_discriminator() -> None:
    compiled = pg.compile(pg.delete(CardPayment).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pg.compile(pg.delete(CardPayment).allow_full_table(reason="wipe cards only"))
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_update_is_scoped_to_its_discriminator() -> None:
    compiled = pg.compile(pg.update(CardPayment).set(amount=5).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pg.compile(pg.update(CardPayment).set(amount=5).allow_full_table(reason="reprice cards"))
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_join_and_alias_are_scoped_to_discriminator() -> None:
    joined = pg.compile(pg.select(Booking).join(CardPayment, kind=pg.enums.JoinKind.LEFT))
    assert "LEFT JOIN desk.payment ON" in joined.sql
    assert "payment.payment_method_type_id = $1" in joined.sql
    cp_alias = CardPayment.alias("cp")
    aliased = pg.compile(pg.select(cp_alias).where(cp_alias.amount > 0))
    assert "cp.payment_method_type_id = $1" in aliased.sql


def test_join_lint_accepts_fk_covered_by_explicit_index() -> None:
    compiled = pg.compile(pg.select(Room).join(JoinCovSample))
    assert "USING (room_id)" in compiled.sql


def test_join_resolution_respects_referenced_schema() -> None:
    class _OtherSchema:
        class Dormitory(pg.Table, schema="unit_other"):
            dormitory_id: pg.Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.JoinLintError):
        pg.compile(pg.select(Room).join(_OtherSchema.Dormitory))


class UnitCtiDog(GenCtiParent, joined=True):
    nickname: pg.Col[str | None] = pg.col()
    good_boy: pg.Col[bool] = pg.col(default=True)
    tags: pg.Col[list[str]] = pg.col(default_factory=list)


def test_insert_subtype_allows_omitting_nullable_and_defaulted_columns() -> None:
    compiled = pg.compile(pg.insert_subtype(UnitCtiDog, gen_cti_parent_id=1))
    assert compiled.sql.startswith("INSERT INTO public.unit_cti_dog")
    assert "good_boy" in compiled.sql
    assert "tags" in compiled.sql
    assert "nickname" not in compiled.sql


def test_func_name_cannot_smuggle_raw_sql() -> None:
    for bad in ("now() --", "a.b.c", "1bad", "", "pg_sleep(1); SELECT 1", "a."):
        with pytest.raises(ValueError, match="Invalid SQL function name"):
            pg.func(bad)


def test_typed_window_frame_and_operator_precedence() -> None:
    q = pg.select(Region).columns(
        pg.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pg.rows_between(
                (2, pg.enums.FrameOffsetDir.PRECEDING), (1, pg.enums.FrameOffsetDir.FOLLOWING)
            ),
        )
        .alias("s1"),
        pg.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pg.range_between(pg.enums.FrameBoundKind.UNBOUNDED_PRECEDING),
        )
        .alias("s2"),
        pg.sum(Region.region_id)
        .over(
            order_by=[Region.region_id.asc()],
            frame=pg.groups_between(
                pg.enums.FrameBoundKind.CURRENT_ROW, pg.enums.FrameBoundKind.UNBOUNDED_FOLLOWING
            ),
        )
        .alias("s3"),
    )
    compiled = pg.compile(q)
    assert "ROWS BETWEEN 2 PRECEDING AND 1 FOLLOWING" in compiled.sql
    assert "RANGE UNBOUNDED PRECEDING" in compiled.sql
    assert "GROUPS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING" in compiled.sql

    # Raw string frame is rejected as a SQL-injection vector
    raw_frame: Any = "ROWS UNBOUNDED PRECEDING) --"
    with pytest.raises(TypeError, match="WindowFrame"):
        pg.sum(Region.region_id).over(frame=raw_frame)

    bad_bound: Any = "raw_sql"
    with pytest.raises(TypeError, match="FrameBoundKind"):
        pg.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_bound))

    bad_offset: Any = (-1, pg.enums.FrameOffsetDir.PRECEDING)
    with pytest.raises(ValueError, match="non-negative integer"):
        pg.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_offset))

    bad_dir: Any = (1, "sideways")
    with pytest.raises(TypeError, match="FrameOffsetDir"):
        pg.sum(Region.region_id).over(frame=pgt.WindowFrame(start=bad_dir))

    # Non-associative comparison parenthesization (O6)
    chained = pg.compile(pg.select(Region).where((Region.region_id == 1) == True))  # noqa: E712
    assert "(region_id = $1) = $2" in chained.sql


def test_sum_of_int4_is_typed_as_int8() -> None:
    compiled = pg.compile(
        pg.select(Room)
        .columns(pg.sum(Room.max_weight_kg).alias("total"))
        .having(pg.sum(Room.max_weight_kg) > 5_000_000_000)
    )
    assert compiled.param_types[-1] == "BIGINT"
    # sum(int8) -> numeric; sum(Expr) preserves/widens correctly; lateral_jsonb without search_path
    big_sum = pg.compile(
        pg.select(Region).columns(pg.sum(Region.region_id)).having(pg.sum(Region.region_id) > 1)
    )
    assert big_sum.param_types[-1] == "NUMERIC"
    lat_no_schema = pg.compile(
        pg.lateral_jsonb(
            Region,
            Dormitory,
            on=(Dormitory.region_id, Region.region_id),
            fields=(Dormitory.dormitory_id,),
            alias="dorms",
        )
    )
    assert "FROM core.region" in lat_no_schema.sql
    lat_json = pg.compile(
        pg.lateral_json(
            Region,
            Dormitory,
            on=(Dormitory.region_id, Region.region_id),
            fields=(Dormitory.dormitory_id,),
            alias="dorms",
        )
    )
    assert "json_agg(json_build_object(" in lat_json.sql
    assert "'[]'::json" in lat_json.sql


def test_numeric_binds_values_beyond_28_significant_digits() -> None:
    compiled = pg.compile(pg.select(GuestReview).where(GuestReview.score == Decimal(10**30)))
    assert compiled.param_types == ("NUMERIC",)


_SHAPE_HASH_SNIPPET = """
import pgdorm as pg

class T(pg.Table, schema="public"):
    t_id: pg.Col[int] = pg.pk()

print(pg.compile(pg.select(T).where(T.t_id == 1)).shape_hash)
"""


def test_shape_hash_is_stable_across_processes() -> None:
    hashes = {
        subprocess.run(
            [sys.executable, "-c", _SHAPE_HASH_SNIPPET],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for _ in range(3)
    }
    assert len(hashes) == 1, hashes
    # M8 / O14: pre-resolved RustPgType on every Col unifies SQL/canonical/OID vocabularies
    rt = Region.region_id.rust_pg_type
    assert rt.sql == "BIGINT"
    assert rt.canonical == "bigint"
    assert rt.oid == 20


def test_on_conflict_do_update_compile_and_guardrails() -> None:

    q1 = pg.compile(
        pg.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(
            Guest.email,
            update_cols=(Guest.first_name,),
            peanut_points=pg.excluded(Guest.peanut_points),
            where=Guest.peanut_points < 100,
        )
        .returning(Guest)
    )
    assert "ON CONFLICT (email) DO UPDATE SET\n" in q1.sql
    assert "first_name = EXCLUDED.first_name" in q1.sql
    assert "peanut_points = EXCLUDED.peanut_points" in q1.sql
    assert "WHERE guest.peanut_points < $" in q1.sql

    # Single-column DO UPDATE + UNSET skip + InsertMany ON CONFLICT DO NOTHING / DO SELECT
    q_single = pg.compile(
        pg.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=5))
        .on_conflict_do_update(Guest.email, first_name="Fixed", peanut_points=pg.UNSET)
    )
    assert "ON CONFLICT (email) DO UPDATE SET first_name = $12" in q_single.sql

    q_many_dn = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        ).on_conflict_do_nothing(Guest.email)
    )
    assert "ON CONFLICT (email) DO NOTHING" in q_many_dn.sql

    q_many_ds = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="L", last_name="Herd", peanut_points=1)]
        ).on_conflict_do_select(Guest.email, for_lock=pg.enums.RowLockMode.UPDATE)
    )
    assert "ON CONFLICT (email) DO SELECT FOR UPDATE" in q_many_ds.sql
    assert q_many_ds.requires_pg19

    # Guardrails
    with pytest.raises(pg.QueryBuildError, match="at least one conflict target"):
        pg.insert(Guest).on_conflict_do_update(first_name="x")
    with pytest.raises(pg.QueryBuildError, match="Unknown column"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, update_cols=(Region.name,))
    with pytest.raises(pg.QueryBuildError, match="Unknown columns"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, bogus=1)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, full_name=1)
    with pytest.raises(pg.QueryBuildError, match="at least one column assignment"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, first_name=pg.UNSET)


def test_open_expression_algebra_compile_precedence_and_guardrails() -> None:

    # Precedence: (n + 1) * 2 keeps parens; n + 2 * 3 omits them; n - (n - 1) keeps parens
    q_math = pg.compile(
        pg.select(Guest).columns(
            ((Guest.peanut_points + 1) * 2).alias("m1"),
            (Guest.peanut_points + Guest.peanut_points * 3).alias("m2"),
            (Guest.peanut_points / 2 % 3).alias("m3"),
            (Guest.peanut_points - (Guest.peanut_points - 1)).alias("m4"),
            Guest.first_name.concat("!").collate("C").alias("c_name"),
            Guest.created_at.at_time_zone("UTC").alias("ts_utc"),
            Guest.created_at.at_time_zone(pg.lit("Europe/Berlin")).alias("ts_ber"),
            pg.case(
                (Guest.peanut_points > 10, "hi"), (Guest.peanut_points > 0, "mid"), else_="low"
            ).alias("tier"),
            pg.case((Guest.peanut_points > 0, 1)).alias("flag"),
        )
    )
    assert "(peanut_points + $1) * $2" in q_math.sql
    assert "peanut_points + peanut_points * $3" in q_math.sql
    assert "peanut_points / $4 % $5" in q_math.sql
    assert "peanut_points - (peanut_points - $6)" in q_math.sql
    assert 'COLLATE "C"' in q_math.sql
    assert "AT TIME ZONE" in q_math.sql
    assert "CASE WHEN" in q_math.sql
    assert "ELSE" in q_math.sql

    # Predicates: between, is_true/false, ne_all, JSONB ops, and subqueries
    sub = pg.select(Room).columns(Room.room_id).where(Room.room_id == Guest.peanut_points)
    q_pred = pg.compile(
        pg.select(Guest).where(
            Guest.peanut_points.between(1, 10)
            & Guest.peanut_points.not_between(20, 30)
            & Guest.marketing_opt_in.is_true()
            & Guest.marketing_opt_in.is_false()
            & Guest.marketing_opt_in.is_not_true()
            & Guest.marketing_opt_in.is_not_false()
            & Guest.peanut_points.ne_all([1, 2])
            & Guest.preferences.json_has_key("k")
            & Guest.preferences.json_path_exists("$.a")
            & (Guest.preferences.json_get("a").json_text(0) == "x")
            & (Guest.preferences.json_path(["a", "b"]).json_text("c") == "y")
            & pg.exists(sub)
            & pg.not_exists(sub)
            & pg.in_subquery(Guest.peanut_points, sub)
            & pg.not_in_subquery(Guest.peanut_points + 1, sub)
            & (Guest.peanut_points > pg.subquery(pg.select(Room).columns(pg.max(Room.room_id))))
        )
    )
    for frag in (
        "BETWEEN",
        "NOT BETWEEN",
        "IS TRUE",
        "IS FALSE",
        "IS NOT TRUE",
        "IS NOT FALSE",
        "<> ALL(",
        " ? ",
        " @? cast(",
        " -> ",
        " ->> ",
        " #> ",
        "EXISTS (",
        "NOT EXISTS (",
        " IN (",
        " NOT IN (",
    ):
        assert frag in q_pred.sql, (frag, q_pred.sql)

    with pytest.raises(ValueError, match="at least one"):
        pg.case()
    with pytest.raises(ValueError, match="collation"):
        Guest.first_name.collate("")


def test_merge_target_validation_and_unnest_select_sources() -> None:

    with pytest.raises(pg.QueryBuildError, match="at least one column mapping"):
        pg.merge(Guest).when_matched_update()
    with pytest.raises(pg.QueryBuildError, match="Unknown target column"):
        pg.merge(Guest).when_matched_update(typo=Guest.peanut_points)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.merge(Guest).when_not_matched_insert(full_name=Guest.peanut_points)
    with pytest.raises(pg.QueryBuildError, match="at least 1 row"):
        pg.merge(Guest).using_rows([])

    c1 = pg.compile(
        pg.merge(Guest)
        .using_rows([Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1)])
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    c2 = pg.compile(
        pg.merge(Guest)
        .using_rows(
            [
                Guest(email="a@herd.org", first_name="A", last_name="Herd", peanut_points=1),
                Guest(email="b@herd.org", first_name="B", last_name="Herd", peanut_points=2),
            ]
        )
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
        .when_not_matched_insert(email=Guest.email, peanut_points=Guest.peanut_points)
    )
    assert "FROM unnest(" in c1.sql
    assert c1.cacheable
    assert c1.shape_hash == c2.shape_hash


def test_insert_default_values_without_values_call() -> None:
    class IdentityNode(pg.Table, schema="public"):
        identity_node_id: pg.Col[int] = pg.pk(default=pg.identity())

    class OptionalNode(pg.Table, schema="public"):
        optional_node_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str | None] = pg.col(default=None)

    c1 = pg.compile(pg.insert(IdentityNode).returning(IdentityNode))
    assert c1.sql == "INSERT INTO public.identity_node\nDEFAULT VALUES\nRETURNING identity_node_id"

    c2 = pg.compile(pg.insert(OptionalNode).returning(OptionalNode))
    assert c2.sql == (
        "INSERT INTO public.optional_node (label)\nVALUES ($1)\nRETURNING optional_node_id, label"
    )

    with pytest.raises(ValueError, match="Insert statement has no \\.values"):
        pg.compile(pg.insert(Region).returning(Region))

    class GuestbookEntry(pg.Table, schema="public"):
        guestbook_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
        doodle: pg.Col[str | None]

    # A nullable column without a default is a required constructor field yet still optional SQL.
    c3 = pg.compile(pg.insert(GuestbookEntry).returning(GuestbookEntry))
    assert c3.sql == (
        "INSERT INTO public.guestbook_entry (doodle)\n"
        "VALUES ($1)\n"
        "RETURNING guestbook_entry_id, doodle"
    )


def test_updated_at_is_touched_on_every_update_and_stamps_are_never_written() -> None:
    # UPDATE re-stamps Booking.updated_at at a fixed, final SET position (constant SQL shape).
    upd = pg.compile(pg.update(Booking).set(reference_code="BK-2").where(Booking.booking_id == 1))
    assert upd.sql.endswith("  reference_code = $1,\n  updated_at = now()\nWHERE booking_id = $2")
    # Guest opts into created_at only, so its updates stay untouched.
    guest_upd = pg.update(Guest).set(last_name="Tusk").where(Guest.guest_id == 1)
    assert "updated_at" not in pg.compile(guest_upd).sql

    for stamp in ("created_at", "updated_at"):
        with pytest.raises(pg.QueryBuildError, match="maintains created_at/updated_at stamps"):
            pg.update(Booking).set(**{stamp: datetime(2026, 1, 1, tzinfo=UTC)})

    with pytest.raises(pg.SchemaLintError, match=r"requires `Col\[datetime\]`"):

        class NaiveStamp(pg.Table, schema="public"):
            naive_stamp_id: pg.Col[int] = pg.pk()
            updated_at: pg.Col[datetime | None] = pg.updated_at()


def test_upsert_and_merge_update_arms_touch_updated_at_unless_mapped() -> None:
    stay = pg.Range(lower=date(2026, 5, 1), upper=date(2026, 5, 3))
    upsert = (
        pg.insert(Booking)
        .values(Booking(dormitory_id=1, primary_guest_id=1, stay=stay, reference_code="BK-1"))
        .on_conflict_do_update(
            Booking.reference_code,
            booking_status_type_id=pg.excluded(Booking.booking_status_type_id),
        )
    )
    assert pg.compile(upsert).sql.endswith(
        "  booking_status_type_id = EXCLUDED.booking_status_type_id,\n  updated_at = now()"
    )
    merge = pg.merge(Booking).using(Booking).on(Booking.reference_code)
    touched = merge.when_matched_update(booking_status_type_id=Booking.booking_status_type_id)
    assert "    booking_status_type_id = s.booking_status_type_id,\n    updated_at = now()" in (
        pg.compile(touched).sql
    )
    mapped = merge.when_matched_update(updated_at=Booking.created_at)
    assert "updated_at = now()" not in pg.compile(mapped).sql
    _ = BookingStatusType


def test_fk_index_lint_checks_pk_unique_partial_and_column_unique(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pgdorm.model import ResolvedForeignKey

    # 1. Single-column unindexed FK on a table with a PK, Unique, and partial Index must fail lint:
    fk_unindexed_1col = ResolvedForeignKey(
        name="fk_room_number_guest",
        columns=("number",),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id",),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_unindexed_1col,))
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Guest).join(Room))

    # 2. Exact-length Unique(dormitory_id, number) satisfies auto_index=False composite FK:
    fk_exact_unique = ResolvedForeignKey(
        name="fk_room_uq_guest",
        columns=("dormitory_id", "number"),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id", "email"),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_exact_unique,))
    assert "JOIN ops.room" in pg.compile(pg.select(Guest).join(Room)).sql

    # 3. Partial index (where_sql is not None) must NOT satisfy an unindexed FK:
    fk_partial_only = ResolvedForeignKey(
        name="fk_room_partial_guest",
        columns=("dormitory_id", "room_category_type_id"),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id", "species_type_id"),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (fk_partial_only,))
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Guest).join(Room))

    # 4. Composite FK starting with a 1-col unique=True column (Guest.email) is NOT fully indexed:
    fk_comp_with_unique_lead = ResolvedForeignKey(
        name="fk_guest_email_first_region",
        columns=("email", "first_name"),
        ref_schema=Region.__pg_schema__,
        ref_table=Region.__pg_table__,
        ref_columns=("code", "name"),
        auto_index=False,
    )
    monkeypatch.setattr(Guest, "__pg_resolved_fks__", (fk_comp_with_unique_lead,))
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Region).join(Guest))


def test_multi_hop_using_collision_falls_back_to_on() -> None:
    # Room -> RoomAssignment via USING (room_id) coalesces room_id, so Task may also use USING.
    q_coalesced = pg.select(Room).join(RoomAssignment).join(Task)
    sql_coalesced = pg.compile(q_coalesced).sql
    assert "JOIN desk.room_assignment USING (room_id)" in sql_coalesced
    assert "JOIN ops.task USING (room_id)" in sql_coalesced

    # When Room -> RoomAssignment uses ON (not USING), room_id exists on both tables without
    # coalescing, so joining Task via USING would trigger PG 42702 and must fall back to ON.
    q_on = (
        pg.select(Room).join(RoomAssignment, on=Room.room_id == RoomAssignment.room_id).join(Task)
    )
    sql_on = pg.compile(q_on).sql
    assert "JOIN ops.task ON room.room_id = task.room_id" in sql_on

    with pytest.raises(pg.JoinLintError, match=r"JoinLint\(require_using=True\)"):
        (
            pg.select(Room)
            .join(RoomAssignment, on=Room.room_id == RoomAssignment.room_id)
            .join(Task, require_using=True)
        )


def test_multi_arg_select_raises_guided_query_build_error() -> None:
    multi_select: Any = pg.select
    with pytest.raises(
        pg.QueryBuildError,
        match=r"pg\.select\(Guest\)\.columns\(Guest\.email, Guest\.first_name\)",
    ):
        multi_select(Guest.email, Guest.first_name)

    with pytest.raises(pg.QueryBuildError, match=r"pg\.select_expr"):
        multi_select(Guest.email, pg.func("upper", Guest.first_name))

    with pytest.raises(pg.QueryBuildError, match=r"pg\.select_expr"):
        multi_select(Guest, Booking)


def test_query_guardrails_cti_insert_many_copy_to_and_subquery_ctes() -> None:
    from pgdorm.query import compile_copy_to

    # Table and joined-Select compile_copy_to resolve joined columns cleanly.
    copy_tbl_sql, tbl_specs = compile_copy_to(Room)
    assert copy_tbl_sql.startswith("COPY ops.room (")
    assert any(n == "room_id" for n, _ in tbl_specs)
    copy_join_sql, join_specs = compile_copy_to(
        pg.select(Room).join(Dormitory).columns(Room.room_id, Dormitory.code)
    )
    assert "COPY (SELECT" in copy_join_sql
    assert [n for n, _ in join_specs] == ["room_id", "code"]

    # CTI insert_many with disjoint discriminator (CleaningTask) and without (GenCtiChild).
    task = CleaningTask(room_id=1, summary="sweep", extra_towels=2, peanut_refill_kg=3)
    cti_ret = pg.compile(pg.insert_many(CleaningTask, [task]).returning(CleaningTask))
    assert "WITH _pgdorm_cti_0 AS" in cti_ret.sql
    assert "row_number() OVER () AS _ord" in cti_ret.sql
    assert "JOIN _pgdorm_cti_1 USING (task_id)" in cti_ret.sql

    cti_plain = pg.compile(pg.insert_many(GenCtiChild, [GenCtiChild(x=1, y=2)]))
    assert "INSERT INTO public.gen_cti_child" in cti_plain.sql
    with pytest.raises(ValueError, match="ON CONFLICT is not supported on multi-table CTI"):
        pg.compile(
            pg.insert_many(CleaningTask, [task]).on_conflict_do_nothing(CleaningTask.task_id)
        )

    # Merge with STI variant source filters the source relation cleanly.
    merge_sti = pg.compile(
        pg.merge(Booking)
        .using(CardPayment)
        .on((Booking.booking_id, CardPayment.booking_id))
        .when_matched_update(Booking.reference_code.to(pg.lit("X")))
    )
    assert "USING (\nSELECT" in merge_sti.sql
    assert "payment_method_type_id" in merge_sti.sql

    # Explicit on= with require_using=True raises JoinLintError.
    with pytest.raises(pg.JoinLintError, match=r"require_using=True"):
        pg.select(Room).join(
            Dormitory, on=Room.dormitory_id == Dormitory.dormitory_id, require_using=True
        )

    # Unbound read CTE inside EXISTS subquery is hoisted automatically.
    vip = pg.cte("vip", pg.select(Guest).columns(Guest.guest_id).where(Guest.peanut_points > 10))
    ex_sql = pg.compile(
        pg.select(Booking).where(
            pg.exists(
                pg.select(vip)
                .columns(vip.col("guest_id"))
                .where(vip.col("guest_id") == Booking.primary_guest_id)
            )
        )
    ).sql
    assert ex_sql.startswith("WITH vip AS")
    assert "EXISTS" in ex_sql
