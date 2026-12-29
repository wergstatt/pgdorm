"""Unit edge-case tests for migrate/_plan planning, diffing, replay, render, and versioning."""

import importlib
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import DependencyState, GrantTargetKind, Privilege


def _col(name: str, pg_type: str = "text", *, nullable: bool = True) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(name=name, pg_type=pg_type, nullable=nullable)


def _tbl(
    name: str, *cols: pgdm.ColumnSnapshot, schema: str = "public", pk: tuple[str, ...] = ()
) -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(name=name, schema=schema, columns=cols, primary_key_columns=pk)


def test_drop_index_diff_drift_renames_and_rbac(tmp_path: Path) -> None:
    diff_rbac = importlib.import_module("pgdorm.migrate._plan._diff_rbac")

    cur_ix = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                schema="public",
                columns=(_col("id", "bigint", nullable=False),),
                primary_key_columns=("id",),
                indexes=(pgdm.IndexSnapshot(name="ix_broken", columns=("id",), valid=False),),
            )
        },
    )
    assert (
        pgdm.compile_plan(
            (pgdm.DropIndex(table="item", name="ix_broken"),),
            schema="public",
            current_snapshot=cur_ix,
            version="20260101_000001",
            title="drop_invalid",
        ).hazards
        == ()
    )

    des_ext = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public",),
        tables={
            "ghost_type": pgdm.TableSnapshot(
                name="ghost_type", schema="public", columns=(), type_seeds=(("1", "ONE"),)
            )
        },
        extensions=("plpgsql", "pg_trgm"),
    )
    ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={}),
        des_ext,
        extension_schemas={"pg_trgm": "ext"},
    )
    assert any(isinstance(op, pgdm.CreateSchema) and op.schema == "ext" for op in ops)
    assert any(
        isinstance(op, pgdm.CreateExtension) and op.name == "pg_trgm" and op.schema == "ext"
        for op in ops
    )
    assert not any(isinstance(op, pgdm.CreateExtension) and op.name == "plpgsql" for op in ops)
    assert not any(isinstance(op, pgdm.SyncTypeTable) for op in ops)

    rec = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                schema="public",
                columns=(_col("id", "bigint", nullable=False),),
                primary_key_columns=("id",),
                indexes=(pgdm.IndexSnapshot(name="ix_expected", columns=("id",)),),
            )
        },
    )
    live = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": _tbl("item", _col("id", "bigint", nullable=False), pk=("id",))},
    )
    assert any(
        item.kind == "drop_index" and item.table == "item"
        for item in pgdm.detect_drift(rec, live).items
    )

    cur_ren = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=("core", "desk"),
        tables={
            "desk.obsolete": _tbl("obsolete", _col("id", "bigint", nullable=False), schema="desk"),
            "desk.guest": _tbl(
                "guest",
                _col("id", "bigint", nullable=False),
                _col("phone"),
                _col("code", nullable=False),
                schema="desk",
                pk=("id",),
            ),
        },
    )
    des_ren = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=("core", "desk"),
        tables={
            "desk.guest": _tbl(
                "guest",
                _col("id", "bigint", nullable=False),
                _col("contact_phone"),
                _col("badge_label"),
                _col("alpha_code", nullable=False),
                _col("beta_code", nullable=False),
                schema="desk",
                pk=("id",),
            )
        },
    )
    assert pgdm.detect_potential_renames(cur_ren, des_ren) == (
        ("desk.guest", "phone", "contact_phone"),
    )

    grant_ops = [
        op
        for op in pgdm.diff_snapshots(
            pgdm.SchemaSnapshot(schema="public"),
            pgdm.SchemaSnapshot(
                schema="public",
                grants=(
                    pgdm.GrantSnapshot(
                        role="app_role",
                        target_kind=GrantTargetKind.SCHEMA,
                        schema="public",
                        table=None,
                        privileges=(Privilege.ALL,),
                    ),
                ),
            ),
        )
        if isinstance(op, pgdm.GrantSchema)
    ]
    assert len(grant_ops) == 1
    assert set(grant_ops[0].privileges) == {
        Privilege.USAGE,
        Privilege.CREATE,
    }
    assert (
        diff_rbac._table_grant_ref("public", None, default_schema="public", multi_schema=False)
        == "public"
    )


def test_historical_order_rebase_renames_render_replay_table_sql_and_versioning(
    tmp_path: Path,
) -> None:
    order_mod, op_base = (
        importlib.import_module("pgdorm.migrate._plan._order"),
        importlib.import_module("pgdorm.migrate._plan._op_base"),
    )
    rebase_mod, renames_mod = (
        importlib.import_module("pgdorm.migrate._plan._rebase"),
        importlib.import_module("pgdorm.migrate._plan._renames"),
    )
    render_mod, replay_table = (
        importlib.import_module("pgdorm.migrate._plan._render"),
        importlib.import_module("pgdorm.migrate._plan._replay_table"),
    )
    table_sql, ver_mod = (
        importlib.import_module("pgdorm.migrate._plan._table_sql"),
        importlib.import_module("pgdorm.migrate._plan._versioning"),
    )

    hist_cls = pgdm.historical_table(
        pgdm.TableSnapshot(
            name="notes",
            schema="",
            columns=(
                pgdm.ColumnSnapshot(
                    name="body", pg_type="text", nullable=False, collation="MyCollation"
                ),
                pgdm.ColumnSnapshot(name="meta", pg_type="jsonb", nullable=True),
            ),
        ),
        "notes",
    )
    assert hist_cls.__pg_columns__["body"].collation == '"MyCollation"'
    assert isinstance(hist_cls.__pg_columns__["meta"].type_decorator, pgd.types.TypeDecorator)
    assert hist_cls.__pg_columns__["meta"].type_decorator.process_bind_param({"k": 1}) == {"k": 1}
    resolved = pgdm.historical_table(
        pgdm.SchemaSnapshot(
            schema="public",
            schemas=("public", "custom"),
            tables={
                "custom.notes": _tbl(
                    "notes", _col("id", "bigint", nullable=False), schema="custom", pk=("id",)
                )
            },
        ),
        "notes",
    )
    assert (resolved.__pg_table__, resolved.__pg_schema__) == ("notes", "custom")

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _CyclicOp:
        op_kind: str
        provides_key: str
        requires_key: str

        def hazards(self, *, is_new_table: bool = False) -> tuple[pgdm.MigrationHazard, ...]:
            return ()

        def provides(
            self, default_schema: str, *, current: pgdm.SchemaSnapshot | None = None
        ) -> frozenset[object]:
            return frozenset({op_base.dep("custom", default_schema, "", self.provides_key)})

        def requires(
            self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
        ) -> frozenset[object]:
            return frozenset({op_base.dep("custom", default_schema, "", self.requires_key)})

    op_a, op_b = (
        _CyclicOp(op_kind="custom_a", provides_key="a", requires_key="b"),
        _CyclicOp(op_kind="custom_b", provides_key="b", requires_key="a"),
    )
    assert order_mod.order_ops_by_dependencies((op_a, op_b), schema="public") == [op_a, op_b]  # ty: ignore[invalid-argument-type]

    res = rebase_mod.SquashResult(
        squashed_version="20260102_000001",
        output_path=tmp_path / "out.py",
        squashed_versions=("20260101_000001", "20260102_000001"),
    )
    assert res.squashed_path == tmp_path / "out.py"
    assert res.removed_versions == (
        "20260101_000001",
        "20260102_000001",
    )
    (tmp_path / "20260101_aaaaaa_init.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "_POOL = {'m': pgdm.Migration(version='20260101_aaaaaa', title='init', ops=())}\n"
        "M_INIT = _POOL['m']\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="top-level Migration"):
        rebase_mod.rebase_migration_files(
            tmp_path, applied_versions=frozenset(), after_version="20260105_aaaaaa"
        )

    snap = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public", "custom"),
        tables={"custom.item": _tbl("item", _col("old_c"), schema="custom")},
    )
    assert renames_mod._type_compat_rank("varchar(10)", "text") == 1
    assert renames_mod._col_type_lookup(snap, "item", "old_c") == "text"
    assert renames_mod._col_type_lookup(snap, "nonexistent", "old_c") is None
    assert (
        renames_mod._find_column_hints(
            (pgdm.DropColumn(table="item", column="old_c"),), current=snap
        )
        == []
    )
    with pytest.raises(ValueError, match="empty schema"):
        renames_mod._parse_tbl_rename_spec(".old=new")
    assert (
        len(
            [
                op
                for op in renames_mod.apply_rename_overrides(
                    [
                        pgdm.DropColumn(table="item", column="old_c"),
                        pgdm.AddColumn(table="item", column=_col("new_c")),
                        pgdm.DropColumn(table="custom.other", column="a"),
                        pgdm.AddColumn(table="custom.other", column=_col("b")),
                    ],
                    renames=(("item", "old_c", "new_c"), ("custom.other", "a", "b")),
                )
                if isinstance(op, pgdm.RenameColumn)
            ]
        )
        == 2
    )

    uid = UUID("00000000-0000-0000-0000-000000000001")
    assert (
        render_mod._render_json_mapping({}, 0),
        render_mod._render_json_value(DependencyState.PRESENT, 0),
        render_mod._render_json_value(uid, 0),
        render_mod._render_scalar_arg(DependencyState.PRESENT),
    ) == ("{}", '"present"', repr(uid), '"present"')

    base_pop = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public", "custom"),
        tables={
            "custom.alpha": _tbl("alpha", _col("id", "bigint", nullable=False), schema="custom"),
            "custom.beta": _tbl("beta", _col("id", "bigint", nullable=False), schema="custom"),
        },
        grants=(
            pgdm.GrantSnapshot(
                role="reader",
                target_kind=GrantTargetKind.TABLE,
                schema="custom",
                table="beta",
                privileges=(Privilege.SELECT,),
            ),
        ),
    )
    m_ops = pgdm.Migration(
        version="20260101_000001",
        title="edge_replay",
        ops=(
            pgdm.GrantSchema(schema="public", role="reader", privileges=(Privilege.ALL,)),
            pgdm.CreateTable(
                table=_tbl("events", _col("id", "bigint", nullable=False), schema="analytics")
            ),
            pgdm.RenameColumn(table="beta", old_name="id", new_name="beta_id"),
            pgdm.RenameTable(old_name="ghost", new_name="phantom"),
            pgdm.RenameColumn(table="ghost", old_name="a", new_name="b"),
            pgdm.DropIndex(table="ghost", name="ix_ghost"),
            pgdm.DropPolicy(table="ghost", name="p_ghost"),
        ),
    )
    out = pgdm.replay_migrations_to_snapshot(
        (m_ops,), schema="public", schemas=("public", "extra"), base_snapshot=base_pop
    )
    assert "analytics" in out.schemas
    assert "extra" in out.schemas
    assert any(c.name == "beta_id" for c in out.tables["custom.beta"].columns)
    assert any(
        g.target_kind is GrantTargetKind.SCHEMA
        and set(g.privileges) == {Privilege.USAGE, Privilege.CREATE}
        for g in out.grants
    )
    assert (
        pgdm.replay_migrations_to_snapshot(
            (),
            schema="public",
            base_snapshot=pgdm.SchemaSnapshot(schema="public", schemas=("public",)),
        ).tables
        == {}
    )
    tbl_noop = _tbl("item", _col("id", "bigint", nullable=False))
    assert replay_table._mutate_table(tbl_noop, pgdm.AnalyzeTable(table="item")) is tbl_noop

    sql_col = table_sql._format_col_sql(
        pgdm.ColumnSnapshot(
            name="title",
            pg_type="text",
            nullable=False,
            not_null_constraint="nn_title",
            collation="C",
        )
    )
    assert 'COLLATE "C"' in sql_col
    assert "CONSTRAINT nn_title NOT NULL" in sql_col
    assert (
        table_sql.format_collation_sql('"already_quoted"'),
        table_sql.format_collation_sql("public.my_coll"),
        table_sql.format_collation_sql("en_US"),
        table_sql.format_collation_sql(None),
    ) == ('"already_quoted"', "public.my_coll", '"en_US"', None)

    saved = ver_mod._LAST_VERSION_STATE[0]
    try:
        today = f"{datetime.now(UTC):%Y%m%d}"
        ver_mod._LAST_VERSION_STATE[0] = (today, ver_mod._MS_PER_DAY - 1)
        rolled = pgdm.new_migration_version()
        assert rolled > f"{today}_zzzzzz" or rolled.endswith("_000000")
        ver_mod._LAST_VERSION_STATE[0] = ("20991231", 5)
        assert pgdm.new_migration_version().startswith("20991231_")
    finally:
        ver_mod._LAST_VERSION_STATE[0] = saved

    @dataclass(frozen=True, slots=True)
    class _PlainSub:
        x: int

    class _WeirdToDict:
        op_kind = "weird"

        def to_dict(self) -> list[int]:
            return [1, 2]

    assert ver_mod._serialize_op_field(_PlainSub(x=7)) == {"x": 7}
    assert ver_mod.op_to_dict(_WeirdToDict()) == {"op_kind": "weird"}
    txt = tmp_path / "readme.txt"
    txt.write_text("not python", encoding="utf-8")
    assert ver_mod._load_migrations_from_file(txt) == []


async def test_exec_batch_non_tx_runner_tx_batch_upgrade_and_verify_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch_mod, non_tx_mod = (
        importlib.import_module("pgdorm.migrate._exec._batch"),
        importlib.import_module("pgdorm.migrate._exec._non_tx"),
    )
    runner_mod, tx_batch_mod = (
        importlib.import_module("pgdorm.migrate._exec._runner"),
        importlib.import_module("pgdorm.migrate._exec._tx_batch"),
    )
    upgrade_mod, verify_mod = (
        importlib.import_module("pgdorm.migrate._exec._upgrade"),
        importlib.import_module("pgdorm.migrate._exec._verify"),
    )

    ddl_act = batch_mod.DdlAction(ddl=cast(Any, SimpleNamespace(sql="SELECT 1")))
    s_n1 = batch_mod.MigrationStep(
        op_kind="add_column", description="a", action=ddl_act, transactional=True
    )
    s_n2 = batch_mod.MigrationStep(
        op_kind="add_column", description="b", action=ddl_act, transactional=True
    )
    s_bar = batch_mod.MigrationStep(
        op_kind="drop_table", description="c", action=ddl_act, transactional=True
    )
    assert (
        len(batch_mod._group_steps([s_n1, s_n2])),
        len(batch_mod._group_steps([s_n1, s_bar])),
    ) == (1, 2)

    class _SqlStateError(Exception):
        def __init__(self, sqlstate: str, msg: str) -> None:
            super().__init__(msg)
            self.sqlstate = sqlstate

    assert non_tx_mod._is_non_tx_timeout_error(
        _SqlStateError("57014", "canceling statement timeout")
    )
    assert not non_tx_mod._is_non_tx_timeout_error(_SqlStateError("57014", "user cancel"))

    async def _boom(*_a: object, **_kw: object) -> None:
        raise _SqlStateError("55P03", "lock timeout")

    lease_ok = False

    class _FakeLease:
        rec_id = 1

        async def is_alive(self, _pool: object) -> bool:
            return lease_ok

    monkeypatch.setattr(non_tx_mod, "execute_step", _boom)
    fake_lease = cast(Any, _FakeLease())
    lp = pgdm.LockPolicy(lock_retries=1, lock_retry_delay=0.0)
    with pytest.raises(non_tx_mod._LeaseLostError):
        await non_tx_mod._run_non_tx_attempts(
            cast(Any, object()),
            cast(Any, object()),
            fake_lease,
            s_n1,
            lock_policy=lp,
            known_indexes=None,
        )
    lease_ok = True
    with pytest.raises(pgdm.MigrationLockError):
        await non_tx_mod._run_non_tx_attempts(
            cast(Any, object()),
            cast(Any, object()),
            fake_lease,
            s_n1,
            lock_policy=lp,
            known_indexes=None,
        )

    drift_calls: list[str] = []

    async def _fake_drift(*_a: object, **_kw: object) -> object:
        drift_calls.append("called")
        return SimpleNamespace(drift_summary="drifted")

    monkeypatch.setattr(runner_mod, "check_drift", _fake_drift)
    latest_v1 = cast(Any, SimpleNamespace(version="v1", after_snapshot_hash="hash_a"))
    p_mis, p_none = (
        SimpleNamespace(schema="core", before_snapshot_hash="hash_b", ops=()),
        SimpleNamespace(schema="core", before_snapshot_hash=None, ops=()),
    )
    assert (
        await runner_mod._check_sync_drift(
            cast(Any, object()),
            (),
            cast(Any, p_mis),
            pgdm.MigrationPolicy(allow_drift=True),
            latest=latest_v1,
            failed_rec=None,
        )
        == "v1"
    )
    assert (
        await runner_mod._check_sync_drift(
            cast(Any, object()),
            (),
            cast(Any, p_none),
            pgdm.MigrationPolicy(allow_drift=False),
            latest=latest_v1,
            failed_rec=None,
        )
        == "v1"
    )
    assert drift_calls == []
    with pytest.raises(pgdm.DriftError):
        await runner_mod._check_sync_drift(
            cast(Any, object()),
            (),
            cast(Any, p_mis),
            pgdm.MigrationPolicy(allow_drift=False),
            latest=latest_v1,
            failed_rec=None,
        )
    assert drift_calls == ["called"]

    pipe_commits: list[bool] = []

    class _FakePool:
        @asynccontextmanager
        async def transaction(self) -> Any:
            class _FakeTx:
                @asynccontextmanager
                async def pipeline(self, *, commit: bool = False) -> Any:
                    pipe_commits.append(commit)
                    yield SimpleNamespace(add=lambda _s: None, _enqueue=lambda *_a, **_kw: None)

            yield _FakeTx()

    async def _fake_verify_after(*_a: object, **_kw: object) -> str:
        return "verified_hash"

    async def _noop_rec(*_a: object, **_kw: object) -> None:
        return None

    monkeypatch.setattr(tx_batch_mod, "_verify_after_hash_in_tx", _fake_verify_after)
    monkeypatch.setattr(tx_batch_mod, "record_step_event", _noop_rec)
    await tx_batch_mod._exec_pipelined_attempt(
        cast(Any, _FakePool()),
        1,
        [(0, s_n1)],
        lock_policy=lp,
        managed_schemas=("core",),
        after_check=None,
    )
    await tx_batch_mod._exec_pipelined_attempt(
        cast(Any, _FakePool()),
        1,
        [(0, s_n1)],
        lock_policy=lp,
        managed_schemas=("core",),
        after_check=cast(Any, SimpleNamespace()),
    )
    assert pipe_commits == [True, False]
    with pytest.raises(pgdm.MigrationLockError):
        await tx_batch_mod._record_and_raise_failure(
            cast(Any, object()), 1, (0, s_n1), RuntimeError("lt"), is_lock_timeout=True
        )
    with pytest.raises(ValueError, match="plain"):
        await tx_batch_mod._record_and_raise_failure(
            cast(Any, object()), 1, (0, s_n1), ValueError("plain"), is_lock_timeout=False
        )

    introspect_calls: list[str] = []

    async def _fake_introspect(*_a: object, **_kw: object) -> pgdm.SchemaSnapshot:
        introspect_calls.append("hit")
        return pgdm.SchemaSnapshot(schema="core")

    monkeypatch.setattr(upgrade_mod, "introspect_schemas", _fake_introspect)
    fake_chain = upgrade_mod._UpgradeChainCtx(
        prim="core",
        tbls=(),
        explicit_schemas=(),
        chain_managed=("core",),
        initial_roles=frozenset(),
        type_tbls=(),
        exp_exts=(),
        pol=pgdm.MigrationPolicy(),
    )
    await upgrade_mod._verify_before_hash(
        cast(Any, object()),
        cast(Any, SimpleNamespace(version="v1", before_snapshot_hash=None)),
        fake_chain,
        managed_schs=("core",),
        tracked_roles=frozenset(),
    )
    assert introspect_calls == []
    with pytest.raises(pgdm.DriftError):
        await upgrade_mod._verify_before_hash(
            cast(Any, object()),
            cast(Any, SimpleNamespace(version="v1", before_snapshot_hash="wrong_hash")),
            fake_chain,
            managed_schs=("core",),
            tracked_roles=frozenset(),
        )
    assert introspect_calls == ["hit"]

    viols: list[str] = []
    verify_mod._collect_table_fk_violations(
        pgdm.TableSnapshot(
            name="t",
            schema="core",
            foreign_keys=(
                pgdm.FkSnapshot(
                    name="fk_ext",
                    columns=("ext_id",),
                    ref_schema="other",
                    ref_table="ext",
                    ref_columns=("id",),
                ),
                pgdm.FkSnapshot(
                    name="fk_ok",
                    columns=("ok_id",),
                    ref_schema="core",
                    ref_table="region",
                    ref_columns=("id",),
                ),
            ),
        ),
        {"core"},
        "core",
        viols,
        set(),
    )
    assert len(viols) == 1
    assert "fk_ext" in viols[0]
