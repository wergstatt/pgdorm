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
        ("add_primary_key", pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("id",))),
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
            "create_append_only_trigger",
            pgdm.CreateAppendOnlyTrigger(table="app.item", message="append only"),
        ),
        ("drop_append_only_trigger", pgdm.DropAppendOnlyTrigger(table="app.item")),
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
    "create_schema": "f721477ab775e829",
    "drop_schema": "0ef6d47e04517f23",
    "create_table": "2e56cd12ba84ab9c",
    "drop_table": "cf670958a8322e63",
    "rename_table": "939a9cede83e9052",
    "alter_table_storage_params": "cf756b7a5e297ebd",
    "add_column_null": "2ab065c1de048aed",
    "add_column_nn": "0cff3c8258ee6f39",
    "drop_column": "670c9641c4b50342",
    "rename_column": "be851b307c1a54cb",
    "alter_column_type": "43e7c060d03ce311",
    "set_not_null": "f608dbbe4b831dd3",
    "drop_not_null": "310144ec96860cb1",
    "set_column_default": "e860720bb8e1058d",
    "drop_column_default": "31a0d9bff593809a",
    "alter_column_expression": "2a72ce124a144d2e",
    "add_foreign_key": "6c9a93bd88b1dd34",
    "add_primary_key": "cb963d8b7794ae4c",
    "add_unique": "6156d95f51e6e2fb",
    "add_unique_using": "bb381849bd7b36ca",
    "add_check": "86cd4ded86664b5a",
    "add_exclude": "4a6a8a8d5ed42347",
    "add_temporal_constraint": "72f73bf3adc837e5",
    "validate_constraint": "9b467f97106626fa",
    "alter_constraint_enforced_true": "f1f4c5528d84e8ac",
    "alter_constraint_enforced_false": "46e7fc04b6cc2963",
    "drop_constraint": "ce8490552f344cac",
    "rename_constraint": "05c3d811b7e33b83",
    "create_index": "ae20c8d6431932d5",
    "create_index_part": "c04a3841098c0f33",
    "drop_index": "552e9a309faa221e",
    "rename_index": "dfb60a4f33213ae4",
    "enable_rls": "95054db62294ed4e",
    "force_rls_true": "5f6389003d8baed5",
    "force_rls_false": "94c895dfcdae4e60",
    "disable_rls": "de53234a2a690b23",
    "create_policy": "13499f2cb5666e84",
    "drop_policy": "32c74c76cc7684ae",
    "create_role": "027510befffc143b",
    "unmanage_role": "bdbe64f75dac8d6d",
    "grant_role": "8cd6ad14640696e7",
    "revoke_role": "0cde5f8f09059074",
    "grant_schema": "9e8b5ef2b8974eb0",
    "revoke_schema": "b97b5b8d33f82b45",
    "grant_table": "7a27dec0ca2911d7",
    "revoke_table": "04933b71ef36781e",
    "grant_schema_sequences": "1d955867f886ef54",
    "revoke_schema_sequences": "9cfca297c6ac1193",
    "alter_default_privileges_grant": "ecdcd4929726ab68",
    "alter_default_privileges_revoke": "05f30be376ebc7c9",
    "create_extension": "e73cd8d9d621a3ef",
    "create_collation": "59a77fd2e28476fc",
    "drop_collation": "ffcc5fc01a3bee98",
    "analyze_table": "698ba743007cfc22",
    "repack_table": "aee6b3ed0738f9a2",
    "reindex_index": "a9ad372a5b044726",
    "set_comment_table": "0ad3757ef49670d0",
    "set_comment_col": "424a5ecdfd531a33",
    "create_partitions": "2c1a2ccedc943cbf",
    "create_append_only_trigger": "dc618ed55f603517",
    "drop_append_only_trigger": "d28e6cfba58c4c69",
    "run_python": "cc4124b05d71b624",
    "sync_type_table": "4efca9812e8b6b06",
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
