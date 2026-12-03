import pytest

import pgdorm as pg
from pgdorm.migrate import (
    AddForeignKey,
    DropConstraint,
    FkSnapshot,
    SchemaSnapshot,
    compile_plan,
    diff_snapshots,
    scaffold_models,
    snapshot_from_tables,
)

pytestmark = pytest.mark.unit


def test_initially_deferred_without_deferrable_raises_schema_lint_error() -> None:
    class Parent(pg.Table):
        parent_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.fk(Parent.parent_id, initially_deferred=True)

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.fk(Parent.parent_id, deferrable=False, initially_deferred=True)

    class Child(pg.Table):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(
            local_refs=(Child.parent_id,),
            ref_cols=(Parent.parent_id,),
            initially_deferred=True,
        )


def test_snapshot_json_roundtrip_and_sparse_defaults() -> None:
    plain = FkSnapshot(
        name="child_parent_id_fkey",
        columns=("parent_id",),
        ref_schema="public",
        ref_table="parent",
        ref_columns=("parent_id",),
    )
    plain_dict = plain.to_dict()
    assert "deferrable" not in plain_dict
    assert "initially_deferred" not in plain_dict
    assert FkSnapshot.from_dict(plain_dict) == plain

    deferred = FkSnapshot(
        name="child_parent_id_fkey",
        columns=("parent_id",),
        ref_schema="public",
        ref_table="parent",
        ref_columns=("parent_id",),
        on_delete="CASCADE",
        deferrable=True,
        initially_deferred=True,
    )
    deferred_dict = deferred.to_dict()
    assert deferred_dict["deferrable"] is True
    assert deferred_dict["initially_deferred"] is True
    assert FkSnapshot.from_dict(deferred_dict) == deferred


def test_snapshot_from_tables_and_create_table_ddl() -> None:
    class Parent(pg.Table):
        parent_id: pg.Col[int] = pg.pk()

    class Child(pg.Table):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.fk(
            Parent.parent_id,
            on_delete=pg.enums.OnDelete.CASCADE,
            deferrable=True,
            initially_deferred=True,
        )
        alt_parent_id: pg.Col[int] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    local_refs=(cls.alt_parent_id,),
                    ref_cols=(Parent.parent_id,),
                    deferrable=True,
                    initially_deferred=False,
                ),
            )

    snap = snapshot_from_tables(Parent, Child, schema="public")
    fks = {fk.columns: fk for fk in snap.tables["child"].foreign_keys}
    assert fks[("parent_id",)].deferrable is True
    assert fks[("parent_id",)].initially_deferred is True
    assert fks[("alt_parent_id",)].deferrable is True
    assert fks[("alt_parent_id",)].initially_deferred is False

    empty = SchemaSnapshot(schema="public", tables={})
    create_plan = compile_plan(diff_snapshots(empty, snap), schema="public", online=False)
    ddl_sql = "\n".join(step.sql for step in create_plan.steps if step.sql is not None)
    assert "ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED" in ddl_sql
    alt_fk_name = fks[("alt_parent_id",)].name
    assert f'CONSTRAINT "{alt_fk_name}" FOREIGN KEY ("alt_parent_id")' in ddl_sql
    assert "DEFERRABLE INITIALLY IMMEDIATE" in ddl_sql


def test_diff_and_compile_plan_deferrable_transitions() -> None:
    class Parent(pg.Table):
        parent_id: pg.Col[int] = pg.pk()

    class ChildPlain(pg.Table, strict_pk=False):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.fk(Parent.parent_id, on_delete=pg.enums.OnDelete.CASCADE)

    class ChildDeferred(pg.Table, strict_pk=False):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.fk(
            Parent.parent_id,
            on_delete=pg.enums.OnDelete.CASCADE,
            deferrable=True,
            initially_deferred=True,
        )

    class ChildImmediate(pg.Table, strict_pk=False):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.fk(
            Parent.parent_id,
            on_delete=pg.enums.OnDelete.CASCADE,
            deferrable=True,
            initially_deferred=False,
        )

    snap_plain = snapshot_from_tables(Parent, ChildPlain, schema="public")
    snap_def = snapshot_from_tables(Parent, ChildDeferred, schema="public")
    snap_imm = snapshot_from_tables(Parent, ChildImmediate, schema="public")
    # Rename table keys to "child" so all three represent the same logical table
    snap_plain = SchemaSnapshot(
        schema="public",
        tables={
            "parent": snap_plain.tables["parent"],
            "child": snap_plain.tables["child_plain"],
        },
    )
    snap_def = SchemaSnapshot(
        schema="public",
        tables={
            "parent": snap_def.tables["parent"],
            "child": snap_def.tables["child_deferred"],
        },
    )
    snap_imm = SchemaSnapshot(
        schema="public",
        tables={
            "parent": snap_imm.tables["parent"],
            "child": snap_imm.tables["child_immediate"],
        },
    )

    ops_to_def = diff_snapshots(snap_plain, snap_def)
    assert any(isinstance(op, DropConstraint) for op in ops_to_def)
    assert any(isinstance(op, AddForeignKey) and op.fk.initially_deferred for op in ops_to_def)

    plan_online = compile_plan(ops_to_def, schema="public", online=True)
    sqls = [step.sql for step in plan_online.steps if step.sql is not None]
    assert any("ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED NOT VALID" in s for s in sqls)
    assert any("VALIDATE CONSTRAINT" in s for s in sqls)

    ops_to_imm = diff_snapshots(snap_def, snap_imm)
    plan_imm = compile_plan(ops_to_imm, schema="public", online=False)
    imm_sqls = [step.sql for step in plan_imm.steps if step.sql is not None]
    assert any("ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE" in s for s in imm_sqls)

    assert diff_snapshots(snap_def, snap_def) == ()


def test_scaffold_models_emits_deferrable_kwargs() -> None:
    class Parent(pg.Table):
        parent_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.parent_id, cls.code),)

    class Child(pg.Table):
        child_id: pg.Col[int] = pg.pk()
        parent_id: pg.Col[int] = pg.fk(
            Parent.parent_id,
            on_delete=pg.enums.OnDelete.CASCADE,
            deferrable=True,
            initially_deferred=True,
        )
        imm_parent_id: pg.Col[int] = pg.fk(
            Parent.parent_id,
            deferrable=True,
            initially_deferred=False,
        )
        alt_parent_id: pg.Col[int] = pg.col()
        alt_parent_code: pg.Col[str] = pg.col()
        alt_parent_2_id: pg.Col[int] = pg.col()
        alt_parent_2_code: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    local_refs=(cls.alt_parent_id, cls.alt_parent_code),
                    ref_cols=(Parent.parent_id, Parent.code),
                    deferrable=True,
                    initially_deferred=False,
                ),
                pg.ForeignKey(
                    local_refs=(cls.alt_parent_2_id, cls.alt_parent_2_code),
                    ref_cols=(Parent.parent_id, Parent.code),
                    deferrable=True,
                    initially_deferred=True,
                ),
            )

    snap = snapshot_from_tables(Parent, Child, schema="public")
    code = scaffold_models(snap).code
    assert "deferrable=True, initially_deferred=True" in code
    assert "pg.fk(Parent, deferrable=True)" in code
    assert "pg.ForeignKey(" in code
    assert "deferrable=True, initially_deferred=True)" in code
    assert "deferrable=True)" in code
    assert "name=" not in code
