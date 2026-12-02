from datetime import UTC, date, datetime, timedelta

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.testing import TestDB

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class WorkflowDag(Table, strict_pk=False):
    dag_id: Col[str] = pg.pk()
    is_paused: Col[bool]


class TaskRun(Table):
    task_run_id: Col[int] = pg.pk(default=pg.identity())
    dag_id: Col[str]
    run_after: Col[datetime] = pg.col(default=pg.now())


class ClubMember(Table):
    club_member_id: Col[int] = pg.pk(default=pg.identity())
    firstname: Col[str]
    surname: Col[str]
    slots: Col[int]


class MetricSample(Table):
    metric_sample_id: Col[int] = pg.pk(default=pg.identity())
    kind: Col[str]
    score: Col[int]
    day: Col[date]


async def test_correlated_exists_filters_unaliased_outer_rows_with_now(pg_db: TestDB) -> None:
    await pg_db.create_all(WorkflowDag, TaskRun)
    await pg_db.execute(
        pg.insert_many(WorkflowDag, [WorkflowDag(dag_id="active_dag", is_paused=False)])
    )
    past = datetime.now(UTC) - timedelta(hours=1)
    future = datetime.now(UTC) + timedelta(hours=1)
    await pg_db.execute(
        pg.insert_many(
            TaskRun,
            [
                TaskRun(dag_id="active_dag", run_after=past),
                TaskRun(dag_id="orphan_dag", run_after=past),
                TaskRun(dag_id="active_dag", run_after=future),
            ],
        )
    )

    rows = await pg_db.all(
        pg.select(TaskRun).where(
            pg.exists(pg.select(WorkflowDag).where(WorkflowDag.dag_id == TaskRun.dag_id))
            & (TaskRun.run_after <= pg.now())
        )
    )
    assert len(rows) == 1
    assert rows[0].dag_id == "active_dag"


async def test_group_by_expression_and_window_order_by_aggregate_nulls_first(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(ClubMember)
    await pg_db.execute(
        pg.insert_many(
            ClubMember,
            [
                ClubMember(firstname="Ada", surname="Lovelace", slots=4),
                ClubMember(firstname="Grace", surname="Hopper", slots=10),
            ],
        )
    )
    member_name = ClubMember.firstname.concat(" ").concat(ClubMember.surname).alias("member")
    total_slots = pg.sum(ClubMember.slots).alias("total")
    rk = pg.rank().over(order_by=[total_slots.desc(nulls_first=True)]).alias("rk")
    grouped = await pg_db.all(
        pg.select(ClubMember)
        .columns(member_name, total_slots, rk)
        .group_by(member_name)
        .order_by(total_slots.desc(nulls_first=True))
    )
    assert grouped == [
        ("Grace Hopper", 10, 1),
        ("Ada Lovelace", 4, 2),
    ]


async def test_select_distinct_and_distinct_on(pg_db: TestDB) -> None:
    await pg_db.create_all(MetricSample)
    await pg_db.insert_many(
        [
            MetricSample(kind="a", score=10, day=date(2025, 3, 15)),
            MetricSample(kind="a", score=30, day=date(2026, 7, 20)),
            MetricSample(kind="b", score=20, day=date(2026, 1, 5)),
        ]
    )

    kinds = await pg_db.all(
        pg.select(MetricSample)
        .columns(MetricSample.kind)
        .distinct()
        .order_by(MetricSample.kind.asc())
    )
    assert kinds == [("a",), ("b",)]

    top_per_kind = await pg_db.all(
        pg.select(MetricSample)
        .columns(MetricSample.kind, MetricSample.score)
        .distinct(MetricSample.kind)
        .order_by(MetricSample.kind.asc(), MetricSample.score.desc())
    )
    assert top_per_kind == [("a", 30), ("b", 20)]
