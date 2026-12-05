from datetime import date
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, CustomType, Table
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class Booking(Table, schema="public"):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    guest_name: Col[str]
    start_date: Col[date]
    end_date: Col[date]


class MetricSample(Table, schema="public"):
    metric_sample_id: Col[int] = pg.pk(default=pg.identity())
    kind: Col[str]
    score: Col[int]
    day: Col[date]


class AccessTuple(Table, schema="public"):
    access_tuple_id: Col[int] = pg.pk(default=pg.identity())
    subject_user: Col[str]


async def test_date_subtraction_and_column_alias_projection(pg_db: TestDB) -> None:
    await pg_db.create_all(Booking)
    await pg_db.execute(
        pg.insert_many(
            Booking,
            [
                Booking(guest_name="Ada", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)),
                Booking(guest_name="Grace", start_date=date(2026, 1, 1), end_date=date(2026, 1, 3)),
            ],
        )
    )
    cost_rows = await pg_db.all(
        pg.select(Booking)
        .columns(
            Booking.guest_name.alias("fname"),
            ((Booking.end_date - Booking.start_date) * 25).alias("cost"),
        )
        .order_by(Booking.guest_name.asc())
    )
    assert cost_rows == [("Ada", 100), ("Grace", 50)]


async def test_reverse_arithmetic_extract_and_sql_cast_spellings(pg_db: TestDB) -> None:
    await pg_db.create_all(MetricSample)
    await pg_db.insert_many(
        [
            MetricSample(kind="a", score=10, day=date(2025, 3, 15)),
            MetricSample(kind="a", score=30, day=date(2026, 7, 20)),
            MetricSample(kind="b", score=20, day=date(2026, 1, 5)),
        ]
    )

    rsub_rows = await pg_db.all(
        pg.select(MetricSample)
        .columns(100 - MetricSample.score)
        .where((MetricSample.score + 5).in_any([15, 25]))
        .order_by(MetricSample.score.asc())
    )
    assert rsub_rows == [(90,), (80,)]

    years = await pg_db.all(
        pg.select(MetricSample)
        .columns(pg.extract(pg.enums.ExtractField.YEAR, MetricSample.day))
        .distinct()
        .order_by(pg.extract(pg.enums.ExtractField.YEAR, MetricSample.day).asc())
    )
    assert years == [(Decimal(2025),), (Decimal(2026),)]

    cast_row = await pg_db.one(
        pg.select(MetricSample)
        .columns(
            pg.cast(MetricSample.score, "integer", returns=int),
            pg.cast(MetricSample.score, "double precision", returns=float),
        )
        .where(MetricSample.score == 30)
    )
    assert cast_row == (30, 30.0)


async def test_leading_underscore_column_roundtrip(pg_db: TestDB) -> None:
    await pg_db.create_all(AccessTuple)
    await pg_db.execute(pg.insert(AccessTuple).values(AccessTuple(subject_user="user:anne")))
    tup = await pg_db.one(pg.select(AccessTuple))
    assert tup.subject_user == "user:anne"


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
