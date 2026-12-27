from dataclasses import replace

import pytest

import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.enums import IndexOrder, PolicyCmd, Privilege
from pgdorm.migrate.enums import GrantTargetKind

pytestmark = pytest.mark.unit


def test_unquote_simple_idents_preserves_sql_types_keywords_and_multiline_literals() -> None:
    expr = "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
    assert pgm_catalog.normalize_sql_expr(expr) == expr
    assert (
        pgm_catalog.normalize_sql_expr('"user" = current_user AND "order" > 0')
        == '"user" = current_user AND "order" > 0'
    )
    assert (
        pgm_catalog.normalize_sql_expr(
            "title   <>\n  'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"
        )
        == "title <> 'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"
    )
    # Double-quoted JSON keys inside single-quoted SQL literals stay byte-for-byte intact.
    assert pgm_catalog.normalize_sql_expr('\'{"kind":"srv"}\'::jsonb') == '\'{"kind":"srv"}\''
    assert (
        pgm_catalog.normalize_sql_expr('"payload" = \'{"kind":"srv"}\'::jsonb')
        == 'payload = \'{"kind":"srv"}\''
    )
    assert (
        pgm_catalog.normalize_sql_expr(
            "\"a'b\" = 'it''s \"quoted\"' AND \"MixedCase\" <> E'foo\\' \"bar\"'"
        )
        == "\"a'b\" = 'it''s \"quoted\"' AND \"MixedCase\" <> E'foo\\' \"bar\"'"
    )
    assert pgm_catalog.normalize_sql_expr("plain_col > 0") == "plain_col > 0"


def test_extension_type_and_opclass_canonicalization_across_schemas() -> None:
    assert pgm_catalog.split_type_schema("public.vector(384)") == ("public", "vector(384)")
    assert pgm_catalog.split_type_schema('"public".vector(384)') == ("public", "vector(384)")
    assert pgm_catalog.split_type_schema("numeric(10,2)") == (None, "numeric(10,2)")
    assert pgm_catalog.split_type_schema("vector(384)") == (None, "vector(384)")

    assert pgm_catalog.is_builtin_pg_type("bigint") is True
    assert pgm_catalog.is_builtin_pg_type("pg_catalog.text[]") is True
    assert pgm_catalog.is_builtin_pg_type("timestamp(3) with time zone") is True
    assert pgm_catalog.is_builtin_pg_type("vector(384)") is False
    assert pgm_catalog.is_builtin_pg_type("public.vector(384)[]") is False

    assert pgm_catalog.normalize_opclass(None) is None
    assert pgm_catalog.normalize_opclass("public.vector_cosine_ops", table_schema="vault") == (
        "vector_cosine_ops"
    )
    assert pgm_catalog.normalize_opclass("pg_catalog.varchar_pattern_ops") == "varchar_pattern_ops"
    assert pgm_catalog.normalize_opclass("ext.custom_ops", table_schema="vault") == (
        "ext.custom_ops"
    )
    assert (
        pgm_catalog.normalize_opclass(
            "ext.custom_ops", table_schema="vault", extra_schemas=frozenset({"ext"})
        )
        == "custom_ops"
    )

    assert pgm_catalog.can_canon_index_opclasses(
        ("public.gin_trgm_ops",), has_pg_trgm=False, using="gin"
    ) is (False)
    assert pgm_catalog.can_canon_index_opclasses(
        ("public.gin_trgm_ops",), has_pg_trgm=True, using="gin"
    ) is (True)

    # Non-public schema table: unqualified extension type & qualified HNSW opclasses match live PG.
    live_tbl = pgdm.TableSnapshot(
        name="embedding",
        schema="vault",
        columns=(
            pgdm.ColumnSnapshot(name="embedding_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="v", pg_type="public.vector(384)"),
            pgdm.ColumnSnapshot(name="vs", pg_type="public.vector(384)[]"),
            pgdm.ColumnSnapshot(name="mood", pg_type="vault.mood"),
        ),
        primary_key_columns=("embedding_id",),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_embedding_v_cos",
                columns=("v",),
                using="hnsw",
                opclasses=("vector_cosine_ops",),
                storage_params=(("ef_construction", "64"), ("m", "16")),
            ),
        ),
    )
    des_tbl = pgdm.TableSnapshot(
        name="embedding",
        schema="vault",
        columns=(
            pgdm.ColumnSnapshot(name="embedding_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="v", pg_type="vector(384)"),
            pgdm.ColumnSnapshot(name="vs", pg_type="vector(384)[]"),
            pgdm.ColumnSnapshot(name="mood", pg_type="mood"),
        ),
        primary_key_columns=("embedding_id",),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_embedding_v_cos",
                columns=("v",),
                using="hnsw",
                opclasses=("public.vector_cosine_ops",),
                storage_params=(("ef_construction", "64"), ("m", "16")),
            ),
        ),
    )
    live_snap = pgdm.SchemaSnapshot(
        schema="vault", schemas=("vault",), tables={"embedding": live_tbl}, extensions=("vector",)
    )
    des_snap = pgdm.SchemaSnapshot(
        schema="vault", schemas=("vault",), tables={"embedding": des_tbl}, extensions=("vector",)
    )
    assert live_snap.canonical_hash() == des_snap.canonical_hash()
    assert pgdm.diff_snapshots(live_snap, des_snap) == ()
    assert pgdm.detect_drift(des_snap, live_snap).in_sync

    # Genuine changes still emit DDL: dimension, explicit schema, array rank, and opclass.
    changed_tbl = pgdm.TableSnapshot(
        name="embedding",
        schema="vault",
        columns=(
            pgdm.ColumnSnapshot(name="embedding_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="v", pg_type="vector(768)"),
            pgdm.ColumnSnapshot(name="vs", pg_type="vector(384)"),
            pgdm.ColumnSnapshot(name="mood", pg_type="public.mood"),
        ),
        primary_key_columns=("embedding_id",),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_embedding_v_cos",
                columns=("v",),
                using="hnsw",
                opclasses=("public.vector_ip_ops",),
                storage_params=(("ef_construction", "64"), ("m", "16")),
            ),
        ),
    )
    changed_ops = pgdm.diff_snapshots(
        live_snap,
        pgdm.SchemaSnapshot(
            schema="vault",
            schemas=("vault",),
            tables={"embedding": changed_tbl},
            extensions=("vector",),
        ),
    )
    altered_cols = {op.column for op in changed_ops if isinstance(op, pgdm.AlterColumnType)}
    assert altered_cols == {"v", "vs", "mood"}
    assert any(isinstance(op, pgdm.DropIndex) for op in changed_ops)
    assert any(isinstance(op, pgdm.CreateIndex) for op in changed_ops)


def test_normalize_pg_type_quotes_char_time_and_numeric() -> None:
    snap = pgdm.TableSnapshot(
        name="t",
        columns=(
            pgdm.ColumnSnapshot(name="a", pg_type='"Role"'),
            pgdm.ColumnSnapshot(name="b", pg_type='"MySchema"."Role"[]'),
            pgdm.ColumnSnapshot(name="c", pg_type="char(5)"),
            pgdm.ColumnSnapshot(name="d", pg_type="bpchar(10)"),
            pgdm.ColumnSnapshot(name="e", pg_type="time"),
            pgdm.ColumnSnapshot(name="f", pg_type="timetz"),
            pgdm.ColumnSnapshot(name="g", pg_type="timestamp(3)"),
            pgdm.ColumnSnapshot(name="h", pg_type="timestamptz(6)"),
            pgdm.ColumnSnapshot(name="i", pg_type="time(2) with time zone"),
            pgdm.ColumnSnapshot(name="j", pg_type="numeric(10)"),
        ),
    )
    rt = pgdm.TableSnapshot.from_dict(snap.to_dict())
    cmap = {c.name: c.pg_type for c in rt.columns}
    assert cmap == {
        "a": '"Role"',
        "b": '"MySchema"."Role"[]',
        "c": "character(5)",
        "d": "character(10)",
        "e": "time without time zone",
        "f": "time with time zone",
        "g": "timestamp(3) without time zone",
        "h": "timestamp(6) with time zone",
        "i": "time(2) with time zone",
        "j": "numeric(10,0)",
    }


def test_unbounded_varchar_to_text_is_safe_widening() -> None:
    op = pgdm.AlterColumnType(
        table="item", column="label", old_type="character varying", new_type="text"
    )
    plan = pgdm.compile_plan((op,), schema="public", version="20261203_aaaaaa", title="widen")
    assert plan.hazards == ()
    assert plan.steps[0].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE


def test_diff_check_matches_raw_desired_when_reparse_diverges() -> None:
    raw_expr = (
        "(lifecycle_stage)::text = ANY "
        "((ARRAY['active'::character varying, 'deleted'::character varying])::text[])"
    )
    reparsed_expr = (
        "(lifecycle_stage)::text = ANY "
        "(ARRAY[('active'::character varying)::text, ('deleted'::character varying)::text])"
    )
    col = pgdm.ColumnSnapshot(name="experiment_id", pg_type="integer", primary_key=True)
    chk_name = "experiments_lifecycle_stage_check"
    cur = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgdm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgdm.CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    des = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgdm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgdm.CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    canon_des = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgdm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgdm.CheckSnapshot(name=chk_name, expr_sql=reparsed_expr),),
            )
        },
    )
    assert pgdm.diff_snapshots(cur, des, canonical_desired=canon_des) == ()


def test_pk_drift_and_preserved_pk_diff_branches() -> None:
    cur = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgdm.TableSnapshot(
                name="w",
                columns=(
                    pgdm.ColumnSnapshot(name="a", pg_type="integer", primary_key=True),
                    pgdm.ColumnSnapshot(name="b", pg_type="integer"),
                ),
                primary_key_columns=("a",),
                primary_key_name="w_pkey",
            )
        },
    )
    des_no_pk = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgdm.TableSnapshot(
                name="w",
                columns=(
                    pgdm.ColumnSnapshot(name="a", pg_type="integer"),
                    pgdm.ColumnSnapshot(name="b", pg_type="integer"),
                ),
                preserved_constraints=("w_pkey",),
            )
        },
    )
    assert pgdm.diff_snapshots(cur, des_no_pk) == ()

    des_moved = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgdm.TableSnapshot(
                name="w",
                columns=(
                    pgdm.ColumnSnapshot(name="a", pg_type="integer"),
                    pgdm.ColumnSnapshot(name="b", pg_type="integer", primary_key=True),
                ),
                primary_key_columns=("b",),
                primary_key_name="w_pkey",
            )
        },
    )
    ops = pgdm.diff_snapshots(cur, des_moved)
    assert any(isinstance(op, pgdm.DropConstraint) and op.constraint_kind == "pk" for op in ops)
    assert any(isinstance(op, pgdm.AddPrimaryKey) and op.columns == ("b",) for op in ops)

    # Temporal PK tables skip regular PK diffing.
    temp_tbl = pgdm.TableSnapshot(
        name="t",
        columns=(
            pgdm.ColumnSnapshot(name="t_id", pg_type="bigint"),
            pgdm.ColumnSnapshot(name="span", pg_type="daterange"),
        ),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="t_pkey", columns=("t_id",), range_column="span", is_primary_key=True
            ),
        ),
    )
    temp_snap = pgdm.SchemaSnapshot(schema="public", tables={"t": temp_tbl})
    assert pgdm.diff_snapshots(temp_snap, temp_snap) == ()


def test_drop_constraint_and_identity_add_hazards() -> None:
    ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.DropConstraint(
            table="memo", name="memo_staff_fkey", constraint_kind=pgdm.enums.ConstraintKind.FK
        ),
        pgdm.AddColumn(
            table="memo",
            column=pgdm.ColumnSnapshot(
                name="memo_id", pg_type="bigint", primary_key=True, identity=True
            ),
        ),
    )
    plan = pgdm.compile_plan(ops, schema="public", version="20261203_aaaaaa", title="hazards")
    codes = {h.code for h in plan.hazards}
    assert "drop_constraint" in codes
    assert "add_identity_column_rewrite" in codes


def test_canonical_hash_matches_catalog_equivalent_snapshots_and_rejects_drift() -> None:
    """Catalog-equivalent code/live representations hash identically; real diffs change hash."""
    desired_tbl = pgdm.TableSnapshot(
        name="item",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(
                name="item_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
                not_null_constraint="nn__item__item_id",
            ),
            pgdm.ColumnSnapshot(
                name="code",
                pg_type="text",
                not_null_constraint="nn__item__code",
                default_sql="COALESCE(label, 'KeepCase')",
                server_managed=True,
            ),
            pgdm.ColumnSnapshot(
                name="label",
                pg_type="text",
                nullable=True,
            ),
            pgdm.ColumnSnapshot(
                name="upper_code",
                pg_type="text",
                generated_expr="UPPER(code)",
                generated_stored=False,
                not_null_constraint="nn__item__upper_code",
            ),
            pgdm.ColumnSnapshot(
                name="created_at",
                pg_type="timestamptz(6)",
                not_null_constraint="nn__item__created_at",
                default_sql="CURRENT_TIMESTAMP",
                server_managed=True,
            ),
            pgdm.ColumnSnapshot(
                name="slots",
                pg_type="time(6) without time zone[]",
                nullable=True,
            ),
        ),
        primary_key_columns=("item_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_parent",
                columns=("item_id",),
                ref_schema="public",
                ref_table="item",
                ref_columns=("item_id",),
                on_delete="cascade",
            ),
            pgdm.FkSnapshot(
                name="fk_label",
                columns=("label",),
                ref_schema=None,
                ref_table="item",
                ref_columns=("code",),
                on_delete='set null ("MyCol")',
            ),
            pgdm.FkSnapshot(
                name="fk_noop",
                columns=("code",),
                ref_schema="public",
                ref_table="item",
                ref_columns=("code",),
                on_delete="",
            ),
        ),
        checks=(
            pgdm.CheckSnapshot(name="chk_code", expr_sql="LENGTH(code) > 0 AND code <> 'KeepCase'"),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_code",
                elements=(("code", "="),),
                where_sql="CODE IS NOT NULL",
            ),
        ),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_expr",
                columns=("expr_code_slug", "code"),
                column_orders=(IndexOrder.ASC, IndexOrder.ASC),
                exprs=("COALESCE(label, 'KeepCase')", None),
                where_sql="CODE <> 'Skip'",
            ),
            pgdm.IndexSnapshot(
                name="ix_plain",
                columns=("code", "label"),
                column_orders=(IndexOrder.ASC, IndexOrder.ASC),
                exprs=(None, None),
            ),
        ),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="p_read",
                cmd=PolicyCmd.ALL,
                roles=("app_user",),
                using_sql="CODE <> 'Secret' OR TRUE",
                with_check_sql="CODE IS NOT NULL AND TRUE",
            ),
        ),
    )
    live_tbl = replace(
        desired_tbl,
        schema=None,
        columns=(
            pgdm.ColumnSnapshot(
                name="item_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
                not_null_constraint="item_item_id_not_null",
            ),
            pgdm.ColumnSnapshot(
                name="code",
                pg_type="text",
                not_null_constraint="item_code_not_null",
                default_sql="coalesce(label, 'KeepCase')",
                server_managed=False,
            ),
            pgdm.ColumnSnapshot(
                name="label",
                pg_type="text",
                nullable=True,
            ),
            pgdm.ColumnSnapshot(
                name="upper_code",
                pg_type="text",
                generated_expr="upper(code)",
                generated_stored=False,
                not_null_constraint="item_upper_code_not_null",
            ),
            pgdm.ColumnSnapshot(
                name="created_at",
                pg_type="timestamp with time zone",
                not_null_constraint="item_created_at_not_null",
                default_sql="now()",
                server_managed=False,
            ),
            pgdm.ColumnSnapshot(
                name="slots",
                pg_type="time without time zone[]",
                nullable=True,
            ),
        ),
        foreign_keys=(
            replace(desired_tbl.foreign_keys[0], ref_schema=None, on_delete="CASCADE"),
            replace(
                desired_tbl.foreign_keys[1], ref_schema="public", on_delete='SET NULL ("MyCol")'
            ),
            replace(desired_tbl.foreign_keys[2], on_delete=None),
        ),
        checks=(
            pgdm.CheckSnapshot(name="chk_code", expr_sql="length(code) > 0 and code <> 'KeepCase'"),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_code",
                elements=(("code", "="),),
                where_sql="code is not null",
            ),
        ),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_expr",
                columns=("expr_pg_slug", "code"),
                exprs=("coalesce(label, 'KeepCase')", None),
                where_sql="code <> 'Skip'",
            ),
            pgdm.IndexSnapshot(
                name="ix_plain",
                columns=("code", "label"),
            ),
        ),
        policies=(
            pgdm.PolicySnapshot(
                name="p_read",
                cmd=PolicyCmd.ALL,
                roles=("app_user",),
                using_sql="code <> 'Secret' or true",
                with_check_sql="code is not null and true",
            ),
        ),
    )
    desired_snap = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": desired_tbl},
        extensions=(),
        roles=(pgdm.RoleSnapshot(name="app_user"),),
        grants=(
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.TABLE,
                schema="public",
                table="item",
                privileges=(Privilege.ALL,),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="public",
                privileges=(Privilege.ALL,),
            ),
        ),
    )
    live_snap = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": live_tbl},
        extensions=("plpgsql",),
        roles=(pgdm.RoleSnapshot(name="app_user"),),
        grants=(
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.TABLE,
                schema="public",
                table="item",
                privileges=(Privilege.SELECT, Privilege.INSERT, Privilege.UPDATE, Privilege.DELETE),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.TABLE,
                schema="public",
                table="item",
                privileges=(Privilege.REFERENCES, Privilege.TRIGGER, Privilege.TRUNCATE),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="public",
                privileges=(Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE),
            ),
        ),
    )
    assert pgdm.diff_snapshots(live_snap, desired_snap) == ()
    assert live_snap.canonical_hash() == desired_snap.canonical_hash()

    # Real schema/literal differences MUST change the canonical hash.
    base_hash = live_snap.canonical_hash()
    mutated_literal = replace(
        live_tbl,
        checks=(
            pgdm.CheckSnapshot(name="chk_code", expr_sql="length(code) > 0 and code <> 'keepcase'"),
        ),
    )
    mutated_prec = replace(
        live_tbl,
        columns=tuple(
            replace(c, pg_type="timestamptz(3)") if c.name == "created_at" else c
            for c in live_tbl.columns
        ),
    )
    mutated_expr = replace(
        live_tbl,
        indexes=(
            replace(live_tbl.indexes[0], exprs=("coalesce(label, 'Other')", None)),
            live_tbl.indexes[1],
        ),
    )
    for bad_snap in (
        replace(live_snap, tables={"item": mutated_literal}),
        replace(live_snap, tables={"item": mutated_prec}),
        replace(live_snap, tables={"item": mutated_expr}),
        replace(live_snap, roles=()),
        replace(live_snap, extensions=("pg_trgm",)),
    ):
        assert bad_snap.canonical_hash() != base_hash

    # Standard SQL single-quoted literals do not treat backslash as an escape character.
    import importlib

    norm_mod = importlib.import_module("pgdorm.migrate._catalog._norm_types")
    assert norm_mod.next_quoted_end("'a\\' AND b = 1", 0) == 4
    assert norm_mod.split_top_level_commas("'a\\', 'b'") == ["'a\\'", "'b'"]
