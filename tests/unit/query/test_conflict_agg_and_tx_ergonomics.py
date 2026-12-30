"""Unit tests for ON CONFLICT target_where/expr, agg default=, set_local, TxOptions.timeout."""

import asyncio
import importlib
from datetime import timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode, RowLockMode
from tests.test_support.dorm import Guest, Room

_read_tx = importlib.import_module("pgdorm.runtime._exec._read_tx")
_tx_settings = importlib.import_module("pgdorm.runtime._exec._tx_settings")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

pytestmark = pytest.mark.unit


def test_on_conflict_target_where_and_expression_targets() -> None:
    # Partial-index arbiter predicate with column target
    q_upd = pgd.compile(
        pgd.insert(Guest)
        .values(first_name="Ada", last_name="Lovelace", email="ada@dorm.pg", peanut_points=10)
        .on_conflict_do_update(
            Guest.email,
            target_where=Guest.email.is_not_null(),
            peanut_points=20,
            where=Guest.peanut_points < 50,
        )
    )
    assert "ON CONFLICT (email) WHERE email IS NOT NULL DO UPDATE SET" in q_upd.sql
    assert "\nWHERE guest.peanut_points < " in q_upd.sql

    # Expression arbiter target + DO NOTHING + DO SELECT
    lower_email = pgd.func.lower(Guest.email)
    q_expr = pgd.compile(
        pgd.insert(Guest)
        .values(first_name="Ada", last_name="Lovelace", email="ADA@DORM.PG", peanut_points=5)
        .on_conflict_do_nothing(lower_email, target_where=Guest.peanut_points > 0)
    )
    assert "ON CONFLICT ((lower(email))) WHERE peanut_points > $15 DO NOTHING" in q_expr.sql

    q_sel = pgd.compile(
        pgd.insert(Guest)
        .values(first_name="Ada", last_name="Lovelace", email="ada@dorm.pg", peanut_points=5)
        .on_conflict_do_select(
            Guest.email,
            for_lock=RowLockMode.UPDATE,
            target_where=Guest.email.is_not_null(),
        )
        .returning(Guest.guest_id)
    )
    assert "ON CONFLICT (email) WHERE email IS NOT NULL DO SELECT FOR UPDATE" in q_sel.sql

    # InsertMany supports target_where & expression targets too
    g1 = Guest(first_name="Ada", last_name="Lovelace", email="ada@dorm.pg", peanut_points=1)
    q_many_nothing = pgd.compile(
        pgd.insert(Guest)
        .values([g1])
        .on_conflict_do_nothing(lower_email, target_where=Guest.email.is_not_null())
    )
    assert "ON CONFLICT ((lower(email))) WHERE email IS NOT NULL DO NOTHING" in q_many_nothing.sql

    q_many_upd = pgd.compile(
        pgd.insert(Guest)
        .values([g1])
        .on_conflict_do_update(
            lower_email,
            target_where=Guest.email.is_not_null(),
            peanut_points=pgd.excluded(Guest.peanut_points),
        )
    )
    assert "ON CONFLICT ((lower(email))) WHERE email IS NOT NULL DO UPDATE SET" in q_many_upd.sql

    q_many_sel = pgd.compile(
        pgd.insert(Guest)
        .values([g1])
        .on_conflict_do_select(Guest.email, target_where=Guest.email.is_not_null())
        .returning(Guest.guest_id)
    )
    assert "ON CONFLICT (email) WHERE email IS NOT NULL DO SELECT" in q_many_sel.sql

    # Validation guards
    base_ins = pgd.insert(Guest).values(first_name="A", last_name="B", email="a@dorm.pg")
    with pytest.raises(pgd.errors.QueryBuildError, match="requires at least one conflict target"):
        base_ins.on_conflict_do_nothing(target_where=Guest.peanut_points > 0)
    with pytest.raises(pgd.errors.QueryBuildError, match="aggregates or windows"):
        base_ins.on_conflict_do_nothing(pgd.fn.count(Guest.guest_id))
    sub = pgd.subquery(pgd.select(Guest).columns(Guest.guest_id).limit(1))
    with pytest.raises(pgd.errors.QueryBuildError, match="subqueries"):
        base_ins.on_conflict_do_nothing(sub)
    with pytest.raises(pgd.errors.QueryBuildError, match="unknown column"):
        base_ins.on_conflict_do_nothing(pgd.func.lower(Room.number))
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate conflict target expression"):
        base_ins.on_conflict_do_nothing(lower_email, lower_email)
    with pytest.raises(pgd.errors.QueryBuildError, match="Table column or Expr"):
        base_ins.on_conflict_do_nothing("email")  # ty: ignore[invalid-argument-type]


def test_aggregate_default_coalesce_kwarg() -> None:
    arr_expr = pgd.fn.array_agg(Guest.first_name, default=[])
    str_expr = pgd.fn.string_agg(Guest.first_name, ", ", default="")

    q = pgd.compile(pgd.select(Guest).columns(arr_expr, str_expr))
    assert "coalesce(array_agg(first_name), $1)" in q.sql
    assert "coalesce(string_agg(first_name, $2), $3)" in q.sql
    assert q.params == ([], ", ", "")
    assert q.param_types == ("TEXT[]", "TEXT", "TEXT")


class _StubConn:
    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.poisoned = False
        self.is_closed = False
        self.tx_status = b"I"
        self.initialized_temps: set[str] = set()
        self.sent: list[list[object]] = []

    async def execute_batch(self, stmts: list[object], *, on_flush: object = None) -> list[object]:
        _ = on_flush
        self.sent.append(list(stmts))
        for st in stmts:
            sql = getattr(st, "sql", "")
            if sql == "BEGIN" or sql.startswith("BEGIN "):
                self.tx_status = b"T"
            elif sql in ("COMMIT", "ROLLBACK"):
                self.tx_status = b"I"
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        for st in stmts:
            sql = getattr(st, "sql", "")
            if isinstance(sql, str):
                if sql.startswith("BEGIN"):
                    self.tx_status = b"T"
                elif sql in ("COMMIT", "ROLLBACK"):
                    self.tx_status = b"I"
        empty = _wt.WireStmtResult(
            columns=(),
            rows=[],
            rows_affected=0,
            command_tag="SELECT 1",
            prepared_hit=False,
            sql="",
            op_tag=None,
        )
        return [empty for _ in stmts]


class _StubEngine:
    def __init__(self, conn: _StubConn) -> None:
        self.conn = conn
        self.search_path_sql: str | None = None
        self.released: list[object] = []

    def wants_per_stmt_timing(self) -> bool:
        return False

    def record_flush(self, *_args: object, **_kwargs: object) -> None:
        pass

    async def acquire(self) -> _StubConn:
        return self.conn

    def release(self, conn: object) -> None:
        self.released.append(conn)


async def test_tx_set_local_validation_and_execution() -> None:
    conn = _StubConn()
    eng = _StubEngine(conn)
    tx = _read_tx.ReadTransaction(eng, conn, pool_mode=PoolMode.SESSION)  # ty: ignore[invalid-argument-type]

    tenant = pgd.setting("app.tenant_id", int)
    await tx.set_local(tenant, 42)
    await tx.set_local("app.region", "eu")

    # First call fuses BEGIN + set_config; second call sends set_config alone
    assert len(conn.sent) == 2
    assert conn.sent[0][0].sql == "BEGIN"  # ty: ignore[missing-attribute]
    assert conn.sent[0][1].params == ("app.tenant_id", "42")  # ty: ignore[missing-attribute]
    assert conn.sent[1][0].params == ("app.region", "eu")  # ty: ignore[missing-attribute]

    with pytest.raises(ValueError, match="Cannot change 'role'"):
        await tx.set_local("role", "postgres")
    with pytest.raises(TypeError, match="expects str"):
        await tx.set_local("app.region", 123)  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="str or Setting"):
        await tx.set_local(123, "x")  # ty: ignore[no-matching-overload]


async def test_tx_options_wall_clock_timeout_and_poisoning() -> None:
    with pytest.raises(TypeError, match="float seconds or timedelta"):
        pgd.TxOptions(timeout="5s")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="finite duration > 0"):
        pgd.TxOptions(timeout=timedelta(0))
    assert pgd.TxOptions(timeout=5.0).timeout == 5.0
    assert pgd.TxOptions(timeout=Decimal("1.5")).timeout == Decimal("1.5")

    # Scoped tx options preserve timeout (timedelta, float, Decimal)
    scoped = _tx_settings.prepare_scoped_tx_options((("role", "app"),), pgd.TxOptions(timeout=2.5))
    assert scoped.timeout == 2.5

    _tx_mod = importlib.import_module("pgdorm.runtime._exec._tx")
    # 1. Expired before statement dispatch -> TransactionTimeoutError + rollback
    conn1 = _StubConn()
    eng1 = _StubEngine(conn1)
    ctx1 = _tx_mod._TxContext(
        eng1,  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.SESSION,
        options=pgd.TxOptions(timeout=0.01),
        tx_cls=_read_tx.ReadTransaction,
    )

    async def _run_expired_before_dispatch() -> None:
        async with ctx1 as tx:
            await asyncio.sleep(0.025)
            await tx.set_local("app.x", "1")

    with pytest.raises(pgd.errors.TransactionTimeoutError, match="wall-clock timeout"):
        await _run_expired_before_dispatch()
    assert eng1.released == [conn1]

    # 2. Slow in-flight statement exceeds deadline -> poisons connection + TransactionTimeoutError
    conn2 = _StubConn(delay=0.1)
    eng2 = _StubEngine(conn2)
    ctx2 = _tx_mod._TxContext(
        eng2,  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.SESSION,
        options=pgd.TxOptions(timeout=timedelta(milliseconds=15)),
        tx_cls=_read_tx.ReadTransaction,
    )
    with pytest.raises(pgd.errors.TransactionTimeoutError, match="wall-clock timeout"):
        async with ctx2 as tx:
            await tx.set_local("app.x", "1")
    assert conn2.poisoned is True
    assert eng2.released == [conn2]

    # 3. Expired right before implicit COMMIT on __aexit__ -> rollback + TransactionTimeoutError
    conn3 = _StubConn()
    eng3 = _StubEngine(conn3)
    ctx3 = _tx_mod._TxContext(
        eng3,  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.SESSION,
        options=pgd.TxOptions(timeout=timedelta(milliseconds=15)),
        tx_cls=_read_tx.ReadTransaction,
    )

    async def _run_expired_before_commit() -> None:
        async with ctx3 as tx:
            await tx.set_local("app.x", "1")
            await asyncio.sleep(0.025)

    with pytest.raises(pgd.errors.TransactionTimeoutError, match="wall-clock timeout"):
        await _run_expired_before_commit()
    assert any(
        st.sql == "ROLLBACK"  # ty: ignore[missing-attribute]
        for batch in conn3.sent
        for st in batch
    )
    assert eng3.released == [conn3]
