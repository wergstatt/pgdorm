import asyncio
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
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
from pgdorm.migrate._catalog import check_pk_func_volatility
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
