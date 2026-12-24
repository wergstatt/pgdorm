"""Unit tests for offline migration replay, incremental offline render, and historical_table()."""

import ast
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import (
    DefaultPrivilegeObject,
    IndexMethod,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from pgdorm.migrate.enums import CollationProvider, ConstraintKind, GrantTargetKind
from tests.test_support.dorm import Dormitory, Region, Room
from tests.test_support.rbac_fixtures import APP_ROLE, Document, Member, Workspace

pytestmark = pytest.mark.unit


async def _invoke(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = await pgdm.run_cli(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_replay_migrations_covers_full_ddl_and_rbac_surface() -> None:
    async def _noop(tx: pgd.Transaction) -> None:
        del tx

    parent_tbl = pgdm.TableSnapshot(
        name="account",
        schema="app",
        columns=(
            pgdm.ColumnSnapshot(
                name="account_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="code", pg_type="text"),
            pgdm.ColumnSnapshot(name="span", pg_type="daterange"),
        ),
        primary_key_columns=("account_id",),
        primary_key_name="account_pkey",
        partition_by=pgdm.PartitionSnapshot(
            strategy=PartitionStrategy.RANGE, columns=("account_id",)
        ),
    )
    child_tbl = pgdm.TableSnapshot(
        name="entry",
        schema="app",
        columns=(
            pgdm.ColumnSnapshot(name="entry_id", pg_type="bigint", primary_key=True, identity=True),
            pgdm.ColumnSnapshot(name="account_id", pg_type="bigint"),
            pgdm.ColumnSnapshot(name="amount", pg_type="integer", nullable=True),
            pgdm.ColumnSnapshot(
                name="double_amt",
                pg_type="integer",
                generated_expr="amount * 2",
                generated_stored=True,
            ),
            pgdm.ColumnSnapshot(name="legacy_col", pg_type="text", nullable=True),
        ),
        primary_key_columns=("entry_id",),
        primary_key_name="entry_pkey",
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_entry_account",
                columns=("account_id",),
                ref_schema="app",
                ref_table="account",
                ref_columns=("account_id",),
                validated=False,
            ),
        ),
    )
    type_tbl = pgdm.TableSnapshot(
        name="status_type",
        schema="app",
        columns=(
            pgdm.ColumnSnapshot(name="status_type_id", pg_type="integer", primary_key=True),
            pgdm.ColumnSnapshot(name="label", pg_type="text"),
        ),
        primary_key_columns=("status_type_id",),
        type_seeds=(("1", "open"),),
    )
    temp_tbl = pgdm.TableSnapshot(
        name="scratch",
        schema="scratch_sch",
        columns=(pgdm.ColumnSnapshot(name="scratch_id", pg_type="bigint", primary_key=True),),
        primary_key_columns=("scratch_id",),
    )

    m1 = pgdm.Migration(
        version="20261201_000001",
        title="init_all",
        ops=(
            pgdm.CreateExtension(name="btree_gist"),
            pgdm.CreateSchema(schema="app"),
            pgdm.CreateSchema(schema="scratch_sch"),
            pgdm.CreateTable(table=parent_tbl),
            pgdm.CreateTable(table=child_tbl),
            pgdm.CreateTable(table=type_tbl),
            pgdm.CreateTable(table=temp_tbl),
            pgdm.CreateRole(name="app_rw"),
            pgdm.GrantRole(role="app_rw", grantee="app_rw"),
            pgdm.RevokeRole(role="app_rw", grantee="app_rw"),
            pgdm.GrantSchema(
                schema="app", role="app_rw", privileges=(Privilege.USAGE, Privilege.CREATE)
            ),
            pgdm.RevokeSchema(schema="app", role="app_rw", privileges=(Privilege.CREATE,)),
            pgdm.GrantTable(table="app.entry", role="app_rw", privileges=(Privilege.ALL,)),
            pgdm.RevokeTable(table="app.entry", role="app_rw", privileges=(Privilege.TRUNCATE,)),
            pgdm.GrantSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.ALL,)),
            pgdm.RevokeSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.UPDATE,)),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT, Privilege.INSERT),
            ),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.INSERT,),
                revoke=True,
            ),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.SEQUENCES,
                privileges=(Privilege.USAGE,),
            ),
            pgdm.GrantTable(
                table="scratch_sch.scratch", role="app_rw", privileges=(Privilege.SELECT,)
            ),
            pgdm.GrantTable(table="app.account", role="app_rw", privileges=(Privilege.SELECT,)),
            pgdm.GrantSchema(schema="scratch_sch", role="app_rw", privileges=(Privilege.USAGE,)),
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="scratch_orphan",
                    schema="scratch_sch",
                    columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
                )
            ),
            pgdm.GrantTable(table="app.status_type", role="app_rw", privileges=(Privilege.SELECT,)),
            pgdm.RevokeTable(
                table="app.status_type", role="app_rw", privileges=(Privilege.SELECT,)
            ),
        ),
    )
    m2 = pgdm.Migration(
        version="20261201_000002",
        title="mutate_all",
        ops=(
            # Column mutations
            pgdm.AddColumn(
                table="app.entry",
                column=pgdm.ColumnSnapshot(
                    name="note", pg_type="text", nullable=True, not_null_constraint="nn_note"
                ),
            ),
            pgdm.AddColumn(
                table="app.entry",
                column=pgdm.ColumnSnapshot(name="extra_pk", pg_type="bigint", primary_key=True),
            ),
            pgdm.AlterColumnType(table="app.entry", column="amount", new_type="bigint"),
            pgdm.AlterColumnExpression(
                table="app.entry", column="double_amt", new_expr="amount * 3", stored=False
            ),
            pgdm.SetColumnDefault(table="app.entry", column="note", default_sql="'n/a'"),
            pgdm.DropColumnDefault(table="app.entry", column="note"),
            pgdm.SetNotNull(table="app.entry", column="amount"),
            pgdm.DropNotNull(table="app.entry", column="note"),
            pgdm.DropColumn(table="app.entry", column="legacy_col"),
            pgdm.DropColumn(table="app.entry", column="extra_pk"),
            # Constraints & indexes
            pgdm.AddCheck(
                table="app.entry",
                check=pgdm.CheckSnapshot(name="ck_amt", expr_sql="amount >= 0", validated=False),
            ),
            pgdm.AddUnique(
                table="app.account", unique=pgdm.UniqueSnapshot(name="uq_code", columns=("code",))
            ),
            pgdm.AddTemporalConstraint(
                table="app.account",
                temporal=pgdm.TemporalSnapshot(
                    name="tq_acct", columns=("code",), range_column="span", is_primary_key=False
                ),
            ),
            pgdm.AddExclude(
                table="app.account",
                exclude=pgdm.ExcludeSnapshot(
                    name="ex_acct", using=IndexMethod.GIST, elements=(("span", "&&"),)
                ),
            ),
            pgdm.AddForeignKey(
                table="app.entry",
                fk=pgdm.FkSnapshot(
                    name="fk_self",
                    columns=("entry_id",),
                    ref_schema="app",
                    ref_table="entry",
                    ref_columns=("entry_id",),
                ),
            ),
            pgdm.AlterConstraintEnforced(table="app.entry", name="ck_amt", enforced=False),
            pgdm.ValidateConstraint(table="app.entry", name="ck_amt"),
            pgdm.ValidateConstraint(table="app.entry", name="fk_entry_account"),
            pgdm.RenameConstraint(table="app.entry", old_name="ck_amt", new_name="ck_amt_pos"),
            pgdm.DropConstraint(
                table="app.entry", name="fk_self", constraint_kind=ConstraintKind.FK
            ),
            pgdm.DropConstraint(
                table="app.entry", name="entry_pkey", constraint_kind=ConstraintKind.PK
            ),
            pgdm.AddPrimaryKey(table="app.entry", name="pk_entry_new", columns=("entry_id",)),
            pgdm.CreateIndex(
                table="app.entry",
                index=pgdm.IndexSnapshot(name="ix_amt", columns=("amount",), include=("note",)),
            ),
            pgdm.RenameIndex(table="app.entry", old_name="ix_amt", new_name="ix_entry_amt"),
            pgdm.DropIndex(table="app.entry", name="ix_unmanaged"),
            # Comments, seeds, RLS, policies
            pgdm.SetComment(table="app.entry", comment="Ledger entries"),
            pgdm.SetComment(table="app.entry", column="amount", comment="Amount in cents"),
            pgdm.SyncTypeTable(
                table="app.status_type",
                pk_column="status_type_id",
                pk_pg_type="integer",
                seeds=(("2", "closed"),),
                prune=False,
            ),
            pgdm.EnableRls(table="app.entry", force=False),
            pgdm.ForceRls(table="app.entry", force=True),
            pgdm.CreatePolicy(
                table="app.entry",
                policy=pgdm.PolicySnapshot(
                    name="p_entry", cmd=PolicyCmd.SELECT, using_sql="amount > 0"
                ),
            ),
            pgdm.CreatePolicy(
                table="app.entry",
                policy=pgdm.PolicySnapshot(name="p_temp", cmd=PolicyCmd.ALL, using_sql="true"),
            ),
            pgdm.DropPolicy(table="app.entry", name="p_temp"),
            pgdm.DisableRls(table="app.entry", no_force=True),
            # Column rename, table rename, and drops
            pgdm.RenameColumn(table="app.account", old_name="account_id", new_name="acct_id"),
            pgdm.RenameTable(old_name="app.account", new_name="ledger_account"),
            pgdm.DropTable(table="scratch_sch.scratch"),
            pgdm.DropSchema(schema="scratch_sch", cascade=True),
            # No-op schema-state ops
            pgdm.CreatePartitions(
                table="app.ledger_account",
                partitions=(("ledger_account_default", pgd.PartitionBounds.default()),),
            ),
            pgdm.ReindexIndex(name="ix_entry_amt", schema="app"),
            pgdm.RepackTable(table="app.entry"),
            pgdm.CreateCollation(
                schema="app", name="ci", provider=CollationProvider.ICU, locale="und-u-ks-level2"
            ),
            pgdm.DropCollation(schema="app", name="ci"),
            pgdm.AnalyzeTable(table="app.entry"),
            pgdm.RunPython(name="noop", fn=_noop),
        ),
    )

    replayed = pgdm.replay_migrations_to_snapshot((m1, m2), schema="app")
    assert replayed.extensions == ("btree_gist",)
    assert replayed.schemas == ("app",)
    assert set(replayed.tables) == {"ledger_account", "entry", "status_type"}

    acct = replayed.tables["ledger_account"]
    assert acct.pk_columns() == ("acct_id",)
    assert acct.partition_by is not None
    assert acct.partition_by.columns == ("acct_id",)

    entry = replayed.tables["entry"]
    cols = entry.column_map()
    assert cols["amount"].pg_type == "bigint"
    assert cols["amount"].nullable is False
    assert cols["amount"].comment == "Amount in cents"
    assert cols["double_amt"].generated_expr == "amount * 3"
    assert cols["double_amt"].generated_stored is False
    assert cols["note"].nullable is True
    assert cols["note"].default_sql is None
    assert "legacy_col" not in cols
    assert entry.primary_key_name == "pk_entry_new"
    assert entry.comment == "Ledger entries"
    assert [c.name for c in entry.checks] == ["ck_amt_pos"]
    assert entry.checks[0].enforced is False
    assert entry.checks[0].validated is True
    assert entry.foreign_keys[0].ref_table == "ledger_account"
    assert entry.foreign_keys[0].ref_columns == ("acct_id",)
    assert entry.foreign_keys[0].validated is True
    assert [ix.name for ix in entry.indexes] == ["ix_entry_amt"]
    assert entry.rls_enabled is False
    assert entry.rls_forced is False
    assert [p.name for p in entry.policies] == ["p_entry"]

    st = replayed.tables["status_type"]
    assert st.type_seeds == (("1", "open"), ("2", "closed"))

    grants = {(g.role, g.target_kind, g.schema, g.table): g.privileges for g in replayed.grants}
    assert grants[("app_rw", GrantTargetKind.SCHEMA, "app", None)] == (Privilege.USAGE,)
    assert Privilege.TRUNCATE not in grants[("app_rw", GrantTargetKind.TABLE, "app", "entry")]
    assert grants[("app_rw", GrantTargetKind.SEQUENCES, "app", None)] == (
        Privilege.SELECT,
        Privilege.USAGE,
    )
    assert grants[("app_rw", GrantTargetKind.DEFAULT_TABLES, "app", None)] == (Privilege.SELECT,)
    assert grants[("app_rw", GrantTargetKind.DEFAULT_SEQUENCES, "app", None)] == (Privilege.USAGE,)
    assert grants[("app_rw", GrantTargetKind.TABLE, "app", "ledger_account")] == (Privilege.SELECT,)
    assert ("app_rw", GrantTargetKind.TABLE, "app", "status_type") not in grants

    # Error branches: unknown table / unknown column
    bad_tbl = pgdm.Migration(
        version="20261201_000003",
        title="bad_tbl",
        ops=(pgdm.SetNotNull(table="app.missing", column="x"),),
    )
    with pytest.raises(pgdm.MigrationError, match="unknown table"):
        pgdm.replay_migrations_to_snapshot((bad_tbl,), schema="app")

    bad_col = pgdm.Migration(
        version="20261201_000004",
        title="bad_col",
        ops=(pgdm.SetNotNull(table="app.entry", column="no_such_col"),),
    )
    with pytest.raises(pgdm.MigrationError, match="unknown column"):
        pgdm.replay_migrations_to_snapshot((m1, m2, bad_col), schema="app")

    # CreateTable.defer_fks omits deferred FKs until AddForeignKey runs
    fk_ab = pgdm.FkSnapshot(
        name="fk_a_b",
        columns=("b_id",),
        ref_schema="app",
        ref_table="b",
        ref_columns=("b_id",),
    )
    tbl_a = pgdm.TableSnapshot(
        name="a",
        schema="app",
        columns=(
            pgdm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="b_id", pg_type="bigint"),
        ),
        primary_key_columns=("a_id",),
        foreign_keys=(fk_ab,),
    )
    m_def = pgdm.Migration(
        version="20261201_000010",
        title="defer_fk",
        ops=(pgdm.CreateTable(table=tbl_a, defer_fks=("fk_a_b",)),),
    )
    mid_snap = pgdm.replay_migrations_to_snapshot((m_def,), schema="app")
    assert mid_snap.tables["a"].foreign_keys == ()
    m_add_fk = pgdm.Migration(
        version="20261201_000011",
        title="attach_fk",
        ops=(pgdm.AddForeignKey(table="app.a", fk=fk_ab),),
    )
    after_snap = pgdm.replay_migrations_to_snapshot((m_def, m_add_fk), schema="app")
    assert [fk.name for fk in after_snap.tables["a"].foreign_keys] == ["fk_a_b"]


async def test_offline_incremental_plan_and_cli_render_v1_to_v2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()

    # App v1: only Region; generate v1 offline with --from-empty
    app_v1 = pgdm.MigrationApp(pgd.Registry(Region), schema="core", migrations_dir=mig_dir)
    plan_v1 = app_v1.plan_offline(title="v1_region", from_empty=True)
    assert plan_v1.before_snapshot_hash is None
    assert plan_v1.after_snapshot_hash is None
    (mig_dir / f"{plan_v1.slug}.py").write_text(
        pgdm.render_python_migration(plan_v1), encoding="utf-8"
    )

    # App v2: add Dormitory + Room; plan_offline() replays v1 and emits ONLY Dormitory + Room!
    app_v2 = pgdm.MigrationApp(
        pgd.Registry(Region, Dormitory, Room),
        schemas=("core", "ops"),
        schema="core",
        migrations_dir=mig_dir,
    )
    plan_v2 = app_v2.plan_offline(title="v2_dorm_room")
    created_tables = [op.table.name for op in plan_v2.ops if isinstance(op, pgdm.CreateTable)]
    assert created_tables == ["dormitory", "room"]
    assert "region" not in created_tables

    # CLI incremental render works automatically offline when --dir has committed migrations!
    app_mod = tmp_path / "offline_evol_app.py"
    app_mod.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Dormitory, Region, Room\n\n"
        'APP = pgdm.MigrationApp(pgd.Registry(Region, Dormitory, Room), schemas=("core", "ops"), '
        f'schema="core", migrations_dir={str(mig_dir)!r})\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    rc, out, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "add_dorm_and_room",
        "--dir",
        str(mig_dir),
        "--app",
        "offline_evol_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc == 0, err
    assert "Wrote " in out
    files = sorted(mig_dir.glob("*.py"))
    assert len(files) == 2
    v2_src = files[1].read_text(encoding="utf-8")
    ast.parse(v2_src)
    assert '"dormitory"' in v2_src
    assert '"room"' in v2_src

    # Explicit --offline overrides DATABASE_URL and produces an empty delta once caught up!
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1:1/never_connected")
    rc3, out3, err3 = await _invoke(
        capsys,
        "migration",
        "render",
        "--offline",
        "--title",
        "noop_check",
        "--app",
        "offline_evol_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc3 == 0, err3
    assert "ops=()," in out3

    # Clear error message when neither DSN nor committed migrations exist
    monkeypatch.delenv("DATABASE_URL", raising=False)
    empty_dir = tmp_path / "empty_migs"
    empty_dir.mkdir()
    rc_err, _, err_msg = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "should_hint",
        "--dir",
        str(empty_dir),
        "--app",
        "offline_evol_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_err == 1
    assert "--offline" in err_msg
    assert "--from-empty" in err_msg

    # Auto-offline without --dir uses app.migrations_path; --offline with empty --dir falls back
    rc_auto, out_auto, err_auto = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "auto_no_dir",
        "--app",
        "offline_evol_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_auto == 0, err_auto
    assert "ops=()," in out_auto

    rc_empty, out_empty, err_empty = await _invoke(
        capsys,
        "migration",
        "render",
        "--offline",
        "--title",
        "empty_dir_fallback",
        "--dir",
        str(empty_dir),
        "--app",
        "offline_evol_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_empty == 0, err_empty
    assert "Wrote " in out_empty
    assert '"region"' in next(empty_dir.glob("*.py")).read_text(encoding="utf-8")

    # Inline app.migrations auto-triggers offline render without --dir or DSN
    inline_mod = tmp_path / "inline_mig_app.py"
    inline_mod.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n\n"
        "_P = pgdm.MigrationApp(pgd.Registry(Region), schema='core').plan_offline("
        "title='inline_init', from_empty=True)\n"
        "_M = pgdm.Migration(version=_P.version, title=_P.title, ops=_P.ops)\n"
        "APP = pgdm.MigrationApp(pgd.Registry(Region), schema='core', migrations=(_M,))\n",
        encoding="utf-8",
    )
    rc_inline, out_inline, err_inline = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "inline_noop",
        "--app",
        "inline_mig_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_inline == 0, err_inline
    assert "ops=()," in out_inline

    # plan_offline enforces closed-world FK boundary (Room in ops references Dormitory in core)
    bad_scope_app = pgdm.MigrationApp(
        pgd.Registry(Room), schemas=("ops",), schema="ops", migrations_dir=mig_dir
    )
    with pytest.raises(pgdm.MigrationError, match="Closed-world FK boundary violation"):
        bad_scope_app.plan_offline(title="bad_fk_boundary", from_empty=True)


def test_historical_table_and_snapshot_tables_all_types_and_guards() -> None:
    rich_tbl = pgdm.TableSnapshot(
        name="audit_type",
        schema="vault",
        columns=(
            pgdm.ColumnSnapshot(
                name="audit_type_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="code", pg_type="character varying(16)"),
            pgdm.ColumnSnapshot(name="ext_ref", pg_type="text", nullable=True),
            pgdm.ColumnSnapshot(name="badge_code", pg_type="text", nullable=True),
            pgdm.ColumnSnapshot(name="ratio", pg_type="numeric(10,2)"),
            pgdm.ColumnSnapshot(name="tags", pg_type="text[]"),
            pgdm.ColumnSnapshot(name="payload", pg_type="jsonb", nullable=True),
            pgdm.ColumnSnapshot(name="payload_list", pg_type="jsonb[]", nullable=True),
            pgdm.ColumnSnapshot(name="raw_json", pg_type="json", nullable=True),
            pgdm.ColumnSnapshot(name="raw_json_list", pg_type="json[]", nullable=True),
            pgdm.ColumnSnapshot(name="span", pg_type="daterange", nullable=True),
            pgdm.ColumnSnapshot(name="vec", pg_type="vector(3)", nullable=True),
            pgdm.ColumnSnapshot(
                name="computed",
                pg_type="integer",
                generated_expr="1 + 1",
                generated_stored=True,
                server_managed=True,
            ),
            pgdm.ColumnSnapshot(name="created_at", pg_type="timestamptz", default_sql="now()"),
        ),
        primary_key_columns=("audit_type_id", "stale_pk_col"),
        unique_constraints=(
            pgdm.UniqueSnapshot(name="uq_audit_code", columns=("code",)),
            pgdm.UniqueSnapshot(name="uq_audit_code_dup", columns=("code",)),
            pgdm.UniqueSnapshot(
                name="uq_audit_ext_ref", columns=("ext_ref",), nulls_not_distinct=False
            ),
            pgdm.UniqueSnapshot(
                name="uq_audit_badge", columns=("badge_code",), nulls_not_distinct=True
            ),
            pgdm.UniqueSnapshot(name="uq_stale_col", columns=("stale_col",)),
        ),
        indexes=(
            pgdm.IndexSnapshot(name="ix_audit_code", columns=("code",)),
            pgdm.IndexSnapshot(name="ix_audit_code_hash", columns=("code",), using="hash"),
            pgdm.IndexSnapshot(name="ix_audit_code_uniq", columns=("code",), unique=True),
            pgdm.IndexSnapshot(
                name="ix_audit_ext_ref_uniq",
                columns=("ext_ref",),
                unique=True,
                where_sql="ext_ref IS NOT NULL",
                nulls_not_distinct=False,
            ),
            pgdm.IndexSnapshot(
                name="ix_audit_ext_ref_uniq_pending",
                columns=("ext_ref",),
                unique=True,
                where_sql="code <> ''",
                nulls_not_distinct=False,
            ),
            pgdm.IndexSnapshot(
                name="ix_audit_badge_uniq",
                columns=("badge_code",),
                unique=True,
                nulls_not_distinct=True,
            ),
            pgdm.IndexSnapshot(name="ix_audit_lower", columns=("expr_0",), exprs=("lower(code)",)),
        ),
    )
    snap = pgdm.SchemaSnapshot(schema="vault", schemas=("vault",), tables={"audit_type": rich_tbl})

    Hist = pgdm.historical_table(rich_tbl)
    assert Hist.__pg_table__ == "audit_type"
    assert Hist.__pg_schema__ == "vault"
    assert Hist.__pg_pk_order__ == ("audit_type_id", "stale_pk_col")
    assert Hist.__pg_read_only__ is False
    assert set(Hist.__pg_columns__) == {c.name for c in rich_tbl.columns}
    assert Hist.__pg_columns__["computed"].server_managed is True
    payload_dec = Hist.__pg_columns__["payload"].type_decorator
    assert isinstance(payload_dec, pgd.TypeDecorator)
    assert payload_dec.process_result_value('{"a": [1, true, null, {"b": "x"}]}') == {
        "a": [1, True, None, {"b": "x"}]
    }
    assert payload_dec.process_result_value({"already": 1}) == {"already": 1}
    assert Hist.__pg_columns__["payload_list"].type_decorator is None
    assert Hist.__pg_columns__["raw_json"].pg_type == "json"
    raw_json_dec = Hist.__pg_columns__["raw_json"].type_decorator
    assert isinstance(raw_json_dec, pgd.TypeDecorator)
    assert raw_json_dec.impl == "json"
    assert Hist.__pg_columns__["raw_json_list"].pg_type == "json[]"
    assert Hist.__pg_columns__["raw_json_list"].type_decorator is None
    ir_spec = Hist._to_ir_spec()
    hist_uqs = {u.columns: u.nulls_not_distinct for u in ir_spec.unique_constraints}
    assert hist_uqs == {
        ("code",): False,
        ("ext_ref",): False,
        ("badge_code",): True,
    }
    hist_ixs = {(ix.columns, ix.unique): ix.nulls_not_distinct for ix in ir_spec.indexes}
    assert hist_ixs == {
        (("code",), False): False,
        (("code",), True): False,
        (("ext_ref",), True): False,
        (("badge_code",), True): True,
    }

    # SnapshotTables caches handles, supports Mapping protocol and from_migrations()
    reg_tables = pgdm.SnapshotTables(snap)
    assert len(reg_tables) == 1
    assert list(reg_tables) == ["audit_type"]
    assert reg_tables.snapshot is snap
    assert reg_tables["audit_type"] is reg_tables.table("audit_type")
    assert reg_tables.table("vault.audit_type", schema="vault").__pg_table__ == "audit_type"
    code_col = reg_tables.col("audit_type", "code")
    assert code_col.name == "code"
    with pytest.raises(KeyError, match="not found on historical table"):
        reg_tables.col("audit_type", "missing_col")

    # Typed query compilation works on reconstructed historical Table with zero raw SQL!
    compiled_sql = pgd.compile(pgd.select(Hist).where(code_col == "A1")).sql
    assert "FROM vault.audit_type" in compiled_sql

    m_rbac = pgdm.Migration(
        version="20261202_000001",
        title="init_ws",
        ops=pgdm.diff_snapshots(
            pgdm.SchemaSnapshot(schema="workspace", tables={}),
            pgdm.snapshot_from_tables(
                Workspace, Member, Document, schema="workspace", roles=(APP_ROLE,)
            ),
        ),
    )
    from_migs = pgdm.SnapshotTables.from_migrations((m_rbac,), schema="workspace")
    assert set(from_migs) == {"workspace", "member", "document"}
    DocHist = from_migs["document"]
    assert DocHist.__pg_table__ == "document"
    assert DocHist.__pg_schema__ == "workspace"

    # Validation errors
    with pytest.raises(ValueError, match="did not match"):
        pgdm.historical_table(rich_tbl, "other")
    with pytest.raises(TypeError, match="TableSnapshot or SchemaSnapshot"):
        pgdm.historical_table("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="requires a table name"):
        pgdm.historical_table(snap)
    with pytest.raises(KeyError, match="not found"):
        pgdm.historical_table(snap, "missing")
    with pytest.raises(KeyError, match="not found"):
        pgdm.historical_table(snap, "other_schema.audit_type")

    # Multi-schema lookup disambiguates same bare table name across schemas
    t_pub = pgdm.TableSnapshot(
        name="event",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="event_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="pub_col", pg_type="text"),
        ),
        primary_key_columns=("event_id",),
    )
    t_aud = pgdm.TableSnapshot(
        name="event",
        schema="audit",
        columns=(
            pgdm.ColumnSnapshot(name="event_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="audit_col", pg_type="text"),
        ),
        primary_key_columns=("event_id",),
    )
    ms_snap = pgdm.SchemaSnapshot(
        schema="public",
        schemas=("audit", "public"),
        tables={"event": t_pub, "audit.event": t_aud},
    )
    ms_tables = pgdm.SnapshotTables(ms_snap)
    aud_cls = ms_tables.table("event", schema="audit")
    assert aud_cls.__pg_schema__ == "audit"
    assert "audit_col" in aud_cls.__pg_columns__
    assert "pub_col" not in aud_cls.__pg_columns__
    assert ms_tables.table("audit.event").__pg_schema__ == "audit"
    pub_cls = ms_tables.table("event", schema="public")
    assert pub_cls.__pg_schema__ == "public"
    assert "pub_col" in pub_cls.__pg_columns__
    with pytest.raises(KeyError, match="not found"):
        ms_tables.table("event", schema="other")
    with pytest.raises(KeyError, match="does not match explicit schema"):
        ms_tables.table("audit.event", schema="public")
    with pytest.raises(ValueError, match="has no columns"):
        pgdm.historical_table(pgdm.TableSnapshot(name="empty", columns=()))
    with pytest.raises(TypeError, match="expected a SchemaSnapshot"):
        pgdm.SnapshotTables("bad")  # ty: ignore[invalid-argument-type]
