"""Unit tests for violating-row constraint pre-checks and failed-validation cleanup."""

import importlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm

pytestmark = pytest.mark.unit


def _pg_err(sqlstate: str, msg: str = "constraint violated") -> pgd.errors.PostgresError:
    err_mod = importlib.import_module("pgdorm.runtime._primitives._errors")
    return pgd.errors.PostgresError(
        msg, fields=err_mod.PgErrorFields(sqlstate=sqlstate, message=msg)
    )


class _FakeHandle:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class _FakePipe:
    def __init__(self, pool: _RecordingPool) -> None:
        self._pool = pool

    def add(self, stmt: object) -> _FakeHandle:
        self._pool.added_stmts.append(stmt)
        return _FakeHandle([])

    def _enqueue(self, _stmt: object, cq: object, *, with_handle: bool = True) -> _FakeHandle:
        sql = getattr(cq, "sql", str(cq))
        self._pool.enqueued_sql.append(sql)
        if self._pool.drop_exc is not None and "DROP CONSTRAINT" in sql:
            raise self._pool.drop_exc
        if with_handle:
            return _FakeHandle(self._pool.precheck_rows)
        return _FakeHandle([])


class _FakeTx:
    def __init__(self, pool: _RecordingPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def pipeline(self, *, commit: bool = False) -> AsyncGenerator[_FakePipe]:
        _ = commit
        yield _FakePipe(self._pool)


class _RecordingPool(pgd.Pool):
    def __init__(
        self,
        *,
        precheck_rows: list[object] | None = None,
        drop_exc: Exception | None = None,
    ) -> None:
        self._search_path = "public"
        self.precheck_rows = precheck_rows or []
        self.drop_exc = drop_exc
        self.enqueued_sql: list[str] = []
        self.added_stmts: list[object] = []
        self.executed_stmts: list[object] = []

    @asynccontextmanager
    async def pipeline(self) -> AsyncGenerator[_FakePipe]:
        yield _FakePipe(self)

    @asynccontextmanager
    async def transaction(self, *_a: object, **_kw: object) -> AsyncGenerator[_FakeTx]:
        yield _FakeTx(self)

    async def all(self, stmt: object) -> list[tuple[int]]:
        _ = stmt
        return [(7,)]

    async def execute(self, stmt: object) -> int:
        self.executed_stmts.append(stmt)
        return 1


def test_compile_constraint_precheck_sql_for_not_null_check_and_fk() -> None:
    qi = importlib.import_module("pgdorm.query._internal")
    nn = qi.compile_constraint_precheck("not_null", "ops", "lot", columns=("settled_at",))
    assert nn.sql == "SELECT 1 FROM ops.lot WHERE settled_at IS NULL LIMIT 1"
    assert nn.cacheable is False

    chk = qi.compile_constraint_precheck("check", "ops", "lot", check_expr_sql="amount_cents > 0")
    assert chk.sql == "SELECT 1 FROM ops.lot WHERE NOT (amount_cents > 0) LIMIT 1"

    fk = qi.compile_constraint_precheck(
        "foreign_key",
        "ops",
        "bid",
        columns=("tenant_id", "lot_id"),
        ref_schema="ops",
        ref_table="lot",
        ref_columns=("tenant_id", "lot_id"),
    )
    assert (
        fk.sql == "SELECT 1 FROM ops.bid AS _s WHERE _s.tenant_id IS NOT NULL "
        "AND _s.lot_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM ops.lot AS _r WHERE _r.tenant_id = _s.tenant_id "
        "AND _r.lot_id = _s.lot_id) LIMIT 1"
    )

    with pytest.raises(pgd.errors.QueryBuildError):
        qi.compile_constraint_precheck("not_null", "ops", "lot", columns=())
    with pytest.raises(pgd.errors.QueryBuildError):
        qi.compile_constraint_precheck("check", "ops", "lot")
    with pytest.raises(pgd.errors.QueryBuildError):
        qi.compile_constraint_precheck("foreign_key", "ops", "bid", columns=("a",))
    with pytest.raises(pgd.errors.QueryBuildError):
        qi.compile_constraint_precheck("unknown", "ops", "lot")


async def test_precheck_stops_before_alter_and_skips_new_columns() -> None:
    guard = importlib.import_module("pgdorm.migrate._exec._constraint_guard")
    plan = pgdm.compile_plan(
        (
            pgdm.SetNotNull(table="ops.lot", column="settled_at"),
            pgdm.AddCheck(
                table="ops.lot",
                check=pgdm.CheckSnapshot(name="ck_lot_pos", expr_sql="amount > 0"),
            ),
            pgdm.AddForeignKey(
                table="ops.bid",
                fk=pgdm.FkSnapshot(
                    name="fk_bid_lot",
                    columns=("lot_id",),
                    ref_table="lot",
                    ref_columns=("lot_id",),
                    ref_schema="ops",
                ),
            ),
        ),
        schema="ops",
        version="20260101_01",
        title="tighten_lot",
    )
    add_nn_step = plan.steps[0]
    add_chk_step = plan.steps[2]
    add_fk_step = plan.steps[4]

    for step, expected in [
        (add_nn_step, "settled_at"),
        (add_chk_step, "ck_lot_pos"),
        (add_fk_step, "fk_bid_lot"),
    ]:
        pool = _RecordingPool(precheck_rows=[(1,)])
        with pytest.raises(pgdm.MigrationError, match=expected) as exc_info:
            await guard.run_group_prechecks(pool, plan, 7, [(0, step)])
        msg = str(exc_info.value)
        assert "20260101_01" in msg
        assert "no schema changes were applied" in msg
        assert "Backfill" in msg
        assert len(pool.enqueued_sql) == 1
        assert pool.enqueued_sql[0].startswith("SELECT 1 FROM")

    # Skip precheck if an earlier step in the same group adds a column on the same table
    add_col_step = pgdm.compile_plan(
        (
            pgdm.AddColumn(
                table="ops.lot",
                column=pgdm.ColumnSnapshot(name="settled_at", pg_type="timestamptz", nullable=True),
            ),
            pgdm.SetNotNull(table="ops.lot", column="settled_at"),
        ),
        schema="ops",
    ).steps
    pool_skip = _RecordingPool(precheck_rows=[(1,)])
    await guard.run_group_prechecks(pool_skip, plan, 7, list(enumerate(add_col_step[:2])))
    assert pool_skip.enqueued_sql == []


async def test_failed_validation_drops_only_added_constraint_and_unmarks_add_step() -> None:
    guard = importlib.import_module("pgdorm.migrate._exec._constraint_guard")
    plan = pgdm.compile_plan(
        (pgdm.SetNotNull(table="ops.lot", column="settled_at"),),
        schema="ops",
        version="20260102_01",
        title="require_settled_at",
    )
    add_step, validate_step = plan.steps[0], plan.steps[1]
    added: dict[tuple[str, str, str], pgdm.MigrationStep] = {}
    guard.track_added_constraints([(0, add_step)], added)
    assert ("ops", "lot", "lot_settled_at_not_null") in added

    # 1. Validation violation (23502) drops the newly added constraint and unmarks add step
    pool = _RecordingPool()
    with pytest.raises(pgdm.MigrationError) as exc_info:
        await guard.maybe_cleanup_failed_validation(
            pool,
            plan,
            9,
            [(1, validate_step)],
            _pg_err("23502", "column settled_at contains null values"),
            added_constraints=added,
            lock_policy=pgdm.LockPolicy(),
        )
    msg = str(exc_info.value)
    assert "20260102_01" in msg
    assert "was dropped and its add step was marked unapplied" in msg
    assert any("DROP CONSTRAINT IF EXISTS lot_settled_at_not_null" in s for s in pool.enqueued_sql)
    assert len(pool.executed_stmts) == 1

    # 2. Pre-existing constraint (not in added_constraints) is NEVER dropped
    pool_preexisting = _RecordingPool()
    await guard.maybe_cleanup_failed_validation(
        pool_preexisting,
        plan,
        9,
        [(1, validate_step)],
        _pg_err("23502", "preexisting"),
        added_constraints={},
        lock_policy=pgdm.LockPolicy(),
    )
    assert pool_preexisting.enqueued_sql == []
    assert pool_preexisting.executed_stmts == []

    # 3. Non-violation SQLSTATE (e.g. 55P03 lock timeout) is NOT dropped
    pool_lock = _RecordingPool()
    await guard.maybe_cleanup_failed_validation(
        pool_lock,
        plan,
        9,
        [(1, validate_step)],
        _pg_err("55P03", "lock timeout"),
        added_constraints=added,
        lock_policy=pgdm.LockPolicy(),
    )
    assert pool_lock.enqueued_sql == []

    # 4. Cleanup failure reports exact remaining database state
    pool_fail_drop = _RecordingPool(drop_exc=_pg_err("55P03", "lock timeout on drop"))
    with pytest.raises(pgdm.MigrationError, match=r"still remains on 'ops\.lot'"):
        await guard.maybe_cleanup_failed_validation(
            pool_fail_drop,
            plan,
            9,
            [(1, validate_step)],
            _pg_err("23514", "check violated"),
            added_constraints=added,
            lock_policy=pgdm.LockPolicy(),
        )
