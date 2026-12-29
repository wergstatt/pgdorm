import json

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB, make_syrupy_extension, postgres_container


async def test_doctor_api_modes_and_formatting(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    # 1. Default read-only doctor on direct/pooler Pool
    report = await pgd.doctor(pg_db)
    from tests.test_support.dorm import Region, SpeciesType

    await pg_db.create_all(Region, SpeciesType)
    await pgdm.introspect_schema(pg_db, schema="core", type_tables=(Region, SpeciesType))
    assert report.ok is True
    assert report.server_version_num >= 180_000
    assert report.server_version != ""
    payload = report.to_dict()
    assert payload["ok"] is True
    assert isinstance(payload["checks"], list)

    text = report.format_text()
    assert "pgdorm doctor" in text
    assert "Recommended Pool.connect(...)" in text

    # 2. ReadPool with write_probe=True skips write probes cleanly
    ro_report = await pgd.doctor(pg_db.read_only(), write_probe=True)
    assert ro_report.ok is True
    by_name = {c.name: c for c in ro_report.checks}
    assert by_name["write_probe"].status == "skip"

    # 3. Pool with write_probe=True rolls back cleanly (zero persistent side effects)
    rw_report = await pgd.doctor(pg_db, write_probe=True)
    assert rw_report.ok is True
    rw_checks = {c.name: c for c in rw_report.checks}
    assert rw_checks["temp_staging_and_returning"].status == "pass"
    assert rw_checks["schema_create_privilege"].status in ("pass", "warn")

    # 4. Transaction mode + unnamed statements snippet & probe path
    async with await pgd.Pool.connect(
        pg_info.dsn,
        max_size=1,
        search_path=pg_db.schema,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    ) as tx_pool:
        tx_report = await pgd.doctor(tx_pool)
        assert tx_report.ok is True
        assert "pool_mode=pg.enums.PoolMode.TRANSACTION" in tx_report.recommended_connect_snippet
        assert "prepared_statements=False" in tx_report.recommended_connect_snippet
        assert {c.name: c.status for c in tx_report.checks}["prepared_statements"] == "pass"


async def test_doctor_cli_standalone_text_json_and_errors(
    pg_info: PgContainerInfo,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Works without --app or pyproject.toml
    rc = await pgdm.run_cli(
        ["doctor", "--write-probe", "--dsn", pg_info.dsn, "--pool-mode", pg_info.pool_mode]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "pgdorm doctor" in out
    assert "[PASS] server_version" in out
    assert "[PASS] temp_staging_and_returning" in out

    # Machine-readable --json + --no-prepared-statements
    rc_json = await pgdm.run_cli(
        [
            "doctor",
            "--no-prepared-statements",
            "--dsn",
            pg_info.dsn,
            "--pool-mode",
            pg_info.pool_mode,
            "--json",
        ]
    )
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ok"] is True
    assert parsed["server_version_num"] >= 180_000

    # Missing DSN exits 1 cleanly without requiring --app
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc_err = await pgdm.run_cli(["doctor"])
    assert rc_err == 1
    assert "no DSN configured" in capsys.readouterr().err


def test_pg_container_info_external_dsn_and_doctor_report_dataclasses() -> None:
    ext = PgContainerInfo(
        major_version=18,
        host="",
        port=0,
        user="",
        password="",
        database="",
        dsn_override="postgresql://u:p@cloud.example:5432/db?sslmode=require",
        pool_mode_override=pgd.enums.PoolMode.TRANSACTION,
    )
    assert ext.is_external is True
    assert ext.dsn == "postgresql://u:p@cloud.example:5432/db?sslmode=require"
    assert ext.pool_mode is pgd.enums.PoolMode.TRANSACTION

    local = PgContainerInfo(
        major_version=18,
        host="127.0.0.1",
        port=5432,
        user="postgres",
        password="secret",
        database="pgdorm",
    )
    assert local.is_external is False
    assert local.dsn == "postgresql://postgres:secret@127.0.0.1:5432/pgdorm"
    assert local.pool_mode is pgd.enums.PoolMode.DIRECT

    custom_cmd = postgres_container(command="postgres -c fsync=off").with_env("PGDORM_PROBE", "1")
    assert custom_cmd._command == "postgres -c fsync=off"
    assert custom_cmd.get_docker_client() is custom_cmd.get_docker_client()
    assert custom_cmd.env["PGDORM_PROBE"] == "1"
    custom_cmd.stop()

    default_ctr = postgres_container()
    assert default_ctr.get_docker_client() is default_ctr.get_docker_client()
    default_ctr.stop()

    ext_cls = make_syrupy_extension()
    ext_inst = ext_cls()
    assert "Range(" in ext_inst.serialize(pgd.types.Range(lower=1, upper=5))
    assert "Range(empty)" in ext_inst.serialize(pgd.types.Range(empty=True))

    failing = pgt.DoctorReport(
        server_version="18.3",
        server_version_num=180_003,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        tls_active=False,
        channel_binding=False,
        checks=(
            pgt.DoctorCheck(
                name="pipeline_1rtt",
                status=pgd.enums.CheckStatus.FAIL,
                detail="pipeline took 2 RTTs",
                remediation="Check proxy settings.",
            ),
        ),
        recommended_connect_snippet='pool = await pg.Pool.connect("postgresql://...")',
    )
    assert failing.ok is False
    rendered = failing.format_text()
    assert "[FAIL] pipeline_1rtt" in rendered
    assert "-> Check proxy settings." in rendered
