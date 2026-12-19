import asyncio
import importlib
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm import PostgresError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "subcmd",
    [
        ["drift"],
        ["status"],
        ["plan"],
    ],
)
async def test_cli_repeatable_and_comma_schema(
    subcmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc = await pgm.run_cli(
        [*subcmd, "--schema", "public,auth", "--schema", "auth", "--schema", "billing"]
    )
    # Exits 1 on missing --dsn/--app rather than parser error (2)
    assert rc == 1
    assert "Error:" in capsys.readouterr().err


async def test_import_migration_app_prepends_cwd_to_sys_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cwd_str = str(await asyncio.to_thread(tmp_path.resolve))
    orig_path = list(sys.path)
    try:
        sys.path[:] = [p for p in sys.path if p != cwd_str]
        with pytest.raises(ModuleNotFoundError):
            await pgm.run_cli(
                ["status", "--app", "_nonexistent_pgdorm_cli_mod:APP", "--dsn", "postgresql://u"]
            )
        assert sys.path[0] == cwd_str
    finally:
        sys.path[:] = orig_path


async def test_cli_schema_normalization_skips_empty_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc = await pgm.run_cli(["doctor", "--schema", "core, , desk", "--schema", "  "])
    assert rc == 1


async def test_cli_leaf_flags_and_init(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # Leaf flags on `doctor` (missing DSN -> rc 1, not parser exit 2).
    rc_doc = await pgm.run_cli(
        [
            "doctor",
            "--write-probe",
            "--schema",
            "app",
            "--pool-mode",
            "transaction",
            "--json",
        ]
    )
    assert rc_doc == 1
    assert "no DSN configured" in capsys.readouterr().err

    # Repeatable flags on `status` and standalone `init`.
    rc_status = await pgm.run_cli(
        ["status", "--schema", "a", "--schema", "b", "--ignore-table", "t1", "--ignore-table", "t2"]
    )
    assert rc_status == 1
    assert "no app configured" in capsys.readouterr().err

    rc_init = await pgm.run_cli(["init", "--package", "demo", "--dir", str(tmp_path / "proj")])
    assert rc_init == 0
    assert (tmp_path / "proj" / "demo" / "models.py").is_file()


def _make_pg_err(
    msg: str,
    *,
    sqlstate: str = "42P01",
    message: str = "",
    detail: str | None = None,
    hint: str | None = None,
) -> PostgresError:
    exc = PostgresError(msg)
    exc.sqlstate = sqlstate
    exc.message = message
    exc.detail = detail
    exc.hint = hint
    return exc


def test_cli_pg_error_formatting() -> None:
    format_pg_error = importlib.import_module("pgdorm.migrate._cli._format").format_pg_error
    err_dep = _make_pg_err(
        "cannot drop column",
        sqlstate="2BP01",
        message="cannot drop column",
        detail="dependent object exists",
        hint="Drop dependents first",
    )
    formatted_dep = format_pg_error(err_dep)
    assert "PostgreSQL error [2BP01]: cannot drop column" in formatted_dep
    assert "Detail: dependent object exists" in formatted_dep
    assert "Hint: Drop dependents first" in formatted_dep

    err_plain = _make_pg_err("syntax error", sqlstate="")
    formatted_plain = format_pg_error(err_plain)
    assert formatted_plain == "PostgreSQL error: syntax error"


def test_effective_schemas_respects_single_schema_override() -> None:
    cli_app = importlib.import_module("pgdorm.migrate._cli._app")
    cli_types = importlib.import_module("pgdorm.migrate._cli._types")
    app = pgm.MigrationApp(schemas=("public", "billing"))
    single = cli_types.CommonOptions(schema="custom", schemas=("custom",))
    default = cli_types.CommonOptions()
    assert cli_app._effective_schemas(app, single) == ("custom",)
    assert cli_app._effective_schemas(app, default) == ("public", "billing")
