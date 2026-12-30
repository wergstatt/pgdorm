"""Exhaustive golden contracts for all migration operations (steps, dict, checksum, render)."""

import hashlib
import importlib
import inspect
import json
from enum import StrEnum
from typing import Any, Protocol

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import (
    CollationProvider,
    ConstraintKind,
    DefaultPrivilegeObject,
    PolicyCmd,
    Privilege,
)


class _DepLike(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def schema(self) -> str: ...
    @property
    def table(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def state(self) -> StrEnum: ...


async def _noop_migration_fn(_conn: object) -> None:
    return None


def _build_snapshots() -> tuple[pgdm.SchemaSnapshot, pgdm.SchemaSnapshot, dict[str, set[str]]]:
    col_id = pgdm.ColumnSnapshot(name="id", pg_type="int8", nullable=False, primary_key=True)
    col_code = pgdm.ColumnSnapshot(name="code", pg_type="text", nullable=False)
    col_qty = pgdm.ColumnSnapshot(
        name="qty", pg_type="int4", nullable=True, default_sql="0", not_null_constraint="nn_qty"
    )
    col_gross = pgdm.ColumnSnapshot(
        name="gross", pg_type="int4", nullable=True, generated_expr="qty * 2", generated_stored=True
    )
    col_period = pgdm.ColumnSnapshot(name="valid_at", pg_type="tstzrange", nullable=False)
    fk = pgdm.FkSnapshot(
        name="fk_item_parent",
        columns=("id",),
        ref_table="parent",
        ref_columns=("id",),
        ref_schema="app",
    )
    uq = pgdm.UniqueSnapshot(name="uq_item_code", columns=("code",))
    ck = pgdm.CheckSnapshot(name="ck_item_qty", expr_sql="qty >= 0")
    ex = pgdm.ExcludeSnapshot(
        name="ex_item_period", using="gist", elements=(("code", "="), ("valid_at", "&&"))
    )
    tmp = pgdm.TemporalSnapshot(
        name="uq_item_temporal", columns=("code",), range_column="valid_at", is_primary_key=False
    )
    ix = pgdm.IndexSnapshot(name="ix_item_code", columns=("code",), where_sql="qty > 0")
    pol = pgdm.PolicySnapshot(
        name="pol_item_sel",
        cmd=PolicyCmd.SELECT,
        roles=("app_ro",),
        using_sql="code <> ''",
    )
    tbl = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(col_id, col_code, col_qty, col_gross, col_period),
        primary_key_columns=("id",),
        foreign_keys=(fk,),
        unique_constraints=(uq,),
        checks=(ck,),
        excludes=(ex,),
        temporal_constraints=(tmp,),
        indexes=(ix,),
        policies=(pol,),
        rls_enabled=True,
    )
    parent = pgdm.TableSnapshot(
        name="parent",
        schema="app",
        columns=(col_id,),
        primary_key_columns=("id",),
    )
    snap = pgdm.SchemaSnapshot(
        schema="app",
        schemas=("app",),
        tables={"app.item": tbl, "app.parent": parent},
        extensions=("btree_gist",),
        roles=(pgdm.RoleSnapshot(name="app_ro"),),
    )
    known = {"app.item": {"id", "code", "qty", "gross", "valid_at"}, "app.parent": {"id"}}
    return snap, snap, known


def _build_all_op_cases() -> list[tuple[str, pgdm.MigrationOp]]:
    col_new = pgdm.ColumnSnapshot(name="note", pg_type="text", nullable=True)
    col_nn = pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=False, default_sql="'x'")
    col_id = pgdm.ColumnSnapshot(name="id", pg_type="int8", nullable=False, primary_key=True)
    fk = pgdm.FkSnapshot(
        name="fk_item_parent",
        columns=("id",),
        ref_table="parent",
        ref_columns=("id",),
        ref_schema="app",
    )
    uq = pgdm.UniqueSnapshot(name="uq_item_code", columns=("code",))
    ck = pgdm.CheckSnapshot(name="ck_item_qty", expr_sql="qty >= 0")
    ex = pgdm.ExcludeSnapshot(
        name="ex_item_period", using="gist", elements=(("code", "="), ("valid_at", "&&"))
    )
    tmp = pgdm.TemporalSnapshot(
        name="uq_item_temporal", columns=("code",), range_column="valid_at", is_primary_key=False
    )
    ix = pgdm.IndexSnapshot(name="ix_item_code", columns=("code",), where_sql="qty > 0")
    pol = pgdm.PolicySnapshot(
        name="pol_item_sel",
        cmd=PolicyCmd.ALL,
        roles=("app_ro",),
        using_sql="code <> ''",
        with_check_sql="qty >= 0",
    )
    tbl_new = pgdm.TableSnapshot(
        name="child",
        schema="app",
        columns=(col_id,),
        primary_key_columns=("id",),
        foreign_keys=(fk,),
        indexes=(pgdm.IndexSnapshot(name="ix_child_id", columns=("id",)),),
    )
    return [
        ("create_schema", pgdm.CreateSchema(schema="app")),
        ("drop_schema", pgdm.DropSchema(schema="app", cascade=True)),
        ("create_table", pgdm.CreateTable(table=tbl_new, defer_fks=("fk_item_parent",))),
        ("drop_table", pgdm.DropTable(table="app.item", cascade=True)),
        ("rename_table", pgdm.RenameTable(old_name="app.item", new_name="item_v2")),
        (
            "alter_table_storage_params",
            pgdm.AlterTableStorageParams(
                table="app.item", set_params=(("fillfactor", "80"),), reset_params=("autovacuum",)
            ),
        ),
        ("add_column_null", pgdm.AddColumn(table="app.item", column=col_new)),
        ("add_column_nn", pgdm.AddColumn(table="app.item", column=col_nn)),
        ("drop_column", pgdm.DropColumn(table="app.item", column="gross")),
        ("rename_column", pgdm.RenameColumn(table="app.item", old_name="code", new_name="slug")),
        (
            "alter_column_type",
            pgdm.AlterColumnType(
                table="app.item", column="qty", new_type="int8", old_type="int4", using_sql="qty"
            ),
        ),
        ("set_not_null", pgdm.SetNotNull(table="app.item", column="qty", constraint_name="nn_q")),
        ("drop_not_null", pgdm.DropNotNull(table="app.item", column="code")),
        ("drop_identity", pgdm.DropIdentity(table="app.item", column="id", if_exists=True)),
        (
            "set_column_default",
            pgdm.SetColumnDefault(table="app.item", column="qty", default_sql="1"),
        ),
        ("drop_column_default", pgdm.DropColumnDefault(table="app.item", column="qty")),
        (
            "alter_column_expression",
            pgdm.AlterColumnExpression(
                table="app.item",
                column="gross",
                new_expr="qty * 3",
                old_expr="qty * 2",
                stored=True,
            ),
        ),
        ("add_foreign_key", pgdm.AddForeignKey(table="app.item", fk=fk)),
        (
            "add_primary_key",
            pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("id",)),
        ),
        (
            "add_primary_key_using",
            pgdm.AddPrimaryKey(
                table="app.item", name="pk_item", columns=("id",), using_index="ix_pk"
            ),
        ),
        ("add_unique", pgdm.AddUnique(table="app.item", unique=uq)),
        ("add_unique_using", pgdm.AddUnique(table="app.item", unique=uq, using_index="ix_u")),
        ("add_check", pgdm.AddCheck(table="app.item", check=ck)),
        ("add_exclude", pgdm.AddExclude(table="app.item", exclude=ex)),
        ("add_temporal_constraint", pgdm.AddTemporalConstraint(table="app.item", temporal=tmp)),
        ("validate_constraint", pgdm.ValidateConstraint(table="app.item", name="ck_item_qty")),
        (
            "alter_constraint_enforced_true",
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=True),
        ),
        (
            "alter_constraint_enforced_false",
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=False),
        ),
        (
            "alter_constraint_deferrable_deferred",
            pgdm.AlterConstraintDeferrable(
                table="app.item",
                name="fk_item_parent",
                deferrable=True,
                initially_deferred=True,
            ),
        ),
        (
            "alter_constraint_deferrable_not",
            pgdm.AlterConstraintDeferrable(
                table="app.item", name="fk_item_parent", deferrable=False
            ),
        ),
        (
            "drop_constraint",
            pgdm.DropConstraint(
                table="app.item", name="ck_item_qty", constraint_kind=ConstraintKind.CHECK
            ),
        ),
        (
            "rename_constraint",
            pgdm.RenameConstraint(table="app.item", old_name="ck_item_qty", new_name="ck_qty_pos"),
        ),
        ("create_index", pgdm.CreateIndex(table="app.item", index=ix)),
        ("create_index_part", pgdm.CreateIndex(table="app.item", index=ix, partitioned=True)),
        ("drop_index", pgdm.DropIndex(table="app.item", name="ix_item_code")),
        (
            "rename_index",
            pgdm.RenameIndex(table="app.item", old_name="ix_item_code", new_name="ix2"),
        ),
        ("enable_rls", pgdm.EnableRls(table="app.item", force=True)),
        ("force_rls_true", pgdm.ForceRls(table="app.item", force=True)),
        ("force_rls_false", pgdm.ForceRls(table="app.item", force=False)),
        ("disable_rls", pgdm.DisableRls(table="app.item", no_force=True)),
        ("create_policy", pgdm.CreatePolicy(table="app.item", policy=pol)),
        ("drop_policy", pgdm.DropPolicy(table="app.item", name="pol_item_sel")),
        ("create_role", pgdm.CreateRole(name="app_ro")),
        ("unmanage_role", pgdm.UnmanageRole(name="app_ro")),
        ("grant_role", pgdm.GrantRole(role="app_ro", grantee="app_rw")),
        ("revoke_role", pgdm.RevokeRole(role="app_ro", grantee="app_rw")),
        (
            "grant_schema",
            pgdm.GrantSchema(schema="app", role="app_ro", privileges=(Privilege.USAGE,)),
        ),
        (
            "revoke_schema",
            pgdm.RevokeSchema(schema="app", role="app_ro", privileges=(Privilege.USAGE,)),
        ),
        (
            "grant_table",
            pgdm.GrantTable(
                table="app.item", role="app_ro", privileges=(Privilege.SELECT,), columns=("code",)
            ),
        ),
        (
            "revoke_table",
            pgdm.RevokeTable(
                table="app.item", role="app_ro", privileges=(Privilege.SELECT,), columns=("code",)
            ),
        ),
        (
            "grant_schema_sequences",
            pgdm.GrantSchemaSequences(schema="app", role="app_ro", privileges=(Privilege.USAGE,)),
        ),
        (
            "revoke_schema_sequences",
            pgdm.RevokeSchemaSequences(schema="app", role="app_ro", privileges=(Privilege.USAGE,)),
        ),
        (
            "alter_default_privileges_grant",
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_ro",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT,),
                revoke=False,
            ),
        ),
        (
            "alter_default_privileges_revoke",
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_ro",
                object_kind=DefaultPrivilegeObject.SEQUENCES,
                privileges=(Privilege.USAGE,),
                revoke=True,
            ),
        ),
        ("create_extension", pgdm.CreateExtension(name="btree_gist", schema="app")),
        (
            "create_collation",
            pgdm.CreateCollation(
                name="ci_und",
                locale="und-u-ks-level2",
                schema="app",
                provider=CollationProvider.ICU,
                deterministic=False,
            ),
        ),
        ("drop_collation", pgdm.DropCollation(name="ci_und", schema="app", cascade=True)),
        ("analyze_table", pgdm.AnalyzeTable(table="app.item")),
        (
            "repack_table",
            pgdm.RepackTable(table="app.item", concurrently=True, analyze=True, using_index="ix1"),
        ),
        ("reindex_index", pgdm.ReindexIndex(name="ix_item_code", schema="app", concurrently=True)),
        ("set_comment_table", pgdm.SetComment(table="app.item", comment="Items table")),
        ("set_comment_col", pgdm.SetComment(table="app.item", column="code", comment=None)),
        (
            "create_partitions",
            pgdm.CreatePartitions(
                table="app.item",
                partitions=(
                    pgdm.PartitionSpec(name="item_2026", for_values="FROM ('2026') TO ('2027')"),
                    pgdm.PartitionSpec(name="item_def", is_default=True),
                ),
            ),
        ),
        (
            "attach_partition",
            pgdm.AttachPartition(
                table="app.item",
                partition="item_legacy",
                for_values="FROM (MINVALUE) TO (1000)",
            ),
        ),
        (
            "sync_identity_sequence",
            pgdm.SyncIdentitySequence(
                table="app.item", column="id", source_table="app.item_legacy"
            ),
        ),
        ("set_append_only_enable", pgdm.SetAppendOnly(table="app.item", enabled=True)),
        ("set_append_only_disable", pgdm.SetAppendOnly(table="app.item", enabled=False)),
        (
            "run_python",
            pgdm.RunPython(name="seed_fn", fn=_noop_migration_fn, target_table="app.item"),
        ),
        (
            "sync_type_table",
            pgdm.SyncTypeTable(
                table="app.item",
                pk_column="id",
                pk_pg_type="int8",
                seeds=((1, "a"), (2, "b")),
                prune=True,
            ),
        ),
    ]


def _serialize_dep(d: _DepLike) -> list[str]:
    return [d.kind, d.schema, d.table, d.name, d.state.value]


def _serialize_step(s: pgdm.MigrationStep) -> dict[str, Any]:
    return {
        "op_kind": s.op_kind,
        "description": s.description,
        "sql": s.sql,
        "lock_mode": s.lock_mode.value,
        "hazard_level": s.hazard_level.value,
        "transactional": s.transactional,
        "retry_on_lock_timeout": s.retry_on_lock_timeout,
        "idempotent_if_exists": s.idempotent_if_exists,
        "target_table": s.target_table,
        "target_schema": s.target_schema,
        "action_type": type(s.action).__name__,
    }


def _serialize_hazard(h: pgdm.MigrationHazard) -> dict[str, Any]:
    return {
        "level": h.level.value,
        "code": h.code,
        "message": h.message,
        "table": h.table,
        "column": h.column,
    }


def _record_case(
    op: pgdm.MigrationOp,
    cur: pgdm.SchemaSnapshot,
    tgt: pgdm.SchemaSnapshot,
    known: dict[str, set[str]],
) -> dict[str, Any]:
    versioning = importlib.import_module("pgdorm.migrate._plan._versioning")
    plan = pgdm.compile_plan(
        (op,),
        schema="app",
        version="20260101_aaaaaa",
        title="golden_case",
        online=True,
        current_snapshot=cur,
        target_snapshot=tgt,
    )
    return {
        "op_kind": op.op_kind,
        "op_to_dict": versioning.op_to_dict(op),
        "checksum": str(versioning.compute_checksum("20260101_aaaaaa", (op,))),
        "rendered": pgdm.render_python_migration(plan),
        "hazards_existing": [_serialize_hazard(h) for h in op.hazards(is_new_table=False)],
        "hazards_new": [_serialize_hazard(h) for h in op.hazards(is_new_table=True)],
        "provides": sorted(_serialize_dep(d) for d in op.provides("app", current=cur)),
        "requires": sorted(
            _serialize_dep(d) for d in op.requires("app", known_cols_by_table=known)
        ),
        "steps_online": [
            _serialize_step(s)
            for s in op.compile_steps(
                "app", online=True, is_new_table=False, current=cur, target=tgt
            )
        ],
        "steps_offline": [
            _serialize_step(s)
            for s in op.compile_steps(
                "app", online=False, is_new_table=False, current=cur, target=tgt
            )
        ],
        "steps_new_table": [
            _serialize_step(s)
            for s in op.compile_steps(
                "app", online=True, is_new_table=True, current=cur, target=tgt
            )
        ],
    }


def _all_concrete_op_classes() -> set[type[object]]:
    return {
        obj
        for name in dir(pgdm)
        if inspect.isclass(obj := getattr(pgdm, name))
        and hasattr(obj, "op_kind")
        and hasattr(obj, "compile_steps")
    }


_GOLDEN_DIGESTS: dict[str, str] = {
    "create_schema": "377705059503f23e",
    "drop_schema": "44a43d275e145f23",
    "create_table": "c0b601f894144946",
    "drop_table": "49094a3d24023a47",
    "rename_table": "17f44536825e2f42",
    "alter_table_storage_params": "3004d958aeac409f",
    "add_column_null": "3913c5e4a35e88f0",
    "add_column_nn": "a32de86359d41283",
    "drop_column": "b40d9e025e6b863a",
    "rename_column": "0c29e279bf9a1126",
    "alter_column_type": "97ccce52c79c9571",
    "set_not_null": "d069d80aade9a478",
    "drop_not_null": "65ce9e9880318e28",
    "drop_identity": "751b1b54272a7208",
    "set_column_default": "ed576ac873197b02",
    "drop_column_default": "cf1b435249013488",
    "alter_column_expression": "7d3c5f07ea10b205",
    "add_foreign_key": "475a0c43680ff21c",
    "add_primary_key": "6a577b289b8ff87f",
    "add_primary_key_using": "7f8c0fbc2bfbeb33",
    "add_unique": "6d9a2c96e20840d0",
    "add_unique_using": "13c2ef1a98c04bda",
    "add_check": "ca738a1afeb25279",
    "add_exclude": "b68cdd4484ebc9bd",
    "add_temporal_constraint": "e519fda14214e18e",
    "validate_constraint": "21b3b31eaff65d3e",
    "alter_constraint_enforced_true": "d3a57b6ebb649c08",
    "alter_constraint_enforced_false": "ff0cd5ac6ba75a4b",
    "alter_constraint_deferrable_deferred": "da1250c19bc18f80",
    "alter_constraint_deferrable_not": "4ea59b1b647e0a3b",
    "drop_constraint": "ca48f31ae1134f18",
    "rename_constraint": "d40da3440e7e82d3",
    "create_index": "a6501dd244fb5b71",
    "create_index_part": "48990c860990356c",
    "drop_index": "33a1fae7acaad352",
    "rename_index": "b3bdf9d59b9c8d70",
    "enable_rls": "f65e5a10f3cf592b",
    "force_rls_true": "03f3b06a46565be5",
    "force_rls_false": "c13fa5ab61302d0f",
    "disable_rls": "5dd16de90ca0c84b",
    "create_policy": "444a3855965afe42",
    "drop_policy": "edbcc2ebc2bd41a6",
    "create_role": "8ee16f8fbbada2d1",
    "unmanage_role": "aafbd11c314b1cac",
    "grant_role": "47a8bb8f5d3b39c4",
    "revoke_role": "aee94ddc5cf578e3",
    "grant_schema": "52eba23741e49978",
    "revoke_schema": "9f391c1216331981",
    "grant_table": "cac2bd55139e4ed3",
    "revoke_table": "252143c0f56f81bc",
    "grant_schema_sequences": "5ef6977883d24b7b",
    "revoke_schema_sequences": "c99bb93ac89ce321",
    "alter_default_privileges_grant": "cafd712134485975",
    "alter_default_privileges_revoke": "368a7f14bafa7f17",
    "create_extension": "8a554a02b89afe96",
    "create_collation": "5f534c90992ca3bd",
    "drop_collation": "ecc5bb31eae7823b",
    "analyze_table": "c96b45441cc7de9c",
    "repack_table": "992c32eafb59abd9",
    "reindex_index": "f287fb9981e7b700",
    "set_comment_table": "03b7dbfdb960f639",
    "set_comment_col": "f59e130401b61a59",
    "create_partitions": "495e868f3a2316ec",
    "attach_partition": "b59dd8a2a36d363c",
    "sync_identity_sequence": "8029f070b71dda9a",
    "set_append_only_enable": "4a33fd42fe8a9cee",
    "set_append_only_disable": "9b8687b8e28d9b78",
    "run_python": "2bafe030a55cd424",
    "sync_type_table": "2a1029eef07a1ca2",
}


@pytest.mark.unit
def test_all_migration_ops_golden_contracts() -> None:
    """Verify every MigrationOp's steps, dict, checksum, hazards, deps, and rendered source."""
    cur, tgt, known = _build_snapshots()
    cases = _build_all_op_cases()
    covered_classes = {type(op) for _, op in cases}
    all_classes = _all_concrete_op_classes()
    assert covered_classes == all_classes, (
        f"Missing op classes: {sorted(c.__name__ for c in all_classes - covered_classes)}"
    )
    for label, op in cases:
        payload = _record_case(op, cur, tgt, known)
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()[:16]
        assert digest == _GOLDEN_DIGESTS[label], f"Golden contract drift for {label}"
    assert pgdm.SetComment(table="item", schema="app", comment="hi").target_table == "app.item"
    assert pgdm.SetComment(table="app.item", comment="hi").target_table == "app.item"
