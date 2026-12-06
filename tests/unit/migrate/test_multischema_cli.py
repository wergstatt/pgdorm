import asyncio
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm import PostgresError
from pgdorm.migrate import (
    AddForeignKey,
    AdoptionMap,
    ColumnSnapshot,
    DropConstraint,
    FkSnapshot,
    PartitionSnapshot,
    RenameColumn,
    RenameTable,
    SchemaSnapshot,
    TableMapping,
    TableSnapshot,
    build_adoption_ops,
)
from pgdorm.migrate._assimilate import (
    AdoptionImpactWarning,
    format_pg_error,
    parse_pipeline_step_index,
)
from pgdorm.migrate._catalog import can_canon_index_exprs, check_pk_func_volatility
from pgdorm.migrate.enums import PkStrategy
from pgdorm.model import SchemaLintError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "subcmd",
    [
        ["audit-schema"],
        ["scaffold", "--out", "out_dir/"],
        ["adopt-plan", "--adoption", "pkg:MAP"],
        [
            "adopt-apply",
            "--adoption",
            "pkg:MAP",
            "--title",
            "adopt_v1",
            "--dry-run",
            "--allow-breaking",
            "--allow-destructive",
            "--allow-unmapped-drops",
        ],
        ["drift"],
    ],
)
async def test_cli_repeatable_and_comma_schema_and_adopt_apply(
    subcmd: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc = await pgm.run_cli(
        ["--schema", "public,auth", "--schema", "auth", "--schema", "billing", *subcmd]
    )
    # Exits 1 on missing --dsn/--app rather than argparse error (2)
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
            await pgm.run_cli(["--app", "_nonexistent_pgdorm_cli_mod:APP", "plan", "--offline"])
        assert sys.path[0] == cwd_str
    finally:
        sys.path[:] = orig_path


def test_adoption_ops_stamp_per_op_schema() -> None:
    live = SchemaSnapshot(
        schema="public",
        schemas=("auth", "public"),
        tables={
            "users": TableSnapshot(
                name="users",
                schema="auth",
                columns=(
                    ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
                    ColumnSnapshot(name="email", pg_type="text", nullable=False),
                ),
            ),
            "sessions": TableSnapshot(
                name="sessions",
                schema="auth",
                columns=(
                    ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
                    ColumnSnapshot(name="user_id", pg_type="bigint", nullable=False),
                ),
                foreign_keys=(
                    FkSnapshot(
                        name="sessions_user_id_fkey",
                        columns=("user_id",),
                        ref_schema="auth",
                        ref_table="users",
                        ref_columns=("id",),
                    ),
                ),
            ),
        },
    )
    desired = SchemaSnapshot(
        schema="public",
        schemas=("auth", "public"),
        tables={
            "account": TableSnapshot(
                name="account",
                schema="auth",
                columns=(
                    ColumnSnapshot(
                        name="account_id", pg_type="bigint", nullable=False, primary_key=True
                    ),
                    ColumnSnapshot(name="email", pg_type="text", nullable=False),
                ),
            ),
            "session": TableSnapshot(
                name="session",
                schema="auth",
                columns=(
                    ColumnSnapshot(
                        name="session_id", pg_type="bigint", nullable=False, primary_key=True
                    ),
                    ColumnSnapshot(name="account_id", pg_type="bigint", nullable=False),
                ),
                foreign_keys=(
                    FkSnapshot(
                        name="sessions_user_id_fkey",
                        columns=("account_id",),
                        ref_schema="auth",
                        ref_table="account",
                        ref_columns=("account_id",),
                    ),
                ),
            ),
        },
    )
    adoption = AdoptionMap(
        tables={
            "users": TableMapping(
                target="account", columns={"id": "account_id"}, pk_strategy=PkStrategy.RENAME
            ),
            "sessions": TableMapping(
                target="session",
                columns={"id": "session_id", "user_id": "account_id"},
                pk_strategy=PkStrategy.RENAME,
            ),
        }
    )
    ops = build_adoption_ops(live, desired, adoption)
    rename_tables = [op for op in ops if isinstance(op, RenameTable)]
    rename_cols = [op for op in ops if isinstance(op, RenameColumn)]
    assert len(rename_tables) == 2
    assert all(op.schema == "auth" for op in rename_tables)
    assert len(rename_cols) == 3
    assert all(op.schema == "auth" for op in rename_cols)

    drop_ops = [op for op in ops if isinstance(op, DropConstraint)]
    add_fk_ops = [op for op in ops if isinstance(op, AddForeignKey)]
    assert all(op.schema == "auth" for op in drop_ops)
    assert all(op.schema == "auth" for op in add_fk_ops)


def test_partition_key_exempt_from_pk_func_volatility() -> None:
    vol_map = {("pg_catalog", "now"): "s"}
    with pytest.raises(SchemaLintError, match="non-VOLATILE"):
        check_pk_func_volatility("event", "created_at", ((None, "now"),), vol_map, "public")

    check_pk_func_volatility(
        "event",
        "created_at",
        ((None, "now"),),
        vol_map,
        "public",
        partition_columns=("created_at",),
    )

    part_tbl = TableSnapshot(
        name="event",
        schema="public",
        columns=(
            ColumnSnapshot(name="event_id", pg_type="bigint", primary_key=True, identity=True),
            ColumnSnapshot(
                name="created_at",
                pg_type="timestamptz",
                primary_key=True,
                default_sql="now()",
            ),
        ),
        partition_by=PartitionSnapshot(strategy="RANGE", columns=("created_at",)),
    )
    assert part_tbl.partition_by is not None
    check_pk_func_volatility(
        part_tbl.name,
        "created_at",
        ((None, "now"),),
        vol_map,
        "public",
        partition_columns=part_tbl.partition_by.columns,
    )


async def test_cli_schema_normalization_skips_empty_parts(tmp_path: Path) -> None:
    rc = await pgm.run_cli(
        ["--schema", "core, , desk", "--schema", "  ", "init", "--dir", str(tmp_path / "m")]
    )
    assert rc == 0


async def test_cli_global_flags_work_before_and_after_subcommands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # Post-subcommand global flags on `doctor` (missing DSN -> rc 1, not argparse exit 2).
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

    # Mixed before + after repeatable flags on `status` and post-subcommand `--json` on `init`.
    rc_status = await pgm.run_cli(
        ["--schema", "a", "--ignore-table", "t1", "status", "--schema", "b", "--ignore-table", "t2"]
    )
    assert rc_status == 1
    assert "no app configured" in capsys.readouterr().err

    rc_init = await pgm.run_cli(
        ["init", "--package", "demo", "--dir", str(tmp_path / "proj"), "--json"]
    )
    assert rc_init == 0
    assert (tmp_path / "proj" / "demo" / "models.py").is_file()


async def test_cli_scaffold_strip_prefix_and_optional_adoption_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    rc_scaf = await pgm.run_cli(
        [
            "scaffold",
            "--strip-prefix",
            "auth_",
            "--strip-prefix",
            "dcim_",
            "--type-table",
            "role",
            "--out",
            str(tmp_path / "out.py"),
        ]
    )
    assert rc_scaf == 1
    assert "no DSN configured" in capsys.readouterr().err

    # `--adoption` is optional on both `adopt-plan` and `adopt-apply` when `--app` is passed.
    rc_plan = await pgm.run_cli(["adopt-plan", "--app", "myproj.models:APP"])
    assert rc_plan == 1
    assert "no DSN configured" in capsys.readouterr().err

    rc_apply = await pgm.run_cli(["adopt-apply", "--app", "myproj.models:APP", "--dry-run"])
    assert rc_apply == 1
    assert "no DSN configured" in capsys.readouterr().err


def _make_pg_err(
    msg: str,
    *,
    sqlstate: str = "42P01",
    message: str = "",
    detail: str | None = None,
    hint: str | None = None,
    stmt_index: int | None = None,
    sql: str | None = None,
) -> PostgresError:
    exc = PostgresError(msg)
    exc.sqlstate = sqlstate
    exc.message = message
    exc.detail = detail
    exc.hint = hint
    exc.stmt_index = stmt_index
    exc.sql = sql
    return exc


def test_cli_pg_error_formatting_and_adoption_target() -> None:
    # Mixed expression index with leading column (None) is canonicalizable.
    assert can_canon_index_exprs((None, "lower(code)"), frozenset()) is True

    plan_with_sql = pgm.compile_plan(
        [RenameTable(old_name="a", new_name="b")], schema="public", title="t"
    )

    async def _noop(_tx: object) -> None:
        return None

    plan_no_sql = pgm.compile_plan(
        [pgm.RunPython(name="no_sql_step", fn=_noop)], schema="public", title="t2"
    )

    err_dep = _make_pg_err(
        "cannot drop (pipeline step 0, tag)",
        sqlstate="2BP01",
        message="cannot drop column",
        detail="view v_note depends on it",
        hint="Drop dependent views first",
        sql="ALTER TABLE note DROP COLUMN body",
    )
    assert parse_pipeline_step_index(err_dep) == 0
    formatted_dep = format_pg_error(
        err_dep,
        plan=plan_with_sql,
        impact_warnings=(
            AdoptionImpactWarning(
                object_kind="view",
                object_name="v_note",
                table="note",
                referenced_old="body",
                detail="references note.body",
            ),
        ),
    )
    assert "PostgreSQL error [2BP01]: cannot drop column" in formatted_dep
    assert "Detail: view v_note depends on it" in formatted_dep
    assert "Hint: Drop dependent views first" in formatted_dep
    assert "Failed step [0]:" in formatted_dep
    assert "ALTER TABLE" in formatted_dep
    assert "[VIEW] v_note: references note.body" in formatted_dep

    err_dep_no_sql = _make_pg_err("cannot drop (pipeline step 0)", sqlstate="2BP01")
    formatted_dep_no_sql = format_pg_error(err_dep_no_sql, plan=plan_no_sql)
    assert "Failed step [0]:" in formatted_dep_no_sql
    assert "execute_plan_tx" in formatted_dep_no_sql

    err_stmt_idx = _make_pg_err("syntax error", sqlstate="", stmt_index=2, sql="SELECT 1")
    assert parse_pipeline_step_index(err_stmt_idx) == 2
    formatted_stmt = format_pg_error(err_stmt_idx)
    assert "PostgreSQL error: syntax error" in formatted_stmt
    assert "Failed pipeline step: 2" in formatted_stmt
    assert "SQL: SELECT 1" in formatted_stmt

    err_plain = _make_pg_err("undefined table", sqlstate="42P01")
    assert parse_pipeline_step_index(err_plain) is None
    formatted_plain = format_pg_error(err_plain)
    assert "PostgreSQL error [42P01]: undefined table" in formatted_plain
    assert "Failed pipeline step" not in formatted_plain
    assert "SQL:" not in formatted_plain
