import asyncio
import importlib
import sys
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest

import pgdorm.migrate as pgdm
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
    rc = await pgdm.run_cli(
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
            await pgdm.run_cli(
                ["status", "--app", "_nonexistent_pgdorm_cli_mod:APP", "--dsn", "postgresql://u"]
            )
        assert sys.path[0] == cwd_str
    finally:
        sys.path[:] = orig_path


async def test_cli_schema_normalization_skips_empty_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc = await pgdm.run_cli(["doctor", "--schema", "core, , desk", "--schema", "  "])
    assert rc == 1


async def test_cli_leaf_flags_and_init(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # Leaf flags on `doctor` (missing DSN -> rc 1, not parser exit 2).
    rc_doc = await pgdm.run_cli(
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
    rc_status = await pgdm.run_cli(
        ["status", "--schema", "a", "--schema", "b", "--ignore-table", "t1", "--ignore-table", "t2"]
    )
    assert rc_status == 1
    assert "no app configured" in capsys.readouterr().err

    rc_init = await pgdm.run_cli(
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
    app = pgdm.MigrationApp(schemas=("public", "billing"))
    single = cli_types.CommonOptions(schema="custom", schemas=("custom",))
    default = cli_types.CommonOptions()
    assert cli_app._effective_schemas(app, single) == ("custom",)
    assert cli_app._effective_schemas(app, default) == ("public", "billing")


def test_new_ddl_ops_cli_flags_and_json_step_parity() -> None:
    import json

    cli_format = importlib.import_module("pgdorm.migrate._cli._format")

    with pytest.raises(ValueError, match="non-empty"):
        pgdm.AddUnique(
            table="item",
            unique=pgdm.UniqueSnapshot(name="uq_item_code", columns=("code",)),
            using_index=" ",
        )
    uq_plan = pgdm.compile_plan(
        (
            pgdm.AddUnique(
                table="item",
                unique=pgdm.UniqueSnapshot(name="uq_item_code", columns=("code",)),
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
    c_coll = pgdm.CreateCollation(name="en_ci", locale="en-u-ks-level2", deterministic=False)
    c_coll_s = pgdm.CreateCollation(name="en_ci", locale="en-US", schema="i18n")
    assert len(c_coll.requires("app", known_cols_by_table={})) == 0
    assert len(c_coll_s.requires("app", known_cols_by_table={})) == 1
    assert len(c_coll_s.provides("app")) == 1
    d_coll = pgdm.DropCollation(name="en_ci", schema="i18n", cascade=True)
    coll_plan = pgdm.compile_plan((c_coll, d_coll), schema="app")
    assert coll_plan.steps[0].sql == (
        "CREATE COLLATION IF NOT EXISTS app.en_ci "
        "(provider = icu, locale = 'en-u-ks-level2', deterministic = false)"
    )
    assert coll_plan.steps[1].sql == "DROP COLLATION IF EXISTS i18n.en_ci CASCADE"
    assert coll_plan.hazards[0].level is pgdm.HazardLevel.DESTRUCTIVE

    # ReindexIndex & RepackTable
    ri_conc = pgdm.ReindexIndex(name="ix_item_code", concurrently=True)
    ri_block = pgdm.ReindexIndex(name="ix_item_code", concurrently=False, schema="alt")
    rp_conc = pgdm.RepackTable(table="item", using_index="ix_item_code", analyze=True)
    rp_block = pgdm.RepackTable(table="item", concurrently=False)
    maint_plan = pgdm.compile_plan((ri_conc, ri_block, rp_conc, rp_block), schema="app")
    assert maint_plan.steps[0].sql == "REINDEX INDEX CONCURRENTLY app.ix_item_code"
    assert maint_plan.steps[0].transactional is False
    assert maint_plan.steps[0].lock_mode is pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert maint_plan.steps[1].sql == "REINDEX INDEX alt.ix_item_code"
    assert maint_plan.steps[1].transactional is True
    assert maint_plan.steps[1].lock_mode is pgdm.LockMode.SHARE
    assert maint_plan.steps[2].sql == (
        "REPACK (CONCURRENTLY, ANALYZE) app.item USING INDEX ix_item_code"
    )
    assert maint_plan.steps[2].transactional is False
    assert maint_plan.steps[2].hazard_level is pgdm.HazardLevel.SAFE
    assert maint_plan.steps[3].sql == "REPACK app.item"
    assert maint_plan.steps[3].transactional is False
    assert maint_plan.steps[3].lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
    assert maint_plan.steps[3].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE

    rich_col = pgdm.ColumnSnapshot(name="label", pg_type="text", collation="en_US")
    rich_idx = pgdm.IndexSnapshot(
        name="ix_rich",
        columns=("label",),
        opclasses=("text_pattern_ops",),
        include=("extra",),
    )
    op_base = importlib.import_module("pgdorm.migrate._plan._op_base")
    assert op_base.col_spec(rich_col).collation == "en_US"
    rich_idx_spec = op_base.index_ddl_spec("app", "item", rich_idx)
    assert rich_idx_spec.opclasses == ("text_pattern_ops",)
    assert rich_idx_spec.include == ("extra",)
    rich_idx_op = pgdm.CreateIndex(table="item", index=rich_idx)
    assert any(
        d.kind == "col" and d.name == "extra"
        for d in rich_idx_op.requires("app", known_cols_by_table={})
    )
    rich_plan = pgdm.compile_plan((rich_idx_op,), schema="app")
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

    # Edge-case unit branches for index expression parser, backfill max PK, and DDL regex guards.
    pooler = importlib.import_module("pgdorm.migrate._catalog._pooler")
    backfill = importlib.import_module("pgdorm.migrate._exec._backfill")
    batch = importlib.import_module("pgdorm.migrate._exec._batch")

    assert pooler._extract_expr_and_opclass("(COALESCE(kind, 'a b')) text_pattern_ops")[2] == (
        "text_pattern_ops"
    )
    assert pooler._extract_expr_and_opclass("lower(name) and 'x'")[2] is None
    assert pooler._quote_sp_ident("my-schema") == '"my-schema"'

    class _Eng:
        search_path_sql = '"my-schema", public'

    class _FakePoolSp:
        search_path = None
        _engine = _Eng()

    assert pooler.pooler_search_path(_FakePoolSp()) == {"search_path": '"my-schema",public'}
    assert backfill._max_pk([5, 2]) == 5
    assert backfill._max_pk([2, 5]) == 5
    assert backfill._max_pk(["a", "z", "m"]) == "z"
    u1 = UUID("00000000-0000-0000-0000-000000000001")
    u2 = UUID("00000000-0000-0000-0000-000000000002")
    assert backfill._max_pk([u1, u2]) == u2
    assert backfill._max_pk([u2, u1]) == u2
    d1, d2 = date(2026, 1, 1), date(2026, 1, 2)
    assert backfill._max_pk([d1, d2]) == d2
    assert backfill._max_pk([d2, d1]) == d2
    with pytest.raises(TypeError, match="Unsupported primary key cursor type"):
        backfill._max_pk([object(), object()])
    assert batch.parse_add_nn_nv("SELECT 1") is None
    assert batch.parse_validate_con("SELECT 1") is None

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
        assert sym in pgdm.__all__
    assert "PartitionBounds" not in pgdm.__all__


def test_cli_typer_help_validation_and_secret_safety() -> None:
    from typer.testing import CliRunner

    typer_mod = importlib.import_module("pgdorm.migrate._cli._typer_app")
    cli_types = importlib.import_module("pgdorm.migrate._cli._types")
    assert typer_mod.APP.pretty_exceptions_show_locals is False
    assert typer_mod.MIGRATION_APP.pretty_exceptions_show_locals is False
    assert typer_mod.SKILLS_APP.pretty_exceptions_show_locals is False

    runner = CliRunner()
    for argv in (
        [],
        ["--help"],
        ["-h"],
        ["--version"],
        ["-V"],
        ["migration"],
        ["migration", "--help"],
        ["migration", "render", "--help"],
        ["skills"],
        ["skills", "--help"],
        ["plan", "--help"],
        ["init"],
    ):
        res = runner.invoke(typer_mod.APP, argv)
        assert res.exit_code == 0, f"{argv}: {res.output}"

    # Strict per-command validation rejects bogus flags, unknown commands, and missing opts.
    for bad_argv in (
        ["plan", "--title"],
        ["plan", "--bogus-flag"],
        ["doctor", "--through", "20260101_aaaaaa"],
        ["nonexistent-cmd"],
        ["migration", "squash"],
        ["migration", "bogus"],
        ["skills", "bogus"],
    ):
        res_bad = runner.invoke(typer_mod.APP, bad_argv)
        assert res_bad.exit_code == 2, f"{bad_argv}: expected exit 2, got {res_bad.exit_code}"

    # Verify `--from-alembic` supports bare, space-separated, and `=`-separated forms.
    parsed_eq, rc_eq = typer_mod.parse_with_typer(["adopt", "--from-alembic=alembic/versions"])
    assert rc_eq == 0
    assert parsed_eq is not None
    assert isinstance(parsed_eq.cmd, cli_types.AdoptCmd)
    assert parsed_eq.cmd.from_alembic == "alembic/versions"

    parsed_sp, rc_sp = typer_mod.parse_with_typer(["adopt", "--from-alembic", "alembic/v2"])
    assert rc_sp == 0
    assert parsed_sp is not None
    assert isinstance(parsed_sp.cmd, cli_types.AdoptCmd)
    assert parsed_sp.cmd.from_alembic == "alembic/v2"

    parsed_bare, rc_bare = typer_mod.parse_with_typer(["adopt", "--from-alembic", "--from-django"])
    assert rc_bare == 0
    assert parsed_bare is not None
    assert isinstance(parsed_bare.cmd, cli_types.AdoptCmd)
    assert parsed_bare.cmd.from_alembic is True
    assert parsed_bare.cmd.from_django is True

    # Cover remaining subcommands, repeatable flags, and boolean pairs.
    parsed_sync, rc_sync = typer_mod.parse_with_typer(
        ["sync", "--title", "s1", "--allow-destructive", "--allow-breaking", "--allow-drift"]
    )
    assert rc_sync == 0
    assert parsed_sync is not None
    assert isinstance(parsed_sync.cmd, cli_types.SyncCmd)
    assert parsed_sync.cmd.allow_drift is True

    parsed_base, rc_base = typer_mod.parse_with_typer(
        ["baseline", "--title", "b1", "--as-of", "20260101_aaaaaa"]
    )
    assert rc_base == 0
    assert parsed_base is not None
    assert isinstance(parsed_base.cmd, cli_types.BaselineCmd)
    assert parsed_base.cmd.as_of == "20260101_aaaaaa"

    parsed_hist, rc_hist = typer_mod.parse_with_typer(["migration", "history", "--json"])
    assert rc_hist == 0
    assert parsed_hist is not None
    assert isinstance(parsed_hist.cmd, cli_types.HistoryCmd)
    assert parsed_hist.common.json_output is True

    parsed_reb, rc_reb = typer_mod.parse_with_typer(
        ["migration", "rebase", "--after", "20990101_aaaaaa", "--rev", "20260101_aaaaaa"]
    )
    assert rc_reb == 0
    assert parsed_reb is not None
    assert isinstance(parsed_reb.cmd, cli_types.RebaseCmd)
    assert parsed_reb.cmd.versions == ("20260101_aaaaaa",)

    parsed_upg, rc_upg = typer_mod.parse_with_typer(
        ["migration", "upgrade", "--dry-run", "--check", "--no-prepared-statements"]
    )
    assert rc_upg == 0
    assert parsed_upg is not None
    assert isinstance(parsed_upg.cmd, cli_types.UpgradeCmd)
    assert parsed_upg.cmd.check is True
    assert parsed_upg.common.prepared_statements is False
