"""Edge-case unit tests covering `_exec`, `_cli`, and `__main__` branches."""

import importlib
import runpy
import sys
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self, cast
from uuid import uuid4

import pytest

import pgdorm.migrate as pgdm
from pgdorm.runtime import Pool, PostgresError
from schema import Region

pytestmark = pytest.mark.unit


def _mod(name: str) -> Any:
    return importlib.import_module(name)


def _pg_err(sqlstate: str, msg: str = "boom") -> PostgresError:
    err = PostgresError(msg)
    err.sqlstate = sqlstate
    return err


def _rec(
    rec_id: int,
    version: str,
    *,
    status: int = 2,
    before_hash: str | None = None,
    after_hash: str | None = None,
) -> pgdm.MigrationRecord:
    return pgdm.MigrationRecord(
        migration_record_id=rec_id,
        target_schema="public",
        version=version,
        title="t",
        migration_mode_type_id=1,
        migration_status_type_id=status,
        checksum=uuid4(),
        before_snapshot_hash=before_hash,
        after_snapshot_hash=after_hash,
    )


class _AsyncCtx:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _FakeHandle:
    def __init__(self, value: object = None) -> None:
        self._value = value

    def one_or_none(self) -> object:
        return self._value

    def one(self) -> object:
        return self._value

    def all(self) -> list[object]:
        return list(self._value) if isinstance(self._value, list) else []


class _FakePipe(_AsyncCtx):
    def __init__(
        self, results: list[object] | None = None, *, exc: Exception | None = None
    ) -> None:
        self._results, self._exc, self._idx = list(results or ()), exc, 0

    def add(self, _stmt: object) -> _FakeHandle:
        val = self._results[self._idx] if self._idx < len(self._results) else None
        self._idx += 1
        return _FakeHandle(val)

    async def __aenter__(self) -> Self:
        if self._exc is not None:
            raise self._exc
        return self


@asynccontextmanager
async def _fake_savepoint() -> AsyncGenerator[None]:
    yield None


class _FakeTx(_AsyncCtx):
    def __init__(
        self, *, pipe_results: list[object] | None = None, pipe_exc: Exception | None = None
    ) -> None:
        self._pipe_results, self._pipe_exc = pipe_results, pipe_exc

    def savepoint(self) -> AbstractAsyncContextManager[None]:
        return _fake_savepoint()

    async def execute(self, _stmt: object) -> int:
        return 1

    async def one(self, _stmt: object) -> object:
        return None

    async def one_or_none(self, _stmt: object) -> object:
        return None

    def pipeline(self, *, commit: bool = False) -> _FakePipe:
        return _FakePipe(self._pipe_results, exc=self._pipe_exc)


class _FakePool:
    def __init__(
        self,
        *,
        all_exc: Exception | None = None,
        one_exc: Exception | None = None,
        one_results: list[object] | None = None,
        all_results: list[list[object]] | None = None,
        pipe_results: list[object] | None = None,
        pipe_exc: Exception | None = None,
        tx_factory: list[_FakeTx] | None = None,
    ) -> None:
        self.dsn = f"postgres://fake/{uuid4().hex[:8]}"
        self._all_exc, self._one_exc = all_exc, one_exc
        self._one_results, self._all_results = list(one_results or ()), list(all_results or ())
        self._pipe_results, self._pipe_exc, self._tx_queue = (
            pipe_results,
            pipe_exc,
            list(tx_factory or ()),
        )
        self.ddls: list[object] = []

    async def all(self, _stmt: object) -> list[object]:
        if self._all_exc is not None:
            raise self._all_exc
        return self._all_results.pop(0) if self._all_results else []

    async def one(self, _stmt: object) -> object:
        return None

    async def one_or_none(self, _stmt: object) -> object:
        if self._one_exc is not None:
            raise self._one_exc
        return self._one_results.pop(0) if self._one_results else None

    def pipeline(self) -> _FakePipe:
        return _FakePipe(self._pipe_results, exc=self._pipe_exc)

    def transaction(self) -> _FakeTx:
        return self._tx_queue.pop(0) if self._tx_queue else _FakeTx()

    async def _execute_ddl(self, ddl: object) -> None:
        self.ddls.append(ddl)


class _FakePoolSub(Pool):
    def __init__(
        self,
        *,
        one_results: list[object] | None = None,
        all_results: list[list[object]] | None = None,
    ) -> None:
        self._one_results, self._all_results, self.ddls = (
            list(one_results or ()),
            list(all_results or ()),
            [],
        )

    async def one(self, *_a: object, **_kw: object) -> Any:
        return None

    async def one_or_none(self, *_a: object, **_kw: object) -> Any:
        return self._one_results.pop(0) if self._one_results else None

    async def all(self, *_a: object, **_kw: object) -> list[Any]:
        return self._all_results.pop(0) if self._all_results else []

    async def _execute_ddl(self, ddl: object) -> None:
        self.ddls.append(ddl)

    def pipeline(self, *_a: object, **_kw: object) -> Any:
        return _FakePipe()

    def transaction(self, *_a: object, **_kw: object) -> Any:
        return _FakeTx()

    async def execute(self, *_a: object, **_kw: object) -> int:
        return 0


def test_cli_format_init_skills_and_entrypoint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fmt, init_mod, skills_mod = (
        _mod("pgdorm.migrate._cli._format"),
        _mod("pgdorm.migrate._cli._init"),
        _mod("pgdorm.migrate._cli._skills"),
    )
    online_plan, cat, cli_app = (
        _mod("pgdorm.migrate._cli._online"),
        _mod("pgdorm.migrate._catalog"),
        _mod("pgdorm.migrate._cli._app"),
    )

    assert fmt.format_pg_error(RuntimeError("plain err")) == "PostgreSQL error: plain err"
    assert fmt.format_history(()) == "No migrations applied."

    async def _noop(_conn: object) -> None:
        return None

    py_step = cat.MigrationStep(
        op_kind="run_python",
        description="custom python op",
        action=cat.PythonAction(name="", fn=_noop),
    )
    assert online_plan._step_label(py_step) == "custom python op"
    assert "custom python op" in fmt.format_plan(
        cat.MigrationPlan(version="20260101_aaaaaa", title="py", steps=(py_step,)), as_json=False
    )
    assert "[invalid_index] public.item.ix_bad" in fmt.format_drift(
        cat.DriftReport(schema="public", items=(), invalid_indexes=(("public.item", "ix_bad"),)),
        as_json=False,
    )
    with pytest.raises(ValueError, match="Invalid Python package name"):
        init_mod.scaffold_project("123-bad", tmp_path)
    assert skills_mod._package_version("nonexistent-pgdorm-dist-xyz") == "0.0.0"

    assert cli_app.main(["--help"]) == 0
    assert "Usage: pgdorm" in capsys.readouterr().out
    prev_argv = sys.argv[:]
    try:
        importlib.import_module("pgdorm.migrate.__main__")
        sys.argv = ["pgdorm", "--help"]
        with pytest.raises(SystemExit) as exc_mod:
            runpy.run_path(str(Path(pgdm.__file__).with_name("__main__.py")), run_name="__main__")
        assert exc_mod.value.code == 0
    finally:
        sys.argv = prev_argv


async def test_cli_app_online_and_status_edge_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_app, cli_types, cli_online = (
        _mod("pgdorm.migrate._cli._app"),
        _mod("pgdorm.migrate._cli._types"),
        _mod("pgdorm.migrate._cli._online"),
    )
    app = pgdm.MigrationApp(schemas=("public", "billing"))
    assert cli_app._effective_schemas(app, cli_types.CommonOptions(schema="custom")) == ("custom",)
    with pytest.raises(AttributeError, match="has no attribute"):
        cli_app._import_migration_app("pgdorm.migrate:NO_SUCH_ATTR_XYZ")
    assert await cli_app.run_cli(["--bogus-unknown-opt"]) == 2
    assert await cli_app.run_cli(["--help"]) == 0
    assert "Usage: pgdorm" in capsys.readouterr().out

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    m1, m2 = (
        pgdm.Migration(version="20260101_aaaaaa", title="one", ops=()),
        pgdm.Migration(version="20260102_bbbbbb", title="two", ops=()),
    )
    for m in (m1, m2):
        (mig_dir / f"{m.slug}.py").write_text(
            pgdm.render_python_migration(pgdm.compile_plan((), version=m.version, title=m.title)),
            encoding="utf-8",
        )
    (tmp_path / "tmp_squash_app_mod.py").write_text(
        "from schema import Region\n"
        "import pgdorm.migrate as pgdm\n"
        "APP = pgdm.MigrationApp(tables=(Region,), schema='core', schemas=('core',))\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        assert (
            await cli_app._handle_squash(
                cli_types.SquashCmd(through=m2.version, migrations_dir=mig_dir),
                cli_types.CommonOptions(app="tmp_squash_app_mod:APP", schema="core"),
                {},
            )
            == 0
        )
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("tmp_squash_app_mod", None)

    assert (
        cli_online._report_doctor_connect_error(
            RuntimeError("connection refused"), "postgres://localhost/db", False
        )
        == 1
    )
    assert (
        await cli_online._print_upgrade_dry_run(
            cli_types.UpgradeCmd(dry_run=True, sql=True),
            pgdm.MigrationApp(schema="public"),
            _FakePool(),
            cli_types.CommonOptions(),
            "public",
            pgdm.MigrationPolicy(),
            None,
        )
        == 0
    )
    assert (
        await cli_online.handle_upgrade(
            cli_types.UpgradeCmd(),
            pgdm.MigrationApp(schema="public"),
            _FakePoolSub(),
            cli_types.CommonOptions(),
            "public",
            pgdm.MigrationPolicy(),
        )
        == 0
    )

    class _StatusApp(pgdm.MigrationApp):
        async def check_drift(self, *_a: object, **_kw: object) -> pgdm.DriftReport:
            return pgdm.DriftReport(schema="public", items=())

        async def history(self, *_a: object, **_kw: object) -> list[pgdm.MigrationRecord]:
            return []

        async def plan_upgrade(self, *_a: object, **_kw: object) -> pgdm.UpgradeDryRunPlan:
            raise pgdm.MigrationError("chain error")

    assert (
        await cli_online._handle_status_or_drift(
            cli_types.StatusCmd(),
            _StatusApp(schema="public"),
            _FakePool(),
            cli_types.CommonOptions(json_output=True),
            "public",
        )
        == 0
    )
    assert '"pending_migrations": []' in capsys.readouterr().out


def test_exec_policy_upgrade_baseline_and_verify_helpers() -> None:
    policy_mod, upgrade_mod, baseline_mod, verify_mod = (
        _mod("pgdorm.migrate._exec._policy"),
        _mod("pgdorm.migrate._exec._upgrade"),
        _mod("pgdorm.migrate._exec._baseline"),
        _mod("pgdorm.migrate._exec._verify"),
    )
    raw_set: object = {"t1"}
    assert pgdm.MigrationPolicy(ignore_tables=raw_set).ignore_tables == frozenset({"t1"})  # ty: ignore[invalid-argument-type]
    assert pgdm.MigrationTarget(tables=(), ignore_tables=raw_set).ignore_tables == frozenset({"t1"})  # ty: ignore[invalid-argument-type]
    assert (
        policy_mod._schema_from_table_list((type("_NoSchemaTable", (), {"__pg_schema__": None}),))
        is None
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _FakeReservedOp:
        op_kind: str = "drop_table"
        table: str = "_pgdm.migration_record"

    assert policy_mod._schema_from_single_op(_FakeReservedOp(), "public") is None
    assert policy_mod._first_clean_schema(("", "   ")) is None
    with pytest.raises(pgdm.HistoryDivergenceError, match="strictly increasing"):
        upgrade_mod._check_monotonic_versions(
            (
                pgdm.Migration(version="20260102_bbbbbb", title="b", ops=()),
                pgdm.Migration(version="20260101_aaaaaa", title="a", ops=()),
            )
        )
    assert (
        baseline_mod._resolve_baseline_version("20260101_aaaaaa", None, "public", "h", "h")
        == "20260101_aaaaaa"
    )
    assert (
        upgrade_mod._check_applied_or_skip(
            pgdm.Migration(version="20260101_aaaaaa", title="pre", ops=()),
            applied_by_ver={},
            baseline_ver="20260102_bbbbbb",
            max_applied_versioned="",
            local_versions={"20260101_aaaaaa", "20260102_bbbbbb"},
            verify_checksums=True,
        )
        is True
    )
    assert (verify_mod._unpack_tables_arg(Region)[0], verify_mod._unpack_tables_arg(None)[0]) == (
        (Region,),
        (),
    )

    m1 = pgdm.Migration(
        version="20260101_aaaaaa",
        title="init",
        ops=(
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="region",
                    schema="core",
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="region_id", pg_type="bigint", primary_key=True, identity=True
                        ),
                        pgdm.ColumnSnapshot(name="old_code", pg_type="varchar(8)"),
                        pgdm.ColumnSnapshot(name="name", pg_type="text"),
                    ),
                    primary_key_columns=("region_id",),
                )
            ),
        ),
    )
    assert any(
        op.op_kind == "rename_column"
        for op in pgdm.MigrationApp(tables=(Region,), schema="core", schemas=("core",))
        .plan_offline(migrations=(m1,), schema="core", renames=("region.old_code=code",))
        .ops
    )


async def test_exec_batch_ledger_and_partition_runner_branches() -> None:
    batch_mod, lq_mod, ledger_mod = (
        _mod("pgdorm.migrate._exec._batch"),
        _mod("pgdorm.migrate._exec._ledger_queries"),
        _mod("pgdorm.migrate._exec._ledger"),
    )
    upgrade_mod, part_mod, runner_mod, tx_mod, cat = (
        _mod("pgdorm.migrate._exec._upgrade"),
        _mod("pgdorm.migrate._exec._partition_index"),
        _mod("pgdorm.migrate._exec._runner"),
        _mod("pgdorm.migrate._exec._tx_batch"),
        _mod("pgdorm.migrate._catalog"),
    )

    snap = pgdm.SchemaSnapshot(schema="public")
    for idx in range(260):
        lq_mod.remember_recorded_snapshot(f"h_{idx}", snap)
    assert lq_mod.lookup_recorded_snapshot(None) is None

    bad_pool = _FakePool(all_exc=_pg_err("42501", "perm"), one_exc=_pg_err("42501", "perm"))
    miss_pool = _FakePool(all_exc=_pg_err("42P01", "missing"))
    for coro in [
        lq_mod.latest_applied(bad_pool),
        ledger_mod._read_layout_fingerprint(bad_pool),
        ledger_mod._acquire_fast_1rtt(
            _FakePool(pipe_exc=_pg_err("42501")),
            eff_schema="public",
            reclaim_stmt=object(),
            ins_stmt=object(),
            start_detail=None,
        ),
        upgrade_mod._fetch_history_and_live_fks(
            _FakePool(pipe_exc=_pg_err("42501")), "public", ("public",)
        ),
    ]:
        with pytest.raises(PostgresError):
            await coro
    fp = ledger_mod._ledger_fingerprint()
    with pytest.raises(PostgresError):
        await ledger_mod.check_no_active_running(
            _FakePool(one_results=[(fp,)], pipe_exc=_pg_err("42501")), "public"
        )

    uid = uuid4()
    assert (
        await lq_mod.find_already_applied_steps(
            miss_pool, target_schema="public", version="v1", checksum=uid
        )
        == {}
    )
    assert (
        await lq_mod.find_already_applied_steps(
            _FakePool(), target_schema="public", version="v1", checksum=uid
        )
        == {}
    )

    app_rec, fail_rec = _rec(5, "20260102_bbbbbb", status=2), _rec(3, "20260101_aaaaaa", status=3)
    got_app, got_fail = await lq_mod.reclaim_and_fetch_latest(
        _FakePool(pipe_results=[[], [app_rec, fail_rec]]), schema="public"
    )
    assert got_app is app_rec
    assert got_fail is None
    role_step = pgdm.MigrationStep(
        op_kind="create_role", description="r", action=cat.DdlAction(ddl=object())
    )
    py_step = pgdm.MigrationStep(
        op_kind="run_python", description="p", action=cat.PythonAction(name="p", fn=lambda _c: None)
    )
    assert not batch_mod._can_pipeline_ddl_steps((role_step, role_step))
    assert not batch_mod._can_pipeline_ddl_steps((py_step, py_step))
    run_rec = _rec(6, "20260102_bbbbbb", status=1)
    with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
        await ledger_mod._acquire_with_parent_check(
            _FakePool(tx_factory=[_FakeTx(pipe_results=[None, [], [run_rec]])]),
            eff_schema="public",
            lock_key="k",
            reclaim_stmt=object(),
            ins_stmt=object(),
            parent_version=None,
            start_detail=None,
        )

    class _RetryAcquirePool(_FakePool):
        def __init__(self) -> None:
            super().__init__(one_results=[(fp,)])
            self._n = 0

        def pipeline(self) -> _FakePipe:
            self._n += 1
            return (
                _FakePipe(exc=_pg_err("42P01", "dropped"))
                if self._n == 1
                else _FakePipe([None, app_rec, None])
            )

    retry_pool = _RetryAcquirePool()
    lq_mod._BOOTSTRAPPED_POOLS.add(lq_mod._pool_token(retry_pool))
    assert (
        await ledger_mod.acquire_running(
            retry_pool,
            cat.MigrationPlan(version="20260103_cccccc", title="retry"),
            mode=pgdm.enums.MigrationModeEnum.SYNC,
        )
        == 5
    )
    assert Region in pgdm.MigrationApp(tables=Region, schema="core").tables

    assert len(part_mod._child_index_name("ix_" + "a" * 50, "child_" + "b" * 30)) == 63
    p_sub = _FakePoolSub()
    assert await part_mod._fetch_attached_child_tables(p_sub, {}) == set()
    assert await part_mod._fetch_attached_child_tables(p_sub, {0: ("public", "ix")}) == set()
    idx_snap = pgdm.IndexSnapshot(name="ix_part", columns=("a",))
    part_step = cat.MigrationStep(
        op_kind="create_index",
        description="part",
        action=cat.DdlAction(
            ddl=_mod("pgdorm.query._internal").CompiledDdl(sql="SELECT 1"),
            partitioned_index=cat.PartitionedIndexTarget(
                schema="public", table="ev", index=idx_snap
            ),
        ),
    )
    p_missing = _FakePoolSub(one_results=[None])
    await part_mod.execute_online_partitioned_index(p_missing, part_step)
    assert len(p_missing.ddls) == 1
    p_tree = _FakePoolSub(
        all_results=[[(101, "public", "ev_p1", "r"), (102, "public", "ev_p2", "r")], [(99, 101)]],
        one_results=[(99, "I"), (555, True)],
    )
    await part_mod._ensure_partition_subtree_index(
        p_tree, idx_snap, parent_rel_oid=10, parent_idx_schema="public", parent_idx_name="ix_part"
    )
    p_tree_none = _FakePoolSub(
        all_results=[[(103, "public", "ev_p3", "r")]], one_results=[None, None]
    )
    await part_mod._ensure_partition_subtree_index(
        p_tree_none,
        idx_snap,
        parent_rel_oid=10,
        parent_idx_schema="public",
        parent_idx_name="ix_part",
    )
    assert (len(p_tree.ddls), len(p_tree_none.ddls)) == (1, 2)

    plan = cat.MigrationPlan(version="20260104_dddddd", title="bad_hash", schema="public")
    ctx = _mod("pgdorm.migrate._exec._policy").PlanRunContext(
        after_hash_schemas=("public",), expected_after_hash="0" * 64
    )
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await runner_mod._finalize_after_hash(
            _FakePool(pipe_results=[[], [], []], one_results=[None]),
            plan,
            rec_id=1,
            t_start=0.0,
            verified_after_hash=None,
            ignore_tables=frozenset(),
            ctx=ctx,
        )
    await runner_mod._check_sync_drift(
        _FakePool(),
        (),
        cat.MigrationPlan(
            version="20260103_cccccc", title="s3", schema="public", before_snapshot_hash="hash_b"
        ),
        pgdm.MigrationPolicy(),
        latest=_rec(1, "20260101_aaaaaa", status=2, after_hash="hash_a"),
        failed_rec=_rec(2, "20260102_bbbbbb", status=3, before_hash="hash_a"),
    )

    calls = 0

    async def _flaky_py(_tx: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _pg_err("55P03", "lock timeout")

    res_h = await tx_mod.run_tx_step_group(
        _FakePool(),
        1,
        [
            (
                0,
                cat.MigrationStep(
                    op_kind="run_python",
                    description="flaky",
                    action=cat.PythonAction(name="flaky", fn=_flaky_py),
                ),
            )
        ],
        lock_policy=pgdm.LockPolicy(lock_retries=2, lock_retry_delay=0.001),
        managed_schemas=("public",),
    )
    assert (res_h, calls) == (None, 2)

    empty_hash = pgdm.SchemaSnapshot(schema="public").canonical_hash()
    rec_done, rec_fail, rec_prev = (
        _rec(9, "20260105_eeeeee", status=2, after_hash=empty_hash),
        _rec(8, "20260104_dddddd", status=3, before_hash="hash_prev"),
        _rec(7, "20260103_cccccc", status=2, after_hash="hash_prev"),
    )
    q_pipes: list[list[object]] = [
        [[], [], [], [], [rec_prev, rec_fail]],
        [None, rec_done, None],
        [rec_done, None],
    ]

    class _SyncEmptyPool(_FakePool):
        def pipeline(self) -> _FakePipe:
            return _FakePipe(q_pipes.pop(0) if q_pipes else [])

        def transaction(self, options: object = None) -> _FakeTx:
            return _FakeTx(pipe_results=q_pipes.pop(0) if q_pipes else [])

        async def execute(self, _stmt: object) -> int:
            return 0

    sync_pool = _SyncEmptyPool()
    lq_mod._BOOTSTRAPPED_POOLS.add(lq_mod._pool_token(sync_pool))
    assert await runner_mod.sync_schema(sync_pool, (), schema="public") is rec_done


async def test_handle_plan_render_sync_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    online_mod = _mod("pgdorm.migrate._cli._online")
    types_mod = _mod("pgdorm.migrate._cli._types")
    calls: list[str] = []

    async def _fake_render(*_a: object, **_kw: object) -> int:
        calls.append("render")
        return 17

    monkeypatch.setattr(online_mod, "_handle_render_online", _fake_render)

    class _FakeApp:
        async def sync(self, *_a: object, **_kw: object) -> None:
            calls.append("sync")

    common = types_mod.CommonOptions(json_output=True)
    pol = pgdm.MigrationPolicy()
    rc_render = await online_mod.handle_plan_render_sync(
        types_mod.RenderCmd(), cast(Any, _FakeApp()), _FakePool(), common, "core", pol
    )
    rc_sync = await online_mod.handle_plan_render_sync(
        types_mod.SyncCmd(), cast(Any, _FakeApp()), _FakePool(), common, "core", pol
    )
    assert (rc_render, rc_sync) == (17, 0)
    assert calls == ["render", "sync"]


async def test_ledger_42703_retry_and_warm_pass1_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger_mod = _mod("pgdorm.migrate._exec._ledger")
    lq_mod = _mod("pgdorm.migrate._exec._ledger_queries")
    up_mod = _mod("pgdorm.migrate._exec._upgrade")
    ver_mod = _mod("pgdorm.migrate._exec._verify")

    # _read_layout_state covers 42703 (schema_exists=True) and empty table (row is None)
    assert await ledger_mod._read_layout_state(_FakePool(one_exc=_pg_err("42703"))) == (None, True)
    assert await ledger_mod._read_layout_state(_FakePool(one_results=[None])) == (None, True)
    assert await ledger_mod._read_layout_fingerprint(_FakePool(one_results=[None])) is None
    assert await lq_mod.reclaim_and_fetch_latest(
        _FakePool(pipe_exc=_pg_err("42P01", "missing")), schema="public"
    ) == (None, None)

    upgrades: list[object] = []

    async def _fake_upgrade(pool: object, exc: Exception) -> bool:
        if isinstance(exc, PostgresError) and exc.sqlstate == "42703":
            upgrades.append(pool)
            return True
        return False

    monkeypatch.setattr(lq_mod, "maybe_upgrade_ledger_on_42703", _fake_upgrade)
    monkeypatch.setattr(up_mod, "maybe_upgrade_ledger_on_42703", _fake_upgrade)
    monkeypatch.setattr(ver_mod, "maybe_upgrade_ledger_on_42703", _fake_upgrade)

    rec1 = _rec(1, "20260101_aaaaaa", status=2)

    class _Once42703Pool(_FakePool):
        def __init__(self, *, pipe_ok: list[object]) -> None:
            super().__init__()
            self._pipe_ok, self._p_calls = pipe_ok, 0

        def pipeline(self) -> _FakePipe:
            self._p_calls += 1
            return (
                _FakePipe(exc=_pg_err("42703", "missing col"))
                if self._p_calls == 1
                else _FakePipe(self._pipe_ok)
            )

    p_laf = _Once42703Pool(pipe_ok=[[], [rec1]])
    assert await lq_mod.reclaim_and_fetch_latest(p_laf, schema="public") == (rec1, None)

    req_cols = [
        ("migration_record_id",),
        ("target_schema",),
        ("version",),
        ("title",),
        ("migration_mode_type_id",),
        ("migration_status_type_id",),
        ("checksum",),
    ]

    class _CompatReadPool(_FakePool):
        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        async def one_or_none(self, _stmt: object) -> object:
            raise _pg_err("42703", "missing col")

        async def all(self, _stmt: object) -> list[object]:
            self._n += 1
            if self._n == 1:
                raise _pg_err("42703", "missing col")
            if self._n in (2, 4):
                return list(req_cols)
            return [(1, "public", "20260101_aaaaaa", "legacy", 1, 2, uuid4())]

    p_ro = _CompatReadPool()
    hist_ro = await lq_mod.migration_history(p_ro, schema="public")
    assert ([r.title for r in hist_ro], hist_ro[0].managed_roles) == (["legacy"], None)
    latest_ro = await lq_mod.latest_applied(p_ro, schema="public")
    assert (latest_ro is not None, latest_ro.title if latest_ro else None) == (True, "legacy")

    p_up = _Once42703Pool(pipe_ok=[[rec1], []])
    assert await up_mod._fetch_history_and_live_fks(p_up, "public", ("public",)) == ([rec1], ())

    p_warm_ro = _Once42703Pool(pipe_ok=[[], [], [], rec1])
    assert await ver_mod._fetch_pass1_warm(p_warm_ro, ("public",), "public", for_sync=False) is None

    p_warm_sync = _Once42703Pool(pipe_ok=[[], [], [], [], [rec1]])
    warm_res = await ver_mod._fetch_pass1_warm(p_warm_sync, ("public",), "public", for_sync=True)
    assert (warm_res is not None, warm_res[1] if warm_res else None) == (True, rec1)
    assert ledger_mod.prune_stale_failed(_rec(5, "20260102_bbbbbb", status=2), rec1) is None

    # Cold _fetch_pass1_and_ledger with `_pgdm` present covers for_sync True and False
    cold_pool = _FakePool(pipe_results=[[(1, "public"), (2, "_pgdm")], [], []], one_results=[rec1])
    _, cold_app, cold_fail = await ver_mod._fetch_pass1_and_ledger(
        cold_pool, ("public",), "public", for_sync=False
    )
    assert cold_app is rec1
    assert cold_fail is None
    cold_fail_pipes: list[list[object]] = [
        [[(1, "public"), (2, "_pgdm")], [], []],
        [[], [rec1]],
    ]

    class _ColdTwoPipePool(_FakePool):
        def pipeline(self) -> _FakePipe:
            return _FakePipe(cold_fail_pipes.pop(0))

    _, cold_app2, cold_fail2 = await ver_mod._fetch_pass1_and_ledger(
        _ColdTwoPipePool(), ("public",), "public", for_sync=True
    )
    assert cold_app2 is rec1
    assert cold_fail2 is None

    # _fetch_pass1_warm: missing ledger -> None; permission error -> re-raise
    p_miss = _FakePool(pipe_exc=_pg_err("42P01", "dropped"))
    assert await ver_mod._fetch_pass1_warm(p_miss, ("public",), "public", for_sync=False) is None
    with pytest.raises(PostgresError):
        await ver_mod._fetch_pass1_warm(
            _FakePool(pipe_exc=_pg_err("42501", "denied")),
            ("public",),
            "public",
            for_sync=False,
        )
    assert len(upgrades) == 3
