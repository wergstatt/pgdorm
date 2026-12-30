"""Unit tests for `_template`, `_rollback`, and `make_db_fixtures(..., isolation=...)`."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self, cast

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import RollbackTestDB, make_db_fixtures
from pgdorm.typing import PoolMode
from tests.test_support.dorm import Region

_tpl_mod = importlib.import_module("pgdorm.testing._template")
_rb_mod = importlib.import_module("pgdorm.testing._rollback")
_fix_mod = importlib.import_module("pgdorm.testing._fixtures")

pytestmark = pytest.mark.unit


async def test_create_database_fast_and_session_admin_pool_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str | None, str | None]] = []

    class _StrategyPool:
        async def create_database(
            self, name: str, *, template: str | None = None, strategy: str | None = None
        ) -> str:
            calls.append((name, template, strategy))
            return "CREATE DATABASE"

    class _LegacyPool:
        async def create_database(self, name: str, *, template: str | None = None) -> str:
            calls.append((name, template, None))
            return "CREATE DATABASE"

    await _tpl_mod._create_database_fast(cast(Any, _StrategyPool()), "db1", template="tpl1")
    await _tpl_mod._create_database_fast(cast(Any, _StrategyPool()), "db2", template=None)
    await _tpl_mod._create_database_fast(cast(Any, _LegacyPool()), "db3", template="tpl1")
    assert calls == [
        ("db1", "tpl1", "file_copy"),
        ("db2", None, None),
        ("db3", "tpl1", None),
    ]

    # _SessionAdminPool reuses one Pool on the active loop and closes cleanly
    created_pools: list[object] = []
    closed_pools: list[object] = []

    class _StubPool:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.DIRECT

        def __init__(self) -> None:
            created_pools.append(self)

        async def close(self) -> None:
            closed_pools.append(self)

        async def create_schema(self, _name: str) -> None:
            return None

        async def drop_schema(self, _name: str, **_kw: object) -> None:
            return None

        def stats(self) -> object:
            return SimpleNamespace(connections_in_use=0)

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    async def _fake_connect(*_a: object, **_kw: object) -> _StubPool:
        return _StubPool()

    monkeypatch.setattr(pgd.Pool, "connect", staticmethod(_fake_connect))
    holder = _tpl_mod._SessionAdminPool("postgresql://u:p@h/db")
    p1 = await holder.get()
    p2 = await holder.get()
    assert p1 is p2
    assert len(created_pools) == 1

    # Explicit admin_pool & spec.admin_holder branches in _clone_template_spec + _drop_template_spec
    spec = _tpl_mod._TemplateSpec(
        dsn="postgresql://u:p@h/db",
        tables=(),
        setup=None,
        pool_mode=PoolMode.DIRECT,
        template_name=None,
        can_create_db=False,
        admin_holder=holder,
    )
    async with _tpl_mod._clone_template_spec(spec, admin_pool=p1) as db_explicit:
        assert db_explicit.schema is not None
    async with _tpl_mod._clone_template_spec(spec) as db_holder:
        assert db_holder.schema is not None
    await holder.close_if_same_loop()
    assert p1 in closed_pools

    # Different-loop close_if_same_loop is a safe no-op
    other_loop = asyncio.new_event_loop()
    try:
        holder._pool = p1
        holder._loop = other_loop
        await holder.close_if_same_loop()
    finally:
        other_loop.close()


async def test_rollback_test_db_guards_and_delegation() -> None:
    # _guard_rollback_stmt handles raw .sql, compiled queries, and non-compilable values
    _rb_mod._guard_rollback_stmt(SimpleNamespace(sql="SELECT 1"))
    with pytest.raises(RuntimeError, match="CONCURRENTLY"):
        _rb_mod._guard_rollback_stmt(SimpleNamespace(sql="CREATE INDEX CONCURRENTLY ix ON t(a)"))
    with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
        _rb_mod._guard_rollback_stmt(SimpleNamespace(sql="LISTEN events"))
    with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
        _rb_mod._guard_rollback_stmt(pgd.select_expr(pgd.func("pg_notify", "ch", "msg")))
    _rb_mod._guard_rollback_stmt(object())  # non-compilable falls through cleanly

    events: list[str] = []

    class _FakeTx:
        extra_attr = "tx-attr"

        def _require_open(self) -> None:
            return

        @asynccontextmanager
        async def savepoint(self) -> AsyncGenerator[None]:
            events.append("sp:enter")
            yield
            events.append("sp:exit")

        class _FakePipe:
            async def __aenter__(self) -> object:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            def add(self, _stmt: object) -> object:
                events.append("pipe:add")
                return None

            def execute_ddl(self, _ddl: object) -> object:
                events.append("pipe:ddl")
                return None

            def _enqueue(self, *_args: object, **_kwargs: object) -> None:
                events.append("pipe:enqueue")

            def __eq__(self, other: object) -> bool:
                return other == "pipe-obj"

            def __hash__(self) -> int:
                return hash("pipe-obj")

        def pipeline(self, *, commit: bool = False) -> _FakePipe:
            events.append(f"pipe:{commit}")
            return self._FakePipe()

        async def all(self, _s: object) -> list[object]:
            return ["all"]

        async def one(self, _s: object, *, error: object = None) -> object:
            del error
            return "one"

        async def one_or_none(self, stmt: object) -> object:
            return None if getattr(stmt, "source", None) is not Region else "one_or_none"

        async def scalar(self, _s: object) -> object:
            return 1

        async def scalar_or_none(self, _s: object) -> object:
            return 2

        async def scalars(self, _s: object) -> list[object]:
            return [3]

        async def exists(self, *_a: object) -> bool:
            return True

        _exists_impl = exists

        async def get(self, _t: object, _pk: object) -> object:
            return "row"

        _get_impl = get

        async def json(self, _s: object, **_kw: object) -> bytes:
            return b"[]"

        async def json_one(self, _s: object, **_kw: object) -> bytes:
            return b"{}"

        async def json_one_or_none(self, _s: object, **_kw: object) -> bytes | None:
            return None

        def stream(self, _s: object, *, batch_size: int = 1000) -> str:
            return f"stream:{batch_size}"

        async def explain(self, _s: object, _o: object = None, **_kw: object) -> str:
            return "plan"

        async def _exec_explain(self, _s: object, _o: object = None, **_kw: object) -> str:
            events.append("tx:exec_explain")
            return "plan"

        async def _execute_ddl(self, _ddl: object) -> None:
            events.append("tx:ddl:ok")

        async def create_partitions(
            self, _parent: object, specs: object, *, if_not_exists: bool = True
        ) -> list[str]:
            events.append(f"tx:create_partitions:{if_not_exists}")
            return [f"CREATE PARTITION {specs!r}"]

        async def attach_partition(self, _parent: object, part: object, *, bounds: object) -> str:
            events.append(f"tx:attach_partition:{part}:{bounds}")
            return "ATTACH PARTITION"

        async def execute(self, _s: object) -> int:
            return 4

        async def insert(self, _r: object, **_kw: object) -> str:
            return "ins"

        _insert_impl = insert

        async def update(self, _t: object, _p: object, **_kw: object) -> str:
            return "upd"

        _update_impl = update

        async def delete(self, *_a: object, **_kw: object) -> bool:
            return True

        _delete_impl = delete

        async def copy_in(self, _t: object, _rs: object, **_kw: object) -> int:
            return 5

    class _FakePool:
        _engine = None
        _search_path = "public"
        _pool_mode = PoolMode.DIRECT

        @asynccontextmanager
        async def transaction(self) -> AsyncGenerator[_FakeTx]:
            events.append("tx:begin")
            try:
                yield _FakeTx()
            except BaseException:
                events.append("tx:rollback")
                raise

        async def detach_partition(self, *_a: object, **_kw: object) -> str:
            raise AssertionError("RollbackTestDB must not call inner_pool.detach_partition")

        async def _execute_ddl(self, _ddl: object) -> None:
            raise AssertionError("RollbackTestDB must not call inner_pool._execute_ddl")

    async with _rb_mod.open_rollback_db(
        cast(Any, _FakePool()), schema="public", dsn="postgresql://u@h/d"
    ) as rb:
        assert isinstance(rb, RollbackTestDB)
        # Fail-fast guards
        ch = pgd.Channel("ch")
        with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
            await rb.notify(ch, "payload")
        with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
            rb.listen(ch)
        with pytest.raises(RuntimeError, match="CREATE/DROP DATABASE"):
            await rb.create_database("x")
        with pytest.raises(RuntimeError, match="CREATE/DROP DATABASE"):
            await rb.drop_database("x")
        with pytest.raises(RuntimeError, match="CONCURRENTLY"):
            await rb.detach_partition(Region, "p1", concurrently=True)
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.detach_partition(Region, "p1", concurrently=False)
        with pytest.raises(RuntimeError, match="CONCURRENTLY"):
            await rb.drop_partition(Region, "p1", concurrently=True)
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.drop_partition(Region, "p1", concurrently=False)
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.create_all(Region)
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.drop_all(Region)
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.create_schema("tmp_s")
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.drop_schema("tmp_s")
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.simulate_scale(Region, relpages=10, reltuples=100.0)
        with pytest.raises(RuntimeError, match="separate connection"):
            rb.read_only()
        with pytest.raises(RuntimeError, match="separate connection"):
            rb.as_role(pgd.Role("app_user"))
        with pytest.raises(RuntimeError, match="separate connection"):
            rb.read_transaction()
        with pytest.raises(RuntimeError, match="separate connection"):
            await rb.retry_transaction(lambda _tx: asyncio.sleep(0))
        with pytest.raises(RuntimeError, match="CONCURRENTLY"):
            await pgdm.apply_ddl(
                rb,
                pgdm.CreateIndex(
                    table="region",
                    index=pgdm.IndexSnapshot(name="ix_r_c", columns=("name",)),
                ),
                schema="core",
                online=True,
            )

        # Non-concurrent apply_ddl and partition ops delegate through outer_tx
        await pgdm.apply_ddl(
            rb,
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_r_nc", columns=("name",)),
            ),
            schema="core",
            online=False,
        )
        b_def = pgd.PartitionBounds.default()
        assert await rb.create_partition(Region, name="p1", bounds=b_def) == (
            f"CREATE PARTITION {[('p1', b_def)]!r}"
        )
        assert await rb.create_partitions(Region, [("p2", b_def)], if_not_exists=False) == [
            f"CREATE PARTITION {[('p2', b_def)]!r}"
        ]
        assert await rb.attach_partition(Region, "p3", bounds=b_def) == "ATTACH PARTITION"

        # CRUD delegations
        sel = pgd.select(Region)
        sel_id = pgd.select(Region).columns(Region.region_id)
        assert await rb.all(sel) == ["all"]
        assert await rb.one(sel) == "one"
        assert await rb.one_or_none(sel) == "one_or_none"
        assert await rb.scalar(sel_id) == 1
        assert await rb.scalar_or_none(sel_id) == 2
        assert await rb.scalars(sel_id) == [3]
        assert await rb.exists(sel) is True
        assert await rb.exists(Region, 1) is True
        assert await rb.get(Region, 1) == "row"
        assert await rb.json(sel) == b"[]"
        assert await rb.json_one(sel) == b"{}"
        assert await rb.json_one_or_none(sel) is None
        assert rb.stream(sel, batch_size=50) == "stream:50"
        assert await rb.explain(sel) == "plan"
        assert await rb._exec_explain(sel) == "plan"
        assert await rb.execute(sel) == 4
        reg_row = Region(region_id=1, code="EU", name="Europe")
        assert await rb.insert(reg_row) == "one"
        assert await rb.insert([reg_row]) == ["all"]
        assert await rb.update(reg_row, pgd.Patch(Region, name="Europe 2")) == "one"
        assert await rb.delete(reg_row) is True
        assert await rb.delete(Region, 1) is True
        assert await rb.copy_in(Region, []) == 5
        assert rb.pipeline() == "pipe-obj"

        # Transaction options / read_only=True / role fail fast instead of silently dropping
        with pytest.raises(RuntimeError, match="Transaction options"):
            async with rb.transaction(read_only=True):
                pass
        with pytest.raises(RuntimeError, match="Transaction options"):
            async with rb.transaction(role=pgd.Role("app_user")):
                pass
        with pytest.raises(RuntimeError, match="Transaction options"):
            async with rb.transaction(pgd.TxOptions(read_only=True)):
                pass

        # Nested transaction uses savepoint + guards notify/listen/json/stream/explain/ddl
        async with rb.transaction() as nested:
            assert nested.extra_attr == "tx-attr"
            assert await nested.execute(sel) == 4
            assert await nested.all(sel) == ["all"]
            assert await nested.one(sel) == "one"
            assert await nested.one_or_none(sel) == "one_or_none"
            assert await nested.scalar(sel) == 1
            assert await nested.scalar_or_none(sel) == 2
            assert await nested.scalars(sel) == [3]
            assert await nested.json(sel) == b"[]"
            assert await nested.json_one(sel) == b"{}"
            assert await nested.json_one_or_none(sel) is None
            assert nested.stream(sel, batch_size=25) == "stream:25"
            assert await nested.explain(sel) == "plan"
            assert await nested._exec_explain(sel) == "plan"
            assert nested.pipeline(commit=True) == "pipe-obj"
            assert nested.pipeline(commit=False) == "pipe-obj"
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                await nested._exec_explain(pgd.select_expr(pgd.func("pg_notify", "ch", "msg")))
            await pgdm.apply_ddl(
                nested,
                pgdm.CreateIndex(
                    table="region",
                    index=pgdm.IndexSnapshot(name="ix_r_nested", columns=("name",)),
                ),
                schema="core",
                online=False,
            )
            with pytest.raises(RuntimeError, match="CONCURRENTLY"):
                await pgdm.apply_ddl(
                    nested,
                    pgdm.CreateIndex(
                        table="region",
                        index=pgdm.IndexSnapshot(name="ix_r_nested_c", columns=("name",)),
                    ),
                    schema="core",
                    online=True,
                )
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                await nested.notify(ch, "x")
            with pytest.raises(RuntimeError, match="LISTEN/NOTIFY"):
                nested.listen(ch)

    assert "tx:rollback" in events
    assert "tx:ddl:ok" in events
    assert "tx:exec_explain" in events
    assert "tx:create_partitions:True" in events
    assert "tx:create_partitions:False" in events
    assert any(e.startswith("tx:attach_partition:p3:") for e in events)
    assert "sp:enter" in events
    assert "sp:exit" in events
    assert events.count("pipe:False") == 4
    assert "pipe:True" not in events


async def test_make_db_fixtures_isolation_validation_and_schema_worker_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="Unknown isolation mode"):
        make_db_fixtures(isolation="bogus")  # ty: ignore[invalid-argument-type]

    # _open_shared_worker_db schema-fallback path + isolation="reset" & "rollback" closures
    class _FakeSharedPool:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.DIRECT

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def create_schema(self, _name: str) -> None:
            return None

        async def drop_schema(self, _name: str, **_kw: object) -> None:
            return None

        async def create_all(self, *_t: object) -> None:
            return None

        async def close(self) -> None:
            return None

        @asynccontextmanager
        async def transaction(self) -> AsyncGenerator[object]:
            yield SimpleNamespace()

    async def _fake_connect(*_a: object, **_kw: object) -> _FakeSharedPool:
        return _FakeSharedPool()

    monkeypatch.setattr(pgd.Pool, "connect", staticmethod(_fake_connect))
    schema_spec = _tpl_mod._TemplateSpec(
        dsn="postgresql://u:p@h/db",
        tables=(),
        setup=None,
        pool_mode=PoolMode.DIRECT,
        template_name=None,
        can_create_db=False,
    )
    async with _fix_mod._open_shared_worker_db(schema_spec, max_size=2) as shared:
        assert shared.schema is not None

    # Exercise isolation="reset" with empty tables & keep_on_failure=True
    reset_fix = make_db_fixtures((), dsn="postgresql://u:p@h/db", isolation="reset")
    rb_fix = make_db_fixtures((), dsn="postgresql://u:p@h/db", isolation="rollback")
    assert set(reset_fix) == set(rb_fix) == {"pg_dsn", "pg_template", "db"}

    req_failed = SimpleNamespace(
        config=SimpleNamespace(getoption=lambda _f: True),
        node=SimpleNamespace(_pgdorm_test_failed=True),
    )
    reset_db_fn: Any = cast(Any, reset_fix["db"])._fixture_function
    agen_reset = reset_db_fn(schema_spec, req_failed)
    db_reset = await agen_reset.__anext__()
    assert db_reset.schema is not None
    with pytest.raises(StopAsyncIteration):
        await agen_reset.__anext__()

    rb_db_fn: Any = cast(Any, rb_fix["db"])._fixture_function
    agen_rb = rb_db_fn(schema_spec, req_failed)
    db_rb = await agen_rb.__anext__()
    assert isinstance(db_rb, RollbackTestDB)
    with pytest.raises(StopAsyncIteration):
        await agen_rb.__anext__()

    # Exercise pg_dsn fixture with --pgdorm-fresh-container flag
    _ = tmp_path
    dsn_fn: Any = cast(Any, reset_fix["pg_dsn"])._fixture_function
    req_dsn = SimpleNamespace(
        config=SimpleNamespace(
            getoption=lambda flag: "postgresql://cli/db" if flag == "--pgdorm-dsn" else True,
            workerinput={"workerid": "master"},
        )
    )
    gen: Iterator[str] = dsn_fn(SimpleNamespace(getbasetemp=lambda: tmp_path / "base"), req_dsn)
    assert next(gen) == "postgresql://cli/db"
    with pytest.raises(StopIteration):
        next(gen)


def test_pgdorm_pytest_shim_options_and_hooks(request: pytest.FixtureRequest) -> None:
    from tests.unit.testing._plugin_helpers import (
        _DummySession,
        _DummyTerminalReporter,
        _DummyWorkerNode,
        _make_config,
    )

    shim: Any = importlib.import_module("_pgdorm_pytest")
    importlib.reload(shim)

    cfg_off = _make_config(shim, [])
    shim.pytest_configure(cfg_off)
    shim.pytest_testnodedown(_DummyWorkerNode(cfg_off), None)
    shim.pytest_testnodedown(_DummyWorkerNode(None), None)
    shim.pytest_sessionfinish(_DummySession(cfg_off))
    shim.pytest_terminal_summary(_DummyTerminalReporter(), cfg_off)
    shim.pytest_unconfigure(cfg_off)
    assert cfg_off.option.pgdorm_fresh_container is False

    cfg_on = _make_config(shim, ["--pgdorm-sql-cov", "--pgdorm-fresh-container"])
    assert cfg_on.option.pgdorm_fresh_container is True
    shim.pytest_configure(cfg_on)
    shim.pytest_testnodedown(_DummyWorkerNode(cfg_on), None)
    shim.pytest_sessionfinish(_DummySession(cfg_on))
    shim.pytest_terminal_summary(_DummyTerminalReporter(), cfg_on)
    shim.pytest_unconfigure(cfg_on)

    # pytest_runtest_makereport marks failed setup/call phase items for --pgdorm-keep-db-on-failure
    item = SimpleNamespace()
    gen_fail = shim.pytest_runtest_makereport(item, None)
    next(gen_fail)
    with pytest.raises(StopIteration):
        gen_fail.send(SimpleNamespace(get_result=lambda: SimpleNamespace(when="call", failed=True)))
    assert item._pgdorm_test_failed is True

    item_setup_fail = SimpleNamespace()
    gen_setup = shim.pytest_runtest_makereport(item_setup_fail, None)
    next(gen_setup)
    with pytest.raises(StopIteration):
        gen_setup.send(
            SimpleNamespace(get_result=lambda: SimpleNamespace(when="setup", failed=True))
        )
    assert item_setup_fail._pgdorm_test_failed is True

    item_ok = SimpleNamespace()
    gen_ok = shim.pytest_runtest_makereport(item_ok, None)
    next(gen_ok)
    with pytest.raises(StopIteration):
        gen_ok.send(SimpleNamespace(get_result=lambda: SimpleNamespace(when="call", failed=False)))
    assert not hasattr(item_ok, "_pgdorm_test_failed")

    # sql_cov fixture both with None and with a real request
    sql_cov_fn = shim.sql_cov._fixture_function
    g1 = sql_cov_fn(None)
    assert next(g1) is not None
    with pytest.raises(StopIteration):
        next(g1)
    g2 = sql_cov_fn(request)
    assert next(g2) is not None
    with pytest.raises(StopIteration):
        next(g2)


async def test_rollback_testdb_exists_dispatches_select_vs_pk() -> None:
    rb_mod = importlib.import_module("pgdorm.testing._rollback")
    calls: list[tuple[object, ...]] = []

    class _OuterTx:
        _stmt_guard: object = None

        async def _exists_impl(self, *args: object) -> bool:
            calls.append(args)
            return True

    rb = rb_mod.RollbackTestDB.__new__(rb_mod.RollbackTestDB)
    rb._outer_tx = cast(Any, _OuterTx())
    q = pgd.select(Region)
    assert await rb.exists(q) is True
    assert await rb.exists(Region, 42) is True
    assert calls == [(q,), (Region, 42)]

    # RollbackTestDB borrows the session pool (owns_pool=False) and TestDB prefers pool._search_path
    closed: list[bool] = []

    class _BorrowedPool:
        def __init__(self, sp: str | None) -> None:
            self._engine = None
            self._search_path = sp
            self._pool_mode = PoolMode.DIRECT

        async def close(self) -> None:
            closed.append(True)

    p_with_sp = _BorrowedPool("pool_sp")
    p_no_sp = _BorrowedPool(None)
    assert _tpl_mod.TestDB(cast(Any, p_with_sp), schema="arg_sch")._search_path == "pool_sp"
    assert _tpl_mod.TestDB(cast(Any, p_no_sp), schema="arg_sch")._search_path == "arg_sch"

    rb_full = RollbackTestDB(cast(Any, p_with_sp), cast(Any, _OuterTx()), schema="arg_sch")
    assert rb_full._owns_pool is False
    await rb_full.close()
    assert closed == []
