"""Unit tests for squash lifecycle ops, diff guards, replay cascades, and surface trim."""

from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._plan as pgm_plan
from pgdorm import typing as pgt
from pgdorm.enums import IndexMethod, PolicyCmd
from pgdorm.model import IndexAccessMethod
from tests.test_support.dorm import DoorEvent, Dormitory, Region

pytestmark = pytest.mark.unit


def _write_migration_file(
    directory: Path,
    *,
    version: str,
    title: str,
    ops: tuple[pgdm.MigrationOp, ...],
    schema: str = "core",
) -> None:
    plan = pgdm.compile_plan(ops, schema=schema, version=version, title=title)
    (directory / f"{plan.slug}.py").write_text(
        pgdm.render_python_migration(plan),
        encoding="utf-8",
    )


def test_squash_model_diff_rejects_run_python_and_preserves_lifecycle_ops(
    tmp_path: Path,
) -> None:
    desired = pgdm.snapshot_from_tables(Region, Dormitory, DoorEvent, schema="core")
    model_ctx = pgm_plan.SquashModelContext(schema="core", desired_snapshot=desired)

    # 1. Model-diff squash rejects RunPython instead of silently dropping it.
    d_py = tmp_path / "run_python_tip"
    d_py.mkdir()
    _write_migration_file(
        d_py,
        version="20260101_aaaaaa",
        title="init_region",
        ops=(
            pgdm.CreateSchema(schema="core", if_not_exists=True),
            pgdm.CreateTable(table=desired.tables["core.region"]),
        ),
    )
    (d_py / "20260102_aaaaaa_backfill.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "async def _backfill(tx): pass\n"
        "M2 = pgdm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='backfill',\n"
        "    ops=(pgdm.RunPython(name='backfill', fn=_backfill),),\n"
        ")\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="RunPython"):
        pgm_plan.squash_migration_files(d_py, through="20260102_aaaaaa", model_ctx=model_ctx)

    # 2. Model-diff squash without pre-ops preserves trailing partitions and triggers in order.
    d_post = tmp_path / "post_only"
    d_post.mkdir()
    part_op = pgdm.CreatePartitions(
        table=DoorEvent,
        partitions=(
            pgdm.PartitionSpec(
                name="door_event_2026",
                for_values="FROM ('2026-01-01') TO ('2027-01-01')",
            ),
            pgdm.PartitionSpec(name="door_event_default", is_default=True),
        ),
    )
    trg_create = pgdm.CreateAppendOnlyTrigger(table=Region)
    trg_drop = pgdm.DropAppendOnlyTrigger(table=Region)
    _write_migration_file(
        d_post,
        version="20260101_aaaaaa",
        title="init_part_and_trg",
        ops=(
            pgdm.CreateSchema(schema="core", if_not_exists=True),
            pgdm.CreateTable(table=desired.tables["core.region"]),
            part_op,
            trg_create,
        ),
    )
    _write_migration_file(
        d_post,
        version="20260102_aaaaaa",
        title="drop_trg",
        ops=(trg_drop,),
    )
    res_post = pgm_plan.squash_migration_files(
        d_post, through="20260102_aaaaaa", model_ctx=model_ctx
    )
    assert res_post.used_model_diff is True
    squashed_post = pgdm.discover_migrations(d_post)
    assert len(squashed_post) == 1
    assert squashed_post[0].ops[-3:] == (part_op, trg_create, trg_drop)

    # 3. Model-diff squash with CreateCollation orders schema -> collation -> tables -> post ops.
    d_coll = tmp_path / "with_collation"
    d_coll.mkdir()
    coll_op = pgdm.CreateCollation(
        name="ci_name",
        locale="und-u-ks-level2",
        schema="core",
        deterministic=False,
    )
    coll_drop = pgdm.DropCollation(name="ci_name", schema="core")
    _write_migration_file(
        d_coll,
        version="20260101_aaaaaa",
        title="collation_and_table",
        ops=(
            pgdm.CreateSchema(schema="core", if_not_exists=True),
            coll_op,
            pgdm.CreateTable(table=desired.tables["core.region"]),
        ),
    )
    _write_migration_file(
        d_coll,
        version="20260102_aaaaaa",
        title="add_partitions",
        ops=(part_op, trg_create, coll_drop),
    )
    res_coll = pgm_plan.squash_migration_files(
        d_coll, through="20260102_aaaaaa", model_ctx=model_ctx
    )
    assert res_coll.used_model_diff is True
    ops = pgdm.discover_migrations(d_coll)[0].ops
    schema_idx = next(
        i for i, op in enumerate(ops) if isinstance(op, pgdm.CreateSchema) and op.schema == "core"
    )
    coll_idx = ops.index(coll_op)
    first_tbl_idx = next(i for i, op in enumerate(ops) if isinstance(op, pgdm.CreateTable))
    assert schema_idx < coll_idx < first_tbl_idx
    assert ops[-3:] == (part_op, trg_create, coll_drop)


def test_diff_rejects_unsupported_inplace_unlogged_identity_and_collation_changes() -> None:
    def _snap(
        *,
        unlogged: bool = False,
        identity: bool = True,
        collation: str | None = "C",
    ) -> pgdm.SchemaSnapshot:
        return pgdm.SchemaSnapshot(
            schema="core",
            tables={
                "room": pgdm.TableSnapshot(
                    name="room",
                    schema="core",
                    unlogged=unlogged,
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="room_id",
                            pg_type="bigint",
                            primary_key=True,
                            identity=identity,
                        ),
                        pgdm.ColumnSnapshot(
                            name="code",
                            pg_type="text",
                            nullable=False,
                            collation=collation,
                        ),
                    ),
                    primary_key_columns=("room_id",),
                )
            },
        )

    base = _snap()
    with pytest.raises(pgdm.MigrationError, match="changing unlogged"):
        pgdm.diff_snapshots(base, _snap(unlogged=True))
    with pytest.raises(pgdm.MigrationError, match="changing unlogged"):
        pgdm.diff_snapshots(_snap(unlogged=True), base)
    with pytest.raises(pgdm.MigrationError, match="changing identity"):
        pgdm.diff_snapshots(base, _snap(identity=False))
    with pytest.raises(pgdm.MigrationError, match="changing identity"):
        pgdm.diff_snapshots(_snap(identity=False), base)
    for bad_cur, bad_des in (
        (None, "C"),
        ("C", None),
        ("C", "POSIX"),
        ("other.ci_name", "core.ci_name"),
    ):
        with pytest.raises(pgdm.MigrationError, match="changing collation"):
            pgdm.diff_snapshots(_snap(collation=bad_cur), _snap(collation=bad_des))

    # Semantically equivalent collation spellings produce 0 diff ops and equal hashes.
    for left, right in (
        ("C", "pg_catalog.C"),
        ("en-US-x-icu", '"en-US-x-icu"'),
        ("core.ci_name", "ci_name"),
        ("default", None),
        ("other.ci_name", '"other"."ci_name"'),
    ):
        s_left, s_right = _snap(collation=left), _snap(collation=right)
        assert pgdm.diff_snapshots(s_left, s_right) == ()
        assert s_left.canonical_hash() == s_right.canonical_hash()
    assert pgm_catalog.normalize_collation("other.ci_name", table_schema="core") == "other.ci_name"


def test_drop_index_releases_include_where_and_expr_column_deps_and_qualified_target() -> None:
    cur = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "ops.room": pgdm.TableSnapshot(
                name="room",
                schema="ops",
                columns=(
                    pgdm.ColumnSnapshot(name="room_id", pg_type="bigint", primary_key=True),
                    pgdm.ColumnSnapshot(name="code", pg_type="text"),
                    pgdm.ColumnSnapshot(name="inc_col", pg_type="text"),
                    pgdm.ColumnSnapshot(name="flag_col", pg_type="boolean"),
                    pgdm.ColumnSnapshot(name="expr_col", pg_type="text"),
                ),
                indexes=(
                    pgdm.IndexSnapshot(
                        name="ix_inc",
                        columns=("code",),
                        include=("inc_col",),
                    ),
                    pgdm.IndexSnapshot(
                        name="ix_partial",
                        columns=("code",),
                        where_sql="flag_col IS TRUE",
                    ),
                    pgdm.IndexSnapshot(
                        name="ix_expr",
                        columns=("lower_expr",),
                        exprs=("lower(expr_col)",),
                    ),
                ),
            )
        },
    )
    raw_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.DropColumn(table="ops.room", column="inc_col"),
        pgdm.DropColumn(table="ops.room", column="flag_col"),
        pgdm.DropColumn(table="ops.room", column="expr_col"),
        pgdm.DropIndex(table="ops.room", name="ix_inc"),
        pgdm.DropIndex(table="ops.room", name="ix_partial"),
        pgdm.DropIndex(table="ops.room", name="ix_expr"),
    )
    ordered = pgdm.order_ops_by_dependencies(raw_ops, schema="ops", current=cur)
    pos = {
        (op.op_kind, op.name if isinstance(op, pgdm.DropIndex) else op.column): i
        for i, op in enumerate(ordered)
        if isinstance(op, (pgdm.DropIndex, pgdm.DropColumn))
    }
    assert pos[("drop_index", "ix_inc")] < pos[("drop_column", "inc_col")]
    assert pos[("drop_index", "ix_partial")] < pos[("drop_column", "flag_col")]
    assert pos[("drop_index", "ix_expr")] < pos[("drop_column", "expr_col")]

    # Schema-qualified CreateTable.target_table preserves schema across multi-schema drift.
    qualified_tbl = cur.tables["ops.room"]
    bare_tbl = replace(qualified_tbl, schema=None)
    assert pgdm.CreateTable(table=qualified_tbl).target_table == "ops.room"
    assert pgdm.CreateTable(table=bare_tbl).target_table == "room"
    rec = pgdm.SchemaSnapshot(
        schema="core",
        tables={"core.room": replace(qualified_tbl, schema="core")},
    )
    live = pgdm.SchemaSnapshot(
        schema="core",
        tables={
            "core.room": replace(qualified_tbl, schema="core"),
            "ops.room": qualified_tbl,
        },
    )
    drift = pgdm.detect_drift(rec, live)
    assert any(item.kind == "create_table" and item.table == "ops.room" for item in drift.items)


def test_replay_drop_column_cascades_across_indexes_checks_temporals_and_excludes() -> None:
    tbl = pgdm.TableSnapshot(
        name="slot",
        schema="ops",
        columns=(
            pgdm.ColumnSnapshot(name="slot_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="keep_col", pg_type="text"),
            pgdm.ColumnSnapshot(name="drop_col", pg_type="text"),
            pgdm.ColumnSnapshot(name="span", pg_type="tstzrange"),
        ),
        primary_key_columns=("slot_id",),
        checks=(
            pgdm.CheckSnapshot(name="ck_keep", expr_sql="keep_col <> ''"),
            pgdm.CheckSnapshot(name="ck_drop", expr_sql="drop_col <> ''"),
        ),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="uq_keep_span",
                columns=("keep_col",),
                range_column="span",
                is_primary_key=False,
            ),
            pgdm.TemporalSnapshot(
                name="uq_drop_key",
                columns=("drop_col",),
                range_column="span",
                is_primary_key=False,
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(name="ex_keep", elements=(("keep_col", "="), ("span", "&&"))),
            pgdm.ExcludeSnapshot(name="ex_drop_el", elements=(("drop_col", "="), ("span", "&&"))),
            pgdm.ExcludeSnapshot(
                name="ex_drop_where",
                elements=(("keep_col", "="), ("span", "&&")),
                where_sql="drop_col IS NOT NULL",
            ),
        ),
        indexes=(
            pgdm.IndexSnapshot(name="ix_keep", columns=("keep_col",)),
            pgdm.IndexSnapshot(name="ix_drop_inc", columns=("keep_col",), include=("drop_col",)),
            pgdm.IndexSnapshot(
                name="ix_drop_where",
                columns=("keep_col",),
                where_sql="drop_col <> ''",
            ),
            pgdm.IndexSnapshot(
                name="ix_drop_expr",
                columns=("lower_drop",),
                exprs=("lower(drop_col)",),
            ),
        ),
    )
    migs = (
        pgdm.Migration(
            version="20260101_aaaaaa",
            title="create_slot",
            ops=(pgdm.CreateTable(table=tbl),),
        ),
        pgdm.Migration(
            version="20260102_aaaaaa",
            title="drop_col",
            ops=(pgdm.DropColumn(table="ops.slot", column="drop_col"),),
        ),
        pgdm.Migration(
            version="20260103_aaaaaa",
            title="drop_span",
            ops=(pgdm.DropColumn(table="ops.slot", column="span"),),
        ),
    )
    after_col = pgdm.replay_migrations_to_snapshot(migs[:2], schema="ops").tables["slot"]
    assert [c.name for c in after_col.checks] == ["ck_keep"]
    assert [tc.name for tc in after_col.temporal_constraints] == ["uq_keep_span"]
    assert [ex.name for ex in after_col.excludes] == ["ex_keep"]
    assert [ix.name for ix in after_col.indexes] == ["ix_keep"]

    after_span = pgdm.replay_migrations_to_snapshot(migs, schema="ops").tables["slot"]
    assert after_span.temporal_constraints == ()
    assert after_span.excludes == ()


def test_historical_table_preserves_collation_and_index_using_methods() -> None:
    tbl = pgdm.TableSnapshot(
        name="vec_catalog",
        schema="ops",
        columns=(
            pgdm.ColumnSnapshot(
                name="vec_catalog_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="code", pg_type="text", collation="C"),
            pgdm.ColumnSnapshot(name="icu_label", pg_type="text", collation="und-x-icu"),
            pgdm.ColumnSnapshot(name="tags", pg_type="text[]"),
            pgdm.ColumnSnapshot(name="embedding", pg_type="vector(4)"),
        ),
        primary_key_columns=("vec_catalog_id",),
        indexes=(
            pgdm.IndexSnapshot(name="ix_tags_btree", columns=("tags",), using=IndexMethod.BTREE),
            pgdm.IndexSnapshot(name="ix_tags_gin", columns=("tags",), using=IndexMethod.GIN),
            pgdm.IndexSnapshot(name="ix_emb_hnsw", columns=("embedding",), using="hnsw"),
        ),
    )
    hist_cls = pgdm.historical_table(tbl)
    assert hist_cls.__pg_columns__["code"].collation == "C"
    assert hist_cls.__pg_columns__["icu_label"].collation == "und-x-icu"
    ir = hist_cls._to_ir_spec()
    col_coll = {c.name: c.collation for c in ir.columns}
    assert col_coll["code"] == "C"
    assert col_coll["icu_label"] == "und-x-icu"
    idx_methods = {(ix.columns, str(ix.using)) for ix in ir.indexes}
    assert (("tags",), "btree") in idx_methods
    assert (("tags",), "gin") in idx_methods
    assert (("embedding",), "hnsw") in idx_methods
    assert isinstance(IndexAccessMethod("hnsw"), IndexAccessMethod)


def test_migrate_surface_trim_and_sparse_snapshot_serialization() -> None:
    assert len(pgdm.__all__) == 126
    removed = {
        "UnmanagedIndexSnapshot",
        "PolicyCmd",
        "CrossBoundaryFk",
        "DriftItem",
        "DriftReport",
        "MigrationHazard",
        "MigrationPlan",
        "MigrationStep",
    }
    assert not (removed & set(pgdm.__all__))
    for gone in ("UnmanagedIndexSnapshot", "PolicyCmd"):
        assert not hasattr(pgdm, gone)
    # Re-bound for `pgdorm.typing` facade re-export without polluting `pgdorm.migrate.__all__`.
    assert hasattr(pgdm, "CrossBoundaryFk")
    assert hasattr(pgdm, "DriftItem")
    assert pgdm.enums.PolicyCmd is PolicyCmd
    assert pgt.DriftReport is not None
    assert pgt.MigrationHazard is not None
    assert pgt.MigrationPlan is not None
    assert pgt.MigrationStep is not None

    with_preserved = pgdm.TableSnapshot(
        name="audit",
        columns=(pgdm.ColumnSnapshot(name="audit_id", pg_type="bigint", primary_key=True),),
        preserved_constraints=("legacy_ck",),
    )
    assert with_preserved.to_dict()["preserved_constraints"] == ["legacy_ck"]
    assert pgdm.TableSnapshot.from_dict(with_preserved.to_dict()) == with_preserved
