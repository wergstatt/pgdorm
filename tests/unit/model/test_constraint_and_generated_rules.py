import dataclasses
from datetime import date
from typing import Annotated, Any, cast

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    DoorEvent,
    PaymentMethodType,
    Region,
)


def test_constraint_lint_errors() -> None:
    with pytest.raises(ValueError, match="referenced columns"):

        class BadFkEmpty(pg.Table, schema="public"):
            bad_fk_empty_id: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        local_refs=(cls.bad_fk_empty_id,),
                        ref_cols=(),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(ValueError, match="matching non-empty"):

        class BadFkLen(pg.Table, schema="public"):
            bad_fk_len_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        local_refs=(cls.bad_fk_len_id, cls.a),
                        ref_cols=(Region.region_id,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )


def test_unsupported_constraint_object_is_named_in_the_error() -> None:
    with pytest.raises(TypeError, match="not-a-constraint"):

        class UnitBrokenConstraint(pg.Table, schema="public"):
            unit_broken_constraint_id: pg.Col[int] = pg.pk()
            label: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return cast(tuple[pg.Unique, ...], ("not-a-constraint",))

    with pytest.raises(pg.SchemaLintError, match="must be declared as a `@classmethod`"):
        type(
            "ClassAttrConstraint",
            (pg.Table,),
            {
                "__annotations__": {
                    "class_attr_constraint_id": pg.Col[int],
                    "label": pg.Col[str],
                },
                "class_attr_constraint_id": pg.pk(),
                "label": pg.col(),
                "__constraints__": (),
            },
            schema="public",
        )


def test_table_rejects_indexes_hook_and_bare_constraint_class_attributes() -> None:
    with pytest.raises(
        pg.SchemaLintError, match=r"`__indexes__` is not supported.*__constraints__"
    ):

        class TableWithIndexesHook(pg.Table, schema="public"):
            table_with_indexes_hook_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()

            @classmethod
            def __indexes__(cls) -> tuple[pg.Index, ...]:
                return (pg.Index(cls.code),)

    bad_constraints: tuple[pg.TableConstraint, ...] = (
        pg.Unique(DoorEvent.door_event_id),
        pg.Index(DoorEvent.door_event_id),
        pg.Check(DoorEvent.door_event_id > 0),
        pg.ForeignKey(
            (DoorEvent.door_event_id,),
            (DoorEvent.door_event_id,),
            on_delete=pg.enums.OnDelete.CASCADE,
        ),
        pg.TemporalUnique(DoorEvent.door_event_id, DoorEvent.door_event_id),
        pg.PartitionBy(strategy=pg.enums.PartitionStrategy.RANGE, columns=("created_at",)),
    )
    with pytest.raises(pg.SchemaLintError, match="at least two columns"):
        pg.TemporalUnique(DoorEvent.door_event_id)
    with pytest.raises(pg.SchemaLintError, match="valid non-empty SQL expression"):
        pg.ServerDefault(sql="'ok', smuggled_col text DEFAULT 'x'")
    assert pg.ServerDefault(is_identity=True).sql is None
    for bad in bad_constraints:
        with pytest.raises(pg.SchemaLintError, match=r"cannot be assigned.*__constraints__"):
            type(
                f"Bare{type(bad).__name__}Table",
                (pg.Table,),
                {
                    "__annotations__": {f"bare_{type(bad).__name__.lower()}_table_id": pg.Col[int]},
                    f"bare_{type(bad).__name__.lower()}_table_id": pg.pk(),
                    "stray_constraint": bad,
                },
                schema="public",
            )

    with pytest.raises(pg.SchemaLintError, match=r"Unique cannot be assigned.*__constraints__"):

        class TableWithConstraintTupleAttr(pg.Table, schema="public"):
            table_with_constraint_tuple_attr_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()
            constraints = (pg.Unique(DoorEvent.door_event_id),)


def test_constraint_referencing_foreign_or_string_column_fails() -> None:
    with pytest.raises(pg.SchemaLintError, match="does not belong"):

        class UnitBadConstraintCol(pg.Table, schema="public"):
            unit_bad_constraint_col_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(DoorEvent.door_event_id),)

    bad_ref: Any = "email"
    with pytest.raises(TypeError, match="expects Col descriptors"):

        class UnitStrConstraintCol(pg.Table, schema="public"):
            unit_str_constraint_col_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(bad_ref),)

    with pytest.raises(TypeError, match="referenced columns must be Col"):

        class UnitStrFkRef(pg.Table, schema="public"):
            unit_str_fk_ref_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey((cls.email,), (bad_ref,), on_delete=pg.enums.OnDelete.NO_ACTION),
                )

    with pytest.raises(pg.SchemaLintError, match="duplicate PartitionBy"):

        class UnitDupPart(pg.Table, schema="public"):
            unit_dup_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(cls.ts), pg.PartitionBy.range(cls.ts))

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class UnitBadPartCol(pg.Table, schema="public"):
            unit_bad_part_col_id: pg.Col[int] = pg.pk()
            ts: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(DoorEvent.door_event_id),)

    with pytest.raises(TypeError, match=r"pg\.Generated"):

        class UnitBadGenItem(pg.Table, schema="public"):
            unit_bad_gen_item_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return cast(tuple[pg.Generated, ...], ("bad",))

    with pytest.raises(pg.SchemaLintError, match="not declared with"):

        class UnitGenNonGenCol(pg.Table, schema="public"):
            unit_gen_non_gen_col_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.col()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.x, cls.x + 1),)

    with pytest.raises(pg.SchemaLintError, match="duplicate expression"):

        class UnitDupGen(pg.Table, schema="public"):
            unit_dup_gen_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            x: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.x, cls.a + 1), pg.Generated(cls.x, cls.a + 2))

    with pytest.raises(pg.SchemaLintError, match="has no entry"):

        class UnitMissingGen(pg.Table, schema="public"):
            unit_missing_gen_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.generated()


def test_dump_json_custom_type_and_literal_type_inference() -> None:
    from dataclasses import dataclass
    from datetime import time, timedelta
    from decimal import Decimal
    from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
    from uuid import UUID

    from pydantic import BaseModel

    class _Item(BaseModel):
        name: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DcItem:
        x: int

    payload: dict[str, pgt.PgValue] = {
        "d": date(2026, 1, 2),
        "t": time(3, 4, 5),
        "u": UUID("00000000-0000-0000-0000-000000000001"),
        "dec": Decimal("12.34"),
        "ip": IPv4Address("127.0.0.1"),
        "enum": PaymentMethodType.CARD,
        "model": _Item(name="hi"),
        "dc": _DcItem(x=9),
    }
    compiled_json = pg.compile(
        pg.select_expr(
            pg.lit(payload, pg_type="jsonb"),
            pg.lit(_Item(name="top"), pg_type="jsonb"),
            pg.lit(_DcItem(x=3), pg_type="json"),
        )
    )
    assert compiled_json.param_types == ("JSONB", "JSONB", "JSON")

    with pytest.raises(TypeError, match="not JSON serializable"):
        pg.compile(pg.select_expr(pg.lit(cast(pgt.PgValue, {"bad": object()}), pg_type="jsonb")))

    with pytest.raises(ValueError, match="Out of range float"):
        pg.compile(pg.select_expr(pg.lit({"bad": float("nan")}, pg_type="jsonb")))

    with pytest.raises(pg.SchemaLintError, match="non-empty"):

        class UnitBadCustom(pg.Table, schema="public"):
            unit_bad_custom_id: pg.Col[int] = pg.pk()
            c: pg.Col[Annotated[str, pg.CustomType(pg_type="  ")]] = pg.col()

    # O7: pg.lit infers date, time, timedelta, IPv4/IPv6, dict/list -> jsonb
    compiled_lits = pg.compile(
        pg.select_expr(
            pg.lit(date(2026, 1, 1)),
            pg.lit(time(12, 0)),
            pg.lit(timedelta(seconds=5)),
            pg.lit(IPv4Address("127.0.0.1")),
            pg.lit(IPv6Address("::1")),
            pg.lit(IPv4Interface("10.0.0.1/24")),
            pg.lit(IPv6Interface("::1/128")),
            pg.lit({"k": 1}),
            pg.lit([1, 2]),
        )
    )
    assert compiled_lits.param_types == (
        "DATE",
        "TIME",
        "INTERVAL",
        "INET",
        "INET",
        "INET",
        "INET",
        "JSONB",
        "JSONB",
    )

    cte = pg.cte("c", pg.select(Region).columns(Region.region_id))
    assert (
        "JOIN"
        in pg.compile(
            pg.select(Region)
            .join_cte(cte, Region.region_id, cte[Region.region_id])
            .columns(Region.name)
        ).sql
    )


@pytest.mark.negative_guardrail
def test_generated_type_table_skips_auto_fk_and_rejects_virtual_constraints() -> None:
    class EntryType(pg.TypeTable, schema="app"):
        MESSAGE = 1
        COMMENT = 2

    class Entry(pg.Table, schema="app"):
        entry_id: pg.Col[int] = pg.pk()
        entry_type_id: pg.Col[EntryType] = pg.col()
        title: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.entry_id, cls.entry_type_id),)

    class Message(pg.Table, schema="app"):
        message_id: pg.Col[int] = pg.pk()
        entry_id: pg.Col[int] = pg.col()
        entry_type_id: pg.Col[EntryType] = pg.generated(mode=pg.enums.GeneratedMode.STORED)
        body: pg.Col[str] = pg.col()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.MESSAGE)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Unique(cls.entry_id, cls.entry_type_id),
                pg.ForeignKey(
                    (cls.entry_id, cls.entry_type_id),
                    (Entry.entry_id, Entry.entry_type_id),
                    on_delete=pg.enums.OnDelete.CASCADE,
                ),
            )

    # Generated TypeTable column skips auto single-column FK & constant B-tree index.
    assert Message.entry_type_id.fk is None
    assert len(Message.__pg_resolved_fks__) == 1
    assert Message.__pg_resolved_fks__[0].columns == ("entry_id", "entry_type_id")
    assert Message.__pg_resolved_fks__[0].ref_table == "entry"
    assert Message.__pg_resolved_indexes__ == ()

    # Unambiguous join: Entry -> Message -> EntryType compiles cleanly without JoinLintError.
    compiled = pg.compile(pg.select(Entry).left_join(Message).join(EntryType))
    assert "LEFT JOIN app.message" in compiled.sql
    assert "JOIN app.entry_type" in compiled.sql

    # Default VIRTUAL generated TypeTable column also skips auto FK without failing.
    class VirtualNote(pg.Table, schema="app"):
        virtual_note_id: pg.Col[int] = pg.pk()
        entry_type_id: pg.Col[EntryType] = pg.generated()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.COMMENT)),)

    assert VirtualNote.entry_type_id.fk is None
    assert VirtualNote.__pg_resolved_fks__ == ()

    # PG 18 fail-fast lints: VIRTUAL generated columns cannot be targeted by constraints/indexes.
    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualFkChild(pg.Table, schema="app"):
            virtual_fk_child_id: pg.Col[int] = pg.pk()
            entry_id: pg.Col[int] = pg.col()
            entry_type_id: pg.Col[EntryType] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.MESSAGE)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.entry_id, cls.entry_type_id),
                        (Entry.entry_id, Entry.entry_type_id),
                        on_delete=pg.enums.OnDelete.CASCADE,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualRefParentFk(pg.Table, schema="app"):
            virtual_ref_parent_fk_id: pg.Col[int] = pg.pk()
            entry_type_id: pg.Col[EntryType] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.entry_type_id,),
                        (VirtualNote.entry_type_id,),
                        on_delete=pg.enums.OnDelete.RESTRICT,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualUniqueTable(pg.Table, schema="app"):
            virtual_unique_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.v),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualIndexTable(pg.Table, schema="app"):
            virtual_index_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.v),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualExprIndexTable(pg.Table, schema="app"):
            virtual_expr_index_table_id: pg.Col[int] = pg.pk()
            raw: pg.Col[str] = pg.col()
            v: pg.Col[str] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, pg.func("lower", cls.raw, returns=str)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(pg.func("lower", cls.v, returns=str)),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualInlineUniqueTable(pg.Table, schema="app"):
            virtual_inline_unique_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = dataclasses.replace(pg.generated(), unique=True)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualInlineIndexTable(pg.Table, schema="app"):
            virtual_inline_index_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = dataclasses.replace(pg.generated(), index=True)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualTemporalUniqueTable(pg.Table, schema="app"):
            virtual_temporal_unique_table_id: pg.Col[int] = pg.pk()
            k: pg.Col[int] = pg.generated()
            span: pg.Col[pg.Range[date]] = pg.col()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.k, pg.lit(1)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalUnique(cls.k, cls.span),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualExcludeTable(pg.Table, schema="app"):
            virtual_exclude_table_id: pg.Col[int] = pg.pk()
            k: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.k, pg.lit(1)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Exclude((cls.k, "=")),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexPredTable(pg.Table, schema="app"):
            virtual_partial_index_pred_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=cls.v > 0),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexBareBoolTable(pg.Table, schema="app"):
            virtual_partial_index_bare_bool_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            is_active: pg.Col[bool] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.is_active, cls.a > 0),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=cls.is_active),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexCompoundTable(pg.Table, schema="app"):
            virtual_partial_index_compound_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a * 2),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=(cls.a > 0) & (cls.v < 100)),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialExcludeTable(pg.Table, schema="app"):
            virtual_partial_exclude_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            is_active: pg.Col[bool] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.is_active, cls.a > 0),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Exclude((cls.a, "="), where=cls.is_active),)

    # Positive case: STORED generated columns are allowed inside partial Index and Exclude `where=`.
    class StoredPartialPredTable(pg.Table, schema="app"):
        stored_partial_pred_table_id: pg.Col[int] = pg.pk()
        a: pg.Col[int] = pg.col()
        is_active: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.is_active, cls.a > 0),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.a, where=cls.is_active),
                pg.Exclude((cls.a, "="), where=cls.is_active),
            )

    assert len(StoredPartialPredTable.__pg_resolved_indexes__) == 1
    assert StoredPartialPredTable.__pg_resolved_indexes__[0].where_sql == "is_active"
    assert len(StoredPartialPredTable.__pg_resolved_excludes__) == 1
    assert StoredPartialPredTable.__pg_resolved_excludes__[0].where_sql == "is_active"
