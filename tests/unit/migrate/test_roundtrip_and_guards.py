"""Unit tests for squash lifecycle ops, diff guards, replay cascades, and surface trim."""

from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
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
    ops: tuple[pgm.MigrationOp, ...],
    schema: str = "core",
) -> None:
    plan = pgm.compile_plan(ops, schema=schema, version=version, title=title)
    (directory / f"{plan.slug}.py").write_text(
        pgm.render_python_migration(plan),
        encoding="utf-8",
    )


def test_squash_model_diff_rejects_run_python_and_preserves_lifecycle_ops(
    tmp_path: Path,
) -> None:
    desired = pgm.snapshot_from_tables(Region, Dormitory, DoorEvent, schema="core")
    model_ctx = pgm_plan.SquashModelContext(schema="core", desired_snapshot=desired)

    # 1. Model-diff squash rejects RunPython instead of silently dropping it.
    d_py = tmp_path / "run_python_tip"
    d_py.mkdir()
    _write_migration_file(
        d_py,
        version="20260101_aaaaaa",
        title="init_region",
        ops=(
            pgm.CreateSchema(schema="core", if_not_exists=True),
            pgm.CreateTable(table=desired.tables["core.region"]),
        ),
    )
    (d_py / "20260102_aaaaaa_backfill.py").write_text(
        "import pgdorm.migrate as pgm\n"
        "async def _backfill(tx): pass\n"
        "M2 = pgm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='backfill',\n"
        "    ops=(pgm.RunPython(name='backfill', fn=_backfill),),\n"
        ")\n",
        encoding="utf-8",
    )
    with pytest.raises(pgm.MigrationError, match="RunPython"):
        pgm_plan.squash_migration_files(d_py, through="20260102_aaaaaa", model_ctx=model_ctx)

    # 2. Model-diff squash without pre-ops preserves trailing partitions and triggers in order.
    d_post = tmp_path / "post_only"
    d_post.mkdir()
    part_op = pgm.CreatePartitions(
        table=DoorEvent,
        partitions=(
            pgm.PartitionSpec(
                name="door_event_2026",
                for_values="FROM ('2026-01-01') TO ('2027-01-01')",
            ),
            pgm.PartitionSpec(name="door_event_default", is_default=True),
        ),
    )
    trg_create = pgm.CreateAppendOnlyTrigger(table=Region)
    trg_drop = pgm.DropAppendOnlyTrigger(table=Region)
    _write_migration_file(
        d_post,
        version="20260101_aaaaaa",
        title="init_part_and_trg",
        ops=(
            pgm.CreateSchema(schema="core", if_not_exists=True),
            pgm.CreateTable(table=desired.tables["core.region"]),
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
    squashed_post = pgm.discover_migrations(d_post)
    assert len(squashed_post) == 1
    assert squashed_post[0].ops[-3:] == (part_op, trg_create, trg_drop)

    # 3. Model-diff squash with CreateCollation orders schema -> collation -> tables -> post ops.
    d_coll = tmp_path / "with_collation"
    d_coll.mkdir()
    coll_op = pgm.CreateCollation(
        name="ci_name",
        locale="und-u-ks-level2",
        schema="core",
        deterministic=False,
    )
    coll_drop = pgm.DropCollation(name="ci_name", schema="core")
    _write_migration_file(
        d_coll,
        version="20260101_aaaaaa",
        title="collation_and_table",
        ops=(
            pgm.CreateSchema(schema="core", if_not_exists=True),
            coll_op,
            pgm.CreateTable(table=desired.tables["core.region"]),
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
    ops = pgm.discover_migrations(d_coll)[0].ops
    schema_idx = next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.CreateSchema) and op.schema == "core"
    )
    coll_idx = ops.index(coll_op)
    first_tbl_idx = next(i for i, op in enumerate(ops) if isinstance(op, pgm.CreateTable))
    assert schema_idx < coll_idx < first_tbl_idx
    assert ops[-3:] == (part_op, trg_create, coll_drop)


def test_diff_rejects_unsupported_inplace_unlogged_identity_and_collation_changes() -> None:
    def _snap(
        *,
        unlogged: bool = False,
        identity: bool = True,
        collation: str | None = "C",
    ) -> pgm.SchemaSnapshot:
        return pgm.SchemaSnapshot(
            schema="core",
            tables={
                "room": pgm.TableSnapshot(
                    name="room",
                    schema="core",
                    unlogged=unlogged,
                    columns=(
                        pgm.ColumnSnapshot(
                            name="room_id",
                            pg_type="bigint",
                            primary_key=True,
                            identity=identity,
                        ),
                        pgm.ColumnSnapshot(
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
    with pytest.raises(pgm.MigrationError, match="changing unlogged"):
        pgm.diff_snapshots(base, _snap(unlogged=True))
    with pytest.raises(pgm.MigrationError, match="changing unlogged"):
        pgm.diff_snapshots(_snap(unlogged=True), base)
    with pytest.raises(pgm.MigrationError, match="changing identity"):
        pgm.diff_snapshots(base, _snap(identity=False))
    with pytest.raises(pgm.MigrationError, match="changing identity"):
        pgm.diff_snapshots(_snap(identity=False), base)
    for bad_cur, bad_des in (
        (None, "C"),
        ("C", None),
        ("C", "POSIX"),
        ("other.ci_name", "core.ci_name"),
    ):
        with pytest.raises(pgm.MigrationError, match="changing collation"):
            pgm.diff_snapshots(_snap(collation=bad_cur), _snap(collation=bad_des))

    # Semantically equivalent collation spellings produce 0 diff ops and equal hashes.
    for left, right in (
        ("C", "pg_catalog.C"),
        ("en-US-x-icu", '"en-US-x-icu"'),
        ("core.ci_name", "ci_name"),
        ("default", None),
        ("other.ci_name", '"other"."ci_name"'),
    ):
        s_left, s_right = _snap(collation=left), _snap(collation=right)
        assert pgm.diff_snapshots(s_left, s_right) == ()
        assert s_left.canonical_hash() == s_right.canonical_hash()
    assert pgm_catalog.normalize_collation("other.ci_name", table_schema="core") == "other.ci_name"


def test_drop_index_releases_include_where_and_expr_column_deps_and_qualified_target() -> None:
    cur = pgm.SchemaSnapshot(
        schema="ops",
        tables={
            "ops.room": pgm.TableSnapshot(
                name="room",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="room_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                    pgm.ColumnSnapshot(name="inc_col", pg_type="text"),
                    pgm.ColumnSnapshot(name="flag_col", pg_type="boolean"),
                    pgm.ColumnSnapshot(name="expr_col", pg_type="text"),
                ),
                indexes=(
                    pgm.IndexSnapshot(
                        name="ix_inc",
                        columns=("code",),
                        include=("inc_col",),
                    ),
                    pgm.IndexSnapshot(
                        name="ix_partial",
                        columns=("code",),
                        where_sql="flag_col IS TRUE",
                    ),
                    pgm.IndexSnapshot(
                        name="ix_expr",
                        columns=("lower_expr",),
                        exprs=("lower(expr_col)",),
                    ),
                ),
            )
        },
    )
    raw_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropColumn(table="ops.room", column="inc_col"),
        pgm.DropColumn(table="ops.room", column="flag_col"),
        pgm.DropColumn(table="ops.room", column="expr_col"),
        pgm.DropIndex(table="ops.room", name="ix_inc"),
        pgm.DropIndex(table="ops.room", name="ix_partial"),
        pgm.DropIndex(table="ops.room", name="ix_expr"),
    )
    ordered = pgm.order_ops_by_dependencies(raw_ops, schema="ops", current=cur)
    pos = {
        (op.op_kind, op.name if isinstance(op, pgm.DropIndex) else op.column): i
        for i, op in enumerate(ordered)
        if isinstance(op, (pgm.DropIndex, pgm.DropColumn))
    }
    assert pos[("drop_index", "ix_inc")] < pos[("drop_column", "inc_col")]
    assert pos[("drop_index", "ix_partial")] < pos[("drop_column", "flag_col")]
    assert pos[("drop_index", "ix_expr")] < pos[("drop_column", "expr_col")]

    # Schema-qualified CreateTable.target_table preserves schema across multi-schema drift.
    qualified_tbl = cur.tables["ops.room"]
    bare_tbl = replace(qualified_tbl, schema=None)
    assert pgm.CreateTable(table=qualified_tbl).target_table == "ops.room"
    assert pgm.CreateTable(table=bare_tbl).target_table == "room"
    rec = pgm.SchemaSnapshot(
        schema="core",
        tables={"core.room": replace(qualified_tbl, schema="core")},
    )
    live = pgm.SchemaSnapshot(
        schema="core",
        tables={
            "core.room": replace(qualified_tbl, schema="core"),
            "ops.room": qualified_tbl,
        },
    )
    drift = pgm.detect_drift(rec, live)
    assert any(item.kind == "create_table" and item.table == "ops.room" for item in drift.items)


def test_replay_drop_column_cascades_across_indexes_checks_temporals_and_excludes() -> None:
    tbl = pgm.TableSnapshot(
        name="slot",
        schema="ops",
        columns=(
            pgm.ColumnSnapshot(name="slot_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="keep_col", pg_type="text"),
            pgm.ColumnSnapshot(name="drop_col", pg_type="text"),
            pgm.ColumnSnapshot(name="span", pg_type="tstzrange"),
        ),
        primary_key_columns=("slot_id",),
        checks=(
            pgm.CheckSnapshot(name="ck_keep", expr_sql="keep_col <> ''"),
            pgm.CheckSnapshot(name="ck_drop", expr_sql="drop_col <> ''"),
        ),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="uq_keep_span",
                columns=("keep_col",),
                range_column="span",
                is_primary_key=False,
            ),
            pgm.TemporalSnapshot(
                name="uq_drop_key",
                columns=("drop_col",),
                range_column="span",
                is_primary_key=False,
            ),
        ),
        excludes=(
            pgm.ExcludeSnapshot(name="ex_keep", elements=(("keep_col", "="), ("span", "&&"))),
            pgm.ExcludeSnapshot(name="ex_drop_el", elements=(("drop_col", "="), ("span", "&&"))),
            pgm.ExcludeSnapshot(
                name="ex_drop_where",
                elements=(("keep_col", "="), ("span", "&&")),
                where_sql="drop_col IS NOT NULL",
            ),
        ),
        indexes=(
            pgm.IndexSnapshot(name="ix_keep", columns=("keep_col",)),
            pgm.IndexSnapshot(name="ix_drop_inc", columns=("keep_col",), include=("drop_col",)),
            pgm.IndexSnapshot(
                name="ix_drop_where",
                columns=("keep_col",),
                where_sql="drop_col <> ''",
            ),
            pgm.IndexSnapshot(
                name="ix_drop_expr",
                columns=("lower_drop",),
                exprs=("lower(drop_col)",),
            ),
        ),
    )
    migs = (
        pgm.Migration(
            version="20260101_aaaaaa",
            title="create_slot",
            ops=(pgm.CreateTable(table=tbl),),
        ),
        pgm.Migration(
            version="20260102_aaaaaa",
            title="drop_col",
            ops=(pgm.DropColumn(table="ops.slot", column="drop_col"),),
        ),
        pgm.Migration(
            version="20260103_aaaaaa",
            title="drop_span",
            ops=(pgm.DropColumn(table="ops.slot", column="span"),),
        ),
    )
    after_col = pgm.replay_migrations_to_snapshot(migs[:2], schema="ops").tables["slot"]
    assert [c.name for c in after_col.checks] == ["ck_keep"]
    assert [tc.name for tc in after_col.temporal_constraints] == ["uq_keep_span"]
    assert [ex.name for ex in after_col.excludes] == ["ex_keep"]
    assert [ix.name for ix in after_col.indexes] == ["ix_keep"]

    after_span = pgm.replay_migrations_to_snapshot(migs, schema="ops").tables["slot"]
    assert after_span.temporal_constraints == ()
    assert after_span.excludes == ()


def test_historical_table_preserves_collation_and_index_using_methods() -> None:
    tbl = pgm.TableSnapshot(
        name="vec_catalog",
        schema="ops",
        columns=(
            pgm.ColumnSnapshot(
                name="vec_catalog_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="code", pg_type="text", collation="C"),
            pgm.ColumnSnapshot(name="icu_label", pg_type="text", collation="und-x-icu"),
            pgm.ColumnSnapshot(name="tags", pg_type="text[]"),
            pgm.ColumnSnapshot(name="embedding", pg_type="vector(4)"),
        ),
        primary_key_columns=("vec_catalog_id",),
        indexes=(
            pgm.IndexSnapshot(name="ix_tags_btree", columns=("tags",), using=IndexMethod.BTREE),
            pgm.IndexSnapshot(name="ix_tags_gin", columns=("tags",), using=IndexMethod.GIN),
            pgm.IndexSnapshot(name="ix_emb_hnsw", columns=("embedding",), using="hnsw"),
        ),
    )
    hist_cls = pgm.historical_table(tbl)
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
    assert len(pgm.__all__) == 126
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
    assert not (removed & set(pgm.__all__))
    for gone in ("UnmanagedIndexSnapshot", "PolicyCmd"):
        assert not hasattr(pgm, gone)
    # Re-bound for `pgdorm.typing` facade re-export without polluting `pgdorm.migrate.__all__`.
    assert hasattr(pgm, "CrossBoundaryFk")
    assert hasattr(pgm, "DriftItem")
    assert pgm.enums.PolicyCmd is PolicyCmd
    assert pgt.DriftReport is not None
    assert pgt.MigrationHazard is not None
    assert pgt.MigrationPlan is not None
    assert pgt.MigrationStep is not None

    with_preserved = pgm.TableSnapshot(
        name="audit",
        columns=(pgm.ColumnSnapshot(name="audit_id", pg_type="bigint", primary_key=True),),
        preserved_constraints=("legacy_ck",),
    )
    assert with_preserved.to_dict()["preserved_constraints"] == ["legacy_ck"]
    assert pgm.TableSnapshot.from_dict(with_preserved.to_dict()) == with_preserved
