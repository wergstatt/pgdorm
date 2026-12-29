from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import Col, Table
from pgdorm.testing import PgContainerInfo, TestDB, create, make_factory
from pgdorm.types import CustomType
from tests.test_support.dorm import Guest, Region
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_date_subtraction_and_column_alias_projection(dorm_db: TestDB) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "Ada", "birth_date": date(2026, 1, 5)},
            {"first_name": "Grace", "birth_date": date(2026, 1, 3)},
        ],
    )
    cost_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.first_name.alias("fname"),
            ((Guest.birth_date - pgd.lit(date(2026, 1, 1))) * 25).alias("cost"),
        )
        .order_by(Guest.first_name.asc())
    )
    assert cost_rows == [("Ada", 100), ("Grace", 50)]


async def test_reverse_arithmetic_extract_and_sql_cast_spellings(dorm_db: TestDB) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"peanut_points": 10, "birth_date": date(2025, 3, 15)},
            {"peanut_points": 30, "birth_date": date(2026, 7, 20)},
            {"peanut_points": 20, "birth_date": date(2026, 1, 5)},
        ],
    )

    rsub_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(100 - Guest.peanut_points)
        .where((Guest.peanut_points + 5).in_any([15, 25]))
        .order_by(Guest.peanut_points.asc())
    )
    assert rsub_rows == [(90,), (80,)]

    years = await dorm_db.all(
        pgd.select(Guest)
        .columns(pgd.fn.extract(pgd.enums.ExtractField.YEAR, Guest.birth_date))
        .distinct()
        .order_by(pgd.fn.extract(pgd.enums.ExtractField.YEAR, Guest.birth_date).asc())
    )
    assert years == [(Decimal(2025),), (Decimal(2026),)]

    cast_row = await dorm_db.one(
        pgd.select(Guest)
        .columns(
            pgd.cast(Guest.peanut_points, "integer", returns=int),
            pgd.cast(Guest.peanut_points, "double precision", returns=float),
        )
        .where(Guest.peanut_points == 30)
    )
    assert cast_row == (30, 30.0)


async def test_leading_underscore_column_roundtrip(dorm_db: TestDB) -> None:
    await create(dorm_db, Region, name="user:anne")
    reg = await dorm_db.one(pgd.select(Region))
    assert reg.name == "user:anne"


async def test_custom_pg_enum_in_any_array_cast(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        "CREATE TYPE job_state AS ENUM ('queued', 'running', 'done');",
    )

    class JobRun(Table, schema="public"):
        job_run_id: Col[int] = pgd.pk()
        state: Col[Annotated[str, CustomType(pg_type="job_state")]]

    await pg_db.create_all(JobRun)
    await pg_db.execute(
        pgd.insert_many(
            JobRun,
            [
                JobRun(state="queued"),
                JobRun(state="running"),
                JobRun(state="done"),
            ],
        )
    )
    active = await pg_db.all(
        pgd.select(JobRun)
        .where(JobRun.state.in_any(["queued", "running"]))
        .order_by(JobRun.job_run_id.asc())
    )
    assert [r.state for r in active] == ["queued", "running"]


async def test_select_except_live_execution(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [
            Region(code="N1", name="North Wing"),
            Region(code="S1", name="South Wing"),
        ]
    )
    rows = await dorm_db.all(
        pgd.select(Region)
        .select_except(Region.region_id, Region.parent_region_id)
        .order_by(Region.code.asc())
    )
    assert rows == [("N1", "North Wing"), ("S1", "South Wing")]


async def test_ltree_operators_live_execution(pg_db: TestDB) -> None:
    await pgdm.upgrade_schema(
        pg_db,
        [
            pgdm.Migration(
                version=pgdm.new_migration_version(),
                title="enable_ltree",
                ops=(pgdm.CreateExtension(name="ltree"),),
            )
        ],
    )
    root = pgd.cast(pgd.lit("Top.Science"), "ltree", returns=str)
    leaf = pgd.cast(pgd.lit("Top.Science.Astronomy"), "ltree", returns=str)
    anc, desc, matched, joined = await pg_db.one(
        pgd.select_expr(
            root.ltree_ancestor_of("Top.Science.Astronomy"),
            leaf.ltree_descendant_of("Top.Science"),
            leaf.ltree_match("*.Science.*"),
            pgd.cast(root.ltree_concat("Physics"), str),
        )
    )
    assert anc is True
    assert desc is True
    assert matched is True
    assert joined == "Top.Science.Physics"


async def test_none_operand_sibling_pg_type_in_coalesce_nullif_greatest_least_case(
    dorm_db: TestDB,
) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "Ada", "peanut_points": 10, "birth_date": date(2026, 4, 1)},
            {"first_name": "Grace", "peanut_points": 0, "birth_date": None},
        ],
    )

    fallback_day = date(2026, 1, 1)
    rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.first_name,
            pgd.fn.coalesce(None, Guest.peanut_points),
            pgd.fn.coalesce(None, Guest.birth_date, fallback_day),
            pgd.fn.nullif(Guest.peanut_points, None),
            pgd.fn.nullif(None, Guest.peanut_points),
            pgd.fn.greatest(None, Guest.peanut_points, 5),
            pgd.fn.least(None, Guest.peanut_points, 5),
            pgd.case((Guest.peanut_points == 0, None), else_=Guest.peanut_points),
            pgd.case((Guest.peanut_points > 5, Guest.peanut_points), else_=None),
        )
        .order_by(Guest.first_name.asc())
    )
    assert rows == [
        ("Ada", 10, date(2026, 4, 1), 10, None, 10, 5, 10, 10),
        ("Grace", 0, fallback_day, 0, None, 5, 0, None, None),
    ]


async def test_fn_round_lower_upper_ntile_nth_value_live(dorm_db: TestDB) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "Ada", "peanut_points": 10},
            {"first_name": "Grace", "peanut_points": 20},
            {"first_name": "Maya", "peanut_points": 30},
            {"first_name": "Oskar", "peanut_points": 40},
        ],
    )
    full_frame = pgd.fn.rows_between(
        pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
        pgd.enums.FrameBoundKind.UNBOUNDED_FOLLOWING,
    )
    price = pgd.lit(Decimal("12.345"))
    ratio = pgd.lit(2.7)
    rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            pgd.fn.lower(Guest.first_name),
            pgd.fn.upper(Guest.first_name),
            pgd.fn.round(price, 2),
            pgd.fn.round(price),
            pgd.fn.round(ratio),
            pgd.fn.round(Guest.peanut_points, 0),
            pgd.fn.ntile(2).over(order_by=Guest.peanut_points.asc()),
            pgd.fn.nth_value(Guest.first_name, 2).over(
                order_by=Guest.peanut_points.asc(), frame=full_frame
            ),
        )
        .order_by(Guest.peanut_points.asc())
    )
    assert rows == [
        ("ada", "ADA", Decimal("12.35"), Decimal(12), 3.0, Decimal(10), 1, "Grace"),
        ("grace", "GRACE", Decimal("12.35"), Decimal(12), 3.0, Decimal(20), 1, "Grace"),
        ("maya", "MAYA", Decimal("12.35"), Decimal(12), 3.0, Decimal(30), 2, "Grace"),
        ("oskar", "OSKAR", Decimal("12.35"), Decimal(12), 3.0, Decimal(40), 2, "Grace"),
    ]
    assert type(rows[0][2]) is Decimal
    assert type(rows[0][4]) is float
    assert type(rows[0][6]) is int

    with pytest.raises(pgd.errors.QueryBuildError, match=r"cast to numeric"):
        pgd.fn.round(pgd.lit(3.14159), 2)  # ty: ignore[no-matching-overload]


async def test_all_zero_arg_fn_helpers_and_range_bounds_live(dorm_db: TestDB) -> None:
    # Every 0-arg scalar/niladic helper in pgd.fn (+ uuidv4/uuidv7) executes cleanly in select_expr
    row = await dorm_db.one(
        pgd.select_expr(
            pgd.fn.now(),
            pgd.fn.current_date(),
            pgd.fn.current_user(),
            pgd.fn.session_user(),
            pgd.fn.current_role(),
            pgd.fn.current_schema(),
            pgd.fn.current_catalog(),
            pgd.fn.count(),
            pgd.uuidv4(),
            pgd.uuidv7(),
        )
    )
    assert isinstance(row[0], datetime)
    assert isinstance(row[1], date)
    for idx in (2, 3, 4, 6):
        assert isinstance(row[idx], str)
        assert row[idx]
    assert row[5] is None or isinstance(row[5], str)
    assert row[7] == 1
    assert isinstance(row[8], UUID)
    assert row[8].version == 4
    assert isinstance(row[9], UUID)
    assert row[9].version == 7

    # Range .lower_bound() / .upper_bound() across daterange, tstzrange, int8range, multirange
    t0 = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    t1 = datetime(2026, 5, 2, 12, 0, tzinfo=UTC)
    d_range = pgd.lit(pgd.types.Range(date(2026, 6, 1), date(2026, 6, 5)), pg_type="daterange")
    ts_range = pgd.lit(pgd.types.Range(t0, t1), pg_type="tstzrange")
    i8_range = pgd.lit(pgd.types.Range(10, 20), pg_type="int8range")
    empty_range = pgd.lit(pgd.types.Range(empty=True), pg_type="daterange")
    d_multi = pgd.lit(
        [
            pgd.types.Range(date(2026, 6, 1), date(2026, 6, 3)),
            pgd.types.Range(date(2026, 6, 10), date(2026, 6, 15)),
        ],
        pg_type="datemultirange",
    )
    i4_multi = pgd.lit(
        [pgd.types.Range(1, 5), pgd.types.Range(10, 20)],
        pg_type="int4multirange",
    )
    bounds = await dorm_db.one(
        pgd.select_expr(
            d_range.lower_bound(),
            d_range.upper_bound(),
            ts_range.lower_bound(),
            ts_range.upper_bound(),
            i8_range.lower_bound(),
            i8_range.upper_bound(),
            empty_range.lower_bound(),
            d_multi.lower_bound(),
            d_multi.upper_bound(),
            i4_multi.lower_bound(),
            i4_multi.upper_bound(),
        )
    )
    assert bounds == (
        date(2026, 6, 1),
        date(2026, 6, 5),
        t0,
        t1,
        10,
        20,
        None,
        date(2026, 6, 1),
        date(2026, 6, 15),
        1,
        20,
    )
