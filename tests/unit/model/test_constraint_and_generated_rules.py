import dataclasses
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, cast

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    DoorEvent,
    PaymentMethodType,
    Region,
)


def test_constraint_lint_errors() -> None:
    with pytest.raises(ValueError, match="referenced columns"):

        class BadFkEmpty(pgd.Table, schema="public"):
            bad_fk_empty_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        local_refs=(cls.bad_fk_empty_id,),
                        ref_cols=(),
                        on_delete=pgd.enums.OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(ValueError, match="matching non-empty"):

        class BadFkLen(pgd.Table, schema="public"):
            bad_fk_len_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[int] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        local_refs=(cls.bad_fk_len_id, cls.a),
                        ref_cols=(Region.region_id,),
                        on_delete=pgd.enums.OnDelete.NO_ACTION,
                    ),
                )


def test_unsupported_constraint_object_is_named_in_the_error() -> None:
    with pytest.raises(TypeError, match="not-a-constraint"):

        class UnitBrokenConstraint(pgd.Table, schema="public"):
            unit_broken_constraint_id: pgd.Col[int] = pgd.pk()
            label: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return cast(tuple[pgd.Unique, ...], ("not-a-constraint",))

    with pytest.raises(pgd.SchemaLintError, match="must be declared as a `@classmethod`"):
        type(
            "ClassAttrConstraint",
            (pgd.Table,),
            {
                "__annotations__": {
                    "class_attr_constraint_id": pgd.Col[int],
                    "label": pgd.Col[str],
                },
                "class_attr_constraint_id": pgd.pk(),
                "label": pgd.col(),
                "__constraints__": (),
            },
            schema="public",
        )


def test_table_rejects_indexes_hook_and_bare_constraint_class_attributes() -> None:
    with pytest.raises(
        pgd.SchemaLintError, match=r"`__indexes__` is not supported.*__constraints__"
    ):

        class TableWithIndexesHook(pgd.Table, schema="public"):
            table_with_indexes_hook_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()

            @classmethod
            def __indexes__(cls) -> tuple[pgd.Index, ...]:
                return (pgd.Index(cls.code),)

    bad_constraints: tuple[pgd.TableConstraint, ...] = (
        pgd.Unique(DoorEvent.door_event_id),
        pgd.Index(DoorEvent.door_event_id),
        pgd.Check(DoorEvent.door_event_id > 0),
        pgd.ForeignKey(
            (DoorEvent.door_event_id,),
            (DoorEvent.door_event_id,),
            on_delete=pgd.enums.OnDelete.CASCADE,
        ),
        pgd.TemporalUnique(DoorEvent.door_event_id, DoorEvent.door_event_id),
        pgd.PartitionBy(strategy=pgd.enums.PartitionStrategy.RANGE, columns=("created_at",)),
    )
    with pytest.raises(pgd.SchemaLintError, match="at least two columns"):
        pgd.TemporalUnique(DoorEvent.door_event_id)
    with pytest.raises(pgd.SchemaLintError, match="valid non-empty SQL expression"):
        pgd.ServerDefault(sql="'ok', smuggled_col text DEFAULT 'x'")
    assert pgd.ServerDefault(is_identity=True).sql is None
    for bad in bad_constraints:
        with pytest.raises(pgd.SchemaLintError, match=r"cannot be assigned.*__constraints__"):
            type(
                f"Bare{type(bad).__name__}Table",
                (pgd.Table,),
                {
                    "__annotations__": {
                        f"bare_{type(bad).__name__.lower()}_table_id": pgd.Col[int]
                    },
                    f"bare_{type(bad).__name__.lower()}_table_id": pgd.pk(),
                    "stray_constraint": bad,
                },
                schema="public",
            )

    with pytest.raises(pgd.SchemaLintError, match=r"Unique cannot be assigned.*__constraints__"):

        class TableWithConstraintTupleAttr(pgd.Table, schema="public"):
            table_with_constraint_tuple_attr_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()
            constraints = (pgd.Unique(DoorEvent.door_event_id),)


def test_constraint_referencing_foreign_or_string_column_fails() -> None:
    with pytest.raises(pgd.SchemaLintError, match="does not belong"):

        class UnitBadConstraintCol(pgd.Table, schema="public"):
            unit_bad_constraint_col_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(DoorEvent.door_event_id),)

    bad_ref: Any = "email"
    with pytest.raises(TypeError, match="expects Col descriptors"):

        class UnitStrConstraintCol(pgd.Table, schema="public"):
            unit_str_constraint_col_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(bad_ref),)

    with pytest.raises(TypeError, match="referenced columns must be Col"):

        class UnitStrFkRef(pgd.Table, schema="public"):
            unit_str_fk_ref_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.email,), (bad_ref,), on_delete=pgd.enums.OnDelete.NO_ACTION
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="duplicate PartitionBy"):

        class UnitDupPart(pgd.Table, schema="public"):
            unit_dup_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.ts), pgd.PartitionBy.range(cls.ts))

    with pytest.raises(pgd.SchemaLintError, match="unknown column"):

        class UnitBadPartCol(pgd.Table, schema="public"):
            unit_bad_part_col_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(DoorEvent.door_event_id),)

    with pytest.raises(TypeError, match=r"pg\.Generated"):

        class UnitBadGenItem(pgd.Table, schema="public"):
            unit_bad_gen_item_id: pgd.Col[int] = pgd.pk()
            x: pgd.Col[int] = pgd.generated()

            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return cast(tuple[pgd.Generated, ...], ("bad",))

    with pytest.raises(pgd.SchemaLintError, match="not declared with"):

        class UnitGenNonGenCol(pgd.Table, schema="public"):
            unit_gen_non_gen_col_id: pgd.Col[int] = pgd.pk()
            x: pgd.Col[int] = pgd.col()

            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return (pgd.Generated(cls.x, cls.x + 1),)

    with pytest.raises(pgd.SchemaLintError, match="duplicate expression"):

        class UnitDupGen(pgd.Table, schema="public"):
            unit_dup_gen_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[int] = pgd.col()
            x: pgd.Col[int] = pgd.generated()

            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return (pgd.Generated(cls.x, cls.a + 1), pgd.Generated(cls.x, cls.a + 2))

    with pytest.raises(pgd.SchemaLintError, match="has no entry"):

        class UnitMissingGen(pgd.Table, schema="public"):
            unit_missing_gen_id: pgd.Col[int] = pgd.pk()
            x: pgd.Col[int] = pgd.generated()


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
    compiled_json = pgd.compile(
        pgd.select_expr(
            pgd.lit(payload, pg_type="jsonb"),
            pgd.lit(_Item(name="top"), pg_type="jsonb"),
            pgd.lit(_DcItem(x=3), pg_type="json"),
        )
    )
    assert compiled_json.param_types == ("JSONB", "JSONB", "JSON")

    with pytest.raises(TypeError, match="not JSON serializable"):
        pgd.compile(pgd.select_expr(pgd.lit(cast(pgt.PgValue, {"bad": object()}), pg_type="jsonb")))

    with pytest.raises(ValueError, match="Out of range float"):
        pgd.compile(pgd.select_expr(pgd.lit({"bad": float("nan")}, pg_type="jsonb")))

    with pytest.raises(pgd.SchemaLintError, match="non-empty"):

        class UnitBadCustom(pgd.Table, schema="public"):
            unit_bad_custom_id: pgd.Col[int] = pgd.pk()
            c: pgd.Col[Annotated[str, pgd.CustomType(pg_type="  ")]] = pgd.col()

    # O7: pg.lit infers date, time, timedelta, IPv4/IPv6, dict/list -> jsonb
    compiled_lits = pgd.compile(
        pgd.select_expr(
            pgd.lit(date(2026, 1, 1)),
            pgd.lit(time(12, 0)),
            pgd.lit(timedelta(seconds=5)),
            pgd.lit(IPv4Address("127.0.0.1")),
            pgd.lit(IPv6Address("::1")),
            pgd.lit(IPv4Interface("10.0.0.1/24")),
            pgd.lit(IPv6Interface("::1/128")),
            pgd.lit({"k": 1}),
            pgd.lit([1, 2]),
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

    cte = pgd.cte("c", pgd.select(Region).columns(Region.region_id))
    assert (
        "JOIN"
        in pgd.compile(
            pgd.select(Region)
            .join_cte(cte, Region.region_id, cte[Region.region_id])
            .columns(Region.name)
        ).sql
    )


@pytest.mark.negative_guardrail
def test_generated_type_table_skips_auto_fk_and_rejects_virtual_constraints() -> None:
    class EntryType(pgd.TypeTable, schema="app"):
        MESSAGE = 1
        COMMENT = 2

    class Entry(pgd.Table, schema="app"):
        entry_id: pgd.Col[int] = pgd.pk()
        entry_type_id: pgd.Col[EntryType] = pgd.col()
        title: pgd.Col[str] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Unique(cls.entry_id, cls.entry_type_id),)

    class Message(pgd.Table, schema="app"):
        message_id: pgd.Col[int] = pgd.pk()
        entry_id: pgd.Col[int] = pgd.col()
        entry_type_id: pgd.Col[EntryType] = pgd.generated(mode=pgd.enums.GeneratedMode.STORED)
        body: pgd.Col[str] = pgd.col()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.entry_type_id, pgd.lit(EntryType.MESSAGE)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Unique(cls.entry_id, cls.entry_type_id),
                pgd.ForeignKey(
                    (cls.entry_id, cls.entry_type_id),
                    (Entry.entry_id, Entry.entry_type_id),
                    on_delete=pgd.enums.OnDelete.CASCADE,
                ),
            )

    # Generated TypeTable column skips auto single-column FK & constant B-tree index.
    assert Message.entry_type_id.fk is None
    assert len(Message.__pg_resolved_fks__) == 1
    assert Message.__pg_resolved_fks__[0].columns == ("entry_id", "entry_type_id")
    assert Message.__pg_resolved_fks__[0].ref_table == "entry"
    assert Message.__pg_resolved_indexes__ == ()

    # Unambiguous join: Entry -> Message -> EntryType compiles cleanly without JoinLintError.
    compiled = pgd.compile(pgd.select(Entry).left_join(Message).join(EntryType))
    assert "LEFT JOIN app.message" in compiled.sql
    assert "JOIN app.entry_type" in compiled.sql

    # Default VIRTUAL generated TypeTable column also skips auto FK without failing.
    class VirtualNote(pgd.Table, schema="app"):
        virtual_note_id: pgd.Col[int] = pgd.pk()
        entry_type_id: pgd.Col[EntryType] = pgd.generated()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.entry_type_id, pgd.lit(EntryType.COMMENT)),)

    assert VirtualNote.entry_type_id.fk is None
    assert VirtualNote.__pg_resolved_fks__ == ()

    # PG 18 fail-fast lints: VIRTUAL generated columns cannot participate in FKs (local or parent).
    with pytest.raises(pgd.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualFkChild(pgd.Table, schema="app"):
            virtual_fk_child_id: pgd.Col[int] = pgd.pk()
            entry_id: pgd.Col[int] = pgd.col()
            entry_type_id: pgd.Col[EntryType] = pgd.generated()

            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return (pgd.Generated(cls.entry_type_id, pgd.lit(EntryType.MESSAGE)),)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.entry_id, cls.entry_type_id),
                        (Entry.entry_id, Entry.entry_type_id),
                        on_delete=pgd.enums.OnDelete.CASCADE,
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualRefParentFk(pgd.Table, schema="app"):
            virtual_ref_parent_fk_id: pgd.Col[int] = pgd.pk()
            entry_type_id: pgd.Col[EntryType] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.entry_type_id,),
                        (VirtualNote.entry_type_id,),
                        on_delete=pgd.enums.OnDelete.RESTRICT,
                    ),
                )

    # Positive case: STORED generated columns are allowed inside partial Index and Exclude `where=`.
    class StoredPartialPredTable(pgd.Table, schema="app"):
        stored_partial_pred_table_id: pgd.Col[int] = pgd.pk()
        a: pgd.Col[int] = pgd.col()
        is_active: pgd.Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.STORED)

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.is_active, cls.a > 0),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.a, where=cls.is_active),
                pgd.Exclude((cls.a, "="), where=cls.is_active),
            )

    assert len(StoredPartialPredTable.__pg_resolved_indexes__) == 1
    assert StoredPartialPredTable.__pg_resolved_indexes__[0].where_sql == "is_active"
    assert len(StoredPartialPredTable.__pg_resolved_excludes__) == 1
    assert StoredPartialPredTable.__pg_resolved_excludes__[0].where_sql == "is_active"


def _build_virtual_gen_ns(
    pk_name: str,
    extra_cols: dict[str, tuple[Any, Any]],
    gen_fn: Callable[[Any], tuple[pgd.Generated, ...]],
    constraints_fn: Callable[[Any], tuple[pgd.TableConstraint, ...]] | None = None,
) -> dict[str, Any]:
    annotations: dict[str, Any] = {pk_name: pgd.Col[int]}
    ns: dict[str, Any] = {pk_name: pgd.pk()}
    for col_name, (col_ann, col_spec) in extra_cols.items():
        annotations[col_name] = col_ann
        ns[col_name] = col_spec
    ns["__annotations__"] = annotations
    ns["__generated__"] = classmethod(gen_fn)
    if constraints_fn is not None:
        ns["__constraints__"] = classmethod(constraints_fn)
    return ns


@pytest.mark.negative_guardrail
@pytest.mark.parametrize(
    ("case_id", "extra_cols", "gen_fn", "constraints_fn"),
    [
        pytest.param(
            "unique_table",
            {"a": (pgd.Col[int], pgd.col()), "v": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            lambda cls: (pgd.Unique(cls.v),),
            id="unique_table",
        ),
        pytest.param(
            "index_col",
            {"a": (pgd.Col[int], pgd.col()), "v": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            lambda cls: (pgd.Index(cls.v),),
            id="index_col",
        ),
        pytest.param(
            "index_expr",
            {"raw": (pgd.Col[str], pgd.col()), "v": (pgd.Col[str], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, pgd.func("lower", cls.raw, returns=str)),),
            lambda cls: (pgd.Index(pgd.func("lower", cls.v, returns=str)),),
            id="index_expr",
        ),
        pytest.param(
            "index_ordered_expr",
            {"raw": (pgd.Col[str], pgd.col()), "v": (pgd.Col[str], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, pgd.func("lower", cls.raw, returns=str)),),
            lambda cls: (pgd.Index(pgd.Index.col(pgd.func("lower", cls.v, returns=str))),),
            id="index_ordered_expr",
        ),
        pytest.param(
            "index_include",
            {"a": (pgd.Col[int], pgd.col()), "v": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            lambda cls: (pgd.Index(cls.a, include=(cls.v,)),),
            id="index_include",
        ),
        pytest.param(
            "inline_unique",
            {
                "a": (pgd.Col[int], pgd.col()),
                "v": (pgd.Col[int], dataclasses.replace(pgd.generated(), unique=True)),
            },
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            None,
            id="inline_unique",
        ),
        pytest.param(
            "inline_index",
            {
                "a": (pgd.Col[int], pgd.col()),
                "v": (pgd.Col[int], dataclasses.replace(pgd.generated(), index=True)),
            },
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            None,
            id="inline_index",
        ),
        pytest.param(
            "temporal_unique",
            {"k": (pgd.Col[int], pgd.generated()), "span": (pgd.Col[pgd.Range[date]], pgd.col())},
            lambda cls: (pgd.Generated(cls.k, pgd.lit(1)),),
            lambda cls: (pgd.TemporalUnique(cls.k, cls.span),),
            id="temporal_unique",
        ),
        pytest.param(
            "exclude_elem",
            {"k": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.k, pgd.lit(1)),),
            lambda cls: (pgd.Exclude((cls.k, "=")),),
            id="exclude_elem",
        ),
        pytest.param(
            "partial_index_cmp",
            {"a": (pgd.Col[int], pgd.col()), "v": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, cls.a + 1),),
            lambda cls: (pgd.Index(cls.a, where=cls.v > 0),),
            id="partial_index_cmp",
        ),
        pytest.param(
            "partial_index_bool",
            {"a": (pgd.Col[int], pgd.col()), "is_active": (pgd.Col[bool], pgd.generated())},
            lambda cls: (pgd.Generated(cls.is_active, cls.a > 0),),
            lambda cls: (pgd.Index(cls.a, where=cls.is_active),),
            id="partial_index_bool",
        ),
        pytest.param(
            "partial_index_compound",
            {"a": (pgd.Col[int], pgd.col()), "v": (pgd.Col[int], pgd.generated())},
            lambda cls: (pgd.Generated(cls.v, cls.a * 2),),
            lambda cls: (pgd.Index(cls.a, where=(cls.a > 0) & (cls.v < 100)),),
            id="partial_index_compound",
        ),
        pytest.param(
            "partial_exclude_bool",
            {"a": (pgd.Col[int], pgd.col()), "is_active": (pgd.Col[bool], pgd.generated())},
            lambda cls: (pgd.Generated(cls.is_active, cls.a > 0),),
            lambda cls: (pgd.Exclude((cls.a, "="), where=cls.is_active),),
            id="partial_exclude_bool",
        ),
    ],
)
def test_virtual_generated_column_rejected_by_constraints_and_indexes(
    case_id: str,
    extra_cols: dict[str, tuple[Any, Any]],
    gen_fn: Callable[[Any], tuple[pgd.Generated, ...]],
    constraints_fn: Callable[[Any], tuple[pgd.TableConstraint, ...]] | None,
) -> None:
    cls_name = f"Virt{''.join(part.title() for part in case_id.split('_'))}"
    ns = _build_virtual_gen_ns(f"virt_{case_id}_id", extra_cols, gen_fn, constraints_fn)
    with pytest.raises(pgd.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):
        type(cls_name, (pgd.Table,), ns, schema="app")


def test_single_site_generated_and_partition_key_declarations_and_guardrails() -> None:
    from pgdorm.query._internal import CompiledDdl
    from tests.test_support.model_fixtures import (
        TIMESCALEDB,
        InlineGeneratedItem,
        InlineHashFkPartEvent,
        InlineListPartNote,
        InlineRangePartLog,
    )

    # 1. Single-site pgd.generated(lambda t: ...) defaults to VIRTUAL, supports STORED opt-in
    assert InlineGeneratedItem.label_virtual.generated is not None
    assert InlineGeneratedItem.label_virtual.generated.mode is pgd.enums.GeneratedMode.VIRTUAL
    assert InlineGeneratedItem.total_stored.generated is not None
    assert InlineGeneratedItem.total_stored.generated.mode is pgd.enums.GeneratedMode.STORED
    gen_ddls = "\n".join(
        d.sql for d in CompiledDdl.create_table_from_ir(InlineGeneratedItem._to_ir_spec())
    )
    assert "GENERATED ALWAYS AS" in gen_ddls
    assert "VIRTUAL" in gen_ddls
    assert "STORED" in gen_ddls
    item = InlineGeneratedItem(first_name="Ada", last_name="Lovelace", qty=2, unit_cents=500)
    assert item.first_name == "Ada"

    # Guardrails for pgd.generated(expr, ...)
    with pytest.raises(TypeError, match=r"expects a callable"):
        pgd.generated("first_name || last_name")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"must return a Col or Expr"):

        class BadInlineGenReturn(pgd.Table, schema="public"):
            bad_inline_gen_return_id: pgd.Col[int] = pgd.pk()
            val: pgd.Col[int] = pgd.generated(lambda _t: "raw-sql")  # ty: ignore[invalid-argument-type]

    with pytest.raises(pgd.SchemaLintError, match="duplicate expression"):

        class DualInlineAndHookGen(pgd.Table, schema="public"):
            dual_inline_and_hook_gen_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[int]
            x: pgd.Col[int] = pgd.generated(lambda t: t.a + 1)

            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return (pgd.Generated(cls.x, cls.a + 2),)

    # 2. Single-site pgd.partition_key(strategy=...) synthesizes PartitionBy cleanly
    assert InlineRangePartLog.__pg_partition_by__ == pgd.PartitionBy(
        strategy=pgd.enums.PartitionStrategy.RANGE,
        columns=("occurred_at",),
        col_refs=(InlineRangePartLog.occurred_at,),
    )
    assert InlineRangePartLog.__pg_pk_order__ == ("inline_range_part_log_id", "occurred_at")
    range_ddl = "\n".join(
        d.sql for d in CompiledDdl.create_table_from_ir(InlineRangePartLog._to_ir_spec())
    )
    assert "PARTITION BY RANGE (occurred_at)" in range_ddl

    assert InlineListPartNote.__pg_partition_by__ is not None
    assert InlineListPartNote.__pg_partition_by__.strategy is pgd.enums.PartitionStrategy.LIST
    assert InlineListPartNote.__pg_partition_by__.columns == ("region_code",)

    assert InlineHashFkPartEvent.__pg_partition_by__ is not None
    assert InlineHashFkPartEvent.__pg_partition_by__.strategy is pgd.enums.PartitionStrategy.HASH
    assert InlineHashFkPartEvent.guest_id.fk is not None
    assert InlineHashFkPartEvent.guest_id.fk.ref_table == "guest"

    # Guardrails for pgd.partition_key(strategy=...)
    with pytest.raises(pgd.SchemaLintError, match="both positionally and via strategy="):
        pgd.partition_key(
            pgd.enums.PartitionStrategy.RANGE,
            strategy=pgd.enums.PartitionStrategy.LIST,
        )

    with pytest.raises(TypeError, match=r"strategy=\.\.\..*PartitionStrategy"):
        pgd.partition_key(strategy="range")  # ty: ignore[invalid-argument-type]

    with pytest.raises(pgd.SchemaLintError, match="only valid when `fk` is given"):
        pgd.partition_key(
            pgd.enums.PartitionStrategy.RANGE,
            on_delete=pgd.enums.OnDelete.CASCADE,
        )

    with pytest.raises(pgd.SchemaLintError, match=r"multiple inline pg\.partition_key"):

        class MultiInlinePartKeys(pgd.Table, schema="public"):
            multi_inline_part_keys_id: pgd.Col[int] = pgd.pk()
            a: pgd.Col[int] = pgd.partition_key(pgd.enums.PartitionStrategy.RANGE)
            b: pgd.Col[int] = pgd.partition_key(pgd.enums.PartitionStrategy.LIST)

    with pytest.raises(pgd.SchemaLintError, match="cannot combine inline"):

        class InlineAndConstraintPartBy(pgd.Table, schema="public"):
            inline_and_constraint_part_by_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[int] = pgd.partition_key(pgd.enums.PartitionStrategy.RANGE)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.ts),)

    with pytest.raises(pgd.SchemaLintError, match="cannot combine inline"):

        class InlineAndExternalPart(pgd.Table, schema="public"):
            inline_and_external_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[int] = pgd.partition_key(pgd.enums.PartitionStrategy.RANGE)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.ExternalPartition(TIMESCALEDB, cls.ts),)

    with pytest.raises(pgd.SchemaLintError, match="unlogged=True cannot be combined"):

        class UnloggedInlinePart(pgd.Table, schema="public", unlogged=True):
            unlogged_inline_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[int] = pgd.partition_key(pgd.enums.PartitionStrategy.RANGE)
