from datetime import date
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col, CustomType, Table
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Guest, Region
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_date_subtraction_and_column_alias_projection(dorm_db: TestDB) -> None:
    await dorm_db.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="ada@dorm.test",
                    first_name="Ada",
                    last_name="Tusk",
                    birth_date=date(2026, 1, 5),
                ),
                Guest(
                    email="grace@dorm.test",
                    first_name="Grace",
                    last_name="Tusk",
                    birth_date=date(2026, 1, 3),
                ),
            ],
        )
    )
    cost_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(
            Guest.first_name.alias("fname"),
            ((Guest.birth_date - pg.lit(date(2026, 1, 1))) * 25).alias("cost"),
        )
        .order_by(Guest.first_name.asc())
    )
    assert cost_rows == [("Ada", 100), ("Grace", 50)]


async def test_reverse_arithmetic_extract_and_sql_cast_spellings(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [
            Guest(
                email="a1@dorm.test",
                first_name="a",
                last_name="One",
                peanut_points=10,
                birth_date=date(2025, 3, 15),
            ),
            Guest(
                email="a2@dorm.test",
                first_name="a",
                last_name="Two",
                peanut_points=30,
                birth_date=date(2026, 7, 20),
            ),
            Guest(
                email="b1@dorm.test",
                first_name="b",
                last_name="One",
                peanut_points=20,
                birth_date=date(2026, 1, 5),
            ),
        ]
    )

    rsub_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(100 - Guest.peanut_points)
        .where((Guest.peanut_points + 5).in_any([15, 25]))
        .order_by(Guest.peanut_points.asc())
    )
    assert rsub_rows == [(90,), (80,)]

    years = await dorm_db.all(
        pg.select(Guest)
        .columns(pg.extract(pg.enums.ExtractField.YEAR, Guest.birth_date))
        .distinct()
        .order_by(pg.extract(pg.enums.ExtractField.YEAR, Guest.birth_date).asc())
    )
    assert years == [(Decimal(2025),), (Decimal(2026),)]

    cast_row = await dorm_db.one(
        pg.select(Guest)
        .columns(
            pg.cast(Guest.peanut_points, "integer", returns=int),
            pg.cast(Guest.peanut_points, "double precision", returns=float),
        )
        .where(Guest.peanut_points == 30)
    )
    assert cast_row == (30, 30.0)


async def test_leading_underscore_column_roundtrip(dorm_db: TestDB) -> None:
    await dorm_db.execute(pg.insert(Region).values(Region(code="U1", name="user:anne")))
    reg = await dorm_db.one(pg.select(Region))
    assert reg.name == "user:anne"


async def test_custom_pg_enum_in_any_array_cast(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    load_sql_schema(
        pg_db,
        pg_info,
        "CREATE TYPE job_state AS ENUM ('queued', 'running', 'done');",
    )

    class JobRun(Table, schema="public"):
        job_run_id: Col[int] = pg.pk(default=pg.identity())
        state: Col[Annotated[str, CustomType(pg_type="job_state")]]

    await pg_db.create_all(JobRun)
    await pg_db.execute(
        pg.insert_many(
            JobRun,
            [
                JobRun(state="queued"),
                JobRun(state="running"),
                JobRun(state="done"),
            ],
        )
    )
    active = await pg_db.all(
        pg.select(JobRun)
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
        pg.select(Region)
        .select_except(Region.region_id, Region.parent_region_id)
        .order_by(Region.code.asc())
    )
    assert rows == [("N1", "North Wing"), ("S1", "South Wing")]


async def test_ltree_operators_live_execution(pg_db: TestDB) -> None:
    await pgm.upgrade_schema(
        pg_db,
        [
            pgm.Migration(
                version=pgm.new_migration_version(),
                title="enable_ltree",
                ops=(pgm.CreateExtension(name="ltree"),),
            )
        ],
    )
    root = pg.cast(pg.lit("Top.Science"), "ltree")
    leaf = pg.cast(pg.lit("Top.Science.Astronomy"), "ltree")
    anc, desc, matched, joined = await pg_db.one(
        pg.select_expr(
            root.ltree_ancestor_of("Top.Science.Astronomy"),
            leaf.ltree_descendant_of("Top.Science"),
            leaf.ltree_match("*.Science.*"),
            pg.cast(root.ltree_concat("Physics"), "text"),
        )
    )
    assert anc is True
    assert desc is True
    assert matched is True
    assert joined == "Top.Science.Physics"
