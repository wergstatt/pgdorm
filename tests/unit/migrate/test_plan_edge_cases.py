"""Unit edge-case tests for migrate/_plan planning, diffing, replay, render, and versioning."""

import importlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import DependencyState, GrantTargetKind, Privilege


def _col(name: str, pg_type: str = "text", *, nullable: bool = True) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(name=name, pg_type=pg_type, nullable=nullable)


def _tbl(
    name: str,
    *cols: pgdm.ColumnSnapshot,
    schema: str = "public",
    pk: tuple[str, ...] = (),
) -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name=name,
        schema=schema,
        columns=cols,
        primary_key_columns=pk,
    )


def test_alembic_docstring_leading_blanks_and_whitespace_only() -> None:
    alembic_mod = importlib.import_module("pgdorm.migrate._plan._alembic")
    title, dt = alembic_mod._parse_docstring_meta(
        "\n\n  Add audit log  \nCreate Date: 2026-01-02 03:04:05"
    )
    assert title == "Add audit log"
    assert dt == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    blank_title, blank_dt = alembic_mod._parse_docstring_meta("   \n\t\n  ")
    assert blank_title == ""
    assert blank_dt is None


def test_compile_drop_index_skips_hazard_for_invalid_index() -> None:
    bad_ix = pgdm.IndexSnapshot(name="ix_broken", columns=("id",), valid=False)
    cur = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                schema="public",
                columns=(_col("id", "bigint", nullable=False),),
                primary_key_columns=("id",),
                indexes=(bad_ix,),
            )
        },
    )
    plan = pgdm.compile_plan(
        (pgdm.DropIndex(table="item", name="ix_broken"),),
        schema="public",
        current_snapshot=cur,
        version="20260101_000001",
        title="drop_invalid",
    )
    assert plan.hazards == ()


def test_diff_extensions_non_public_schema_and_empty_typetable_seeds() -> None:
    cur = pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={}, extensions=())
    empty_tt = pgdm.TableSnapshot(
        name="ghost_type",
        schema="public",
        columns=(),
        type_seeds=(("1", "ONE"),),
    )
    des = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public",),
        tables={"ghost_type": empty_tt},
        extensions=("plpgsql", "pg_trgm"),
    )
    ops = pgdm.diff_snapshots(cur, des, extension_schemas={"pg_trgm": "ext"})
    assert any(isinstance(op, pgdm.CreateSchema) and op.schema == "ext" for op in ops)
    assert any(
        isinstance(op, pgdm.CreateExtension) and op.name == "pg_trgm" and op.schema == "ext"
        for op in ops
    )
    assert not any(isinstance(op, pgdm.CreateExtension) and op.name == "plpgsql" for op in ops)
    assert not any(isinstance(op, pgdm.SyncTypeTable) for op in ops)


def test_detect_drift_reports_valid_extra_index_in_live_snapshot() -> None:
    extra_ix = pgdm.IndexSnapshot(name="ix_expected", columns=("id",))
    recorded = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                schema="public",
                columns=(_col("id", "bigint", nullable=False),),
                primary_key_columns=("id",),
                indexes=(extra_ix,),
            )
        },
    )
    live = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": _tbl("item", _col("id", "bigint", nullable=False), pk=("id",))},
    )
    report = pgdm.detect_drift(recorded, live)
    assert any(item.kind == "drop_index" and item.table == "item" for item in report.items)


def test_detect_potential_renames_dropped_table_and_token_tiebreak() -> None:
    cur = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=("core", "desk"),
        tables={
            "desk.obsolete": _tbl("obsolete", _col("id", "bigint", nullable=False), schema="desk"),
            "desk.guest": _tbl(
                "guest",
                _col("id", "bigint", nullable=False),
                _col("phone", "text", nullable=True),
                _col("code", "text", nullable=False),
                schema="desk",
                pk=("id",),
            ),
        },
    )
    des = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=("core", "desk"),
        tables={
            "desk.guest": _tbl(
                "guest",
                _col("id", "bigint", nullable=False),
                _col("contact_phone", "text", nullable=True),
                _col("badge_label", "text", nullable=True),
                _col("alpha_code", "text", nullable=False),
                _col("beta_code", "text", nullable=False),
                schema="desk",
                pk=("id",),
            ),
        },
    )
    assert pgdm.detect_potential_renames(cur, des) == (("desk.guest", "phone", "contact_phone"),)


def test_diff_rbac_schema_all_and_empty_table_grant_ref() -> None:
    diff_rbac = importlib.import_module("pgdorm.migrate._plan._diff_rbac")
    cur = pgdm.SchemaSnapshot(schema="public", tables={})
    des = pgdm.SchemaSnapshot(
        schema="public",
        tables={},
        grants=(
            pgdm.GrantSnapshot(
                role="app_role",
                target_kind=GrantTargetKind.SCHEMA,
                schema="public",
                table=None,
                privileges=(Privilege.ALL,),
            ),
        ),
    )
    ops = pgdm.diff_snapshots(cur, des)
    grant_ops = [op for op in ops if isinstance(op, pgdm.GrantSchema)]
    assert len(grant_ops) == 1
    assert set(grant_ops[0].privileges) == {Privilege.USAGE, Privilege.CREATE}
    assert (
        diff_rbac._table_grant_ref("public", None, default_schema="public", multi_schema=False)
        == "public"
    )


def test_historical_table_edge_cases_lookup_collation_json_and_keyless() -> None:
    tbl_snap = pgdm.TableSnapshot(
        name="notes",
        schema="",
        columns=(
            pgdm.ColumnSnapshot(
                name="body", pg_type="text", nullable=False, collation="MyCollation"
            ),
            pgdm.ColumnSnapshot(name="meta", pg_type="jsonb", nullable=True),
        ),
        primary_key_columns=(),
    )
    hist_cls = pgdm.historical_table(tbl_snap, "notes")
    pg_cols = hist_cls.__pg_columns__
    assert pg_cols["body"].collation == '"MyCollation"'
    dec = pg_cols["meta"].type_decorator
    assert isinstance(dec, pgd.TypeDecorator)
    assert dec.process_bind_param({"k": 1}) == {"k": 1}

    qual_snap = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public", "custom"),
        tables={
            "custom.notes": pgdm.TableSnapshot(
                name="notes",
                schema="custom",
                columns=(_col("id", "bigint", nullable=False),),
                primary_key_columns=("id",),
            )
        },
    )
    resolved = pgdm.historical_table(qual_snap, "notes")
    assert resolved.__pg_table__ == "notes"
    assert resolved.__pg_schema__ == "custom"


def test_order_ops_handles_non_fk_dependency_cycle_gracefully() -> None:
    order_mod = importlib.import_module("pgdorm.migrate._plan._order")
    op_base = importlib.import_module("pgdorm.migrate._plan._op_base")

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _CyclicOp:
        op_kind: str
        provides_key: str
        requires_key: str

        def hazards(self, *, is_new_table: bool = False) -> tuple[pgdm.MigrationHazard, ...]:
            del is_new_table
            return ()

        def provides(
            self, default_schema: str, *, current: pgdm.SchemaSnapshot | None = None
        ) -> frozenset[object]:
            del current
            return frozenset({op_base.dep("custom", default_schema, "", self.provides_key)})

        def requires(
            self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
        ) -> frozenset[object]:
            del known_cols_by_table
            return frozenset({op_base.dep("custom", default_schema, "", self.requires_key)})

    op_a = _CyclicOp(op_kind="custom_a", provides_key="a", requires_key="b")
    op_b = _CyclicOp(op_kind="custom_b", provides_key="b", requires_key="a")
    ordered = order_mod.order_ops_by_dependencies(
        (op_a, op_b),  # ty: ignore[invalid-argument-type]
        schema="public",
    )
    assert ordered == [op_a, op_b]


def test_rebase_non_call_assignment_and_squash_result_aliases(tmp_path: Path) -> None:
    rebase_mod = importlib.import_module("pgdorm.migrate._plan._rebase")
    res = rebase_mod.SquashResult(
        squashed_version="20260102_000001",
        output_path=tmp_path / "out.py",
        squashed_versions=("20260101_000001", "20260102_000001"),
    )
    assert res.squashed_path == tmp_path / "out.py"
    assert res.removed_versions == ("20260101_000001", "20260102_000001")

    mig_file = tmp_path / "20260101_aaaaaa_init.py"
    mig_file.write_text(
        "import pgdorm.migrate as pgdm\n"
        "_POOL = {'m': pgdm.Migration(version='20260101_aaaaaa', title='init', ops=())}\n"
        "M_INIT = _POOL['m']\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="top-level Migration"):
        rebase_mod.rebase_migration_files(
            tmp_path,
            applied_versions=frozenset(),
            after_version="20260105_aaaaaa",
        )


def test_renames_type_distance_lookup_ambiguous_and_tuple_specs() -> None:
    renames_mod = importlib.import_module("pgdorm.migrate._plan._renames")
    assert renames_mod._type_compat_rank("varchar(10)", "text") == 1

    snap = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("public", "custom"),
        tables={
            "custom.item": _tbl("item", _col("old_c", "text"), schema="custom"),
        },
    )
    assert renames_mod._col_type_lookup(snap, "item", "old_c") == "text"
    assert renames_mod._col_type_lookup(snap, "nonexistent", "old_c") is None

    drop_only_ops = (pgdm.DropColumn(table="item", column="old_c"),)
    assert renames_mod._find_column_hints(drop_only_ops, current=snap) == []

    with pytest.raises(ValueError, match="empty schema"):
        renames_mod._parse_tbl_rename_spec(".old=new")

    ops = [
        pgdm.DropColumn(table="item", column="old_c"),
        pgdm.AddColumn(table="item", column=_col("new_c", "text")),
        pgdm.DropColumn(table="custom.other", column="a"),
        pgdm.AddColumn(table="custom.other", column=_col("b", "text")),
    ]
    rewritten = renames_mod.apply_rename_overrides(
        ops,
        renames=(("item", "old_c", "new_c"), ("custom.other", "a", "b")),
    )
    ren_ops = [op for op in rewritten if isinstance(op, pgdm.RenameColumn)]
    assert len(ren_ops) == 2


def test_render_empty_mapping_strenum_fallback_and_non_dataclass_op() -> None:
    render_mod = importlib.import_module("pgdorm.migrate._plan._render")
    assert render_mod._render_json_mapping({}, 0) == "{}"
    assert render_mod._render_json_value(DependencyState.PRESENT, 0) == '"present"'
    uid = UUID("00000000-0000-0000-0000-000000000001")
    assert render_mod._render_json_value(uid, 0) == repr(uid)
    assert render_mod._render_scalar_arg(DependencyState.PRESENT) == '"present"'
    assert render_mod._op_render_kwargs(object()) == []


def test_replay_base_snapshot_grants_missing_targets_and_schemas() -> None:
    replay_table = importlib.import_module("pgdorm.migrate._plan._replay_table")

    base_populated = pgdm.SchemaSnapshot(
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
        (m_ops,),
        schema="public",
        schemas=("public", "extra"),
        base_snapshot=base_populated,
    )
    assert "analytics" in out.schemas
    assert "extra" in out.schemas
    assert any(c.name == "beta_id" for c in out.tables["custom.beta"].columns)
    assert any(
        g.target_kind is GrantTargetKind.SCHEMA
        and set(g.privileges) == {Privilege.USAGE, Privilege.CREATE}
        for g in out.grants
    )

    empty_base = pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={})
    out_empty = pgdm.replay_migrations_to_snapshot((), schema="public", base_snapshot=empty_base)
    assert out_empty.tables == {}

    tbl = _tbl("item", _col("id", "bigint", nullable=False))
    noop_op = pgdm.AnalyzeTable(table="item")
    assert replay_table._mutate_table(tbl, noop_op) is tbl


def test_table_sql_collation_and_named_not_null_formatting() -> None:
    table_sql = importlib.import_module("pgdorm.migrate._plan._table_sql")
    col = pgdm.ColumnSnapshot(
        name="title",
        pg_type="text",
        nullable=False,
        not_null_constraint="nn_title",
        collation="C",
    )
    sql = table_sql._format_col_sql(col)
    assert 'COLLATE "C"' in sql
    assert "CONSTRAINT nn_title NOT NULL" in sql
    assert table_sql.format_collation_sql('"already_quoted"') == '"already_quoted"'
    assert table_sql.format_collation_sql("public.my_coll") == "public.my_coll"
    assert table_sql.format_collation_sql("en_US") == '"en_US"'
    assert table_sql.format_collation_sql(None) is None


def test_versioning_clock_rollover_serialization_and_non_python_file(tmp_path: Path) -> None:
    ver_mod = importlib.import_module("pgdorm.migrate._plan._versioning")
    saved_state = ver_mod._LAST_VERSION_STATE[0]
    try:
        today = f"{datetime.now(UTC):%Y%m%d}"
        ver_mod._LAST_VERSION_STATE[0] = (today, ver_mod._MS_PER_DAY - 1)
        rolled = pgdm.new_migration_version()
        assert rolled > f"{today}_zzzzzz" or rolled.endswith("_000000")

        ver_mod._LAST_VERSION_STATE[0] = ("20991231", 5)
        clamped = pgdm.new_migration_version()
        assert clamped.startswith("20991231_")
    finally:
        ver_mod._LAST_VERSION_STATE[0] = saved_state

    @dataclass(frozen=True, slots=True)
    class _PlainSub:
        x: int

    assert ver_mod._serialize_op_field(_PlainSub(x=7)) == {"x": 7}

    class _WeirdToDict:
        op_kind = "weird"

        def to_dict(self) -> list[int]:
            return [1, 2]

    assert ver_mod.op_to_dict(_WeirdToDict()) == {"op_kind": "weird"}

    txt_file = tmp_path / "readme.txt"
    txt_file.write_text("not python", encoding="utf-8")
    assert ver_mod._load_migrations_from_file(txt_file) == []


async def test_exec_batch_non_tx_runner_tx_batch_upgrade_and_verify_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from typing import Any, cast

    batch_mod = importlib.import_module("pgdorm.migrate._exec._batch")
    non_tx_mod = importlib.import_module("pgdorm.migrate._exec._non_tx")
    runner_mod = importlib.import_module("pgdorm.migrate._exec._runner")
    tx_batch_mod = importlib.import_module("pgdorm.migrate._exec._tx_batch")
    upgrade_mod = importlib.import_module("pgdorm.migrate._exec._upgrade")
    verify_mod = importlib.import_module("pgdorm.migrate._exec._verify")

    # 1. _batch.group_steps_for_execution: merges non-barriers, splits structural barriers
    ddl_act = batch_mod.DdlAction(ddl=cast(Any, SimpleNamespace(sql="SELECT 1")))
    s_norm1 = batch_mod.MigrationStep(
        op_kind="add_column", description="a", action=ddl_act, transactional=True
    )
    s_norm2 = batch_mod.MigrationStep(
        op_kind="add_column", description="b", action=ddl_act, transactional=True
    )
    s_bar = batch_mod.MigrationStep(
        op_kind="drop_table", description="c", action=ddl_act, transactional=True
    )
    assert len(batch_mod._group_steps([s_norm1, s_norm2])) == 1
    assert len(batch_mod._group_steps([s_norm1, s_bar])) == 2

    # 2. _non_tx._is_non_tx_timeout_error & _run_non_tx_attempts lease-loss guard
    class _SqlStateError(Exception):
        def __init__(self, sqlstate: str, msg: str) -> None:
            super().__init__(msg)
            self.sqlstate = sqlstate

    assert non_tx_mod._is_non_tx_timeout_error(
        _SqlStateError("57014", "canceling statement timeout")
    )
    assert not non_tx_mod._is_non_tx_timeout_error(_SqlStateError("57014", "user cancel"))

    async def _boom_step(*_a: object, **_kw: object) -> None:
        raise _SqlStateError("55P03", "lock timeout")

    monkeypatch.setattr(non_tx_mod, "execute_step", _boom_step)
    lp = pgdm.LockPolicy(lock_retries=1, lock_retry_delay=0.0)
    lease_ok = False

    async def _lease_fn(*_a: object, **_kw: object) -> bool:
        return lease_ok

    monkeypatch.setattr(non_tx_mod, "is_lease_running", _lease_fn)
    with pytest.raises(non_tx_mod._LeaseLostError):
        await non_tx_mod._run_non_tx_attempts(
            cast(Any, object()), cast(Any, object()), 1, s_norm1, lock_policy=lp, known_indexes=None
        )
    lease_ok = True
    with pytest.raises(pgdm.MigrationLockError):
        await non_tx_mod._run_non_tx_attempts(
            cast(Any, object()), cast(Any, object()), 1, s_norm1, lock_policy=lp, known_indexes=None
        )

    # 3. _runner._check_sync_drift: allow_drift bypass + before_snapshot_hash drift detection
    latest_rec = SimpleNamespace(version="v1", after_snapshot_hash="hash_a")

    async def _fake_latest(*_a: object, **_kw: object) -> tuple[object, None]:
        return latest_rec, None

    drift_calls: list[str] = []

    async def _fake_check_drift(*_a: object, **_kw: object) -> object:
        drift_calls.append("called")
        return SimpleNamespace(drift_summary="drifted")

    monkeypatch.setattr(runner_mod, "latest_applied_and_failed", _fake_latest)
    monkeypatch.setattr(runner_mod, "check_drift", _fake_check_drift)
    plan_mismatch = SimpleNamespace(schema="core", before_snapshot_hash="hash_b", ops=())
    plan_none = SimpleNamespace(schema="core", before_snapshot_hash=None, ops=())
    assert (
        await runner_mod._check_sync_drift(
            cast(Any, object()),
            (),
            cast(Any, plan_mismatch),
            pgdm.MigrationPolicy(allow_drift=True),
        )
        == "v1"
    )
    assert drift_calls == []
    assert (
        await runner_mod._check_sync_drift(
            cast(Any, object()), (), cast(Any, plan_none), pgdm.MigrationPolicy(allow_drift=False)
        )
        == "v1"
    )
    assert drift_calls == []
    with pytest.raises(pgdm.DriftError):
        await runner_mod._check_sync_drift(
            cast(Any, object()),
            (),
            cast(Any, plan_mismatch),
            pgdm.MigrationPolicy(allow_drift=False),
        )
    assert drift_calls == ["called"]

    # 4. _tx_batch._exec_pipelined_attempt commit flag & _record_and_raise_failure lock error
    pipe_commits: list[bool] = []

    class _FakePipe:
        def add(self, _stmt: object) -> None:
            pass

        def _enqueue(self, *_a: object, **_kw: object) -> None:
            pass

    class _FakeTx:
        @asynccontextmanager
        async def pipeline(self, *, commit: bool = False) -> Any:
            pipe_commits.append(commit)
            yield _FakePipe()

    class _FakePool:
        @asynccontextmanager
        async def transaction(self) -> Any:
            yield _FakeTx()

    async def _fake_verify_after(*_a: object, **_kw: object) -> str:
        return "verified_hash"

    monkeypatch.setattr(tx_batch_mod, "_verify_after_hash_in_tx", _fake_verify_after)
    await tx_batch_mod._exec_pipelined_attempt(
        cast(Any, _FakePool()),
        1,
        [(0, s_norm1)],
        lock_policy=lp,
        managed_schemas=("core",),
        after_check=None,
    )
    await tx_batch_mod._exec_pipelined_attempt(
        cast(Any, _FakePool()),
        1,
        [(0, s_norm1)],
        lock_policy=lp,
        managed_schemas=("core",),
        after_check=cast(Any, SimpleNamespace()),
    )
    assert pipe_commits == [True, False]

    async def _noop_rec(*_a: object, **_kw: object) -> None:
        pass

    monkeypatch.setattr(tx_batch_mod, "record_step_event", _noop_rec)
    with pytest.raises(pgdm.MigrationLockError):
        await tx_batch_mod._record_and_raise_failure(
            cast(Any, object()), 1, (0, s_norm1), RuntimeError("lt"), is_lock_timeout=True
        )
    with pytest.raises(ValueError, match="plain"):
        await tx_batch_mod._record_and_raise_failure(
            cast(Any, object()), 1, (0, s_norm1), ValueError("plain"), is_lock_timeout=False
        )

    # 5. _upgrade._verify_before_hash skips when None and raises DriftError on mismatch
    introspect_calls: list[str] = []

    async def _fake_introspect(*_a: object, **_kw: object) -> pgdm.SchemaSnapshot:
        introspect_calls.append("hit")
        return pgdm.SchemaSnapshot(schema="core")

    monkeypatch.setattr(upgrade_mod, "introspect_schemas", _fake_introspect)
    await upgrade_mod._verify_before_hash(
        cast(Any, object()),
        cast(Any, SimpleNamespace(version="v1", before_snapshot_hash=None)),
        prim="core",
        managed_schs=("core",),
        ignore_tables=frozenset(),
        type_tbls=(),
        tracked_roles=frozenset(),
        exp_exts=(),
    )
    assert introspect_calls == []
    with pytest.raises(pgdm.DriftError):
        await upgrade_mod._verify_before_hash(
            cast(Any, object()),
            cast(Any, SimpleNamespace(version="v1", before_snapshot_hash="wrong_hash")),
            prim="core",
            managed_schs=("core",),
            ignore_tables=frozenset(),
            type_tbls=(),
            tracked_roles=frozenset(),
            exp_exts=(),
        )
    assert introspect_calls == ["hit"]

    # 6. _verify._collect_table_fk_violations flags unmanaged ref_schema and allows managed
    fk_out = pgdm.FkSnapshot(
        name="fk_ext",
        columns=("ext_id",),
        ref_schema="other",
        ref_table="ext",
        ref_columns=("id",),
    )
    fk_in = pgdm.FkSnapshot(
        name="fk_ok",
        columns=("ok_id",),
        ref_schema="core",
        ref_table="region",
        ref_columns=("id",),
    )
    tbl_fk = pgdm.TableSnapshot(name="t", schema="core", foreign_keys=(fk_out, fk_in))
    viols: list[str] = []
    verify_mod._collect_table_fk_violations(tbl_fk, {"core"}, "core", viols, set())
    assert len(viols) == 1
    assert "fk_ext" in viols[0]
