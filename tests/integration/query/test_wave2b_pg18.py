from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, CustomType, Table
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class W2bDag(Table, strict_pk=False):
    dag_id: Col[str] = pg.pk()
    is_paused: Col[bool]


class W2bTaskInstance(Table, strict_pk=False):
    task_instance_id: Col[int] = pg.pk(default=pg.identity())
    dag_id: Col[str]
    run_after: Col[datetime] = pg.col(default=pg.now())


class W2bMember(Table, strict_pk=False):
    member_id: Col[int] = pg.pk(default=pg.identity())
    firstname: Col[str]
    surname: Col[str]
    slots: Col[int]
    start_date: Col[date]
    end_date: Col[date]


class W2bTuple(Table, strict_pk=False):
    w2b_tuple_id: Col[int] = pg.pk(default=pg.identity())
    _user: Col[str]


async def test_wave2b_pg18_exists_groupby_window_arith_now_underscore(pg_db: TestDB) -> None:
    await pg_db.create_all(W2bDag, W2bTaskInstance, W2bMember, W2bTuple)

    await pg_db.execute(pg.insert_many(W2bDag, [W2bDag(dag_id="active_dag", is_paused=False)]))
    past = datetime.now(UTC) - timedelta(hours=1)
    future = datetime.now(UTC) + timedelta(hours=1)
    await pg_db.execute(
        pg.insert_many(
            W2bTaskInstance,
            [
                W2bTaskInstance(dag_id="active_dag", run_after=past),
                W2bTaskInstance(dag_id="orphan_dag", run_after=past),
                W2bTaskInstance(dag_id="active_dag", run_after=future),
            ],
        )
    )

    # #17: Correlated EXISTS over unaliased tables must filter (not tautology)
    # #21: pg.now() in expression
    rows = await pg_db.all(
        pg.select(W2bTaskInstance).where(
            pg.exists(pg.select(W2bDag).where(W2bDag.dag_id == W2bTaskInstance.dag_id))
            & (W2bTaskInstance.run_after <= pg.now())
        )
    )
    assert len(rows) == 1
    assert rows[0].dag_id == "active_dag"

    # #3: GROUP BY expression with literal + #2/#20: window ORDER BY agg + NULLS FIRST
    # #5: Col.alias + #6: (date - date) * 25
    await pg_db.execute(
        pg.insert_many(
            W2bMember,
            [
                W2bMember(
                    firstname="Ada",
                    surname="Lovelace",
                    slots=4,
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 5),
                ),
                W2bMember(
                    firstname="Grace",
                    surname="Hopper",
                    slots=10,
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 3),
                ),
            ],
        )
    )
    member_name = W2bMember.firstname.concat(" ").concat(W2bMember.surname).alias("member")
    total_slots = pg.sum(W2bMember.slots).alias("total")
    rk = pg.rank().over(order_by=[total_slots.desc(nulls_first=True)]).alias("rk")
    grouped = await pg_db.all(
        pg.select(W2bMember)
        .columns(member_name, total_slots, rk)
        .group_by(member_name)
        .order_by(total_slots.desc(nulls_first=True))
    )
    assert grouped == [
        ("Grace Hopper", 10, 1),
        ("Ada Lovelace", 4, 2),
    ]

    cost_rows = await pg_db.all(
        pg.select(W2bMember)
        .columns(
            W2bMember.firstname.alias("fname"),
            ((W2bMember.end_date - W2bMember.start_date) * 25).alias("cost"),
        )
        .order_by(W2bMember.firstname.asc())
    )
    assert cost_rows == [("Ada", 100), ("Grace", 50)]

    # #42: leading-underscore column
    await pg_db.execute(pg.insert(W2bTuple).values(W2bTuple(_user="user:anne")))
    tup = await pg_db.one(pg.select(W2bTuple))
    assert tup._user == "user:anne"


async def test_wave2b_pg18_custom_enum_array_paths_bug_33(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    enum_name = "w2b_task_state"
    load_sql_schema(
        pg_db,
        pg_info,
        f"CREATE TYPE {enum_name} AS ENUM ('queued', 'running', 'done');",
    )

    class W2bEnumJob(Table, strict_pk=False):
        w2b_enum_job_id: Col[int] = pg.pk(default=pg.identity())
        state: Col[Annotated[str, CustomType(pg_type=enum_name)]]

    await pg_db.create_all(W2bEnumJob)

    await pg_db.execute(
        pg.insert_many(
            W2bEnumJob,
            [
                W2bEnumJob(state="queued"),
                W2bEnumJob(state="running"),
                W2bEnumJob(state="done"),
            ],
        )
    )
    active = await pg_db.all(
        pg.select(W2bEnumJob)
        .where(W2bEnumJob.state.in_any(["queued", "running"]))
        .order_by(W2bEnumJob.w2b_enum_job_id.asc())
    )
    assert [r.state for r in active] == ["queued", "running"]
