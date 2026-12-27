import pytest

import pgdorm as pgd
from pgdorm.migrate import (
    AddCheck,
    AddForeignKey,
    AlterConstraintEnforced,
    CheckSnapshot,
    ColumnSnapshot,
    CreateTable,
    DropConstraint,
    FkSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    ValidateConstraint,
    compile_plan,
    diff_snapshots,
    snapshot_from_tables,
)
from pgdorm.migrate import (
    enums as pgm_enums,
)
from tests.test_support.dorm import Dormitory, Room

pytestmark = pytest.mark.unit


def test_model_constraint_builders_accept_enforced_flag() -> None:
    chk_default = pgd.Check(Room.max_weight_kg >= 500)
    chk_un = pgd.Check(Room.max_weight_kg >= 500, enforced=False)
    assert chk_default.enforced is True
    assert chk_un.enforced is False

    fk_default = pgd.ForeignKey(
        (Room.dormitory_id,),
        (Dormitory.dormitory_id,),
        on_delete=pgd.enums.OnDelete.CASCADE,
    )
    fk_un = pgd.ForeignKey(
        (Room.dormitory_id,),
        (Dormitory.dormitory_id,),
        on_delete=pgd.enums.OnDelete.CASCADE,
        enforced=False,
    )
    assert fk_default.enforced is True
    assert fk_un.enforced is False

    inline_fk = pgd.fk(
        Dormitory.dormitory_id,
        on_delete=pgd.enums.OnDelete.CASCADE,
        options=pgd.FkOptions(enforced=False),
    )
    assert inline_fk.fk.enforced is False

    self_fk = pgd.self_fk(
        on_delete=pgd.enums.OnDelete.SET_NULL,
        options=pgd.FkOptions(enforced=False),
    )
    assert self_fk.self_fk.enforced is False


@pytest.mark.parametrize(
    ("snapshot", "present", "absent"),
    [
        pytest.param(
            CheckSnapshot(name="ck_wt", expr_sql="max_weight_kg >= 500"),
            {},
            ("enforced",),
            id="check-defaults",
        ),
        pytest.param(
            CheckSnapshot(
                name="ck_wt", expr_sql="max_weight_kg >= 500", validated=False, enforced=False
            ),
            {"enforced": False, "validated": False},
            (),
            id="check-not-enforced",
        ),
        pytest.param(
            FkSnapshot(
                name="fk_dorm",
                columns=("dormitory_id",),
                ref_schema="core",
                ref_table="dormitory",
                ref_columns=("dormitory_id",),
                on_delete="CASCADE",
            ),
            {},
            ("enforced", "deferrable", "initially_deferred"),
            id="fk-defaults",
        ),
        pytest.param(
            FkSnapshot(
                name="fk_dorm",
                columns=("dormitory_id",),
                ref_schema="core",
                ref_table="dormitory",
                ref_columns=("dormitory_id",),
                on_delete="CASCADE",
                validated=False,
                enforced=False,
            ),
            {"enforced": False, "validated": False},
            ("deferrable", "initially_deferred"),
            id="fk-not-enforced",
        ),
        pytest.param(
            FkSnapshot(
                name="child_parent_id_fkey",
                columns=("parent_id",),
                ref_schema="public",
                ref_table="parent",
                ref_columns=("parent_id",),
                on_delete="CASCADE",
                deferrable=True,
                initially_deferred=True,
            ),
            {"deferrable": True, "initially_deferred": True},
            ("enforced",),
            id="fk-deferrable-deferred",
        ),
        pytest.param(
            FkSnapshot(
                name="child_parent_id_fkey",
                columns=("parent_id",),
                ref_schema="public",
                ref_table="parent",
                ref_columns=("parent_id",),
                deferrable=True,
                initially_deferred=False,
            ),
            {"deferrable": True},
            ("initially_deferred", "enforced"),
            id="fk-deferrable-immediate",
        ),
    ],
)
def test_snapshot_json_roundtrip_sparse_defaults(
    snapshot: CheckSnapshot | FkSnapshot,
    present: dict[str, object],
    absent: tuple[str, ...],
) -> None:
    payload = snapshot.to_dict()
    for key, expected in present.items():
        assert payload[key] is expected
    for key in absent:
        assert key not in payload
    assert type(snapshot).from_dict(payload) == snapshot


def _sample_snapshots(
    *,
    fk_enforced: bool = True,
    fk_validated: bool = True,
    chk_enforced: bool = True,
    chk_validated: bool = True,
    chk_name: str = "ck_wt",
) -> SchemaSnapshot:
    dorm = TableSnapshot(
        name="dormitory",
        columns=(ColumnSnapshot(name="dormitory_id", pg_type="bigint", primary_key=True),),
        primary_key_columns=("dormitory_id",),
    )
    room = TableSnapshot(
        name="room",
        columns=(
            ColumnSnapshot(name="room_id", pg_type="bigint", primary_key=True),
            ColumnSnapshot(name="dormitory_id", pg_type="bigint"),
            ColumnSnapshot(name="max_weight_kg", pg_type="integer"),
        ),
        primary_key_columns=("room_id",),
        foreign_keys=(
            FkSnapshot(
                name="fk_dorm",
                columns=("dormitory_id",),
                ref_schema="core",
                ref_table="dormitory",
                ref_columns=("dormitory_id",),
                on_delete="CASCADE",
                validated=fk_validated,
                enforced=fk_enforced,
            ),
        ),
        checks=(
            CheckSnapshot(
                name=chk_name,
                expr_sql="max_weight_kg >= 500",
                validated=chk_validated,
                enforced=chk_enforced,
            ),
        ),
    )
    return SchemaSnapshot(schema="core", tables={"dormitory": dorm, "room": room})


def test_create_add_and_alter_enforced_ddl() -> None:
    snap_un = _sample_snapshots(
        fk_enforced=False, fk_validated=False, chk_enforced=False, chk_validated=False
    )
    create_plan = compile_plan((CreateTable(table=snap_un.tables["room"]),), schema="core")
    create_sql = create_plan.steps[0].sql
    assert create_sql is not None
    assert "ON DELETE CASCADE NOT ENFORCED" in create_sql
    assert "CHECK (max_weight_kg >= 500) NOT ENFORCED" in create_sql

    add_fk = AddForeignKey(table="room", fk=snap_un.tables["room"].foreign_keys[0])
    add_ck = AddCheck(table="room", check=snap_un.tables["room"].checks[0])

    # Online mode must NOT split NOT ENFORCED constraints into NOT VALID + VALIDATE CONSTRAINT.
    add_plan = compile_plan((add_fk, add_ck), schema="core", online=True)
    assert len(add_plan.steps) == 2
    assert add_plan.steps[0].sql is not None
    assert add_plan.steps[0].sql.endswith("ON DELETE CASCADE NOT ENFORCED")
    assert add_plan.steps[1].sql == (
        "ALTER TABLE core.room\n  ADD CONSTRAINT ck_wt CHECK (max_weight_kg >= 500) NOT ENFORCED"
    )

    op_on_fk = AlterConstraintEnforced(table="room", name="fk_dorm", enforced=True)
    op_on_ck = AlterConstraintEnforced(table="room", name="ck_wt", enforced=True)
    op_off_ck = AlterConstraintEnforced(table="room", name="ck_wt", enforced=False)
    p_on = compile_plan((op_on_ck,), schema="core", version="20261206_aaaaaa", title="on")
    p_off = compile_plan((op_off_ck,), schema="core", version="20261206_aaaaaa", title="on")
    assert p_on.checksum != p_off.checksum
    assert op_on_ck.requires("core", known_cols_by_table={})

    alter_plan = compile_plan((op_on_fk, op_off_ck), schema="core")
    assert [s.sql for s in alter_plan.steps] == [
        "ALTER TABLE core.room\n  ALTER CONSTRAINT fk_dorm ENFORCED",
        "ALTER TABLE core.room\n  ALTER CONSTRAINT ck_wt NOT ENFORCED",
    ]


def test_diff_snapshots_emits_alter_constraint_enforced_and_skips_unvalidated_not_enforced() -> (
    None
):
    snap_en = _sample_snapshots(
        fk_enforced=True, fk_validated=True, chk_enforced=True, chk_validated=True
    )
    snap_un = _sample_snapshots(
        fk_enforced=False, fk_validated=False, chk_enforced=False, chk_validated=False
    )

    # Identical NOT ENFORCED snapshots emit zero ops and are NOT flagged as unvalidated.
    assert diff_snapshots(snap_un, snap_un) == ()
    assert snap_un.unvalidated_constraints == ()

    # Canonical hash normalizes validated=True vs False on NOT ENFORCED constraints.
    snap_un_val_true = _sample_snapshots(
        fk_enforced=False, fk_validated=True, chk_enforced=False, chk_validated=True
    )
    assert snap_un.canonical_hash() == snap_un_val_true.canonical_hash()

    # Flipping True -> False: PG 18 alters FK enforceability in place, recreates CHECK.
    ops_off = diff_snapshots(snap_en, snap_un)
    assert ops_off == (
        AlterConstraintEnforced(table="room", name="fk_dorm", enforced=False),
        DropConstraint(table="room", name="ck_wt", constraint_kind=pgm_enums.ConstraintKind.CHECK),
        AddCheck(table="room", check=snap_un.tables["room"].checks[0]),
    )

    # Flipping False -> True: FK uses AlterConstraintEnforced, CHECK uses Drop + Add.
    ops_on = diff_snapshots(snap_un, snap_en)
    assert ops_on == (
        AlterConstraintEnforced(table="room", name="fk_dorm", enforced=True),
        DropConstraint(table="room", name="ck_wt", constraint_kind=pgm_enums.ConstraintKind.CHECK),
        AddCheck(table="room", check=snap_en.tables["room"].checks[0]),
    )

    # Enforced but unvalidated constraint still emits ValidateConstraint.
    snap_nv = _sample_snapshots(
        fk_enforced=True, fk_validated=False, chk_enforced=True, chk_validated=False
    )
    assert diff_snapshots(snap_nv, snap_en) == (
        ValidateConstraint(table="room", name="fk_dorm"),
        ValidateConstraint(table="room", name="ck_wt"),
    )

    # Renamed CHECK that also flips enforced emits Drop + Add (PG 18 cannot alter CHECK enforced).
    snap_renamed = _sample_snapshots(
        fk_enforced=True,
        fk_validated=True,
        chk_enforced=True,
        chk_validated=True,
        chk_name="ck_weight_new",
    )
    ops_ren = diff_snapshots(snap_un, snap_renamed)
    assert (
        DropConstraint(table="room", name="ck_wt", constraint_kind=pgm_enums.ConstraintKind.CHECK)
        in ops_ren
    )
    assert AddCheck(table="room", check=snap_renamed.tables["room"].checks[0]) in ops_ren

    # Dormitory tables snapshot with enforced=True by default.
    dorm_snap = snapshot_from_tables(Dormitory, Room, schema="core")
    assert all(fk.enforced for fk in dorm_snap.tables["ops.room"].foreign_keys)
    assert all(ck.enforced for ck in dorm_snap.tables["ops.room"].checks)
