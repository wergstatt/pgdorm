"""Live PG tests for model-aware drift checks, plan parity, and unmigratable diff reporting."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import Privilege
from pgdorm.testing import TestDB
from tests.integration.migrations.schema import V2, Account, AuditLog
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

REPO_ROOT = Path(__file__).resolve().parents[3]


def _run_drift_cli_subprocess(app_spec: str, dsn: str, schema: str, extra_path: Path) -> int:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "PYTEST_"))}
    py_paths = [str(extra_path), str(REPO_ROOT / "python"), str(REPO_ROOT / "examples")]
    if existing := env.get("PYTHONPATH"):
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pgdorm.migrate",
            "drift",
            "--app",
            app_spec,
            "--dsn",
            dsn,
            "--schema",
            schema,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode


async def test_drift_catches_unmigrated_model_column_index_and_rls_same_and_new_process(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    """After upgrade, check_drift & `pgdorm drift` exit 2 for new column, index, or unlisted RLS."""
    assert pg_db.schema is not None
    schema = pg_db.schema

    # Apply initial Account schema via versioned migration (DB matches last migration hash).
    init_plan = await pgdm.plan_migration(pg_db, (Account,), schema=schema)
    m_init = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="init_account",
        ops=init_plan.ops,
    )
    await pgdm.upgrade_schema(pg_db, (m_init,), schema=schema, tables=(Account,))

    # Write a small app module covering column delta, index delta, and RLS delta.
    app_file = tmp_path / "drift_app.py"
    app_file.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import Account, V2\n"
        "from tests.test_support.dorm import Dormitory, Region\n"
        f"APP_V2 = pgdm.MigrationApp(pgd.Registry(V2.Account), schema={schema!r})\n"
        f"APP_V1 = pgdm.MigrationApp(pgd.Registry(Account), schema={schema!r})\n"
        "APP_DORM = pgdm.MigrationApp(pgd.Registry(Region, Dormitory), schema='core')\n",
        encoding="utf-8",
    )

    # Situation 1: model has new columns + unique constraint vs unchanged DB.
    plan_v2 = await pgdm.plan_migration(pg_db, (V2.Account,), schema=schema)
    plan_kinds = [op.op_kind for op in plan_v2.ops]
    assert "add_column" in plan_kinds

    drift_v2 = await pgdm.check_drift(pg_db, tables=(V2.Account,), schema=schema)
    assert not drift_v2.in_sync
    assert drift_v2.items == ()
    assert [it.kind for it in drift_v2.pending] == plan_kinds
    assert "drop_column" not in [it.kind for it in drift_v2.pending]

    # Without tables=, DB matches last migration hash -> in_sync=True.
    assert (await pgdm.check_drift(pg_db, schema=schema)).in_sync

    # CLI exit code 2 in both same process and a brand-new subprocess.
    sys.path.insert(0, str(tmp_path))
    try:
        rc_same = await pgdm.run_cli(
            ["drift", "--app", "drift_app:APP_V2", "--dsn", pg_db.dsn, "--schema", schema]
        )
        assert rc_same == 2
        assert _run_drift_cli_subprocess("drift_app:APP_V2", pg_db.dsn, schema, tmp_path) == 2

        # Situation 2: model has an index not yet migrated in DB (DB matches last migration hash).
        await pg_db.drop_schema("core", cascade=True)
        dorm_snap = pgdm.snapshot_from_tables(Region, Dormitory, schema="core")
        dorm_idx = dorm_snap.tables["dormitory"].indexes[0]
        dorm_plan = await pgdm.plan_migration(pg_db, (Region, Dormitory), schema="core")
        m_dorm_init = pgdm.Migration(
            version=pgdm.new_migration_version(),
            title="init_dorm",
            ops=dorm_plan.ops,
        )
        m_drop_idx = pgdm.Migration(
            version=pgdm.new_migration_version(),
            title="drop_dorm_idx",
            ops=(pgdm.DropIndex(table="core.dormitory", name=dorm_idx.name),),
        )
        await pgdm.upgrade_schema(
            pg_db,
            (m_dorm_init, m_drop_idx),
            schema="core",
            tables=(Region, Dormitory),
            policy=pgdm.MigrationPolicy(allow_breaking=True),
        )

        drift_idx = await pgdm.check_drift(pg_db, tables=(Region, Dormitory), schema="core")
        assert not drift_idx.in_sync
        assert drift_idx.items == ()
        assert [it.kind for it in drift_idx.pending] == ["create_index"]
        rc_idx_same = await pgdm.run_cli(
            ["drift", "--app", "drift_app:APP_DORM", "--dsn", pg_db.dsn, "--schema", "core"]
        )
        assert rc_idx_same == 2
        assert _run_drift_cli_subprocess("drift_app:APP_DORM", pg_db.dsn, "core", tmp_path) == 2

        # Situation 3: RLS enabled via migration while Account model does not declare RLS.
        m_rls = pgdm.Migration(
            version=pgdm.new_migration_version(),
            title="enable_rls_only_in_migration",
            ops=(pgdm.EnableRls(table=Account, force=True),),
        )
        await pgdm.upgrade_schema(pg_db, (m_init, m_rls), schema=schema, tables=(Account,))

        drift_rls = await pgdm.check_drift(pg_db, tables=(Account,), schema=schema)
        assert not drift_rls.in_sync
        assert drift_rls.items == ()
        assert [it.kind for it in drift_rls.pending] == ["disable_rls"]
        rc_rls_same = await pgdm.run_cli(
            ["drift", "--app", "drift_app:APP_V1", "--dsn", pg_db.dsn, "--schema", schema]
        )
        assert rc_rls_same == 2
        assert _run_drift_cli_subprocess("drift_app:APP_V1", pg_db.dsn, schema, tmp_path) == 2
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("drift_app", None)


async def test_drift_matches_plan_migration_across_operation_kinds(pg_db: TestDB) -> None:
    """For every schema delta, check_drift pending ops match plan_migration 1-to-1."""
    assert pg_db.schema is not None
    schema = pg_db.schema
    role_name = f"parity_ro_{uuid4().hex[:8]}"

    # 1. Missing tables + role + type table -> drift matches plan.
    role_decl = pgd.Role(role_name)
    reg_v1 = pgd.Registry(
        Account,
        RoomCategoryType,
        roles={
            role_decl: (
                pgd.Grant.schema(schema, include_sequences=False),
                pgd.Grant.table(Account, privileges=(Privilege.SELECT,)),
            ),
        },
    )
    plan1 = await pgdm.plan_migration(pg_db, reg_v1, schema=schema)
    drift1 = await pgdm.check_drift(pg_db, tables=reg_v1, schema=schema)
    assert not plan1.is_empty
    assert not drift1.in_sync
    assert [it.kind for it in drift1.pending] == [op.op_kind for op in plan1.ops]

    # 2. After sync, both plan and drift are empty / in sync.
    await pgdm.sync_schema(pg_db, reg_v1, schema=schema, title="init_parity")
    assert (await pgdm.plan_migration(pg_db, reg_v1, schema=schema)).is_empty
    assert (await pgdm.check_drift(pg_db, tables=reg_v1, schema=schema)).in_sync

    # 3. Add table (AuditLog) + add column/index (V2.Account) + drop role -> drift matches plan.
    reg_v2 = pgd.Registry(V2.Account, AuditLog, RoomCategoryType)
    plan2 = await pgdm.plan_migration(pg_db, reg_v2, schema=schema)
    drift2 = await pgdm.check_drift(pg_db, tables=reg_v2, schema=schema)
    assert not plan2.is_empty
    assert not drift2.in_sync
    assert [it.kind for it in drift2.pending] == [op.op_kind for op in plan2.ops]

    # 4. After syncing v2 (allow_breaking for role revoke), both are empty again.
    await pgdm.sync_schema(
        pg_db,
        reg_v2,
        schema=schema,
        title="upgrade_v2",
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert (await pgdm.plan_migration(pg_db, reg_v2, schema=schema)).is_empty
    assert (await pgdm.check_drift(pg_db, tables=reg_v2, schema=schema)).in_sync


async def test_drift_reports_unmigratable_difference_without_raising(pg_db: TestDB) -> None:
    """An unmigratable diff (e.g. serial PK vs IDENTITY model) becomes a report entry, not crash."""
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core", if_not_exists=True)

    # Create core.region with a legacy SERIAL primary key instead of IDENTITY.
    async with await psycopg.AsyncConnection.connect(
        pg_db.dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        await conn.execute(
            "CREATE TABLE core.region ("
            "region_id BIGSERIAL PRIMARY KEY, "
            "code TEXT NOT NULL UNIQUE, "
            "name TEXT NOT NULL)"
        )

    with pytest.raises(pgdm.MigrationError):
        await pgdm.plan_migration(pg_db, (Region,), schema="core")

    report = await pgdm.check_drift(pg_db, tables=(Region,), schema="core")
    assert not report.in_sync
    assert any(it.kind == "unmigratable" for it in report.pending)
