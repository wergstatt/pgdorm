"""Live-PG 18 Hypothesis differential oracle for compositional query expressions."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm as pg
from pgdorm import Col, CustomType, Table
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_ENUM_NAME = "oracle_job_state"


class OracleDept(Table, schema="public"):
    oracle_dept_id: Col[int] = pg.pk(default=pg.identity())
    dept_id: Col[str] = pg.col(unique=True)
    active: Col[bool]


class OracleTask(Table, schema="public"):
    oracle_task_id: Col[int] = pg.pk(default=pg.identity())
    task_id: Col[int] = pg.col(default=0)
    dept_id: Col[str]
    owner: Col[str]
    score: Col[int | None]
    state: Col[Annotated[str, CustomType(pg_type=_ENUM_NAME)]]
    start_date: Col[date]
    end_date: Col[date]
    run_after: Col[datetime]


@dataclass(frozen=True, kw_only=True, slots=True)
class TaskRow:
    dept_id: str
    owner: str
    score: int | None
    state: str
    start_date: date
    end_date: date
    run_after: datetime


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryCase:
    min_score: int
    negate_exists: bool
    only_past: bool
    states: tuple[str, ...]
    use_or_branch: bool
    multiplier: int


_QUERY_CASE_ST = st.builds(
    QueryCase,
    min_score=st.integers(min_value=0, max_value=25),
    negate_exists=st.booleans(),
    only_past=st.booleans(),
    states=st.lists(
        st.sampled_from(["queued", "running", "done"]),
        min_size=1,
        max_size=3,
        unique=True,
    ).map(tuple),
    use_or_branch=st.booleans(),
    multiplier=st.integers(min_value=1, max_value=20),
)

_SEEDED_BY_SCHEMA: dict[str, tuple[datetime, dict[str, bool], list[TaskRow]]] = {}


def _seed_rows(now_utc: datetime) -> tuple[dict[str, bool], list[TaskRow]]:
    depts = {"eng": True, "ops": False}
    past = now_utc - timedelta(hours=2)
    future = now_utc + timedelta(hours=2)
    tasks = [
        TaskRow(
            dept_id="eng",
            owner="ada",
            score=10,
            state="queued",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 5),
            run_after=past,
        ),
        TaskRow(
            dept_id="eng",
            owner="ada",
            score=20,
            state="running",
            start_date=date(2026, 1, 2),
            end_date=date(2026, 1, 8),
            run_after=past,
        ),
        TaskRow(
            dept_id="ops",
            owner="grace",
            score=None,
            state="done",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 4),
            run_after=past,
        ),
        TaskRow(
            dept_id="orphan",
            owner="linus",
            score=15,
            state="running",
            start_date=date(2026, 1, 3),
            end_date=date(2026, 1, 10),
            run_after=future,
        ),
    ]
    return depts, tasks


async def _ensure_seeded(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> tuple[datetime, dict[str, bool], list[TaskRow]]:
    cached = _SEEDED_BY_SCHEMA.get(pg_db.schema)
    if cached is not None:
        return cached
    load_sql_schema(
        pg_db,
        pg_info,
        f"CREATE TYPE {_ENUM_NAME} AS ENUM ('queued', 'running', 'done');",
    )
    await pg_db.create_all(OracleDept, OracleTask)
    now_utc = datetime.now(UTC)
    depts, tasks = _seed_rows(now_utc)
    await pg_db.execute(
        pg.insert_many(
            OracleDept,
            [OracleDept(dept_id=k, active=v) for k, v in depts.items()],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            OracleTask,
            [
                OracleTask(
                    dept_id=t.dept_id,
                    owner=t.owner,
                    score=t.score,
                    state=t.state,
                    start_date=t.start_date,
                    end_date=t.end_date,
                    run_after=t.run_after,
                )
                for t in tasks
            ],
        )
    )
    state = (now_utc, depts, tasks)
    _SEEDED_BY_SCHEMA[pg_db.schema] = state
    return state


def _eval_predicate(
    row: TaskRow, depts: dict[str, bool], case: QueryCase, now_utc: datetime
) -> bool:
    has_dept = row.dept_id in depts
    exists_ok = (not has_dept) if case.negate_exists else has_dept
    state_ok = row.state in case.states
    time_ok = (row.run_after <= now_utc) if case.only_past else (row.run_after > now_utc)
    score_ok = row.score is not None and row.score >= case.min_score
    if case.use_or_branch:
        return (exists_ok and state_ok) or (score_ok and time_ok)
    return exists_ok and state_ok and time_ok


def _reference_group_rank(
    tasks: list[TaskRow], states: tuple[str, ...]
) -> list[tuple[str, int | None, int]]:
    buckets: dict[str, int | None] = {}
    for t in tasks:
        if t.state not in states:
            continue
        key = f"{t.owner}:{t.dept_id}"
        if t.score is not None:
            buckets[key] = (buckets.get(key) or 0) + t.score
        else:
            buckets.setdefault(key, None)

    ordered = sorted(
        buckets.items(),
        key=lambda kv: (kv[1] is not None, -(kv[1] or 0), kv[0]),
    )
    result: list[tuple[str, int | None, int]] = []
    for idx, (k, val) in enumerate(ordered):
        rank = result[-1][2] if idx > 0 and ordered[idx - 1][1] == val else idx + 1
        result.append((k, val, rank))
    return result


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_QUERY_CASE_ST)
async def test_expr_oracle_property_suite(
    pg_db: TestDB, pg_info: PgContainerInfo, case: QueryCase
) -> None:
    now_utc, depts, tasks = await _ensure_seeded(pg_db, pg_info)

    sub = pg.select(OracleDept).where(OracleDept.dept_id == OracleTask.dept_id)
    exists_expr = ~pg.exists(sub) if case.negate_exists else pg.exists(sub)
    state_expr = OracleTask.state.in_any(list(case.states))
    time_expr = (
        OracleTask.run_after <= pg.now() if case.only_past else OracleTask.run_after > pg.now()
    )
    score_expr = OracleTask.score >= case.min_score
    pred = (
        (exists_expr & state_expr) | (score_expr & time_expr)
        if case.use_or_branch
        else (exists_expr & state_expr & time_expr)
    )

    # 1. Predicate + date arithmetic oracle
    actual_rows = await pg_db.all(
        pg.select(OracleTask)
        .columns(
            OracleTask.owner.alias("owner"),
            ((OracleTask.end_date - OracleTask.start_date) * case.multiplier).alias("weighted"),
        )
        .where(pred)
        .order_by(OracleTask.oracle_task_id.asc())
    )
    expected_rows = [
        (t.owner, (t.end_date - t.start_date).days * case.multiplier)
        for t in tasks
        if _eval_predicate(t, depts, case, now_utc)
    ]
    assert actual_rows == expected_rows

    # 2. GROUP BY literal-bearing expr + window ORDER BY over aggregate
    label = OracleTask.owner.concat(":").concat(OracleTask.dept_id).alias("lbl")
    total = pg.sum(OracleTask.score).alias("total")
    rk = pg.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    grouped = await pg_db.all(
        pg.select(OracleTask)
        .columns(label, total, rk)
        .where(state_expr)
        .group_by(label)
        .order_by(total.desc(nulls_first=True), label.asc())
    )
    assert grouped == _reference_group_rank(tasks, case.states)
