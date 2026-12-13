"""Pure unit tests for MigrationOp JSON serde, tamper-sealed manifests, and `.reverse()`."""

import json
from dataclasses import replace
from pathlib import Path
from typing import get_args

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate._catalog import ViewDependencySnapshot
from pgdorm.migrate._exec import (
    MigrationMode,
    MigrationRecord,
    MigrationStatus,
    _decode_ledger_op,
    _expected_rollback_hash,
    _group_steps,
)
from pgdorm.migrate._plan import (
    BackfillEnumFk,
    IdentitySeqOptions,
    SetComment,
    SetTablePersistence,
    compute_checksum,
    op_to_dict,
)


async def _fwd_py(_tx: pg.Transaction) -> None:
    return None


async def _rev_py(_tx: pg.Transaction) -> None:
    return None


def _sample_table(
    name: str = "guest",
    *,
    schema: str | None = None,
    unlogged: bool = False,
    comment: str | None = None,
    rls_enabled: bool = False,
    rls_forced: bool = False,
    policies: tuple[pgm.PolicySnapshot, ...] = (),
    type_seeds: tuple[tuple[str, str], ...] = (),
) -> pgm.TableSnapshot:
    return pgm.TableSnapshot(
        name=name,
        schema=schema,
        columns=(
            pgm.ColumnSnapshot(
                name=f"{name}_id",
                pg_type="bigint",
                nullable=False,
                not_null_constraint=f"{name}_{name}_id_not_null",
                primary_key=True,
                identity=True,
            ),
            pgm.ColumnSnapshot(
                name="code",
                pg_type="text",
                nullable=False,
                not_null_constraint=f"{name}_code_not_null",
                default_sql="'abc'",
                comment="guest code",
            ),
            pgm.ColumnSnapshot(
                name="note",
                pg_type="text",
                nullable=True,
            ),
            pgm.ColumnSnapshot(
                name="code_upper",
                pg_type="text",
                nullable=True,
                generated_expr="upper(code)",
                generated_stored=False,
            ),
            pgm.ColumnSnapshot(
                name="stay_span",
                pg_type="daterange",
                nullable=False,
            ),
        ),
        primary_key_columns=(f"{name}_id",),
        primary_key_name=f"{name}_pkey",
        foreign_keys=(
            pgm.FkSnapshot(
                name=f"{name}_ref_fk",
                columns=("code",),
                ref_schema="public",
                ref_table="other",
                ref_columns=("code",),
                enforced=True,
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name=f"{name}_code_key", columns=("code",)),),
        checks=(pgm.CheckSnapshot(name=f"chk_{name}_code", expr_sql="length(code) > 0"),),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name=f"tp_{name}_span",
                columns=(f"{name}_id",),
                range_column="stay_span",
                is_primary_key=False,
            ),
        ),
        indexes=(
            pgm.IndexSnapshot(name=f"ix_{name}_code", columns=("code",)),
            pgm.IndexSnapshot(name=f"ix_{name}_note", columns=("note",)),
        ),
        unlogged=unlogged,
        comment=comment,
        rls_enabled=rls_enabled,
        rls_forced=rls_forced,
        policies=policies,
        type_seeds=type_seeds,
    )


def _all_structural_op_samples() -> list[pgm.MigrationOp]:
    tbl = _sample_table()
    col = pgm.ColumnSnapshot(name="extra", pg_type="text", nullable=True)
    fk = tbl.foreign_keys[0]
    uq = tbl.unique_constraints[0]
    chk = tbl.checks[0]
    tc = tbl.temporal_constraints[0]
    idx = tbl.indexes[0]
    return [
        pgm.CreateExtension(name="pg_trgm"),
        pgm.CreateExtension(name="btree_gist", schema="extensions"),
        pgm.CreateSchema(schema="ops", if_not_exists=True),
        pgm.CreateSchema(schema="ops", if_not_exists=False),
        pgm.DropSchema(schema="ops", if_exists=True, cascade=False),
        pgm.DropSchema(schema="ops", if_exists=False, cascade=True),
        pgm.CreateTable(table=tbl, defer_fks=("guest_ref_fk",)),
        pgm.DropTable(table="guest", schema="core", cascade=True),
        pgm.DropTable(table="guest"),
        pgm.RenameTable(old_name="guest", new_name="resident", schema="core"),
        pgm.RenameConstraint(table="guest", old_name="a", new_name="b"),
        pgm.RenameIndex(table="guest", old_name="ix_a", new_name="ix_b"),
        pgm.RenameColumn(table="guest", old_name="code", new_name="slug", schema="core"),
        pgm.AddColumn(table="guest", column=col),
        pgm.DropColumn(table="guest", column="note"),
        pgm.AlterColumnType(
            table="guest", column="code", old_type="text", new_type="character varying(64)"
        ),
        pgm.AlterColumnType(
            table="guest", column="code", new_type="integer", using_sql="code::integer"
        ),
        pgm.AlterColumnExpression(
            table="guest",
            column="code_upper",
            old_expr="upper(code)",
            new_expr="lower(code)",
            stored=True,
        ),
        pgm.AddColumnIdentity(
            table="guest",
            column="guest_id",
            seq_options=IdentitySeqOptions(
                start_with=10, increment_by=2, min_value=1, max_value=1000, cache=5, cycle=True
            ),
        ),
        pgm.AddColumnIdentity(table="guest", column="guest_id"),
        pgm.DropColumnIdentity(table="guest", column="guest_id"),
        pgm.SetColumnDefault(table="guest", column="code", default_sql="'xyz'"),
        pgm.DropColumnDefault(table="guest", column="code"),
        pgm.SetNotNull(table="guest", column="note", constraint_name="guest_note_nn"),
        pgm.SetNotNull(table="guest", column="note"),
        pgm.DropNotNull(table="guest", column="code"),
        pgm.RestartIdentity(table="guest", column="guest_id", start_with=42),
        pgm.AddForeignKey(table="guest", fk=fk, schema="core"),
        pgm.AddCheck(table="guest", check=chk),
        pgm.AddUnique(table="guest", unique=uq, transactional_only=True),
        pgm.AddPrimaryKey(table="guest", name="guest_pkey", columns=("guest_id",)),
        pgm.AddTemporalConstraint(table="guest", temporal=tc),
        pgm.DropConstraint(
            table="guest",
            name="guest_ref_fk",
            constraint_kind=pgm.enums.ConstraintKind.FK,
            schema="core",
        ),
        pgm.ValidateConstraint(table="guest", name="chk_guest_code"),
        pgm.AlterConstraintEnforced(table="guest", name="chk_guest_code", enforced=False),
        pgm.AlterConstraintEnforced(table="guest", name="chk_guest_code", enforced=True),
        pgm.CreateIndex(table="guest", index=idx, partitioned=True),
        pgm.DropIndex(table="guest", name="ix_guest_code", partitioned=True),
        pgm.SyncTypeTable(
            table="room_type",
            schema="core",
            pk_column="room_type_id",
            pk_pg_type="integer",
            seeds=(("1", "single"), ("2", "suite")),
            prune=True,
        ),
        BackfillEnumFk(
            table="guest",
            fk_col="status_id",
            old_col="status",
            type_table="status_type",
            type_pk="status_type_id",
            schema="core",
            type_schema="core",
        ),
        pgm.AnalyzeTable(table="guest"),
        pgm.RepackTable(
            table="guest", concurrently=False, using_index="ix_guest_code", analyze=False
        ),
        pgm.EnableRls(table="guest", force=True),
        pgm.EnableRls(table="guest", force=False),
        pgm.DisableRls(table="guest", disable=True, no_force=True),
        pgm.DisableRls(table="guest", disable=False, no_force=True),
        pgm.CreatePolicy(
            table="guest", name="p_tenant", using_sql="true", with_check_sql="code <> ''"
        ),
        pgm.DropPolicy(table="guest", name="p_tenant", if_exists=False),
        pgm.GrantSchema(schema="core", role="app_ro", scope=pgm.enums.GrantScope.ALL_TABLES),
        pgm.RevokeSchema(schema="core", role="app_ro", scope=pgm.enums.GrantScope.ALL_SEQUENCES),
        pgm.DropSequence(
            name="guest_seq", seq_schema="core", table="guest", column="guest_id", if_exists=False
        ),
        SetTablePersistence(table="guest", unlogged=True),
        SetTablePersistence(table="guest", unlogged=False),
        SetComment(kind="schema", comment="schema note"),
        SetComment(kind="table", table="guest", comment=None),
        SetComment(kind="column", table="guest", column="code", comment="col note"),
        pgm.CreateOrReplaceView(schema="core", name="v_guest", definition="SELECT 1"),
        pgm.DropView(schema="core", name="v_guest", if_exists=False, cascade=True),
        pgm.CreateMaterializedView(
            schema="core",
            name="mv_guest",
            definition="SELECT 1",
            with_data=False,
            if_not_exists=True,
        ),
        pgm.DropMaterializedView(schema="core", name="mv_guest", if_exists=False, cascade=True),
        pgm.CreateOrReplaceFunction(
            schema="core",
            name="fn_a",
            identity_args="integer",
            definition=(
                "CREATE OR REPLACE FUNCTION core.fn_a(integer) RETURNS integer "
                "LANGUAGE sql AS 'SELECT $1'"
            ),
        ),
        pgm.DropFunction(
            schema="core", name="fn_a", identity_args="integer", if_exists=False, cascade=True
        ),
        pgm.CreateOrReplaceTrigger(
            schema="core",
            table="guest",
            name="trg_a",
            definition=(
                "CREATE TRIGGER trg_a BEFORE INSERT ON core.guest "
                "FOR EACH ROW EXECUTE FUNCTION core.fn_a()"
            ),
        ),
        pgm.DropTrigger(schema="core", table="guest", name="trg_a", if_exists=False, cascade=True),
    ]


def test_all_52_migration_ops_serde_roundtrip_and_checksum_invariance() -> None:
    all_op_classes = get_args(pgm.MigrationOp.__value__)
    assert len(all_op_classes) == 52
    kinds = [cls.op_kind for cls in all_op_classes]
    assert len(set(kinds)) == 52

    samples = _all_structural_op_samples()
    covered = {type(op) for op in samples}
    expected_structural = set(all_op_classes) - {pgm.RunPython}
    assert covered == expected_structural

    ver = "20261210_abcdef"
    for op in samples:
        encoded = op_to_dict(op)
        decoded = pgm.op_from_dict(encoded)
        assert decoded == op, f"Round-trip mismatch for {type(op).__name__}"
        assert compute_checksum(ver, (op,)) == compute_checksum(ver, (decoded,))

    # RunPython checksum stability when reverse_fn is None vs populated
    rp_plain = pgm.RunPython(name="backfill", fn=_fwd_py)
    rp_rev = pgm.RunPython(name="backfill", fn=_fwd_py, reverse_fn=_rev_py)
    d_plain = op_to_dict(rp_plain)
    d_rev = op_to_dict(rp_rev)
    assert "reverse_fn" not in d_plain
    assert "reverse_fn" in d_rev
    with pytest.raises(pgm.MigrationError, match="run_python"):
        pgm.op_from_dict(d_plain)


def test_serde_strict_validation_errors() -> None:
    with pytest.raises(pgm.MigrationError, match="Expected JSON object"):
        pgm.op_from_dict("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgm.MigrationError, match="Unknown migration op kind"):
        pgm.op_from_dict({"op": "not_a_real_op"})
    with pytest.raises(pgm.MigrationError, match="Invalid comment target kind"):
        pgm.op_from_dict({"op": "set_comment", "kind": "database"})

    # Exercise every strict serde type validator via public op_from_dict(...)
    with pytest.raises(pgm.MigrationError, match="Expected string"):
        pgm.op_from_dict({"op": "analyze_table", "table": 1})
    with pytest.raises(pgm.MigrationError, match="Expected string or null"):
        pgm.op_from_dict({"op": "drop_table", "table": "guest", "schema": 1})
    assert pgm.op_from_dict({"op": "create_extension", "name": "pg_trgm"}) == pgm.CreateExtension(
        name="pg_trgm"
    )
    with pytest.raises(pgm.MigrationError, match="Missing required boolean"):
        pgm.op_from_dict({"op": "alter_constraint_enforced", "table": "guest", "name": "ck"})
    with pytest.raises(pgm.MigrationError, match="Expected boolean"):
        pgm.op_from_dict(
            {"op": "alter_constraint_enforced", "table": "guest", "name": "ck", "enforced": "yes"}
        )
    assert pgm.op_from_dict(
        {"op": "add_column_identity", "table": "guest", "column": "id", "seq_options": {}}
    ) == pgm.AddColumnIdentity(table="guest", column="id", seq_options=IdentitySeqOptions())
    with pytest.raises(pgm.MigrationError, match="Expected boolean or null"):
        pgm.op_from_dict(
            {
                "op": "add_column_identity",
                "table": "guest",
                "column": "id",
                "seq_options": {"cycle": 1},
            }
        )
    with pytest.raises(pgm.MigrationError, match="Expected integer"):
        pgm.op_from_dict(
            {"op": "restart_identity", "table": "guest", "column": "id", "start_with": True}
        )
    assert pgm.op_from_dict(
        {
            "op": "add_column_identity",
            "table": "guest",
            "column": "id",
            "seq_options": {"cache": 7},
        }
    ) == pgm.AddColumnIdentity(table="guest", column="id", seq_options=IdentitySeqOptions(cache=7))
    with pytest.raises(pgm.MigrationError, match="Expected object"):
        pgm.op_from_dict({"op": "add_column", "table": "guest", "column": []})
    with pytest.raises(pgm.MigrationError, match="Missing required list"):
        pgm.op_from_dict({"op": "add_primary_key", "table": "guest", "name": "pk"})
    assert pgm.op_from_dict(
        {"op": "create_table", "table": _sample_table("guest").to_dict()}
    ) == pgm.CreateTable(table=_sample_table("guest"))
    with pytest.raises(pgm.MigrationError, match="Expected list of strings"):
        pgm.op_from_dict(
            {"op": "add_primary_key", "table": "guest", "name": "pk", "columns": "abc"}
        )
    with pytest.raises(pgm.MigrationError, match="Expected string item"):
        pgm.op_from_dict({"op": "add_primary_key", "table": "guest", "name": "pk", "columns": [1]})
    with pytest.raises(pgm.MigrationError, match="Expected list of \\[k, v\\] pairs"):
        pgm.op_from_dict(
            {
                "op": "sync_type_table",
                "table": "t",
                "pk_column": "t_id",
                "pk_pg_type": "integer",
                "seeds": "bad",
            }
        )
    with pytest.raises(pgm.MigrationError, match="Expected 2-string pair"):
        pgm.op_from_dict(
            {
                "op": "sync_type_table",
                "table": "t",
                "pk_column": "t_id",
                "pk_pg_type": "integer",
                "seeds": [["only_one"]],
            }
        )
    assert pgm.op_from_dict({"op": "drop_constraint", "table": "guest", "name": "c"}) == (
        pgm.DropConstraint(
            table="guest", name="c", constraint_kind=pgm.enums.ConstraintKind.UNKNOWN
        )
    )
    with pytest.raises(pgm.MigrationError, match="Invalid ConstraintKind"):
        pgm.op_from_dict(
            {"op": "drop_constraint", "table": "guest", "name": "c", "constraint_kind": "bogus"}
        )

    # Default _BaseOp.reverse raises IrreversibleMigrationError
    base_reverse = pgm.AnalyzeTable.__mro__[2].__dict__["reverse"]
    with pytest.raises(pgm.IrreversibleMigrationError, match="is irreversible"):
        base_reverse(
            pgm.AnalyzeTable(table="guest"), pgm.SchemaSnapshot(schema="public", tables={})
        )


def test_migration_json_manifest_tamper_sealing_and_chain_verification() -> None:
    empty = pgm.SchemaSnapshot(schema="public", tables=frozendict())
    tbl = _sample_table("guest")
    op1 = pgm.CreateTable(table=tbl)
    s1 = pgm.apply_ops(empty, (op1,))
    op2 = pgm.AddColumn(
        table="guest", column=pgm.ColumnSnapshot(name="nickname", pg_type="text", nullable=True)
    )
    s2 = pgm.apply_ops(s1, (op2,))

    p1 = pgm.compile_plan(
        (op1,),
        schema="public",
        version="20261210_aaaaaa",
        title="init_guest",
        current_snapshot=empty,
        target_snapshot=s1,
    )
    p2 = pgm.compile_plan(
        (op2,),
        schema="public",
        version="20261210_bbbbbb",
        title="add_nickname",
        current_snapshot=s1,
        target_snapshot=s2,
    )
    raw1 = pgm.render_migration_json(p1)
    raw2 = pgm.render_migration_json(p2)
    m1 = pgm.Migration.from_json(raw1)
    m2 = pgm.Migration.from_json(raw2)
    assert m1.checksum == p1.checksum
    assert m1.before_snapshot_hash == empty.canonical_hash()
    assert m1.after_snapshot_hash == s1.canonical_hash()
    pgm.verify_migration_chain((m1, m2), initial_snapshot=empty)

    # Tampering ops or version fails checksum verification
    tampered_ops = raw2.replace('"nickname"', '"nicknam2"')
    with pytest.raises(pgm.ChecksumMismatchError, match="failed checksum verification"):
        pgm.Migration.from_json(tampered_ops)
    tampered_ver = raw2.replace("20261210_bbbbbb", "20261210_bbbbbc")
    with pytest.raises(pgm.ChecksumMismatchError, match="failed checksum verification"):
        pgm.Migration.from_json(tampered_ver)
    # Bypassing checksum verification succeeds when requested explicitly
    assert pgm.Migration.from_json(tampered_ops, verify_checksum=False).version == m2.version

    # Malformed manifest payloads
    with pytest.raises(pgm.MigrationError, match="Cannot serialize Migration containing RunPython"):
        pgm.Migration(
            version="20261210_cccccc", title="py_only", ops=(pgm.RunPython(name="p", fn=_fwd_py),)
        ).to_dict()
    with pytest.raises(pgm.MigrationError, match="Invalid migration JSON"):
        pgm.Migration.from_json("{broken")
    with pytest.raises(pgm.MigrationError, match="Expected JSON object"):
        pgm.Migration.from_json("[]")
    with pytest.raises(pgm.MigrationError, match="Expected JSON object"):
        pgm.Migration.from_dict("bad")  # ty: ignore[invalid-argument-type]

    bad_ver = dict(json.loads(raw1), schema_version=99)
    with pytest.raises(pgm.MigrationError, match="Unsupported migration manifest schema_version"):
        pgm.Migration.from_dict(bad_ver)
    bad_ops_list = dict(json.loads(raw1), ops="not-a-list")
    with pytest.raises(pgm.MigrationError, match="Expected list for 'ops'"):
        pgm.Migration.from_dict(bad_ops_list)
    bad_op_item = dict(json.loads(raw1), ops=[123])
    with pytest.raises(pgm.MigrationError, match="Expected JSON object for MigrationOp"):
        pgm.Migration.from_dict(bad_op_item)
    missing_sum = {k: v for k, v in json.loads(raw1).items() if k != "checksum"}
    with pytest.raises(pgm.ChecksumMismatchError, match="missing a valid string 'checksum'"):
        pgm.Migration.from_dict(missing_sum)
    malformed_sum = dict(json.loads(raw1), checksum="not-a-uuid")
    with pytest.raises(pgm.ChecksumMismatchError, match="malformed checksum"):
        pgm.Migration.from_dict(malformed_sum)

    # Chain verification errors: broken adjacent hashes, replay before/after mismatches
    broken_m2 = replace(m2, before_snapshot_hash="0" * 64)
    with pytest.raises(pgm.HistoryDivergenceError, match="snapshot chain broken"):
        pgm.verify_migration_chain((m1, broken_m2))
    bad_before_m1 = replace(m1, before_snapshot_hash="f" * 64)
    with pytest.raises(pgm.HistoryDivergenceError, match="before_snapshot_hash mismatch"):
        pgm.verify_migration_chain((bad_before_m1,), initial_snapshot=empty)
    bad_after_m1 = replace(m1, after_snapshot_hash="e" * 64)
    with pytest.raises(pgm.HistoryDivergenceError, match="after_snapshot_hash mismatch"):
        pgm.verify_migration_chain((bad_after_m1,), initial_snapshot=empty)


def test_discover_migrations_json_py_bom_and_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m1 = pgm.Migration(version="20261210_000001", title="first_json", ops=())
    m2 = pgm.Migration(version="20261210_000002", title="second_py", ops=())
    dir_migs = tmp_path / "dir_migs"
    dir_migs.mkdir()
    # Write JSON with UTF-8 BOM to verify utf-8-sig resilience + ignored private files
    (dir_migs / f"{m1.slug}.json").write_bytes(b"\xef\xbb\xbf" + m1.to_json().encode("utf-8"))
    (dir_migs / "_ignored.json").write_text("{not valid json", encoding="utf-8")
    (dir_migs / "_helper.py").write_text("X = 1\n", encoding="utf-8")
    (dir_migs / f"{m2.slug}.py").write_text(
        "import pgdorm.migrate as pgm\n"
        'M = pgm.Migration(version="20261210_000002", title="second_py", ops=())\n',
        encoding="utf-8",
    )

    loaded_path = pgm.discover_migrations(dir_migs)
    assert [m.version for m in loaded_path] == [m1.version, m2.version]
    loaded_str = pgm.discover_migrations(str(dir_migs), verify_chain=False)
    assert [m.version for m in loaded_str] == [m1.version, m2.version]

    with pytest.raises(ValueError, match="does not exist"):
        pgm.discover_migrations(tmp_path / "no_such_dir")

    # Package containing BOTH .py and .json manifests
    pkg_dir = tmp_path / "mixed_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / f"{m1.slug}.json").write_text(m1.to_json(), encoding="utf-8")
    (pkg_dir / "m2.py").write_text(
        "import pgdorm.migrate as pgm\n"
        'M = pgm.Migration(version="20261210_000002", title="second_py", ops=())\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    loaded_pkg = pgm.discover_migrations("mixed_pkg")
    assert [m.version for m in loaded_pkg] == [m1.version, m2.version]

    # Duplicate version across .json and .py fails via HistoryDivergenceError
    (pkg_dir / "dup.py").write_text(
        "import pgdorm.migrate as pgm\n"
        'M = pgm.Migration(version="20261210_000001", title="dup_py", ops=())\n',
        encoding="utf-8",
    )
    with pytest.raises(pgm.HistoryDivergenceError, match="Duplicate migration version"):
        pgm.discover_migrations("mixed_pkg")


def test_reverse_table_and_schema_ops() -> None:
    tbl = _sample_table(
        "guest",
        unlogged=True,
        comment="guest table",
        rls_enabled=True,
        rls_forced=True,
        type_seeds=(("1", "a"),),
    )
    snap = pgm.SchemaSnapshot(schema="public", schemas=("public", "ops"), tables={"guest": tbl})

    # CreateSchema: new -> DropSchema, existing / public / before.schema -> ()
    assert pgm.CreateSchema(schema="new_sch").reverse(snap) == (
        pgm.DropSchema(schema="new_sch", if_exists=True, cascade=False),
    )
    assert pgm.CreateSchema(schema="public").reverse(snap) == ()
    assert pgm.CreateSchema(schema="ops").reverse(snap) == ()
    s_applied = pgm.CreateSchema(schema="new_sch").apply(snap)
    assert "new_sch" in s_applied.schemas
    assert pgm.CreateSchema(schema="new_sch").apply(s_applied) == s_applied

    # DropSchema: non-cascade or empty cascade -> CreateSchema; non-empty cascade -> irreversible
    assert pgm.DropSchema(schema="ops", cascade=False).reverse(snap) == (
        pgm.CreateSchema(schema="ops", if_not_exists=True),
    )
    assert pgm.DropSchema(schema="ops", cascade=True).reverse(snap) == (
        pgm.CreateSchema(schema="ops", if_not_exists=True),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="drop_schema"):
        pgm.DropSchema(schema="public", cascade=True).reverse(snap)
    s_dropped = pgm.DropSchema(schema="ops").apply(s_applied)
    assert "ops" not in s_dropped.schemas

    # CreateTable -> DropTable
    assert pgm.CreateTable(table=tbl).reverse(snap) == (
        pgm.DropTable(table="guest", schema=None, cascade=False),
    )

    # DropTable restores CreateTable + unlogged + comments + type_seeds + RLS
    rev_drop = pgm.DropTable(table="guest").reverse(snap)
    assert [op.op_kind for op in rev_drop] == [
        "create_table",
        "set_table_persistence",
        "set_comment",
        "set_comment",
        "sync_type_table",
        "enable_rls",
    ]
    with pytest.raises(pgm.IrreversibleMigrationError, match="missing from before snapshot"):
        pgm.DropTable(table="missing").reverse(snap)
    snap_with_legacy_pol = pgm.SchemaSnapshot(
        schema="public", tables={"guest": replace(tbl, policies=(pgm.PolicySnapshot(name="p1"),))}
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="RLS policy"):
        pgm.DropTable(table="guest").reverse(snap_with_legacy_pol)
    full_pol = pgm.PolicySnapshot(
        name="p_tenant",
        permissive=False,
        cmd="SELECT",
        roles=("app_reader",),
        using_sql="true",
    )
    snap_with_full_pol = pgm.SchemaSnapshot(
        schema="public", tables={"guest": replace(tbl, policies=(full_pol,))}
    )
    rev_full = pgm.DropTable(table="guest").reverse(snap_with_full_pol)
    assert rev_full[-1] == pgm.CreatePolicy(
        table="guest",
        name="p_tenant",
        using_sql="true",
        with_check_sql=None,
        cmd="SELECT",
        permissive=False,
        roles=("app_reader",),
    )
    # DropTable CASCADE blocked when incoming FK or view dependency exists
    child = pgm.TableSnapshot(
        name="stay",
        columns=(pgm.ColumnSnapshot(name="stay_id", pg_type="bigint", primary_key=True),),
        foreign_keys=(
            pgm.FkSnapshot(
                name="stay_guest_fk",
                columns=("guest_id",),
                ref_table="guest",
                ref_columns=("guest_id",),
            ),
        ),
    )
    snap_fk = pgm.SchemaSnapshot(schema="public", tables={"guest": tbl, "stay": child})
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropTable(table="guest", cascade=True).reverse(snap_fk)
    assert pgm.DropTable(table="stay", cascade=True).reverse(snap_fk) == (
        pgm.CreateTable(table=child),
    )
    snap_viewdep = replace(
        snap,
        view_dependencies=(
            ViewDependencySnapshot(
                view_schema="public",
                view_name="v_g",
                is_materialized=False,
                table_name="guest",
                column_name="code",
            ),
        ),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropTable(table="guest", cascade=True).reverse(snap_viewdep)

    # Renames swap old/new
    assert pgm.RenameTable(old_name="a", new_name="b").reverse(snap) == (
        pgm.RenameTable(old_name="b", new_name="a"),
    )
    assert pgm.RenameConstraint(table="guest", old_name="c1", new_name="c2").reverse(snap) == (
        pgm.RenameConstraint(table="guest", old_name="c2", new_name="c1"),
    )
    assert pgm.RenameIndex(table="guest", old_name="i1", new_name="i2").reverse(snap) == (
        pgm.RenameIndex(table="guest", old_name="i2", new_name="i1"),
    )
    assert pgm.RenameColumn(table="guest", old_name="x", new_name="y").reverse(snap) == (
        pgm.RenameColumn(table="guest", old_name="y", new_name="x"),
    )


def test_reverse_column_and_constraint_and_index_ops() -> None:
    tbl = _sample_table("guest")
    snap = pgm.SchemaSnapshot(schema="public", tables={"guest": tbl})

    # AddColumn / DropColumn (restores col + matching index + col comment)
    new_col = pgm.ColumnSnapshot(name="bio", pg_type="text", nullable=True)
    assert pgm.AddColumn(table="guest", column=new_col).reverse(snap) == (
        pgm.DropColumn(table="guest", column="bio"),
    )
    rev_dc = pgm.DropColumn(table="guest", column="code").reverse(snap)
    assert [op.op_kind for op in rev_dc] == ["add_column", "create_index", "set_comment"]
    rev_dc_note = pgm.DropColumn(table="guest", column="note").reverse(snap)
    assert [op.op_kind for op in rev_dc_note] == ["add_column", "create_index"]
    with pytest.raises(pgm.IrreversibleMigrationError, match=r"column guest\.missing"):
        pgm.DropColumn(table="guest", column="missing").reverse(snap)

    # AlterColumnType
    assert pgm.AlterColumnType(
        table="guest", column="code", old_type="text", new_type="character varying(50)"
    ).reverse(snap) == (
        pgm.AlterColumnType(
            table="guest", column="code", old_type="character varying(50)", new_type="text"
        ),
    )
    assert pgm.AlterColumnType(table="guest", column="code", new_type="integer").reverse(snap) == (
        pgm.AlterColumnType(table="guest", column="code", old_type="integer", new_type="text"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="USING"):
        pgm.AlterColumnType(
            table="guest", column="code", new_type="integer", using_sql="code::integer"
        ).reverse(snap)

    # AlterColumnExpression
    assert pgm.AlterColumnExpression(
        table="guest", column="code_upper", new_expr="lower(code)"
    ).reverse(snap) == (
        pgm.AlterColumnExpression(
            table="guest",
            column="code_upper",
            old_expr="lower(code)",
            new_expr="upper(code)",
            stored=False,
        ),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="prior generated expression"):
        pgm.AlterColumnExpression(table="guest", column="note", new_expr="upper(code)").reverse(
            snap
        )

    # Identity / Default / NotNull / RestartIdentity
    assert pgm.AddColumnIdentity(table="guest", column="note").reverse(snap) == (
        pgm.DropColumnIdentity(table="guest", column="note"),
    )
    assert pgm.DropColumnIdentity(table="guest", column="guest_id").reverse(snap) == (
        pgm.AddColumnIdentity(table="guest", column="guest_id"),
    )
    assert pgm.DropColumnIdentity(table="guest", column="note").reverse(snap) == ()

    assert pgm.SetColumnDefault(table="guest", column="note", default_sql="'x'").reverse(snap) == (
        pgm.DropColumnDefault(table="guest", column="note"),
    )
    assert (
        pgm.SetColumnDefault(table="guest", column="code", default_sql="'abc'").reverse(snap) == ()
    )
    assert pgm.SetColumnDefault(table="guest", column="code", default_sql="'new'").reverse(
        snap
    ) == (pgm.SetColumnDefault(table="guest", column="code", default_sql="'abc'"),)
    assert pgm.DropColumnDefault(table="guest", column="note").reverse(snap) == ()
    assert pgm.DropColumnDefault(table="guest", column="code").reverse(snap) == (
        pgm.SetColumnDefault(table="guest", column="code", default_sql="'abc'"),
    )

    assert pgm.SetNotNull(table="guest", column="code").reverse(snap) == ()
    assert pgm.SetNotNull(table="guest", column="note").reverse(snap) == (
        pgm.DropNotNull(table="guest", column="note"),
    )
    assert pgm.DropNotNull(table="guest", column="note").reverse(snap) == ()
    assert pgm.DropNotNull(table="guest", column="code").reverse(snap) == (
        pgm.SetNotNull(table="guest", column="code", constraint_name="guest_code_not_null"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="restart_identity"):
        pgm.RestartIdentity(table="guest", column="guest_id", start_with=10).reverse(snap)

    # Constraints & Indexes
    assert pgm.AddForeignKey(table="guest", fk=tbl.foreign_keys[0]).reverse(snap) == (
        pgm.DropConstraint(
            table="guest", name="guest_ref_fk", constraint_kind=pgm.enums.ConstraintKind.FK
        ),
    )
    assert pgm.AddCheck(table="guest", check=tbl.checks[0]).reverse(snap) == (
        pgm.DropConstraint(
            table="guest", name="chk_guest_code", constraint_kind=pgm.enums.ConstraintKind.CHECK
        ),
    )
    assert pgm.AddUnique(table="guest", unique=tbl.unique_constraints[0]).reverse(snap) == (
        pgm.DropConstraint(
            table="guest", name="guest_code_key", constraint_kind=pgm.enums.ConstraintKind.UNIQUE
        ),
    )
    # AddPrimaryKey on nullable col adds DropNotNull; non-null or missing table drops PK only
    assert pgm.AddPrimaryKey(table="guest", name="pk_note", columns=("note",)).reverse(snap) == (
        pgm.DropConstraint(
            table="guest", name="pk_note", constraint_kind=pgm.enums.ConstraintKind.PK
        ),
        pgm.DropNotNull(table="guest", column="note"),
    )
    assert pgm.AddPrimaryKey(table="guest", name="pk_id", columns=("guest_id",)).reverse(snap) == (
        pgm.DropConstraint(
            table="guest", name="pk_id", constraint_kind=pgm.enums.ConstraintKind.PK
        ),
    )
    assert pgm.AddPrimaryKey(table="missing", name="pk_m", columns=("id",)).reverse(snap) == (
        pgm.DropConstraint(
            table="missing", name="pk_m", constraint_kind=pgm.enums.ConstraintKind.PK
        ),
    )
    assert pgm.AddTemporalConstraint(table="guest", temporal=tbl.temporal_constraints[0]).reverse(
        snap
    ) == (
        pgm.DropConstraint(
            table="guest", name="tp_guest_span", constraint_kind=pgm.enums.ConstraintKind.TEMPORAL
        ),
    )
    # DropConstraint restores all 6 constraint kinds and rejects missing
    assert isinstance(
        pgm.DropConstraint(table="guest", name="guest_ref_fk").reverse(snap)[0], pgm.AddForeignKey
    )
    assert isinstance(
        pgm.DropConstraint(table="guest", name="guest_code_key").reverse(snap)[0], pgm.AddUnique
    )
    assert isinstance(
        pgm.DropConstraint(table="guest", name="chk_guest_code").reverse(snap)[0], pgm.AddCheck
    )
    assert isinstance(
        pgm.DropConstraint(table="guest", name="tp_guest_span").reverse(snap)[0],
        pgm.AddTemporalConstraint,
    )
    assert isinstance(
        pgm.DropConstraint(table="guest", name="guest_pkey").reverse(snap)[0], pgm.AddPrimaryKey
    )
    assert isinstance(
        pgm.DropConstraint(table="guest", name="guest_code_not_null").reverse(snap)[0],
        pgm.SetNotNull,
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="not found"):
        pgm.DropConstraint(table="guest", name="missing_con").reverse(snap)

    assert pgm.ValidateConstraint(table="guest", name="chk_guest_code").reverse(snap) == ()
    assert (
        pgm.AlterConstraintEnforced(table="guest", name="chk_guest_code", enforced=True).reverse(
            snap
        )
        == ()
    )
    assert pgm.AlterConstraintEnforced(
        table="guest", name="chk_guest_code", enforced=False
    ).reverse(snap) == (
        pgm.AlterConstraintEnforced(table="guest", name="chk_guest_code", enforced=True),
    )

    assert pgm.CreateIndex(table="guest", index=tbl.indexes[0]).reverse(snap) == (
        pgm.DropIndex(table="guest", name="ix_guest_code", partitioned=False),
    )
    assert pgm.DropIndex(table="guest", name="ix_guest_code").reverse(snap) == (
        pgm.CreateIndex(table="guest", index=tbl.indexes[0], partitioned=False),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="missing_idx"):
        pgm.DropIndex(table="guest", name="missing_idx").reverse(snap)


def test_reverse_misc_and_programmable_ops() -> None:
    tbl = _sample_table("guest", type_seeds=(("1", "a"),), rls_enabled=False, rls_forced=False)
    empty = pgm.SchemaSnapshot(schema="public", tables=frozendict())
    snap = pgm.SchemaSnapshot(
        schema="public",
        schema_comment="old schema",
        tables={"guest": tbl},
        views=(
            pgm.ViewSnapshot(schema="public", name="v_old", definition="SELECT 1"),
            pgm.ViewSnapshot(schema="public", name="v_empty", definition=""),
            pgm.ViewSnapshot(
                schema="public", name="mv_old", definition="SELECT 1", materialized=True
            ),
        ),
        functions=(
            pgm.FunctionSnapshot(
                schema="public",
                name="fn_old",
                identity_args="integer",
                definition=(
                    "CREATE OR REPLACE FUNCTION public.fn_old(integer) RETURNS integer "
                    "LANGUAGE sql AS 'SELECT $1'"
                ),
            ),
        ),
        triggers=(
            pgm.TriggerSnapshot(
                schema="public",
                table="guest",
                name="trg_old",
                definition=(
                    "CREATE TRIGGER trg_old BEFORE INSERT ON public.guest "
                    "FOR EACH ROW EXECUTE FUNCTION public.fn_old()"
                ),
            ),
        ),
    )

    # Misc ops
    assert pgm.CreateExtension(name="pg_trgm").reverse(snap) == ()
    assert pgm.AnalyzeTable(table="guest").reverse(snap) == ()
    assert pgm.RepackTable(table="guest").reverse(snap) == ()
    assert (
        pgm.SyncTypeTable(
            table="guest", pk_column="guest_id", pk_pg_type="bigint", seeds=(("1", "a"),)
        ).reverse(snap)
        == ()
    )
    assert pgm.SyncTypeTable(
        table="guest", pk_column="guest_id", pk_pg_type="bigint", seeds=(("1", "a"), ("2", "b"))
    ).reverse(snap) == (
        pgm.SyncTypeTable(
            table="guest",
            pk_column="guest_id",
            pk_pg_type="bigint",
            seeds=(("1", "a"),),
            prune=True,
        ),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="backfill_enum_fk"):
        BackfillEnumFk(
            table="guest",
            fk_col="f",
            old_col="o",
            type_table="t",
            type_pk="t_id",
        ).reverse(snap)

    # RLS / Policy / Grant / Revoke
    s_rls = pgm.EnableRls(table="guest", force=True).apply(snap)
    assert s_rls.tables["guest"].rls_enabled is True
    assert s_rls.tables["guest"].rls_forced is True
    assert pgm.EnableRls(table="missing").apply(snap) == snap
    assert pgm.EnableRls(table="guest", force=True).reverse(snap) == (
        pgm.DisableRls(table="guest", disable=True, no_force=True),
    )
    assert pgm.EnableRls(table="guest", force=True).reverse(s_rls) == ()
    s_dis = pgm.DisableRls(table="guest", disable=True, no_force=True).apply(s_rls)
    assert s_dis.tables["guest"].rls_enabled is False
    assert pgm.DisableRls(table="missing").apply(snap) == snap
    assert pgm.DisableRls(table="guest", disable=True, no_force=True).reverse(s_rls) == (
        pgm.EnableRls(table="guest", force=True),
    )
    assert pgm.DisableRls(table="guest").reverse(snap) == ()
    plan_rls = pgm.compile_plan(
        (
            pgm.DisableRls(table="guest", disable=True, no_force=True),
            pgm.DisableRls(table="guest", disable=False, no_force=True),
            pgm.DisableRls(table="guest", disable=True, no_force=False),
            pgm.DropPolicy(table="guest", name="p1"),
            pgm.RevokeSchema(schema="public", role="r1"),
        ),
        schema="public",
    )
    assert any("NO FORCE ROW LEVEL SECURITY" in (s.sql or "") for s in plan_rls.steps)
    assert any("DISABLE ROW LEVEL SECURITY" in (s.sql or "") for s in plan_rls.steps)
    assert any("DROP POLICY IF EXISTS" in (s.sql or "") for s in plan_rls.steps)
    assert any("REVOKE USAGE ON SCHEMA" in (s.sql or "") for s in plan_rls.steps)

    s_pol = pgm.CreatePolicy(table="guest", name="p1", using_sql="true").apply(s_rls)
    assert pgm.PolicySnapshot(name="p1", using_sql="true") in s_pol.tables["guest"].policies
    assert pgm.CreatePolicy(table="missing", name="p1", using_sql="true").apply(snap) == snap
    assert pgm.CreatePolicy(table="guest", name="p1", using_sql="true").reverse(snap) == (
        pgm.DropPolicy(table="guest", name="p1", if_exists=True),
    )
    after_drop_pol = pgm.DropPolicy(table="guest", name="p1").apply(s_pol)
    assert all(p.name != "p1" for p in after_drop_pol.tables["guest"].policies)
    assert pgm.DropPolicy(table="missing", name="p1").apply(snap) == snap
    assert pgm.DropPolicy(table="guest", name="p1").reverse(s_pol) == (
        pgm.CreatePolicy(table="guest", name="p1", using_sql="true"),
    )
    legacy_pol_snap = pgm.SchemaSnapshot(
        schema="public",
        tables={"guest": replace(s_rls.tables["guest"], policies=(pgm.PolicySnapshot(name="p1"),))},
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="drop_policy"):
        pgm.DropPolicy(table="guest", name="p1").reverse(legacy_pol_snap)

    assert pgm.GrantSchema(schema="public", role="app").reverse(snap) == (
        pgm.RevokeSchema(schema="public", role="app"),
    )
    assert pgm.RevokeSchema(schema="public", role="app").reverse(snap) == (
        pgm.GrantSchema(schema="public", role="app"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="drop_sequence"):
        pgm.DropSequence(name="s").reverse(snap)

    # SetTablePersistence & SetComment
    assert SetTablePersistence(table="guest", unlogged=False).reverse(snap) == ()
    assert SetTablePersistence(table="guest", unlogged=True).reverse(snap) == (
        SetTablePersistence(table="guest", unlogged=False),
    )
    assert SetComment(kind="schema", comment="new").reverse(snap) == (
        SetComment(kind="schema", comment="old schema"),
    )
    assert SetComment(kind="schema", comment="old schema").reverse(snap) == ()
    assert SetComment(kind="table", table="guest", comment="tbl doc").reverse(snap) == (
        SetComment(kind="table", table="guest", comment=None),
    )
    assert SetComment(kind="column", table="guest", column="code", comment="new").reverse(snap) == (
        SetComment(kind="column", table="guest", column="code", comment="guest code"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="prior comment"):
        SetComment(kind="view", table="v_old", comment="x").reverse(snap)
    with pytest.raises(pgm.IrreversibleMigrationError, match="column name is missing"):
        SetComment(kind="column", table="guest", comment="x").reverse(snap)

    # RunPython with and without reverse_fn + Python rendering
    rp_ok = pgm.RunPython(name="step", fn=_fwd_py, reverse_fn=_rev_py)
    assert rp_ok.reverse(snap) == (
        pgm.RunPython(name="reverse_step", fn=_rev_py, reverse_fn=_fwd_py),
    )
    rendered_py = pgm.render_python_migration(pgm.compile_plan((rp_ok,), schema="public"))
    assert "reverse_fn=_rev_py" in rendered_py
    with pytest.raises(pgm.IrreversibleMigrationError, match="no reverse_fn"):
        pgm.RunPython(name="one_way", fn=_fwd_py).reverse(snap)

    # Programmable ops: create-new, replace-existing, drop, empty-def, cascade
    assert pgm.CreateOrReplaceView(schema="public", name="v_new", definition="SELECT 2").reverse(
        snap
    ) == (pgm.DropView(schema="public", name="v_new", if_exists=True, cascade=False),)
    assert pgm.CreateOrReplaceView(schema="public", name="v_old", definition="SELECT 2").reverse(
        snap
    )[0] == pgm.CreateOrReplaceView(schema="public", name="v_old", definition="SELECT 1")
    with pytest.raises(pgm.IrreversibleMigrationError, match="previous definition"):
        pgm.CreateOrReplaceView(schema="public", name="v_empty", definition="SELECT 2").reverse(
            snap
        )
    assert pgm.DropView(schema="public", name="v_old").reverse(snap) == (
        pgm.CreateOrReplaceView(schema="public", name="v_old", definition="SELECT 1"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropView(schema="public", name="v_old", cascade=True).reverse(snap)

    assert pgm.CreateMaterializedView(
        schema="public", name="mv_new", definition="SELECT 2"
    ).reverse(snap) == (
        pgm.DropMaterializedView(schema="public", name="mv_new", if_exists=True, cascade=False),
    )
    rev_mv = pgm.CreateMaterializedView(
        schema="public", name="mv_old", definition="SELECT 2"
    ).reverse(snap)
    assert [op.op_kind for op in rev_mv] == ["drop_materialized_view", "create_materialized_view"]
    assert pgm.DropMaterializedView(schema="public", name="mv_old").reverse(snap) == (
        pgm.CreateMaterializedView(schema="public", name="mv_old", definition="SELECT 1"),
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropMaterializedView(schema="public", name="mv_old", cascade=True).reverse(snap)

    assert pgm.CreateOrReplaceFunction(
        schema="public",
        name="fn_new",
        identity_args="",
        definition="CREATE FUNCTION f() RETURNS void LANGUAGE sql AS ''",
    ).reverse(snap) == (
        pgm.DropFunction(
            schema="public", name="fn_new", identity_args="", if_exists=True, cascade=False
        ),
    )
    rev_fn_old = pgm.CreateOrReplaceFunction(
        schema="public",
        name="fn_old",
        identity_args="integer",
        definition=(
            "CREATE OR REPLACE FUNCTION public.fn_old(integer) RETURNS integer "
            "LANGUAGE sql AS 'SELECT $1 + 1'"
        ),
    ).reverse(snap)[0]
    assert isinstance(rev_fn_old, pgm.CreateOrReplaceFunction)
    assert rev_fn_old.definition == snap.functions[0].definition
    assert (
        pgm.DropFunction(schema="public", name="fn_old", identity_args="integer")
        .reverse(snap)[0]
        .definition
        == snap.functions[0].definition
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropFunction(schema="public", name="fn_old", cascade=True).reverse(snap)

    assert pgm.CreateOrReplaceTrigger(
        schema="public",
        table="guest",
        name="trg_new",
        definition=(
            "CREATE TRIGGER trg_new BEFORE INSERT ON public.guest "
            "FOR EACH ROW EXECUTE FUNCTION public.fn_old()"
        ),
    ).reverse(snap) == (
        pgm.DropTrigger(
            schema="public", table="guest", name="trg_new", if_exists=True, cascade=False
        ),
    )
    rev_trg_old = pgm.CreateOrReplaceTrigger(
        schema="public",
        table="guest",
        name="trg_old",
        definition=(
            "CREATE TRIGGER trg_old AFTER INSERT ON public.guest "
            "FOR EACH ROW EXECUTE FUNCTION public.fn_old()"
        ),
    ).reverse(snap)[0]
    assert isinstance(rev_trg_old, pgm.CreateOrReplaceTrigger)
    assert rev_trg_old.definition == snap.triggers[0].definition
    assert (
        pgm.DropTrigger(schema="public", table="guest", name="trg_old").reverse(snap)[0].definition
        == snap.triggers[0].definition
    )
    with pytest.raises(pgm.IrreversibleMigrationError, match="CASCADE"):
        pgm.DropTrigger(schema="public", table="guest", name="trg_old", cascade=True).reverse(snap)
    with pytest.raises(pgm.IrreversibleMigrationError, match="previous definition"):
        pgm.DropTrigger(schema="public", table="guest", name="trg_old").reverse(empty)


def test_reverse_migration_circular_fk_and_retained_extension() -> None:
    t_a = pgm.TableSnapshot(
        name="alpha",
        columns=(
            pgm.ColumnSnapshot(name="alpha_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="beta_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_a_b", columns=("beta_id",), ref_table="beta", ref_columns=("beta_id",)
            ),
        ),
    )
    t_b = pgm.TableSnapshot(
        name="beta",
        columns=(
            pgm.ColumnSnapshot(name="beta_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="alpha_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_b_a", columns=("alpha_id",), ref_table="alpha", ref_columns=("alpha_id",)
            ),
        ),
    )
    before = pgm.SchemaSnapshot(schema="public", tables={"alpha": t_a, "beta": t_b})
    mig = pgm.Migration(
        version="20261210_circ01",
        title="drop_cycle_and_ext",
        ops=(
            pgm.CreateExtension(name="pg_trgm"),
            pgm.DropConstraint(table="alpha", name="fk_a_b"),
            pgm.DropTable(table="beta"),
            pgm.DropTable(table="alpha"),
        ),
    )
    rev_plan = pgm.reverse_migration(mig, before)
    assert [op.op_kind for op in rev_plan.ops] == [
        "create_table",
        "create_table",
        "add_foreign_key",
    ]
    assert rev_plan.target_snapshot is not None
    assert "pg_trgm" in rev_plan.target_snapshot.extensions
    # Replaying forward then reverse converges back to before (plus retained extension)
    after = pgm.apply_ops(before, mig.ops)
    restored = pgm.apply_ops(after, rev_plan.ops)
    assert restored.canonical_hash() == rev_plan.after_snapshot_hash


async def test_cli_rollback_and_render_help_flags(capsys: pytest.CaptureFixture[str]) -> None:
    rc_rb = await pgm.run_cli(["rollback", "--help"])
    assert rc_rb == 0
    rb_help = capsys.readouterr().out
    assert "--steps" in rb_help
    assert "--dry-run" in rb_help
    assert "--no-verify-snapshot" in rb_help

    rc_ren = await pgm.run_cli(["migration", "render", "--help"])
    assert rc_ren == 0
    assert "--format" in capsys.readouterr().out


def test_rollback_helper_edge_cases() -> None:
    from uuid import UUID

    with pytest.raises(pgm.IrreversibleMigrationError, match="malformed"):
        _decode_ledger_op("not-an-object")

    empty = pgm.SchemaSnapshot(schema="public", tables=frozendict())
    ext_op = pgm.CreateExtension(name="pg_trgm")
    rec_base = MigrationRecord(
        migration_id=1,
        target_schema="public",
        version="20261210_000001",
        parent_version=None,
        title="base",
        migration_mode_type_id=MigrationMode.VERSIONED,
        migration_status_type_id=MigrationStatus.APPLIED,
        checksum=UUID(int=1),
        ops_json=[],
        schema_snapshot=empty.to_dict(),
        before_snapshot_hash=None,
        after_snapshot_hash=empty.canonical_hash(),
    )
    # pos > 0 with added extension adjusts hash to retain extension
    h_pos = _expected_rollback_hash(
        pos=1, applied=(rec_base, rec_base), rec=rec_base, ops=(ext_op,), before_snapshot=empty
    )
    assert h_pos == replace(empty, extensions=("pg_trgm",)).canonical_hash()
    # Root pos == 0 with before_snapshot_hash=None (both with and without added extension)
    h_root_ext = _expected_rollback_hash(
        pos=0, applied=(rec_base,), rec=rec_base, ops=(ext_op,), before_snapshot=empty
    )
    assert h_root_ext == h_pos
    h_root_plain = _expected_rollback_hash(
        pos=0, applied=(rec_base,), rec=rec_base, ops=(), before_snapshot=empty
    )
    assert h_root_plain == empty.canonical_hash()


def test_manifest_bom_hash_validation_and_metadata_guards() -> None:
    empty = pgm.SchemaSnapshot(schema="public", tables=frozendict())
    tbl = _sample_table("guest")
    op1 = pgm.CreateTable(table=tbl)
    s1 = pgm.apply_ops(empty, (op1,))
    plan = pgm.compile_plan(
        (op1,),
        schema="public",
        version="20261210_aaaaaa",
        title="init_guest",
        current_snapshot=empty,
        target_snapshot=s1,
    )
    raw = pgm.render_migration_json(plan)

    # UTF-8 BOM passed directly to Migration.from_json is handled cleanly
    loaded_bom = pgm.Migration.from_json("\ufeff" + raw)
    assert loaded_bom.checksum == plan.checksum
    assert loaded_bom.before_snapshot_hash == empty.canonical_hash()

    # Non-SHA-256 snapshot hashes and invalid metadata raise MigrationError
    payload = json.loads(raw)
    with pytest.raises(pgm.MigrationError, match="Invalid SHA-256 hex digest"):
        pgm.Migration.from_dict(dict(payload, before_snapshot_hash="not-a-sha256"))
    with pytest.raises(pgm.MigrationError, match="Invalid SHA-256 hex digest"):
        pgm.Migration.from_dict(dict(payload, after_snapshot_hash="ABCD" * 16))
    with pytest.raises(pgm.MigrationError, match="Invalid migration manifest metadata"):
        pgm.Migration.from_dict(
            dict(payload, version="", title="init_guest"), verify_checksum=False
        )
    with pytest.raises(pgm.MigrationError, match="Invalid migration manifest metadata"):
        pgm.Migration.from_dict(dict(payload, title="   "), verify_checksum=False)


def test_canonical_hash_is_column_order_invariant() -> None:
    col_id = pgm.ColumnSnapshot(
        name="region_id", pg_type="bigint", nullable=False, primary_key=True, identity=True
    )
    col_code = pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False)
    col_mid = pgm.ColumnSnapshot(
        name="priority",
        pg_type="bigint",
        nullable=False,
        not_null_constraint="nn_region_priority",
        default_sql="1",
    )
    col_name = pgm.ColumnSnapshot(name="name", pg_type="text", nullable=False)

    snap_mid = pgm.SchemaSnapshot(
        schema="core",
        tables={
            "region": pgm.TableSnapshot(
                name="region",
                columns=(col_id, col_code, col_mid, col_name),
                primary_key_columns=("region_id",),
            )
        },
    )
    snap_end = pgm.SchemaSnapshot(
        schema="core",
        tables={
            "region": pgm.TableSnapshot(
                name="region",
                columns=(col_id, col_code, col_name, col_mid),
                primary_key_columns=("region_id",),
            )
        },
    )
    assert snap_mid.canonical_hash() == snap_end.canonical_hash()


def test_programmable_arg_canonicalization_triggers_and_multischema_reverse() -> None:
    # Function lookup and replay match PG named args, aliases, modes, and multi-word types
    fn_snap = pgm.FunctionSnapshot(
        schema="core",
        name="price_stay",
        identity_args=(
            "IN guest_id int4, qty numeric(10, 2), rate double precision, "
            "ts timestamp(6) with time zone, VARIADIC tags text[]"
        ),
        definition=(
            "CREATE OR REPLACE FUNCTION core.price_stay(guest_id integer) RETURNS integer "
            "LANGUAGE sql AS 'SELECT 1'"
        ),
    )
    trg_constraint = pgm.TriggerSnapshot(
        schema="core",
        table="guest",
        name="trg_guest_check",
        definition=(
            "CREATE CONSTRAINT TRIGGER trg_guest_check AFTER INSERT ON core.guest "
            "FOR EACH ROW EXECUTE FUNCTION core.price_stay()"
        ),
    )
    trg_commented = pgm.TriggerSnapshot(
        schema="core",
        table="guest",
        name="trg_guest_audit",
        definition=(
            "-- audit trigger\nCREATE TRIGGER trg_guest_audit BEFORE INSERT ON core.guest "
            "FOR EACH ROW EXECUTE FUNCTION core.price_stay()"
        ),
    )
    ops_tbl = _sample_table(
        "guest",
        schema="ops",
        unlogged=True,
        comment="ops guest",
        rls_enabled=True,
        rls_forced=True,
        type_seeds=(("1", "a"),),
    )
    snap = pgm.SchemaSnapshot(
        schema="public",
        schemas=("public", "ops"),
        tables={"ops.guest": ops_tbl},
        functions=(fn_snap,),
        triggers=(trg_constraint, trg_commented),
    )

    # Canonical signature matches type-only op (including empty/trailing comma chunks)
    type_only_args = (
        ", integer, , numeric(10,2), double precision, "
        "timestamp(6) with time zone, variadic text[], "
    )
    replace_fn = pgm.CreateOrReplaceFunction(
        schema="core",
        name="price_stay",
        identity_args=type_only_args,
        definition=(
            "CREATE OR REPLACE FUNCTION core.price_stay(guest_id integer) RETURNS integer "
            "LANGUAGE sql AS 'SELECT 2'"
        ),
    )
    applied_fn = replace_fn.apply(snap)
    assert len(applied_fn.functions) == 1
    rev_price = replace_fn.reverse(snap)[0]
    assert isinstance(rev_price, pgm.CreateOrReplaceFunction)
    assert rev_price.definition == fn_snap.definition
    drop_fn = pgm.DropFunction(schema="core", name="price_stay", identity_args=type_only_args)
    assert drop_fn.apply(snap).functions == ()
    assert drop_fn.reverse(snap)[0].definition == fn_snap.definition

    # Plain CREATE TRIGGER compiles with OR REPLACE (preserving comments); CONSTRAINT drops first
    rev_constraint = pgm.CreateOrReplaceTrigger(
        schema="core",
        table="guest",
        name="trg_guest_check",
        definition=(
            "CREATE CONSTRAINT TRIGGER trg_guest_check AFTER UPDATE ON core.guest "
            "FOR EACH ROW EXECUTE FUNCTION core.price_stay()"
        ),
    ).reverse(snap)
    assert [op.op_kind for op in rev_constraint] == ["drop_trigger", "create_or_replace_trigger"]
    trg_plan = pgm.compile_plan(
        (
            pgm.CreateOrReplaceTrigger(
                schema="core",
                table="guest",
                name="trg_guest_audit",
                definition=trg_commented.definition,
            ),
            pgm.CreateOrReplaceTrigger(
                schema="core",
                table="guest",
                name="trg_guest_or_rep",
                definition=(
                    "CREATE OR REPLACE TRIGGER trg_guest_or_rep AFTER INSERT ON core.guest "
                    "FOR EACH ROW EXECUTE FUNCTION core.price_stay()"
                ),
            ),
        ),
        schema="core",
    )
    assert "CREATE OR REPLACE TRIGGER trg_guest_audit" in (trg_plan.steps[0].sql or "")
    assert (trg_plan.steps[0].sql or "").startswith("-- audit trigger\n")
    assert "CREATE OR REPLACE TRIGGER trg_guest_or_rep" in (trg_plan.steps[1].sql or "")

    # Multi-schema DropTable.reverse qualifies extras and RenameTable updates table_schemas
    rev_ops_drop = pgm.DropTable(table="guest", schema="ops").reverse(snap)
    assert any(
        isinstance(op, SetTablePersistence) and op.table == "ops.guest" for op in rev_ops_drop
    )
    assert any(isinstance(op, pgm.EnableRls) and op.table == "ops.guest" for op in rev_ops_drop)
    assert any(
        isinstance(op, pgm.SyncTypeTable) and op.table == "guest" and op.schema == "ops"
        for op in rev_ops_drop
    )
    ren_plan = pgm.compile_plan(
        (
            pgm.RenameTable(old_name="guest", new_name="resident", schema="ops"),
            pgm.RenameColumn(table="resident", old_name="code", new_name="slug"),
        ),
        schema="public",
    )
    assert "ALTER TABLE ops.resident\n  RENAME COLUMN code TO slug" in (ren_plan.steps[1].sql or "")


def test_group_steps_respects_concurrent_and_separate_tx_barriers() -> None:
    tbl = _sample_table("guest")
    # DropIndex CONCURRENTLY flushes before subsequent DropColumn
    p_drop = pgm.compile_plan(
        (
            pgm.DropIndex(table="guest", name="ix_guest_code"),
            pgm.DropColumn(table="guest", column="code"),
        ),
        schema="public",
        online=True,
    )
    g_drop = _group_steps(p_drop.steps)
    assert [(is_tx, [st.op_kind for _, st in grp]) for is_tx, grp in g_drop] == [
        (False, ["drop_index"]),
        (True, ["drop_column"]),
    ]

    # CreateIndex CONCURRENTLY flushes before RenameIndex, but batches RenameColumn before it
    p_cidx = pgm.compile_plan(
        (
            pgm.CreateIndex(table="guest", index=tbl.indexes[0]),
            pgm.RenameColumn(table="guest", old_name="note", new_name="memo"),
            pgm.RenameIndex(table="guest", old_name="ix_guest_code", new_name="ix_guest_slug"),
        ),
        schema="public",
        online=True,
    )
    g_cidx = _group_steps(p_cidx.steps)
    assert [(is_tx, [st.op_kind for _, st in grp]) for is_tx, grp in g_cidx] == [
        (True, ["rename_column"]),
        (False, ["create_index"]),
        (True, ["rename_index"]),
    ]

    # AddUnique (CONCURRENTLY + separate_tx) flushes before RenameConstraint; Validate before Drop
    p_uq = pgm.compile_plan(
        (
            pgm.AddUnique(table="guest", unique=tbl.unique_constraints[0]),
            pgm.RenameConstraint(table="guest", old_name="guest_code_key", new_name="uq_code"),
        ),
        schema="public",
        online=True,
    )
    g_uq = _group_steps(p_uq.steps)
    assert [grp[0][1].op_kind for _, grp in g_uq] == [
        "create_index",
        "add_unique",
        "rename_constraint",
    ]
    p_val = pgm.compile_plan(
        (
            pgm.ValidateConstraint(table="guest", name="chk_guest_code"),
            pgm.AnalyzeTable(table="guest"),
            pgm.DropConstraint(table="guest", name="chk_guest_code"),
        ),
        schema="public",
        online=True,
    )
    g_val = _group_steps(p_val.steps)
    assert [(is_tx, [st.op_kind for _, st in grp]) for is_tx, grp in g_val] == [
        (True, ["analyze_table"]),
        (True, ["validate_constraint"]),
        (True, ["drop_constraint"]),
    ]
