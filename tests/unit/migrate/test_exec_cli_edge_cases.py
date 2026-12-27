"""Edge-case unit tests covering `_exec`, `_cli`, and `__main__` branches."""

import importlib
import runpy
import sys
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.runtime import Pool, PostgresError
from schema import Region

pytestmark = pytest.mark.unit


def _mod(name: str) -> object:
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


class _AsyncCtxBase(AbstractAsyncContextManager[Self]):
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _FakePipeHandle:
    def __init__(self, value: object = None) -> None:
        self._value = value

    def one_or_none(self) -> object:
        return self._value

    def one(self) -> object:
        return self._value

    def all(self) -> list[object]:
        return list(self._value) if isinstance(self._value, list) else []


class _FakePipeline(_AsyncCtxBase):
    def __init__(
        self, results: list[object] | None = None, *, exc: Exception | None = None
    ) -> None:
        self._results = list(results or ())
        self._exc = exc
        self._idx = 0

    def add(self, _stmt: object) -> _FakePipeHandle:
        val = self._results[self._idx] if self._idx < len(self._results) else None
        self._idx += 1
        return _FakePipeHandle(val)

    async def __aenter__(self) -> Self:
        if self._exc is not None:
            raise self._exc
        return self


@asynccontextmanager
async def _fake_savepoint() -> AsyncIterator[None]:
    yield None


class _FakeTx(_AsyncCtxBase):
    def __init__(
        self,
        *,
        one_or_none_exc: Exception | None = None,
        execute_exc: Exception | None = None,
        pipe_results: list[object] | None = None,
        pipe_exc: Exception | None = None,
    ) -> None:
        self._one_or_none_exc = one_or_none_exc
        self._execute_exc = execute_exc
        self._pipe_results = pipe_results
        self._pipe_exc = pipe_exc

    def savepoint(self) -> AbstractAsyncContextManager[None]:
        return _fake_savepoint()

    async def execute(self, _stmt: object) -> int:
        if self._execute_exc is not None:
            raise self._execute_exc
        return 1

    async def one(self, _stmt: object) -> object:
        return None

    async def one_or_none(self, _stmt: object) -> object:
        if self._one_or_none_exc is not None:
            raise self._one_or_none_exc
        return None

    def pipeline(self, *, commit: bool = False) -> _FakePipeline:
        del commit
        return _FakePipeline(self._pipe_results, exc=self._pipe_exc)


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
        self._all_exc = all_exc
        self._one_exc = one_exc
        self._one_results = list(one_results or ())
        self._all_results = list(all_results or ())
        self._pipe_results = pipe_results
        self._pipe_exc = pipe_exc
        self._tx_queue = list(tx_factory or ())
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

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(self._pipe_results, exc=self._pipe_exc)

    def transaction(self) -> _FakeTx:
        return self._tx_queue.pop(0) if self._tx_queue else _FakeTx()

    async def _execute_ddl(self, ddl: object) -> None:
        self.ddls.append(ddl)


class _FakePoolSub(Pool):
    """Lightweight Pool subclass for unit-testing isinstance(conn, Pool) branches without I/O."""

    def __init__(
        self,
        *,
        one_results: list[object] | None = None,
        all_results: list[list[object]] | None = None,
    ) -> None:
        self._one_results = list(one_results or ())
        self._all_results = list(all_results or ())
        self.ddls: list[object] = []

    async def one(self, _stmt: object) -> object:
        return None

    async def one_or_none(self, *_args: object, **_kwargs: object) -> object:
        return self._one_results.pop(0) if self._one_results else None

    async def all(self, *_args: object, **_kwargs: object) -> list[object]:
        return self._all_results.pop(0) if self._all_results else []

    async def _execute_ddl(self, ddl: object) -> None:
        self.ddls.append(ddl)

    def pipeline(self, *_args: object, **_kwargs: object) -> _FakePipeline:
        return _FakePipeline()

    def transaction(self, *_args: object, **_kwargs: object) -> _FakeTx:
        return _FakeTx()

    async def execute(self, *_args: object, **_kwargs: object) -> int:
        return 0


def test_cli_parser_help_and_error_branches() -> None:
    parser = _mod("pgdorm.migrate._cli._parser")
    assert parser.parse_cli_args([]) is None
    assert parser.parse_cli_args(["--help"]) is None
    assert parser.parse_cli_args(["migration"]) is None
    assert parser.parse_cli_args(["migration", "--help"]) is None
    assert parser.parse_cli_args(["plan", "--help"]) is None

    parsed_al = parser.parse_cli_args(["adopt", "--from-alembic=alembic/versions"])
    assert parsed_al is not None
    assert parsed_al.cmd.from_alembic == "alembic/versions"

    with pytest.raises(ValueError, match="requires a value"):
        parser.parse_cli_args(["plan", "--title"])
    with pytest.raises(ValueError, match="Unknown CLI option"):
        parser.parse_cli_args(["plan", "--bogus-flag"])
    with pytest.raises(ValueError, match="Unknown command"):
        parser.parse_cli_args(["nonexistent-cmd"])
    with pytest.raises(ValueError, match="requires --through"):
        parser.parse_cli_args(["migration", "squash"])
    with pytest.raises(ValueError, match="Unknown migration subcommand"):
        parser.parse_cli_args(["migration", "bogus"])
    with pytest.raises(ValueError, match="Unknown subcommand"):
        parser.parse_cli_args(["skills", "bogus"])


def test_cli_format_init_and_skills_edge_branches(tmp_path: Path) -> None:
    fmt = _mod("pgdorm.migrate._cli._format")
    init_mod = _mod("pgdorm.migrate._cli._init")
    skills_mod = _mod("pgdorm.migrate._cli._skills")
    online_plan = _mod("pgdorm.migrate._cli._online_plan")
    cat = _mod("pgdorm.migrate._catalog")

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
    plan = cat.MigrationPlan(version="20260101_aaaaaa", title="py", steps=(py_step,))
    text = fmt.format_plan(plan, as_json=False)
    assert "custom python op" in text

    rep = cat.DriftReport(
        schema="public",
        items=(),
        invalid_indexes=(("public.item", "ix_bad"),),
    )
    assert "[invalid_index] public.item.ix_bad" in fmt.format_drift(rep, as_json=False)

    with pytest.raises(ValueError, match="Invalid Python package name"):
        init_mod.scaffold_project("123-bad", tmp_path)

    assert skills_mod._package_version("nonexistent-pgdorm-dist-xyz") == "0.0.0"


def test_cli_main_and_module_entrypoint(capsys: pytest.CaptureFixture[str]) -> None:
    cli_app = _mod("pgdorm.migrate._cli._app")
    with pytest.raises(SystemExit) as exc_info:
        cli_app.main(["--help"])
    assert exc_info.value.code == 0
    assert "Usage: pgdorm" in capsys.readouterr().out

    prev_argv = sys.argv[:]
    try:
        sys.argv = ["pgdorm", "--help"]
        with pytest.raises(SystemExit) as exc_mod:
            runpy.run_module("pgdorm.migrate", run_name="__main__")
        assert exc_mod.value.code == 0
    finally:
        sys.argv = prev_argv


async def test_cli_app_and_main_edge_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_app = _mod("pgdorm.migrate._cli._app")
    cli_types = _mod("pgdorm.migrate._cli._types")
    cli_online = _mod("pgdorm.migrate._cli._online")
    cli_online_plan = _mod("pgdorm.migrate._cli._online_plan")

    app = pgdm.MigrationApp(schemas=("public", "billing"))
    assert cli_app._effective_schemas(app, cli_types.CommonOptions(schema="custom")) == ("custom",)

    with pytest.raises(AttributeError, match="has no attribute"):
        cli_app._import_migration_app("pgdorm.migrate:NO_SUCH_ATTR_XYZ")

    assert await cli_app.run_cli(["--bogus-unknown-opt"]) == 2
    assert await cli_app.run_cli(["--help"]) == 0
    assert "Usage: pgdorm" in capsys.readouterr().out

    # Offline squash with app.tables and no DSN exercises model_ctx offline branch.
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    m1 = pgdm.Migration(version="20260101_aaaaaa", title="one", ops=())
    m2 = pgdm.Migration(version="20260102_bbbbbb", title="two", ops=())
    (mig_dir / f"{m1.slug}.py").write_text(
        pgdm.render_python_migration(pgdm.compile_plan((), version=m1.version, title=m1.title)),
        encoding="utf-8",
    )
    (mig_dir / f"{m2.slug}.py").write_text(
        pgdm.render_python_migration(pgdm.compile_plan((), version=m2.version, title=m2.title)),
        encoding="utf-8",
    )
    app_mod_file = tmp_path / "tmp_squash_app_mod.py"
    app_mod_file.write_text(
        "from schema import Region\n"
        "import pgdorm.migrate as pgdm\n"
        "APP = pgdm.MigrationApp(tables=(Region,), schema='core', schemas=('core',))\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc = await cli_app._handle_squash(
            cli_types.SquashCmd(through=m2.version, migrations_dir=str(mig_dir)),
            cli_types.CommonOptions(app="tmp_squash_app_mod:APP", schema="core"),
            {},
        )
        assert rc == 0
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("tmp_squash_app_mod", None)

    # _report_doctor_connect_error without pgbouncer in DSN.
    assert (
        cli_online._report_doctor_connect_error(
            RuntimeError("connection refused"), "postgres://localhost/db", False
        )
        == 1
    )

    # dispatch_online_cmd unsupported command raises MigrationError.
    with pytest.raises(pgdm.MigrationError, match="Unsupported command"):
        await cli_online.dispatch_online_cmd(
            cli_types.InitCmd(),
            app,
            _FakePool(),
            cli_types.CommonOptions(),
            "public",
            ("public",),
        )

    # _print_upgrade_dry_run with --sql and 0 pending migrations emits empty output.
    rc_dry = await cli_online_plan._print_upgrade_dry_run(
        cli_types.UpgradeCmd(dry_run=True, sql=True),
        pgdm.MigrationApp(schema="public"),
        _FakePool(),
        cli_types.CommonOptions(),
        "public",
        pgdm.MigrationPolicy(),
        None,
    )
    assert rc_dry == 0

    # handle_upgrade when app.tables is empty skips post-upgrade plan hint.
    rc_upg = await cli_online_plan.handle_upgrade(
        cli_types.UpgradeCmd(),
        pgdm.MigrationApp(schema="public"),
        _FakePoolSub(),
        cli_types.CommonOptions(),
        "public",
        pgdm.MigrationPolicy(),
    )
    assert rc_upg == 0


async def test_cli_status_catches_migration_error_from_plan_upgrade(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_online = _mod("pgdorm.migrate._cli._online")
    cli_types = _mod("pgdorm.migrate._cli._types")

    class _StatusApp(pgdm.MigrationApp):
        async def check_drift(self, *_a: object, **_kw: object) -> pgdm.DriftReport:
            return pgdm.DriftReport(schema="public", items=())

        async def history(self, *_a: object, **_kw: object) -> list[pgdm.MigrationRecord]:
            return []

        async def plan_upgrade(self, *_a: object, **_kw: object) -> pgdm.UpgradeDryRunPlan:
            raise pgdm.MigrationError("chain error")

    rc = await cli_online._handle_status_or_drift(
        cli_types.StatusCmd(),
        _StatusApp(schema="public"),
        _FakePool(),
        cli_types.CommonOptions(json_output=True),
        "public",
    )
    assert rc == 0
    assert '"pending_migrations": []' in capsys.readouterr().out


def test_exec_policy_upgrade_baseline_and_verify_helpers() -> None:
    policy_mod = _mod("pgdorm.migrate._exec._policy")
    upgrade_mod = _mod("pgdorm.migrate._exec._upgrade")
    baseline_mod = _mod("pgdorm.migrate._exec._baseline")
    verify_mod = _mod("pgdorm.migrate._exec._verify")

    raw_set: object = {"t1"}
    pol = pgdm.MigrationPolicy(ignore_tables=raw_set)  # ty: ignore[invalid-argument-type]
    assert pol.ignore_tables == frozenset({"t1"})
    tgt = pgdm.MigrationTarget(tables=(), ignore_tables=raw_set)  # ty: ignore[invalid-argument-type]
    assert tgt.ignore_tables == frozenset({"t2"}) or tgt.ignore_tables == frozenset({"t1"})
    opt = pgdm.AdoptOptions(ignore_tables=raw_set)  # ty: ignore[invalid-argument-type]
    assert opt.ignore_tables == frozenset({"t1"})

    scope = policy_mod.ManagedScope(
        target_schema="public",
        roles=("PUBLIC", pgd.Role("r1"), pgd.Role("r1")),
    )
    assert scope.role_names == ("r1",)

    class _NoSchemaTable:
        __pg_schema__ = None

    assert policy_mod._schema_from_table_list((_NoSchemaTable,)) is None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _FakeReservedOp:
        op_kind: str = "drop_table"
        table: str = "_pgdorm.migration_record"

    assert policy_mod._schema_from_single_op(_FakeReservedOp(), "public") is None
    assert policy_mod._first_clean_schema(("", "   ")) is None

    with pytest.raises(pgdm.HistoryDivergenceError, match="strictly increasing"):
        upgrade_mod._check_monotonic_versions(
            (
                pgdm.Migration(version="20260102_bbbbbb", title="b", ops=()),
                pgdm.Migration(version="20260101_aaaaaa", title="a", ops=()),
            )
        )

    assert baseline_mod._resolve_baseline_version("20260101_aaaaaa", None, "public", "h", "h") == (
        "20260101_aaaaaa"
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

    assert verify_mod._unpack_tables_arg(Region)[0] == (Region,)
    assert verify_mod._unpack_tables_arg(None)[0] == ()

    app = pgdm.MigrationApp(tables=(Region,), schema="core", schemas=("core",))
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
    plan_ren = app.plan_offline(
        migrations=(m1,),
        schema="core",
        renames=("region.old_code=code",),
    )
    assert any(op.op_kind == "rename_column" for op in plan_ren.ops)


async def test_exec_batch_and_ledger_error_branches() -> None:
    batch_mod = _mod("pgdorm.migrate._exec._batch")
    lq_mod = _mod("pgdorm.migrate._exec._ledger_queries")
    ledger_mod = _mod("pgdorm.migrate._exec._ledger")
    cat = _mod("pgdorm.migrate._catalog")

    assert batch_mod.parse_add_nn_nv(
        "ALTER TABLE public.item ADD CONSTRAINT nn_x NOT NULL col_a NOT VALID"
    ) == ("public.item", "nn_x", "col_a")
    assert batch_mod.parse_validate_con("ALTER TABLE public.item VALIDATE CONSTRAINT nn_x") == (
        "public.item",
        "nn_x",
    )

    with pytest.raises(TypeError, match="batch flushing"):
        await batch_mod._flush_batch(object(), [object()], [None])
    with pytest.raises(TypeError, match="DDL execution"):
        await batch_mod._exec_ddl_on(object(), object())
    with pytest.raises(TypeError, match="query execution"):
        await batch_mod._exec_query_action(object(), object())

    # Snapshot cache overflow (> 256) and None lookup.
    snap = pgdm.SchemaSnapshot(schema="public")
    for idx in range(260):
        lq_mod.remember_recorded_snapshot(f"h_{idx}", snap)
    assert lq_mod.lookup_recorded_snapshot(None) is None

    # Non-missing-ledger error re-raises cleanly; missing-ledger returns empty/None.
    bad_pool = _FakePool(all_exc=_pg_err("42501", "perm"), one_exc=_pg_err("42501", "perm"))
    with pytest.raises(PostgresError):
        await lq_mod.latest_applied(bad_pool)
    with pytest.raises(PostgresError):
        await lq_mod.adopted_history(bad_pool)

    miss_pool = _FakePool(all_exc=_pg_err("42P01", "missing"))
    assert await lq_mod.adopted_history(miss_pool) == []
    assert await lq_mod.adopted_history(miss_pool, schema="core") == []
    uid = uuid4()
    assert (
        await lq_mod.find_already_applied_steps(
            miss_pool, target_schema="public", version="v1", checksum=uid
        )
        == frozenset()
    )
    assert (
        await lq_mod.find_already_applied_steps(
            _FakePool(), target_schema="public", version="v1", checksum=uid
        )
        == frozenset()
    )

    # latest_applied_and_failed drops stale failed record with id <= applied.id.
    app_rec = _rec(5, "20260102_bbbbbb", status=2)
    fail_rec = _rec(3, "20260101_aaaaaa", status=3)
    got_app, got_fail = await lq_mod.latest_applied_and_failed(
        _FakePool(pipe_results=[app_rec, fail_rec]), schema="public"
    )
    assert got_app is app_rec
    assert got_fail is None

    # _ledger.py non-missing error re-raises & active lock in parent check.
    with pytest.raises(PostgresError):
        await ledger_mod._read_layout_fingerprint(bad_pool)
    fp = ledger_mod._ledger_fingerprint()
    boot_pool = _FakePool(
        one_results=[(fp,)],
        pipe_exc=_pg_err("42501"),
    )
    with pytest.raises(PostgresError):
        await ledger_mod.check_no_active_running(boot_pool, "public")
    with pytest.raises(PostgresError):
        await ledger_mod._acquire_fast_1rtt(
            _FakePool(pipe_exc=_pg_err("42501")),
            eff_schema="public",
            lock_key="k",
            reclaim_stmt=object(),
            rec_row=app_rec,
            start_detail=None,
        )
    upgrade_mod = _mod("pgdorm.migrate._exec._upgrade")
    with pytest.raises(PostgresError):
        await upgrade_mod._fetch_history_and_live_fks(
            _FakePool(pipe_exc=_pg_err("42501")), "public", ("public",)
        )
    role_step = pgdm.MigrationStep(
        op_kind="create_role", description="r", action=cat.DdlAction(ddl=object())
    )
    py_step = pgdm.MigrationStep(
        op_kind="run_python", description="p", action=cat.PythonAction(name="p", fn=lambda _c: None)
    )
    assert not batch_mod._can_pipeline_ddl_steps((role_step, role_step))
    assert not batch_mod._can_pipeline_ddl_steps((py_step, py_step))
    with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
        await ledger_mod._acquire_with_parent_check(
            _FakePool(tx_factory=[_FakeTx(pipe_results=[None, None, app_rec, None])]),
            eff_schema="public",
            lock_key="k",
            reclaim_stmt=object(),
            rec_row=app_rec,
            parent_version=None,
            start_detail=None,
        )

    # acquire_running retries once on missing-ledger error (42P01) when pool was cached warm.
    class _RetryAcquirePool(_FakePool):
        def __init__(self) -> None:
            super().__init__(one_results=[(fp,)])
            self._pipe_attempts = 0

        def pipeline(self) -> _FakePipeline:
            self._pipe_attempts += 1
            if self._pipe_attempts == 1:
                return _FakePipeline(exc=_pg_err("42P01", "dropped ledger"))
            return _FakePipeline([None, None, app_rec, None])

    retry_pool = _RetryAcquirePool()
    lq_mod._BOOTSTRAPPED_POOLS.add(lq_mod._pool_token(retry_pool))
    rec_id = await ledger_mod.acquire_running(
        retry_pool,
        cat.MigrationPlan(version="20260103_cccccc", title="retry"),
        mode=pgdm.enums.MigrationModeEnum.SYNC,
    )
    assert rec_id == 5

    # MigrationApp.adopted delegates to ledger adopted_history.
    assert await pgdm.MigrationApp(schema="public").adopted(miss_pool) == []


async def test_exec_partition_index_runner_and_tx_retry_branches() -> None:
    part_mod = _mod("pgdorm.migrate._exec._partition_index")
    runner_mod = _mod("pgdorm.migrate._exec._runner")
    tx_mod = _mod("pgdorm.migrate._exec._tx_batch")
    cat = _mod("pgdorm.migrate._catalog")

    long_name = part_mod._child_index_name("ix_" + "a" * 50, "child_" + "b" * 30)
    assert len(long_name) == 63

    p_sub = _FakePoolSub()
    assert await part_mod._fetch_attached_child_tables(p_sub, {}) == set()
    assert await part_mod._fetch_attached_child_tables(p_sub, {0: ("public", "ix")}) == set()

    idx_snap = pgdm.IndexSnapshot(name="ix_part", columns=("a",))
    step_no_part = cat.MigrationStep(
        op_kind="create_index",
        description="plain",
        action=cat.PythonAction(name="noop", fn=lambda _c: _noop_coro()),
    )
    with pytest.raises(pgdm.MigrationError, match="without partitioned_index"):
        await part_mod.execute_online_partitioned_index(p_sub, step_no_part)

    compiled_ddl_cls = _mod("pgdorm.query._internal").CompiledDdl

    part_step = cat.MigrationStep(
        op_kind="create_index",
        description="part",
        action=cat.DdlAction(
            ddl=compiled_ddl_cls(sql="SELECT 1"),
            partitioned_index=cat.PartitionedIndexTarget(
                schema="public", table="ev", index=idx_snap
            ),
        ),
    )
    with pytest.raises(pgdm.MigrationError, match="cannot run inside a Transaction"):
        await part_mod.execute_online_partitioned_index(object(), part_step)

    # parent_rel is None executes ON ONLY DDL directly and returns.
    p_missing = _FakePoolSub(one_results=[None])
    await part_mod.execute_online_partitioned_index(p_missing, part_step)
    assert len(p_missing.ddls) == 1

    # _ensure_partition_subtree_index skips attached child and skips already-valid child index.
    p_tree = _FakePoolSub(
        all_results=[
            [(101, "public", "ev_p1", "r"), (102, "public", "ev_p2", "r")],
            [(99, 101)],
        ],
        one_results=[
            (99, "I"),
            (555, True),
        ],
    )
    await part_mod._ensure_partition_subtree_index(
        p_tree,
        idx_snap,
        parent_rel_oid=10,
        parent_idx_schema="public",
        parent_idx_name="ix_part",
    )
    assert len(p_tree.ddls) == 1

    # _ensure_partition_subtree_index when parent index relation is missing (`idx_rel is None`).
    p_tree_none = _FakePoolSub(
        all_results=[[(103, "public", "ev_p3", "r")]],
        one_results=[None, None],
    )
    await part_mod._ensure_partition_subtree_index(
        p_tree_none,
        idx_snap,
        parent_rel_oid=10,
        parent_idx_schema="public",
        parent_idx_name="ix_part",
    )
    assert len(p_tree_none.ddls) == 2

    # _finalize_after_hash mismatch fails migration & raises DriftError.
    live_snap = pgdm.SchemaSnapshot(schema="public")

    class _AfterPool(_FakePool):
        pass

    plan = cat.MigrationPlan(version="20260104_dddddd", title="bad_hash", schema="public")
    ctx = _mod("pgdorm.migrate._exec._policy").PlanRunContext(
        after_hash_schemas=("public",),
        expected_after_hash="0" * 64,
    )
    p_after = _AfterPool(pipe_results=[[], [], []], one_results=[None])
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await runner_mod._finalize_after_hash(
            p_after,
            plan,
            rec_id=1,
            t_start=0.0,
            verified_after_hash=None,
            ignore_tables=frozenset(),
            ctx=ctx,
        )

    # _check_sync_drift returns immediately when latest SYNC failure is resumable.
    applied_rec = _rec(1, "20260101_aaaaaa", status=2, after_hash="hash_a")
    failed_sync = _rec(2, "20260102_bbbbbb", status=3, before_hash="hash_a")
    await runner_mod._check_sync_drift(
        _FakePool(pipe_results=[applied_rec, failed_sync]),
        (),
        cat.MigrationPlan(
            version="20260103_cccccc",
            title="s3",
            schema="public",
            before_snapshot_hash="hash_b",
        ),
        pgdm.MigrationPolicy(),
    )

    # Sequential lock-timeout (55P03) retry succeeds on attempt 2.
    calls = 0

    async def _flaky_py(_tx: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _pg_err("55P03", "lock timeout")

    py_step = cat.MigrationStep(
        op_kind="run_python",
        description="flaky",
        action=cat.PythonAction(name="flaky", fn=_flaky_py),
    )
    res_h = await tx_mod.run_tx_step_group(
        _FakePool(),
        1,
        [(0, py_step)],
        lock_policy=pgdm.LockPolicy(lock_retries=2, lock_retry_delay=0.001),
        managed_schemas=("public",),
    )
    assert (res_h, calls, live_snap.schema) == (None, 2, "public")

    # sync_schema closes out an already-converged failed SYNC when plan is empty.
    lq_mod = _mod("pgdorm.migrate._exec._ledger_queries")
    empty_hash = pgdm.SchemaSnapshot(schema="public").canonical_hash()
    rec_done = _rec(9, "20260105_eeeeee", status=2, after_hash=empty_hash)
    rec_fail = _rec(8, "20260104_dddddd", status=3, before_hash="hash_prev")
    rec_prev = _rec(7, "20260103_cccccc", status=2, after_hash="hash_prev")
    q_pipes = [[[], [], []], [rec_prev, rec_fail], [None, None, rec_done, None], [rec_done, None]]

    class _SyncEmptyPool(_FakePool):
        def pipeline(self) -> _FakePipeline:
            return _FakePipeline(q_pipes.pop(0) if q_pipes else [])

        async def execute(self, _stmt: object) -> int:
            return 0

    sync_pool = _SyncEmptyPool()
    lq_mod._BOOTSTRAPPED_POOLS.add(lq_mod._pool_token(sync_pool))
    assert await runner_mod.sync_schema(sync_pool, (), schema="public") is rec_done


async def _noop_coro() -> None:
    return None
