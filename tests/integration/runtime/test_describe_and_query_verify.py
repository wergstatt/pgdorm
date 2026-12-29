"""Live PostgreSQL integration tests for wire Describe and cross-release query compatibility."""

import asyncio
import importlib
import json
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.runtime import (
    SqlCoverageConfig,
    SqlCoverageRecorder,
    UndefinedColumnError,
    WireTransportError,
)
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, LoyaltyTierType, SpeciesType

pytestmark = pytest.mark.integration


def _guest_registry() -> pgd.Registry:
    return pgd.Registry(SpeciesType, LoyaltyTierType, Guest)


async def test_pool_describe_and_verify_prepared_zero_execution(
    pg_db: TestDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = _guest_registry()
    async with await pgd.Pool.connect(pg_db.dsn) as pool:
        await pool.create_schema("core")
        await pool.create_schema("desk")
        await pool.create_all(reg)

        # 1. Describe a SELECT with a parameter, NOT NULL cols, nullable col, and expression
        q_sel = (
            pgd.select(Guest)
            .columns(
                Guest.guest_id,
                Guest.first_name,
                Guest.pillow,
                (Guest.peanut_points + 1).alias("next_pts"),
            )
            .where(Guest.peanut_points >= 10)
            .allow_seq_scan(reason="test describe")
        )
        desc = await pool.describe(q_sel)
        assert len(desc.params) == 2
        assert desc.params[0].position == 1
        assert desc.params[0].pg_type == "int8"
        assert desc.params[1].position == 2
        assert desc.params[1].pg_type == "int8"
        by_name = {c.name: c for c in desc.columns}
        assert by_name["guest_id"].nullable is False
        assert by_name["guest_id"].table_oid > 0
        assert by_name["guest_id"].column_id > 0
        assert by_name["first_name"].nullable is False
        assert by_name["pillow"].nullable is True
        assert by_name["next_pts"].nullable is None
        assert by_name["next_pts"].table_oid == 0

        # 1b. Describe 0-param queries (with & without columns) and empty batches
        const_desc = await pool.describe(pgd.select_expr(pgd.fn.now()))
        assert const_desc.params == ()
        assert len(const_desc.columns) == 1
        noparam_del = await pool.describe(pgd.delete(Guest).where(Guest.pillow.is_null()))
        assert noparam_del.params == ()
        assert noparam_del.columns == ()
        assert await pool._describe_raw([]) == []
        assert (await pool.verify_prepared([])).checked == 0

        # 2. Describe DML (INSERT & DELETE) executes ZERO rows (no Bind/Execute)
        ins = (
            pgd.insert(Guest)
            .values(
                email="ghost@dorm.example",
                first_name="ShouldNotExist",
                last_name="Ghost",
            )
            .returning(Guest.guest_id, Guest.email)
        )
        ins_desc = await pool.describe(ins)
        assert [c.name for c in ins_desc.columns] == ["guest_id", "email"]
        count_after_ins_desc = await pool.scalar(
            pgd.select(Guest).columns(pgd.fn.count()).allow_seq_scan(reason="test count")
        )
        assert count_after_ins_desc == 0

        await pool.insert(Guest(email="real@dorm.example", first_name="Real", last_name="Elephant"))
        del_stmt = pgd.delete(Guest).where(Guest.email == "real@dorm.example")
        del_desc = await pool.describe(del_stmt)
        assert del_desc.columns == ()
        count_after_del_desc = await pool.scalar(
            pgd.select(Guest).columns(pgd.fn.count()).allow_seq_scan(reason="test count")
        )
        assert count_after_del_desc == 1

        # 3. verify_prepared() succeeds in 1 RTT for valid queries and catches dropped columns
        p_pillow = pgd.prepare(
            lambda email: (
                pgd.select(Guest).columns(Guest.guest_id, Guest.pillow).where(Guest.email == email)
            )
        )
        p_basic = pgd.prepare(
            lambda email: (
                pgd.select(Guest)
                .columns(Guest.guest_id, Guest.first_name)
                .where(Guest.email == email)
            )
        )
        report_ok = await pool.verify_prepared([p_pillow, p_basic])
        assert report_ok.ok is True
        assert report_ok.checked == 2

        # Drop Guest.pillow via MigrationApp -> verify_prepared reports SQLSTATE 42703
        mig_drop = pgdm.Migration(
            version="20260101_000001",
            title="drop_pillow",
            ops=(pgdm.DropColumn(table=Guest, column="pillow"),),
        )
        app = pgdm.MigrationApp(
            reg,
            migrations=(mig_drop,),
            policy=pgdm.MigrationPolicy(allow_destructive=True, allow_breaking=True),
        )
        await app.upgrade(pool)

        report_bad = await pool.verify_prepared([p_pillow, p_basic])
        assert report_bad.ok is False
        assert report_bad.checked == 2
        assert len(report_bad.issues) == 1
        assert report_bad.issues[0].sqlstate == "42703"
        with pytest.raises(UndefinedColumnError):
            await pool.describe(p_pillow)

        # Verify describe_wire_statements error + cancel poisoning cleanly
        desc_mod = importlib.import_module("pgdorm.runtime._primitives._describe")
        conn_bad = await pool._engine.acquire()
        try:
            conn_bad.close()
            with pytest.raises(WireTransportError):
                await desc_mod.describe_wire_statements(conn_bad, [("SELECT 1", ())])
            assert conn_bad.poisoned is True
        finally:
            pool._engine.release(conn_bad)

        # Cancelled describe poisons connection and propagates CancelledError
        conn_c = await pool._engine.acquire()
        try:

            async def _cancel_wait(_gen: object) -> object:
                raise asyncio.CancelledError

            monkeypatch.setattr(conn_c._conn, "wait", _cancel_wait)
            with pytest.raises(asyncio.CancelledError):
                await desc_mod.describe_wire_statements(conn_c, [("SELECT 1", ())])
            assert conn_c.poisoned is True
        finally:
            monkeypatch.undo()
            pool._engine.release(conn_c)

        # 4. DualPool delegates describe(), verify_prepared(), and _describe_raw() identically
        async with await pgd.DualPool.connect(pg_db.dsn, pg_db.dsn) as dual:
            d_desc = await dual.describe(p_basic)
            assert [c.name for c in d_desc.columns] == ["guest_id", "first_name"]
            d_rep = await dual.verify_prepared([p_basic])
            assert d_rep.ok is True
            raw_dual = await dual._describe_raw([("SELECT 1", ())])
            assert len(raw_dual) == 1
            assert raw_dual[0].error is None


async def test_migration_verify_against_manifest_catches_breaking_schema_drift(
    pg_db: TestDB,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reg = _guest_registry()
    mig_drop = pgdm.Migration(
        version="20260101_000001",
        title="drop_pillow",
        ops=(pgdm.DropColumn(table=Guest, column="pillow"),),
    )
    app = pgdm.MigrationApp(
        reg,
        migrations=(mig_drop,),
        policy=pgdm.MigrationPolicy(allow_destructive=True, allow_breaking=True),
    )
    async with await pgd.Pool.connect(pg_db.dsn) as pool:
        await pool.create_schema("core")
        await pool.create_schema("desk")
        await pool.create_all(reg)

        # Capture release N queries via SqlCoverageRecorder
        rec = SqlCoverageRecorder(SqlCoverageConfig(include_internal=False))
        with rec:
            await pool.all(
                pgd.select(Guest)
                .columns(Guest.guest_id, Guest.pillow)
                .where(Guest.email == "none@dorm.example")
                .tag("list_guest_pillows")
            )
            await pool.all(
                pgd.select(Guest)
                .columns(Guest.guest_id, Guest.first_name)
                .where(Guest.email == "none@dorm.example")
                .tag("list_guests")
            )
        cov_file = tmp_path / "release-n-cov.json"
        cov_file.write_text(rec.report().to_json(), encoding="utf-8")

        manifest_file = tmp_path / "release-n-manifest.json"
        rc_exp = await pgdm.run_cli(
            [
                "sql-cov",
                "export",
                "--input",
                str(cov_file),
                "--format",
                "manifest",
                "--output",
                str(manifest_file),
            ]
        )
        assert rc_exp == 0
        capsys.readouterr()

        # Before breaking migration: both MigrationApp.verify_queries and CLI pass
        ok_rep = await app.verify_queries(pool, against=manifest_file)
        assert ok_rep.ok is True
        assert ok_rep.checked == 2

        rc_ok = await pgdm.run_cli(
            [
                "migration",
                "verify",
                "--against",
                str(manifest_file),
                "--dsn",
                pg_db.dsn,
                "--app",
                "tests.integration.migrations.schema:CLI_APP",
            ]
        )
        assert rc_ok == 0
        assert "all compatible" in capsys.readouterr().out

        # Apply breaking migration (dropping Guest.pillow) -> catches 42703 cleanly
        await app.upgrade(pool)

        bad_rep = await app.verify_queries(pool, against=manifest_file)
        assert bad_rep.ok is False
        assert len(bad_rep.failures) == 1
        assert bad_rep.failures[0].sqlstate == "42703"
        assert bad_rep.failures[0].op_tag == "list_guest_pillows"

        rc_fail = await pgdm.run_cli(
            [
                "migration",
                "verify",
                "--against",
                str(manifest_file),
                "--dsn",
                pg_db.dsn,
                "--json",
            ]
        )
        assert rc_fail == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["failures"][0]["sqlstate"] == "42703"


async def test_pool_config_registry_zero_arg_ddl_verify_schema_and_doctor(
    pg_db: TestDB,
) -> None:
    reg = _guest_registry()

    # 1. verify_schema_on_connect=True fails fast and closes pool when schema is missing
    with pytest.raises(pgd.errors.SchemaLintError, match="guest"):
        await pgd.Pool.connect(
            pg_db.dsn,
            config=pgd.PoolConfig(registry=reg, verify_schema_on_connect=True),
        )

    # 2. PoolConfig(registry=reg) unlocks zero-arg create_all/drop_all, verify_schema, and doctor
    async with await pgd.Pool.connect(
        pg_db.dsn,
        config=pgd.PoolConfig(registry=reg),
    ) as pool:
        assert pool.registry is reg
        assert pool.read_only().registry is reg

        # Before create_all: verify_schema reports missing tables and doctor fails schema_contract
        bad_rep = await pool.verify_schema()
        assert bad_rep.ok is False
        assert bad_rep.checked == len(reg.tables)
        assert any(i.sqlstate == "42P01" for i in bad_rep.issues)

        doc_bad = await pgd.doctor(pool)
        schema_chk_bad = next(c for c in doc_bad.checks if c.name == "schema_contract")
        assert schema_chk_bad.status is pgd.enums.CheckStatus.FAIL

        # Zero-arg create_all() creates all tables/schemas from bound registry
        created = await pool.create_all()
        assert created

        ok_rep = await pool.verify_schema()
        assert ok_rep.ok is True
        assert ok_rep.checked == len(reg.tables)

        doc_ok = await pgd.doctor(pool)
        schema_chk_ok = next(c for c in doc_ok.checks if c.name == "schema_contract")
        assert schema_chk_ok.status is pgd.enums.CheckStatus.PASS

        # verify_schema_on_connect=True succeeds once tables exist
        async with await pgd.Pool.connect(
            pg_db.dsn,
            config=pgd.PoolConfig(registry=reg.freeze(), verify_schema_on_connect=True),
        ) as verified_pool:
            assert verified_pool.registry is not None

        # DualPool propagates bound registry for zero-arg create_all/drop_all/verify_schema/doctor
        async with await pgd.DualPool.connect(
            pg_db.dsn,
            pg_db.dsn,
            tx_config=pgd.PoolConfig(registry=reg),
        ) as dual:
            assert dual.registry is reg
            assert (await dual.verify_schema()).ok is True
            dual_doc = await pgd.doctor(dual)
            dual_chk = next(c for c in dual_doc.checks if c.name == "schema_contract")
            assert dual_chk.status is pgd.enums.CheckStatus.PASS
            dropped = await dual.drop_all(cascade=True)
            assert dropped

        assert (await pool.verify_schema()).ok is False
