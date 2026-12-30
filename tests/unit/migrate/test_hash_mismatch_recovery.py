"""Unit tests for multi-commit snapshot hash discrepancy diagnostics and --accept-schema."""

import importlib
from typing import Any, Self
from uuid import uuid4

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import MigrationModeEnum, MigrationStatusEnum

pytestmark = pytest.mark.unit


def test_format_mismatch_message_and_unverified_history_rendering() -> None:
    hm: Any = importlib.import_module("pgdorm.migrate._exec._hash_mismatch")
    fmt: Any = importlib.import_module("pgdorm.migrate._cli._format")
    ver_mod: Any = importlib.import_module("pgdorm.migrate._exec._verify")
    cat: Any = importlib.import_module("pgdorm.migrate._catalog")

    items = (
        cat.DriftItem(
            kind="add_column", table="visit", detail="Add column visit.held", schema="shop"
        ),
    )
    msg_applied = hm.format_mismatch_message(
        phase="after",
        version="20260102_bbbbbb",
        expected_hash="aaaaaaaaaaaa1111",
        actual_hash="bbbbbbbbbbbb2222",
        items=items,
        applied=True,
    )
    assert "Snapshot hash mismatch after migration '20260102_bbbbbb'" in msg_applied
    assert "recorded as APPLIED (unverified)" in msg_applied
    assert "Add column visit.held" in msg_applied
    assert "--accept-schema 20260102_bbbbbb" in msg_applied

    msg_rolled_back = hm.format_mismatch_message(
        phase="after",
        version="20260102_bbbbbb",
        expected_hash="aaaaaaaaaaaa1111",
        actual_hash="bbbbbbbbbbbb2222",
        items=(),
        applied=False,
    )
    assert "recorded as APPLIED" not in msg_rolled_back
    assert "--accept-schema 20260102_bbbbbb" in msg_rolled_back

    rec_unv = pgdm.MigrationRecord(
        migration_record_id=1,
        target_schema="shop",
        version="20260102_bbbbbb",
        title="add_idx",
        migration_mode_type_id=int(MigrationModeEnum.VERSIONED),
        migration_status_type_id=int(MigrationStatusEnum.APPLIED),
        checksum=uuid4(),
        after_snapshot_hash="bbbbbbbbbbbb2222",
        snapshot_verified=False,
    )
    assert "[unverified]" in fmt.format_history([rec_unv])
    assert fmt.format_record_dict(rec_unv)["snapshot_verified"] is False
    drift_items = ver_mod._out_of_band_drift_items(
        rec_unv, live_hash="bbbbbbbbbbbb2222", prim="shop"
    )
    assert len(drift_items) == 1
    assert drift_items[0].kind == "schema_hash_unverified"
    assert "--accept-schema 20260102_bbbbbb" in drift_items[0].detail


def test_accept_schema_cli_flags_and_after_hash_check_gating() -> None:
    typer_mod: Any = importlib.import_module("pgdorm.migrate._cli._typer_app")
    online_mod: Any = importlib.import_module("pgdorm.migrate._cli._online")
    runner_mod: Any = importlib.import_module("pgdorm.migrate._exec._runner")
    policy_mod: Any = importlib.import_module("pgdorm.migrate._exec._policy")

    parsed, rc = typer_mod.parse_with_typer(
        ["migration", "upgrade", "--accept-schema", "20260102_bbbbbb"]
    )
    assert rc == 0
    assert parsed is not None
    assert parsed.cmd.accept_schema == "20260102_bbbbbb"

    parsed_bad, _ = typer_mod.parse_with_typer(
        ["migration", "upgrade", "--dry-run", "--accept-schema", "20260102_bbbbbb"]
    )
    assert parsed_bad is not None
    with pytest.raises(
        pgdm.MigrationError, match="--accept-schema cannot be combined with --dry-run"
    ):
        online_mod._validate_upgrade_flags(parsed_bad.cmd, parsed_bad.common)

    plan = pgdm.compile_plan((), schema="shop", version="20260102_bbbbbb", title="t")
    ctx_norm = policy_mod.PlanRunContext(
        after_hash_schemas=("shop",), expected_after_hash="abcd1234"
    )
    # Single atomic tx gets in-tx AfterHashCheck; multi-commit and accept_schema do not
    assert (
        runner_mod._build_after_hash_check(plan, ctx_norm, frozenset(), single_atomic_tx=True)
        is not None
    )
    assert (
        runner_mod._build_after_hash_check(plan, ctx_norm, frozenset(), single_atomic_tx=False)
        is None
    )
    ctx_acc = policy_mod.PlanRunContext(
        after_hash_schemas=("shop",), expected_after_hash="abcd1234", accept_schema=True
    )
    assert (
        runner_mod._build_after_hash_check(plan, ctx_acc, frozenset(), single_atomic_tx=True)
        is None
    )


async def test_accept_schema_ledger_runner_upgrade_and_unformatted_warnings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from tests.test_support.dorm import Region
    from tests.test_support.model_schema_fixtures import ExternalDoc

    hm: Any = importlib.import_module("pgdorm.migrate._exec._hash_mismatch")
    ledger_mod: Any = importlib.import_module("pgdorm.migrate._exec._ledger")
    runner_mod: Any = importlib.import_module("pgdorm.migrate._exec._runner")
    upgrade_mod: Any = importlib.import_module("pgdorm.migrate._exec._upgrade")
    verify_mod: Any = importlib.import_module("pgdorm.migrate._exec._verify")
    online_mod: Any = importlib.import_module("pgdorm.migrate._cli._online")
    policy_mod: Any = importlib.import_module("pgdorm.migrate._exec._policy")
    cli_types: Any = importlib.import_module("pgdorm.migrate._cli._types")

    empty = pgdm.SchemaSnapshot(schema="core", schemas=("core",), tables={})
    rec_unv = pgdm.MigrationRecord(
        migration_record_id=7,
        target_schema="core",
        version="001",
        title="t1",
        migration_mode_type_id=int(MigrationModeEnum.VERSIONED),
        migration_status_type_id=int(MigrationStatusEnum.APPLIED),
        checksum=uuid4(),
        after_snapshot_hash="actual_h",
        snapshot_verified=False,
    )
    rec_ok = pgdm.MigrationRecord(
        migration_record_id=7,
        target_schema="core",
        version="001",
        title="t1",
        migration_mode_type_id=int(MigrationModeEnum.VERSIONED),
        migration_status_type_id=int(MigrationStatusEnum.APPLIED),
        checksum=uuid4(),
        after_snapshot_hash="actual_h",
        snapshot_verified=True,
    )

    # 1. _hash_mismatch falls back to uncanonicalized expected on MigrationError/PostgresError
    async def _fail_canon(*_a: object, **_kw: object) -> object:
        raise pgdm.MigrationError("canon fail")

    monkeypatch.setattr(hm, "canonicalize_snapshot_with_pg", _fail_canon)
    m0 = pgdm.Migration(version="001", title="init", ops=())
    assert (
        await hm.compute_mismatch_items(
            object(), schema="core", live_snap=empty, expected_migrations=(m0,)
        )
        == ()
    )

    # 2. accept_migration_schema succeeds and raises MigrationLockError when record not APPLIED
    class _FakePipe:
        def __init__(self, rec: object) -> None:
            self._rec = rec

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        def add(self, _stmt: object) -> object:
            return SimpleNamespace(one_or_none=lambda: self._rec)

    class _FakeTxPool:
        def __init__(self, rec: object) -> None:
            self._rec = rec

        @asynccontextmanager
        async def transaction(self) -> Any:
            yield SimpleNamespace(pipeline=lambda *, _commit=False, **_kw: _FakePipe(self._rec))

    assert await ledger_mod.accept_migration_schema(_FakeTxPool(rec_ok), 7, detail="ok") is rec_ok
    with pytest.raises(pgdm.MigrationLockError, match="record not APPLIED"):
        await ledger_mod.accept_migration_schema(_FakeTxPool(None), 7, detail="nope")

    # 3. runner _finalize_after_hash accept_schema=True returns note
    async def _intro_empty(*_a: object, **_kw: object) -> pgdm.SchemaSnapshot:
        return empty

    monkeypatch.setattr(runner_mod, "introspect_schemas", _intro_empty)
    plan_empty = pgdm.compile_plan((), schema="core", version="001", title="t1")
    ctx_acc = policy_mod.PlanRunContext(
        after_hash_schemas=("core",),
        expected_after_hash="different_hash",
        accept_schema=True,
    )
    _, err_acc, note_acc = await runner_mod._finalize_after_hash(
        object(),
        plan_empty,
        verified_after_hash=None,
        ignore_tables=frozenset(),
        ctx=ctx_acc,
    )
    assert err_acc is None
    assert note_acc is not None
    assert "Accepted live schema hash" in note_acc

    # 4. runner _run_compiled_plan releases lease with snapshot_verified=False on post_drift_err
    released: list[dict[str, object]] = []

    class _FakeLease:
        async def release(self, _pool: object, **kw: object) -> pgdm.MigrationRecord:
            released.append(kw)
            return rec_unv

    @asynccontextmanager
    async def _fake_hb(*_a: object, **_kw: object) -> Any:
        yield None

    async def _fake_acquire(*_a: object, **_kw: object) -> _FakeLease:
        return _FakeLease()

    async def _fake_groups(*_a: object, **_kw: object) -> tuple[None, None]:
        return None, None

    async def _fake_post_drift(*_a: object, **_kw: object) -> tuple[str, Exception, None]:
        return (
            "actual_h",
            pgdm.DriftError("post drift", report=pgdm.DriftReport(schema="core", items=())),
            None,
        )

    monkeypatch.setattr(runner_mod.MigrationLease, "acquire", _fake_acquire)
    monkeypatch.setattr(runner_mod, "LeaseHeartbeat", _fake_hb)
    monkeypatch.setattr(runner_mod, "_execute_step_groups", _fake_groups)
    monkeypatch.setattr(runner_mod, "_finalize_after_hash", _fake_post_drift)
    with pytest.raises(pgdm.DriftError, match="post drift"):
        await runner_mod._run_compiled_plan(
            object(),
            plan_empty,
            mode=MigrationModeEnum.VERSIONED,
            policy=pgdm.MigrationPolicy(),
            ctx=policy_mod.PlanRunContext(after_hash_schemas=("core",), expected_after_hash="exp"),
        )
    assert released
    assert released[0]["snapshot_verified"] is False

    # 5. upgrade helpers: accept_schema skips before-hash, accepts unverified, rejects unknown
    chain_ctx = upgrade_mod._UpgradeChainCtx(
        prim="core",
        tbls=(Region,),
        explicit_schemas=("core",),
        chain_managed=("core",),
        initial_roles=frozenset(),
        type_tbls=(),
        exp_exts=(),
        pol=pgdm.MigrationPolicy(accept_schema="001"),
        accept_schema="001",
    )
    monkeypatch.setattr(upgrade_mod, "introspect_schemas", _intro_empty)
    await upgrade_mod._verify_before_hash(
        object(),
        pgdm.Migration(version="001", title="t1", ops=(), before_snapshot_hash="bad"),
        chain_ctx,
        managed_schs=("core",),
        tracked_roles=frozenset(),
    )
    monkeypatch.setattr(
        upgrade_mod, "accept_migration_schema", lambda *_a, **_kw: _async_val(rec_ok)
    )
    acc_out: list[pgdm.MigrationRecord] = []
    await upgrade_mod._maybe_accept_existing(object(), m0, chain_ctx, rec_unv, acc_out)
    assert acc_out == [rec_ok]

    # upgrade_schema: read-only ignore_tables + unknown accept_schema raises MigrationError
    monkeypatch.setattr(
        upgrade_mod, "_fetch_history_and_live_fks", lambda *_a, **_kw: _async_val(([], False))
    )
    rw_stub = SimpleNamespace(is_read_only=False, transaction=lambda: None, execute=lambda: None)
    with pytest.raises(pgdm.MigrationError, match="Unknown migration version for accept_schema"):
        await upgrade_mod.upgrade_schema(
            rw_stub,
            (m0,),
            tables=(Region, ExternalDoc),
            schema="core",
            policy=pgdm.MigrationPolicy(accept_schema="missing_ver"),
        )

    # MigrationApp.upgrade passes accept_schema into policy
    seen_pol: list[pgdm.MigrationPolicy] = []

    async def _fake_upgrade_schema(*_a: object, **kw: object) -> list[pgdm.MigrationRecord]:
        pol = kw["policy"]
        assert isinstance(pol, pgdm.MigrationPolicy)
        seen_pol.append(pol)
        return []

    app_mod: Any = importlib.import_module("pgdorm.migrate._exec._app")
    monkeypatch.setattr(app_mod, "upgrade_schema", _fake_upgrade_schema)
    app = pgdm.MigrationApp(tables=(Region,), migrations=(m0,), schema="core")
    await app.upgrade(rw_stub, accept_schema="001")  # ty: ignore[invalid-argument-type]
    assert seen_pol[-1].accept_schema == "001"

    # 6. verify.plan_migration warns on unformatted_tables
    monkeypatch.setattr(verify_mod, "introspect_schemas", _intro_empty)
    monkeypatch.setattr(
        verify_mod,
        "canonicalize_snapshot_with_pg_report",
        lambda *_a, **_kw: _async_val((empty, ("region",))),
    )
    monkeypatch.setattr(
        verify_mod,
        "_fetch_pass1_and_ledger",
        lambda *_a, **_kw: _async_val((empty, None, None)),
    )
    monkeypatch.setattr(
        verify_mod,
        "finish_introspect_pass2",
        lambda *_a, **_kw: _async_val((empty, ())),
    )
    with caplog.at_level(logging.WARNING):
        planned = await verify_mod.plan_migration(object(), tables=(Region,), schema="core")
    assert planned.after_snapshot_hash is None
    assert "could not canonicalize table(s)" in caplog.text

    # 7. _online.py: --accept-schema drift emit + unformatted warnings in baseline/squash
    monkeypatch.setattr(online_mod, "introspect_schemas", _intro_empty)
    monkeypatch.setattr(
        online_mod,
        "canonicalize_snapshot_with_pg_report",
        lambda *_a, **_kw: _async_val((empty, ("region",))),
    )
    base_plan = await online_mod._plan_render_from_empty(
        cli_types.RenderCmd(title="init", out_dir=None),
        app,
        object(),
        "core",
        pgdm.MigrationPolicy(),
    )
    assert base_plan.after_snapshot_hash is None
    assert "omitted after_snapshot_hash" in capsys.readouterr().err

    class _SquashPool:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(online_mod, "connect_pool", lambda *_a, **_kw: _async_val(_SquashPool()))
    monkeypatch.setattr(online_mod, "migration_history", lambda *_a, **_kw: _async_val([rec_ok]))
    ver_sq, ctx_sq = await online_mod.load_squash_online_state(
        "postgresql://x/y", cli_types.CommonOptions(), app, "core"
    )
    assert ver_sq == frozenset({"001"})
    assert ctx_sq is None
    assert "could not canonicalize table(s) for squash" in capsys.readouterr().err

    class _UpgradeApp:
        tables = (Region,)
        migrations = (m0,)
        migrations_dir = None

        async def check_drift(self, *_a: object, **_kw: object) -> pgdm.DriftReport:
            return pgdm.DriftReport(schema="core", items=())

        async def upgrade(self, *_a: object, **_kw: object) -> list[pgdm.MigrationRecord]:
            return [rec_ok]

        async def plan(self, *_a: object, **_kw: object) -> pgdm.MigrationPlan:
            return plan_empty

    rc = await online_mod.handle_upgrade(
        cli_types.UpgradeCmd(accept_schema="001"),
        _UpgradeApp(),
        object(),
        cli_types.CommonOptions(),
        "core",
        pgdm.MigrationPolicy(),
    )
    assert rc == 0


async def _async_val[T](val: T) -> T:
    return val
