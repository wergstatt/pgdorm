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

    rc_init = await pgm.run_cli(
        ["init", "--package", "demo", "--project-dir", str(tmp_path / "proj")]
    )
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


def test_new_ddl_ops_cli_flags_and_json_step_parity() -> None:
    import json
    from dataclasses import dataclass

    cli_format = importlib.import_module("pgdorm.migrate._cli._format")
    cli_parser = importlib.import_module("pgdorm.migrate._cli._parser")

    with pytest.raises(ValueError, match="non-empty"):
        pgm.AddUnique(
            table="item",
            unique=pgm.UniqueSnapshot(name="uq_item_code", columns=("code",)),
            using_index=" ",
        )
    uq_plan = pgm.compile_plan(
        (
            pgm.AddUnique(
                table="item",
                unique=pgm.UniqueSnapshot(name="uq_item_code", columns=("code",)),
                using_index="ix_item_code_uniq",
            ),
        ),
        schema="app",
    )
    assert len(uq_plan.steps) == 1
    assert uq_plan.steps[0].separate_tx is True
    assert uq_plan.steps[0].sql == (
        "ALTER TABLE app.item\n  ADD CONSTRAINT uq_item_code UNIQUE USING INDEX ix_item_code_uniq"
    )

    # CreateCollation & DropCollation
    c_coll = pgm.CreateCollation(name="en_ci", locale="en-u-ks-level2", deterministic=False)
    c_coll_s = pgm.CreateCollation(name="en_ci", locale="en-US", schema="i18n")
    assert len(c_coll.requires("app", known_cols_by_table={})) == 0
    assert len(c_coll_s.requires("app", known_cols_by_table={})) == 1
    assert len(c_coll_s.provides("app")) == 1
    d_coll = pgm.DropCollation(name="en_ci", schema="i18n", cascade=True)
    coll_plan = pgm.compile_plan((c_coll, d_coll), schema="app")
    assert coll_plan.steps[0].sql == (
        "CREATE COLLATION IF NOT EXISTS app.en_ci "
        "(provider = icu, locale = 'en-u-ks-level2', deterministic = false)"
    )
    assert coll_plan.steps[1].sql == "DROP COLLATION IF EXISTS i18n.en_ci CASCADE"
    assert coll_plan.hazards[0].level is pgm.HazardLevel.DESTRUCTIVE

    # ReindexIndex & RepackTable
    ri_conc = pgm.ReindexIndex(name="ix_item_code", concurrently=True)
    ri_block = pgm.ReindexIndex(name="ix_item_code", concurrently=False, schema="alt")
    rp_conc = pgm.RepackTable(table="item", using_index="ix_item_code", analyze=True)
    rp_block = pgm.RepackTable(table="item", concurrently=False)
    maint_plan = pgm.compile_plan((ri_conc, ri_block, rp_conc, rp_block), schema="app")
    assert maint_plan.steps[0].sql == "REINDEX INDEX CONCURRENTLY app.ix_item_code"
    assert maint_plan.steps[0].transactional is False
    assert maint_plan.steps[0].lock_mode is pgm.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert maint_plan.steps[1].sql == "REINDEX INDEX alt.ix_item_code"
    assert maint_plan.steps[1].transactional is True
    assert maint_plan.steps[1].lock_mode is pgm.LockMode.SHARE
    assert maint_plan.steps[2].sql == (
        "REPACK (CONCURRENTLY, ANALYZE) app.item USING INDEX ix_item_code"
    )
    assert maint_plan.steps[2].transactional is False
    assert maint_plan.steps[2].hazard_level is pgm.HazardLevel.SAFE
    assert maint_plan.steps[3].sql == "REPACK app.item"
    assert maint_plan.steps[3].transactional is False
    assert maint_plan.steps[3].lock_mode is pgm.LockMode.ACCESS_EXCLUSIVE
    assert maint_plan.steps[3].hazard_level is pgm.HazardLevel.LOCK_SENSITIVE

    # Forward-compatible IndexSnapshot include + opclasses and ColumnSnapshot collation
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RichCol:
        name: str
        pg_type: str
        nullable: bool = False
        not_null_constraint: str | None = None
        not_null_validated: bool = True
        primary_key: bool = False
        identity: bool = False
        default_sql: str | None = None
        generated_expr: str | None = None
        generated_stored: bool = False
        server_managed: bool = False
        comment: str | None = None
        collation: str | None = None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RichIdx:
        name: str
        columns: tuple[str, ...]
        column_orders: tuple[str, ...] = ()
        unique: bool = False
        nulls_not_distinct: bool = False
        where_sql: str | None = None
        valid: bool = True
        using: str = "btree"
        opclass: str | None = None
        opclasses: tuple[str | None, ...] = ()
        include: tuple[str, ...] = ()
        exprs: tuple[str | None, ...] = ()
        storage_params: tuple[tuple[str, str], ...] = ()

    rich_col = _RichCol(name="label", pg_type="text", collation="en_US")
    rich_idx = _RichIdx(
        name="ix_rich",
        columns=("label",),
        opclasses=("text_pattern_ops",),
        include=("extra",),
    )
    op_base = importlib.import_module("pgdorm.migrate._plan._op_base")
    cli_types = importlib.import_module("pgdorm.migrate._cli._types")
    assert op_base.col_spec(rich_col).collation == "en_US"  # ty: ignore[invalid-argument-type]
    rich_idx_spec = op_base.index_ddl_spec("app", "item", rich_idx)  # ty: ignore[invalid-argument-type]
    assert rich_idx_spec.opclasses == ("text_pattern_ops",)
    assert rich_idx_spec.include == ("extra",)
    rich_idx_op = pgm.CreateIndex(table="item", index=rich_idx)  # ty: ignore[invalid-argument-type]
    assert any(
        d.kind == "col" and d.name == "extra"
        for d in rich_idx_op.requires("app", known_cols_by_table={})
    )
    rich_plan = pgm.compile_plan((rich_idx_op,), schema="app")
    assert rich_plan.steps[0].sql == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_rich\n"
        "  ON app.item (label text_pattern_ops) INCLUDE (extra)"
    )

    # JSON step parity (op_kind, hazard_level, lock_mode as enum name)
    plan_json = json.loads(cli_format.format_plan(maint_plan, as_json=True))
    step0 = plan_json["steps"][0]
    assert step0["op_kind"] == "reindex_index"
    assert step0["hazard_level"] == "safe"
    assert step0["lock_mode"] == "SHARE_UPDATE_EXCLUSIVE"

    # Unified CLI flags
    parsed_reb = cli_parser.parse_cli_args(
        ["migration", "rebase", "--after", "20990101_aaaaaa", "--rev", "20260101_aaaaaa"]
    )
    assert parsed_reb is not None
    assert isinstance(parsed_reb.cmd, cli_types.RebaseCmd)
    assert parsed_reb.cmd.versions == ("20260101_aaaaaa",)
    parsed_upg = cli_parser.parse_cli_args(
        ["migration", "upgrade", "--dry-run", "--check", "--no-prepared-statements"]
    )
    assert parsed_upg is not None
    assert isinstance(parsed_upg.cmd, cli_types.UpgradeCmd)
    assert parsed_upg.cmd.check is True
    assert parsed_upg.common.prepared_statements is False

    # Public facade exports
    for sym in (
        "AdoptOptions",
        "AdoptResult",
        "CreateCollation",
        "DropCollation",
        "ReindexIndex",
        "RepackTable",
        "UpgradeDryRunPlan",
        "adopted_history",
        "plan_upgrade",
    ):
        assert sym in pgm.__all__
    assert "PartitionBounds" not in pgm.__all__
