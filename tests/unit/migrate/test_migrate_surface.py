from datetime import date
from typing import Any, cast

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm


class TagEnumType(pg.TypeTable, schema="public"):
    ONE = 1
    TWO = 2


TagEnum = TagEnumType


class SampleEntity(pg.Table, schema="public"):
    sample_entity_id: pg.Col[int] = pg.pk(default=pg.identity())
    label: pg.Col[str] = pg.col(default="x")
    note: pg.Col[str | None] = pg.col(default=None)


async def _noop_python_op(_tx: pg.Transaction) -> None:
    return None


def test_compile_plan_render_and_op_helpers_exhaustive() -> None:
    col_id = pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True)
    col_name = pgm.ColumnSnapshot(name="name", pg_type="character varying(50)", nullable=True)
    col_vol = pgm.ColumnSnapshot(name="uid", pg_type="uuid", default_sql="gen_random_uuid()")
    col_gen = pgm.ColumnSnapshot(
        name="upper_name", pg_type="text", generated_expr="upper(name)", generated_stored=True
    )
    fk_snap = pgm.FkSnapshot(
        name="fk_item_parent",
        columns=("parent_id",),
        ref_table="parent",
        ref_columns=("parent_id",),
        on_delete=pg.enums.OnDelete.CASCADE,
    )
    uq_snap = pgm.UniqueSnapshot(name="uq_item_name", columns=("name",))
    chk_snap = pgm.CheckSnapshot(name="chk_item_name", expr_sql="name <> ''")
    tc_snap = pgm.TemporalSnapshot(
        name="pk_item_span", columns=("item_id",), range_column="span", is_primary_key=True
    )
    idx_snap = pgm.IndexSnapshot(name="idx_item_name", columns=("name",), unique=False)
    part_snap = pgm.PartitionSnapshot(strategy="RANGE", columns=("day_key",))
    tbl_snap = pgm.TableSnapshot(
        name="item",
        columns=(col_id, col_name),
        foreign_keys=(fk_snap,),
        unique_constraints=(uq_snap,),
        checks=(chk_snap,),
        temporal_constraints=(tc_snap,),
        indexes=(idx_snap,),
        partition_by=part_snap,
        type_seeds=(("1", "one"),),
    )

    # Round-trip all snapshot to_dict / from_dict & helper properties
    schema_snap = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "item": tbl_snap,
            "bad": pgm.TableSnapshot(
                name="bad",
                columns=(
                    pgm.ColumnSnapshot(
                        name="x",
                        pg_type="text",
                        nullable=False,
                        not_null_constraint="bad_x_not_null",
                        not_null_validated=False,
                    ),
                ),
                indexes=(pgm.IndexSnapshot(name="idx_bad", columns=("x",), valid=False),),
            ),
        },
    )
    roundtrip = pgm.SchemaSnapshot.from_dict(schema_snap.to_dict())
    assert roundtrip.tables["item"].name == "item"
    assert schema_snap.invalid_indexes == (("bad", "idx_bad"),)
    assert schema_snap.unvalidated_constraints == (("bad", "bad_x_not_null"),)
    assert pgm.HazardLevel.DESTRUCTIVE.label == "destructive"
    assert pgm.LockMode.SHARE_UPDATE_EXCLUSIVE.label == "SHARE UPDATE EXCLUSIVE"

    # Exercise normalize_sql_expr via legacy_where / snapshot_from_tables and typed create_index
    class NormWhere(pg.Table, schema="public"):
        norm_where_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.label, where=pgm.legacy_where("((CURRENT_TIMESTAMP))")),
                pg.Index(cls.label, unique=True, where=pgm.legacy_where("(a = 1) AND (b = 2)")),
            )

    nw_snap = pgm.snapshot_from_tables(NormWhere, schema="app").tables["norm_where"]
    assert nw_snap.indexes[0].where_sql == "now()"
    assert nw_snap.indexes[1].where_sql == "(a = 1) AND (b = 2)"
    ci_typed = pgm.create_index(SampleEntity, SampleEntity.label, where=SampleEntity.label != "")
    assert ci_typed.index.where_sql is not None
    with pytest.raises(TypeError, match=r"pg\.Expr\[bool\]"):
        pgm.create_index(SampleEntity, SampleEntity.label, where=cast(Any, "label <> ''"))

    class ChildSetNull(pg.Table, schema="public"):
        child_set_null_id: pg.Col[int] = pg.pk(default=pg.identity())
        sample_entity_id: pg.Col[int | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    local_refs=(cls.sample_entity_id,),
                    ref_cols=(SampleEntity.sample_entity_id,),
                    on_delete=pg.SetNull(cls.sample_entity_id),
                ),
            )

    sn = pgm.snapshot_from_tables(SampleEntity, ChildSetNull, schema="app")
    assert "child_set_null" in sn.tables

    # Custom error attributes
    hz = pgm.MigrationHazard(level=pgm.HazardLevel.BREAKING, code="c", message="m")
    assert pgm.UnsafeMigrationError("u", hazards=(hz,)).hazards == (hz,)
    dr = pgm.DriftReport(schema="app", items=())
    assert pgm.DriftError("d", report=dr).report is dr

    # Op constructors (both Table/Col and string forms)
    assert pgm.drop_column(SampleEntity, SampleEntity.note).column == "note"
    assert pgm.rename_column(SampleEntity, old=SampleEntity.note, new="memo").new_name == "memo"
    assert pgm.rename_table(old=SampleEntity, new="sample_entity_v2").new_name == "sample_entity_v2"
    assert pgm.set_not_null(SampleEntity.note).column == "note"
    assert pgm.drop_not_null(SampleEntity.label).column == "label"
    assert pgm.add_unique(SampleEntity, SampleEntity.label).unique.columns == ("label",)
    assert (
        pgm.add_check(SampleEntity, SampleEntity.label != "", name="chk_lbl").table
        == "sample_entity"
    )
    assert pgm.create_schema("s1").schema == "s1"
    assert pgm.drop_schema("s1", cascade=True).cascade is True
    assert pgm.enable_rls(SampleEntity, force=True).force is True
    assert (
        pgm.create_policy(
            SampleEntity,
            name="p1",
            using=pg.lit(True),
            with_check=SampleEntity.label != "",
        ).name
        == "p1"
    )
    assert pgm.grant_schema("s1", role="app_role").role == "app_role"
    assert pgm.analyze_table(SampleEntity).table == "sample_entity"
    assert pgm.sync_type_table(TagEnumType).seeds == (("1", "one"), ("2", "two"))
    with pytest.raises(ValueError, match=r"not a pg\.TypeTable"):
        pgm.sync_type_table(SampleEntity)

    # Immutable TypeTable (id, code) contract: updating an existing id's code is rejected
    tt_old = pgm.TableSnapshot(
        name="tag_enum_type",
        columns=(
            pgm.ColumnSnapshot(name="tag_enum_type_id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        type_seeds=(("1", "one"), ("2", "two")),
    )
    tt_bad = pgm.TableSnapshot(
        name="tag_enum_type",
        columns=tt_old.columns,
        type_seeds=(("1", "renamed"), ("2", "two")),
    )
    with pytest.raises(pg.SchemaLintError, match="immutable"):
        pgm.diff_snapshots(
            pgm.SchemaSnapshot(schema="public", tables={"tag_enum_type": tt_old}),
            pgm.SchemaSnapshot(schema="public", tables={"tag_enum_type": tt_bad}),
        )
    with pytest.raises(pg.SchemaLintError, match="immutable"):
        pgm.SyncTypeTable(
            table="tag_enum_type",
            pk_column="tag_enum_type_id",
            pk_pg_type="integer",
            seeds=(("1", "renamed"), ("2", "two")),
        ).apply(pgm.SchemaSnapshot(schema="public", tables={"tag_enum_type": tt_old}))

    all_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.CreateSchema(schema="app"),
        pgm.CreateTable(table=tbl_snap, defer_fks=()),
        pgm.AddColumn(
            table="item",
            column=pgm.ColumnSnapshot(name="extra_new", pg_type="text", nullable=True),
        ),
        pgm.RenameTable(old_name="item", new_name="item_v2"),
        pgm.AddColumn(table="existing", column=col_vol),
        pgm.AddColumn(table="existing", column=col_gen),
        pgm.AddColumn(
            table="existing",
            column=pgm.ColumnSnapshot(
                name="virt_gen",
                pg_type="text",
                generated_expr="lower(name)",
                generated_stored=False,
            ),
        ),
        pgm.DropColumn(table="existing", column="old_c"),
        pgm.RenameColumn(table="existing", old_name="a", new_name="b"),
        pgm.AlterColumnType(table="existing", column="c1", old_type="varchar(20)", new_type="text"),
        pgm.AlterColumnType(
            table="existing", column="c2", old_type="varchar(20)", new_type="varchar(50)"
        ),
        pgm.AlterColumnType(
            table="existing", column="c3", old_type="numeric(10,2)", new_type="numeric"
        ),
        pgm.AlterColumnType(
            table="existing", column="c4", old_type="numeric(10,2)", new_type="numeric(12,2)"
        ),
        pgm.AlterColumnType(table="existing", column="c5", old_type=None, new_type="bigint"),
        pgm.AlterColumnType(table="existing", column="c6", old_type="text", new_type="text"),
        pgm.AlterColumnExpression(
            table="existing", column="g", old_expr="a", new_expr="b", stored=True
        ),
        pgm.AddColumnIdentity(table="existing", column="id"),
        pgm.DropColumnIdentity(table="existing", column="id"),
        pgm.AddTemporalConstraint(table="existing", temporal=tc_snap),
        pgm.SetColumnDefault(table="existing", column="c1", default_sql="'x'"),
        pgm.DropColumnDefault(table="existing", column="c1"),
        pgm.SetNotNull(table="existing", column="c1"),
        pgm.DropNotNull(table="existing", column="c1"),
        pgm.AddForeignKey(table="existing", fk=fk_snap),
        pgm.AddCheck(table="existing", check=chk_snap),
        pgm.AddUnique(table="existing", unique=uq_snap),
        pgm.DropConstraint(table="existing", name="old_con"),
        pgm.ValidateConstraint(table="existing", name="fk_item_parent"),
        pgm.CreateIndex(table="existing", index=idx_snap),
        pgm.DropIndex(table="existing", name="idx_item_name"),
        pgm.SyncTypeTable(
            table="tag_enum_type",
            pk_column="tag_enum_type_id",
            pk_pg_type="integer",
            seeds=(("1", "one"),),
        ),
        pgm.SyncTypeTable(
            table="uuid_enum_type",
            pk_column="uuid_enum_type_id",
            pk_pg_type="uuid",
            seeds=(("11111111-1111-1111-1111-111111111111", "u1"),),
        ),
        pgm.SyncTypeTable(
            table="empty_type",
            pk_column="empty_type_id",
            pk_pg_type="text",
            seeds=(),
        ),
        pgm.AnalyzeTable(table="existing"),
        pgm.EnableRls(table="existing", force=True),
        pgm.CreatePolicy(table="existing", name="pol_" + "x" * 70, using_sql="true"),
        pgm.GrantSchema(schema="app", role="app_role", scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.RunPython(name="backfill", fn=_noop_python_op, target_table="existing"),
        pgm.DropTable(table="existing", cascade=True),
        pgm.DropSchema(schema="app", cascade=True),
    )

    plan_online = pgm.compile_plan(
        all_ops, schema="app", version="20261203_aaaaaa", title="all", online=True
    )
    assert not plan_online.is_empty
    assert plan_online.has_destructive
    assert plan_online.has_breaking
    assert any(s.sql is None for s in plan_online.steps)  # PythonAction
    assert any(
        s.sql is not None and "ON CONFLICT" in s.sql for s in plan_online.steps
    )  # QueryAction
    assert any(h.code == "identifier_too_long" for h in plan_online.hazards)

    # Offline compilation covers non-concurrent / single-phase branches of _ddl_ops.py
    plan_offline = pgm.compile_plan(
        (
            pgm.SetNotNull(table="existing", column="c1"),
            pgm.AddForeignKey(table="existing", fk=fk_snap),
            pgm.AddCheck(table="existing", check=chk_snap),
            pgm.AddUnique(table="existing", unique=uq_snap),
            pgm.CreateIndex(table="existing", index=idx_snap),
            pgm.DropIndex(table="existing", name="idx_item_name"),
            pgm.EnableRls(table="existing", force=False),
            pgm.SyncTypeTable(
                table="str_type",
                pk_column="str_type_id",
                pk_pg_type="text",
                seeds=(("k", "v"),),
                prune=True,
            ),
        ),
        schema="app",
        online=False,
    )
    assert len(plan_offline.steps) == 9

    # Render Python migration covers every branch in _render.py
    rendered = pgm.render_python_migration(plan_online)
    assert "pgm.CreateSchema(" in rendered
    assert "pgm.DropSchema(" in rendered
    assert "pgm.RunPython(" in rendered


def test_diff_snapshots_edge_cases() -> None:
    # TypeTable new + seed diff + dropped table + col mutations + invalid index + not-null
    cur_t = pgm.TableSnapshot(
        name="t1",
        columns=(
            pgm.ColumnSnapshot(name="t1_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="a", pg_type="integer", default_sql="1", nullable=True),
            pgm.ColumnSnapshot(name="b", pg_type="text", nullable=False),
            pgm.ColumnSnapshot(
                name="c",
                pg_type="text",
                nullable=False,
                not_null_constraint="t1_c_not_null",
                not_null_validated=False,
            ),
            pgm.ColumnSnapshot(name="g_keep", pg_type="text"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_drop", columns=("a",), ref_table="other", ref_columns=("other_id",)
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_drop", columns=("b",)),),
        checks=(pgm.CheckSnapshot(name="chk_same", expr_sql="a > 0", validated=True),),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="tc_keep", columns=("t1_id",), range_column="r", is_primary_key=False
            ),
        ),
        indexes=(pgm.IndexSnapshot(name="idx_invalid", columns=("b",), valid=False),),
        type_seeds=(("1", "one"),),
    )
    des_t = pgm.TableSnapshot(
        name="t1",
        columns=(
            pgm.ColumnSnapshot(name="t1_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="a", pg_type="bigint", default_sql=None, nullable=False),
            pgm.ColumnSnapshot(name="b", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(name="c", pg_type="text", nullable=False),
            pgm.ColumnSnapshot(name="g_keep", pg_type="text"),
            pgm.ColumnSnapshot(
                name="g_new", pg_type="text", generated_expr="upper(b)", generated_stored=False
            ),
        ),
        checks=(pgm.CheckSnapshot(name="chk_same", expr_sql="a > 0", validated=True),),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="tc_keep", columns=("t1_id",), range_column="r", is_primary_key=False
            ),
        ),
        type_seeds=(("1", "one"), ("2", "two")),
    )
    new_type = pgm.TableSnapshot(
        name="role_type",
        columns=(
            pgm.ColumnSnapshot(name="role_type_id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="role_type_code_key", columns=("code",)),),
        type_seeds=(("1", "admin"),),
    )
    no_pk_tbl = pgm.TableSnapshot(
        name="log_row",
        columns=(pgm.ColumnSnapshot(name="msg", pg_type="text"),),
    )
    drop_tbl = pgm.TableSnapshot(
        name="obsolete",
        columns=(pgm.ColumnSnapshot(name="obsolete_id", pg_type="bigint", primary_key=True),),
    )

    cur = pgm.SchemaSnapshot(schema="s", tables={"t1": cur_t, "obsolete": drop_tbl})
    des = pgm.SchemaSnapshot(
        schema="s", tables={"t1": des_t, "role_type": new_type, "log_row": no_pk_tbl}
    )
    ops = pgm.diff_snapshots(cur, des)
    kinds = {op.op_kind for op in ops}
    assert {
        "create_table",
        "sync_type_table",
        "drop_index",
        "add_column",
        "alter_column_type",
        "drop_column_default",
        "set_not_null",
        "drop_not_null",
        "validate_constraint",
        "drop_constraint",
        "drop_table",
    } <= kinds


def test_snapshot_from_dict_and_to_dict_reject_malformed_types() -> None:
    bad_obj: Any = object()
    with pytest.raises(TypeError, match="Unsupported value in migration JSON data"):
        pgm.ColumnSnapshot(name="c", pg_type="text", default_sql=bad_obj).to_dict()

    with pytest.raises(TypeError, match="Expected sequence of strings"):
        pgm.UniqueSnapshot.from_dict({"name": "uq_t", "columns": "not_a_seq"})

    with pytest.raises(TypeError, match="Expected mapping for 'partition_by'"):
        pgm.TableSnapshot.from_dict({"name": "t", "partition_by": "bad"})

    with pytest.raises(TypeError, match="Expected sequence for 'columns'"):
        pgm.TableSnapshot.from_dict({"name": "t", "columns": "bad"})

    with pytest.raises(TypeError, match="Expected mapping for 'columns'"):
        pgm.TableSnapshot.from_dict({"name": "t", "columns": ["not_a_mapping"]})

    with pytest.raises(TypeError, match="Expected sequence for 'type_seeds'"):
        pgm.TableSnapshot.from_dict({"name": "t", "type_seeds": "bad"})

    with pytest.raises(TypeError, match="Expected 2-item pair in 'type_seeds'"):
        pgm.TableSnapshot.from_dict({"name": "t", "type_seeds": [["only_one"]]})

    with pytest.raises(TypeError, match="Expected mapping for 'tables'"):
        pgm.SchemaSnapshot.from_dict({"schema": "public", "tables": ["bad"]})

    with pytest.raises(TypeError, match=r"Expected mapping for \"tables\['t'\]\""):
        pgm.SchemaSnapshot.from_dict({"schema": "public", "tables": {"t": "bad"}})


def test_snapshot_from_tables_covers_all_table_shapes() -> None:
    class MixinSkip(pg.Table, abstract=True):
        pass

    class ReadOnlySkip(pg.Table, read_only=True, schema="public"):
        ro_id: pg.Col[int] = pg.pk()

    class TempSkip(pg.Table, temp=True):
        tmp_id: pg.Col[int] = pg.pk()

    class NoPkTbl(pg.Table, temp=True):
        val: pg.Col[str] = pg.col()

    class PolyRoot(pg.Table, schema="public"):
        poly_root_id: pg.Col[int] = pg.pk(default=pg.identity())
        tag_enum_type_id: pg.Col[TagEnum] = pg.discriminator(TagEnumType)

    class PolyVariant(PolyRoot, variant=TagEnum.ONE):
        extra: pg.Col[str | None] = pg.col(default=None)

    class FullFeatures(pg.Table, schema="public"):
        full_features_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)
        span: pg.Col[pg.Range[date]] = pg.col()
        restrict_sample_entity_id: pg.Col[int] = pg.fk(
            SampleEntity.sample_entity_id, on_delete=pg.enums.OnDelete.RESTRICT
        )
        set_null_sample_entity_id: pg.Col[int | None] = pg.fk(
            SampleEntity.sample_entity_id, on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        covered_sample_entity_id: pg.Col[int] = pg.fk(
            SampleEntity.sample_entity_id, on_delete=pg.enums.OnDelete.NO_ACTION, auto_index=True
        )
        no_idx_sample_entity_id: pg.Col[int] = pg.fk(
            SampleEntity.sample_entity_id, on_delete=pg.enums.OnDelete.CASCADE, auto_index=False
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Unique(cls.code, cls.covered_sample_entity_id),
                pg.TemporalPrimaryKey(cls.full_features_id, cls.span),
                pg.Index(cls.covered_sample_entity_id),
                pg.Index(cls.code, where=cls.code != ""),
            )

    snap = pgm.snapshot_from_tables(
        MixinSkip,
        ReadOnlySkip,
        TempSkip,
        NoPkTbl,
        TagEnumType,
        SampleEntity,
        PolyRoot,
        PolyVariant,
        FullFeatures,
        schema="app",
    )
    assert set(snap.tables) == {
        "tag_enum_type",
        "sample_entity",
        "poly_root",
        "full_features",
    }
    ff = snap.tables["full_features"]
    on_dels = {fk.columns[0]: fk.on_delete for fk in ff.foreign_keys}
    assert on_dels["restrict_sample_entity_id"] == "RESTRICT"
    assert on_dels["set_null_sample_entity_id"] == "SET NULL"
    assert on_dels["covered_sample_entity_id"] is None
    assert on_dels["no_idx_sample_entity_id"] == "CASCADE"
    assert len(ff.temporal_constraints) == 1
    assert any(i.columns == ("code",) and i.where_sql is not None for i in ff.indexes)
    assert len([i for i in ff.indexes if i.columns == ("covered_sample_entity_id",)]) == 1
    assert any(
        i.columns == ("set_null_sample_entity_id",) and i.where_sql is not None for i in ff.indexes
    )
