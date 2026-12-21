"""Mutation-hardening contracts for canonical_hash, partition rebuilds, _replay_state, and diff."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgm
from pgdorm.enums import PartitionStrategy
from pgdorm.migrate.enums import ConstraintKind

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool = False,
    primary_key: bool = False,
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name, pg_type=pg_type, nullable=nullable, primary_key=primary_key
    )


def test_canonical_hash_stays_invariant_to_type_seeds_for_mode_b_interop() -> None:
    # Mode B `upgrade_schema` introspects without Python `TypeTable` classes (`type_seeds=()`),
    # whereas Mode A `sync_schema` populates `type_seeds`. Keeping `canonical_hash()` structural
    # prevents false-positive `snapshot_hash_mismatch` across Mode A <-> Mode B transitions;
    # wiped TypeTable rows are caught separately by `_wiped_type_table_items` and `detect_drift`.
    base_tbl = pgm.TableSnapshot(
        name="status_type",
        schema="core",
        columns=(_col("status_type_id", "integer", primary_key=True), _col("code", "text")),
        primary_key_columns=("status_type_id",),
    )
    snap_empty = pgm.SchemaSnapshot(schema="core", tables={"status_type": base_tbl})
    snap_seeded = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": replace(base_tbl, type_seeds=(("1", "open"), ("2", "closed")))},
    )
    assert snap_empty.canonical_hash() == snap_seeded.canonical_hash()


def test_partition_rebuild_preserves_type_seeds_and_drops_readds_sibling_fks() -> None:
    parent_cur = pgm.TableSnapshot(
        name="status_type",
        schema="core",
        columns=(_col("status_type_id", "integer", primary_key=True), _col("code", "text")),
        primary_key_columns=("status_type_id",),
        type_seeds=(("1", "open"), ("2", "closed")),
    )
    parent_des = replace(
        parent_cur,
        partition_by=pgm.PartitionSnapshot(
            strategy=PartitionStrategy.LIST, columns=("status_type_id",)
        ),
    )
    other_tbl = pgm.TableSnapshot(
        name="other",
        schema="core",
        columns=(_col("other_id", primary_key=True),),
        primary_key_columns=("other_id",),
    )
    fk_unchanged = pgm.FkSnapshot(
        name="fk_child_status",
        columns=("status_type_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
    )
    fk_modified_cur = pgm.FkSnapshot(
        name="fk_child_status_alt",
        columns=("alt_status_id",),
        ref_schema="core",
        ref_table="status_type",
        ref_columns=("status_type_id",),
        on_delete="RESTRICT",
    )
    fk_modified_des = replace(fk_modified_cur, on_delete="CASCADE")
    fk_unrelated = pgm.FkSnapshot(
        name="fk_child_other",
        columns=("other_id",),
        ref_schema="core",
        ref_table="other",
        ref_columns=("other_id",),
    )
    child_cur = pgm.TableSnapshot(
        name="child",
        schema="core",
        columns=(
            _col("child_id", primary_key=True),
            _col("status_type_id", "integer"),
            _col("alt_status_id", "integer"),
            _col("other_id"),
        ),
        primary_key_columns=("child_id",),
        foreign_keys=(fk_unchanged, fk_modified_cur, fk_unrelated),
    )
    child_des = replace(child_cur, foreign_keys=(fk_unchanged, fk_modified_des, fk_unrelated))

    cur = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": parent_cur, "child": child_cur, "other": other_tbl},
    )
    des = pgm.SchemaSnapshot(
        schema="core",
        tables={"status_type": parent_des, "child": child_des, "other": other_tbl},
    )
    ops = pgm.diff_snapshots(cur, des)

    drop_fk_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.DropConstraint)
        and op.table == "child"
        and op.name == "fk_child_status"
        and op.constraint_kind is ConstraintKind.FK
    )
    drop_tbl_i = next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.DropTable) and op.table == "status_type"
    )
    create_tbl_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateTable) and op.table.name == "status_type"
    )
    sync_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.SyncTypeTable)
        and op.table == "status_type"
        and op.seeds == (("1", "open"), ("2", "closed"))
    )
    add_fk_i = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.AddForeignKey)
        and op.table == "child"
        and op.fk.name == "fk_child_status"
    )
    assert drop_fk_i < drop_tbl_i < create_tbl_i < add_fk_i
    assert create_tbl_i < sync_i
    # Modified FK is dropped/re-added once (no duplicate DropConstraint/AddForeignKey)
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgm.DropConstraint) and op.name == "fk_child_status_alt"
        )
        == 1
    )
    assert (
        sum(
            1
            for op in ops
            if isinstance(op, pgm.AddForeignKey) and op.fk.name == "fk_child_status_alt"
        )
        == 1
    )
    # Unrelated FK is untouched
    assert not any(isinstance(op, pgm.DropConstraint) and op.name == "fk_child_other" for op in ops)
