"""Unit tests for comment canonical hashing, SetComment op, and declarative comment diffing."""

import hashlib
import json
from dataclasses import replace

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._plan import (
    OperationDependency,
    SetComment,
    compute_checksum,
    normalize_migration_ops,
    op_to_dict,
    order_ops_by_dependencies,
)
from pgdorm.migrate.enums import DependencyState
from tests.test_support.dorm import Charge, DoorEvent, Guest, Region, Room, SpeciesType

pytestmark = pytest.mark.unit


def _dep(kind: str, schema: str, table: str, name: str = "") -> OperationDependency:
    return OperationDependency(
        kind=kind, schema=schema, table=table, name=name, state=DependencyState.PRESENT
    )


def test_canonical_hash_preserves_uncommented_and_tracks_comments() -> None:
    # A comment-less table must hash identically to the pre-comment canonical JSON payload
    # (no `"comment"` key emitted when `comment is None`).
    plain_col = pgdm.ColumnSnapshot(
        name="item_id",
        pg_type="bigint",
        nullable=False,
        primary_key=True,
        identity=True,
    )
    plain_tbl = pgdm.TableSnapshot(
        name="item",
        schema="core",
        columns=(plain_col,),
        primary_key_columns=("item_id",),
    )
    plain_snap = pgdm.SchemaSnapshot(schema="core", schemas=("core",), tables={"item": plain_tbl})
    expected_payload = {
        "schemas": ["core"],
        "tables": [
            {
                "schema": "core",
                "name": "item",
                "columns": [
                    {
                        "name": "item_id",
                        "pg_type": "bigint",
                        "nullable": False,
                        "primary_key": True,
                        "identity": True,
                        "default_sql": None,
                        "generated_expr": None,
                        "generated_stored": False,
                    }
                ],
                "primary_key_columns": ["item_id"],
                "foreign_keys": [],
                "unique_constraints": [],
                "checks": [],
                "temporal_constraints": [],
                "indexes": [],
                "partition_by": None,
                "unlogged": False,
            }
        ],
    }
    expected_hash = hashlib.sha256(
        json.dumps(expected_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert plain_snap.canonical_hash() == expected_hash

    base = pgdm.snapshot_from_tables(Region, SpeciesType, schema="core")
    region = base.tables["region"]
    base_hash = base.canonical_hash()

    with_tbl_comment = replace(
        base,
        tables={**base.tables, "region": replace(region, comment="Geographic sales regions.")},
    )
    assert with_tbl_comment.canonical_hash() != base_hash

    updated_cols = tuple(
        replace(c, comment="ISO region code.") if c.name == "code" else c for c in region.columns
    )
    with_col_comment = replace(
        base,
        tables={**base.tables, "region": replace(region, columns=updated_cols)},
    )
    assert with_col_comment.canonical_hash() != base_hash
    assert with_col_comment.canonical_hash() != with_tbl_comment.canonical_hash()

    cleared = replace(
        with_tbl_comment,
        tables={**with_tbl_comment.tables, "region": replace(region, comment=None)},
    )
    assert cleared.canonical_hash() == base_hash


def test_set_comment_op_validation_refs_deps_and_compilation() -> None:
    op_tbl_typed = SetComment(table=Guest, comment="Registered guests.")
    op_tbl_str = SetComment(table="desk.guest", comment="Registered guests.")
    assert op_tbl_typed == op_tbl_str
    assert op_to_dict(op_tbl_typed) == op_to_dict(op_tbl_str)
    assert compute_checksum("20260801_aaaaaa", (op_tbl_typed,)) == compute_checksum(
        "20260801_aaaaaa", (op_tbl_str,)
    )
    assert normalize_migration_ops((op_tbl_typed,)) == (op_tbl_typed,)
    assert op_tbl_typed.requires("core", known_cols_by_table={}) == frozenset(
        {_dep("table", "desk", "guest")}
    )

    op_col_typed = SetComment(table=Guest, column=Guest.email, comment="O'Brien's contact email")
    op_col_str = SetComment(table="desk.guest", column="email", comment="O'Brien's contact email")
    assert op_col_typed == op_col_str
    assert op_col_typed.requires("core", known_cols_by_table={}) == frozenset(
        {_dep("table", "desk", "guest"), _dep("col", "desk", "guest", "email")}
    )

    op_clear_tbl = SetComment(table="guest", schema="desk", comment=None)
    op_clear_col = SetComment(table="guest", schema="desk", column="email", comment=None)
    assert op_clear_tbl.requires("public", known_cols_by_table={}) == frozenset(
        {_dep("table", "desk", "guest")}
    )
    assert op_clear_col.requires("public", known_cols_by_table={}) == frozenset(
        {_dep("table", "desk", "guest"), _dep("col", "desk", "guest", "email")}
    )

    plan = pgdm.compile_plan(
        (op_tbl_typed, op_col_typed, op_clear_tbl, op_clear_col),
        schema="core",
        version="20260801_aaaaaa",
        title="comment_ops",
    )
    assert [s.sql for s in plan.steps] == [
        "COMMENT ON TABLE desk.guest IS 'Registered guests.'",
        "COMMENT ON COLUMN desk.guest.email IS 'O''Brien''s contact email'",
        "COMMENT ON TABLE desk.guest IS NULL",
        "COMMENT ON COLUMN desk.guest.email IS NULL",
    ]
    assert [s.description for s in plan.steps] == [
        "Set comment on guest",
        "Set comment on guest.email",
        "Clear comment on guest",
        "Clear comment on guest.email",
    ]
    for step in plan.steps:
        assert step.lock_mode is pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
        assert step.hazard_level is pgdm.HazardLevel.SAFE
        assert step.transactional is True
        assert step.retry_on_lock_timeout is True

    rendered = pgdm.render_python_migration(plan)
    assert "pgdm.SetComment(" in rendered

    with pytest.raises(ValueError, match="empty string comment"):
        SetComment(table=Guest, comment="")
    with pytest.raises(ValueError, match="NUL bytes"):
        SetComment(table=Guest, column=Guest.email, comment="bad\0text")
    with pytest.raises(pgd.errors.SchemaLintError, match="does not belong"):
        SetComment(table=Room, column=Guest.email, comment="wrong owner")


def test_diff_snapshots_emits_set_comment_for_new_recreated_and_evolved_schemas() -> None:
    # 1. New tables (including TypeTable) emit SetComment ordered after CreateTable
    guest_snap = pgdm.snapshot_from_tables(Guest, schema="desk")
    species_snap = pgdm.snapshot_from_tables(SpeciesType, schema="core")
    species_commented = replace(
        species_snap,
        tables={
            "species_type": replace(
                species_snap.tables["species_type"],
                comment="Supported elephant species.",
                columns=tuple(
                    replace(c, comment="Stable snake_case lookup code.") if c.name == "code" else c
                    for c in species_snap.tables["species_type"].columns
                ),
            )
        },
    )
    empty_desk = pgdm.SchemaSnapshot(schema="desk", tables={})
    new_ops = pgdm.diff_snapshots(empty_desk, guest_snap)
    comment_ops = [op for op in new_ops if isinstance(op, SetComment)]
    assert comment_ops == [
        SetComment(table="desk.guest", comment=Guest.__pg_comment__),
        SetComment(table="desk.guest", column="email", comment=Guest.email.comment),
    ]
    create_idx = next(i for i, op in enumerate(new_ops) if isinstance(op, pgdm.CreateTable))
    first_comment_idx = next(i for i, op in enumerate(new_ops) if isinstance(op, SetComment))
    assert create_idx < first_comment_idx

    tt_ops = pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", tables={}), species_commented)
    assert [op for op in tt_ops if isinstance(op, SetComment)] == [
        SetComment(table="core.species_type", comment="Supported elephant species."),
        SetComment(
            table="core.species_type",
            column="code",
            comment="Stable snake_case lookup code.",
        ),
    ]

    # 2. Changing partition_by on an existing table refuses destructive drop+create
    part_cur = pgdm.snapshot_from_tables(DoorEvent, schema="ops")
    door = part_cur.tables["door_event"]
    door_recreated = replace(
        door,
        partition_by=None,
        comment="Unpartitioned door audit log.",
        columns=tuple(
            replace(c, comment="Event timestamp.") if c.name == "scanned_at" else c
            for c in door.columns
        ),
    )
    with pytest.raises(pgdm.MigrationError, match="Cannot change partitioning"):
        pgdm.diff_snapshots(part_cur, replace(part_cur, tables={"door_event": door_recreated}))

    # Newly created table emits table and column comments after CreateTable
    door_sch = door.schema or "ops"
    empty_ops = pgdm.SchemaSnapshot(schema=door_sch, schemas=(door_sch,), tables={})
    new_ops = pgdm.diff_snapshots(
        empty_ops,
        pgdm.SchemaSnapshot(
            schema=door_sch, schemas=(door_sch,), tables={"door_event": door_recreated}
        ),
    )
    assert [op.op_kind for op in new_ops[:3]] == [
        "create_table",
        "set_comment",
        "set_comment",
    ]
    assert new_ops[1] == SetComment(
        table=f"{door_sch}.door_event", comment="Unpartitioned door audit log."
    )
    assert new_ops[2] == SetComment(
        table=f"{door_sch}.door_event", column="scanned_at", comment="Event timestamp."
    )

    # 3. Newly added regular + generated columns (with and without comments)
    region_cur = pgdm.snapshot_from_tables(Region, schema="core")
    reg_tbl = region_cur.tables["region"]
    reg_added = replace(
        reg_tbl,
        columns=(
            *reg_tbl.columns,
            pgdm.ColumnSnapshot(
                name="summary", pg_type="text", nullable=True, comment="Short region summary."
            ),
            pgdm.ColumnSnapshot(name="notes", pg_type="text", nullable=True),
            pgdm.ColumnSnapshot(
                name="upper_code",
                pg_type="text",
                nullable=False,
                generated_expr="upper(code)",
                generated_stored=False,
                comment="Uppercase code projection.",
            ),
            pgdm.ColumnSnapshot(
                name="lower_code",
                pg_type="text",
                nullable=False,
                generated_expr="lower(code)",
                generated_stored=False,
            ),
        ),
    )
    add_ops = pgdm.diff_snapshots(region_cur, replace(region_cur, tables={"region": reg_added}))
    add_comments = [op for op in add_ops if isinstance(op, SetComment)]
    assert add_comments == [
        SetComment(table="region", column="summary", comment="Short region summary."),
        SetComment(table="region", column="upper_code", comment="Uppercase code projection."),
    ]
    for col_name in ("summary", "upper_code"):
        add_i = next(
            i
            for i, op in enumerate(add_ops)
            if isinstance(op, pgdm.AddColumn) and op.column.name == col_name
        )
        com_i = next(
            i
            for i, op in enumerate(add_ops)
            if isinstance(op, SetComment) and op.column == col_name
        )
        assert add_i < com_i

    # 4. Replaced generated column (STORED -> VIRTUAL) preserves desired comment
    charge_cur = pgdm.snapshot_from_tables(Charge, schema="desk")
    chg = charge_cur.tables["charge"]
    chg_virtual_with_comment = replace(
        chg,
        columns=tuple(
            replace(c, generated_stored=False, comment="Computed line total.")
            if c.name == "amount"
            else c
            for c in chg.columns
        ),
    )
    rep_ops = pgdm.diff_snapshots(
        charge_cur, replace(charge_cur, tables={"charge": chg_virtual_with_comment})
    )
    assert [op.op_kind for op in rep_ops] == ["drop_column", "add_column", "set_comment"]
    assert rep_ops[2] == SetComment(table="charge", column="amount", comment="Computed line total.")

    chg_virtual_no_comment = replace(
        chg,
        columns=tuple(
            replace(c, generated_stored=False, comment=None) if c.name == "amount" else c
            for c in chg.columns
        ),
    )
    rep_plain_ops = pgdm.diff_snapshots(
        charge_cur, replace(charge_cur, tables={"charge": chg_virtual_no_comment})
    )
    assert [op.op_kind for op in rep_plain_ops] == ["drop_column", "add_column"]

    # 5. Existing table/column comment add, update, clear, and unchanged (0 ops) + detect_drift
    guest_tbl = guest_snap.tables["guest"]
    assert pgdm.diff_snapshots(guest_snap, guest_snap) == ()

    guest_updated = replace(
        guest_tbl,
        comment="Updated guest directory.",
        columns=tuple(
            replace(c, comment="Updated email doc.")
            if c.name == "email"
            else (replace(c, comment="Given name.") if c.name == "first_name" else c)
            for c in guest_tbl.columns
        ),
    )
    upd_ops = pgdm.diff_snapshots(guest_snap, replace(guest_snap, tables={"guest": guest_updated}))
    assert upd_ops == (
        SetComment(table="guest", column="email", comment="Updated email doc."),
        SetComment(table="guest", column="first_name", comment="Given name."),
        SetComment(table="guest", comment="Updated guest directory."),
    )

    guest_cleared = replace(
        guest_tbl,
        comment=None,
        columns=tuple(replace(c, comment=None) for c in guest_tbl.columns),
    )
    clear_ops = pgdm.diff_snapshots(
        guest_snap, replace(guest_snap, tables={"guest": guest_cleared})
    )
    assert clear_ops == (
        SetComment(table="guest", column="email", comment=None),
        SetComment(table="guest", comment=None),
    )

    # Dependency sorter places SetComment after AddColumn even when provided reversed
    reversed_ops = order_ops_by_dependencies(
        (
            SetComment(table="region", column="tagline", comment="Short tagline."),
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="tagline", pg_type="text", nullable=True),
            ),
        ),
        schema="core",
        current=region_cur,
    )
    assert [op.op_kind for op in reversed_ops] == ["add_column", "set_comment"]

    # Drift detection flags comment mismatches and clears when comments match
    drift_diff = pgdm.detect_drift(guest_snap, replace(guest_snap, tables={"guest": guest_cleared}))
    assert not drift_diff.in_sync
    assert [item.kind for item in drift_diff.items] == ["set_comment", "set_comment"]
    assert pgdm.detect_drift(guest_snap, guest_snap).in_sync
