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

_S = pgd.errors.SchemaLintError
_C = pgd.Col
_ON_DEL = pgd.enums.OnDelete


def _bad_tbl(
    exc: type[Exception],
    match: str,
    name: str,
    cols: dict[str, tuple[Any, Any]] | None = None,
    *,
    constraints: Callable[[Any], tuple[pgd.TableConstraint, ...]] | None = None,
    generated: Callable[[Any], tuple[pgd.Generated, ...]] | None = None,
    extra: dict[str, Any] | None = None,
    **kw: Any,
) -> None:
    pk = f"{''.join(f'_{c.lower()}' if c.isupper() else c for c in name).lstrip('_')}_id"
    c = cols or {}
    ns: dict[str, Any] = {
        "__annotations__": {pk: _C[int], **{k: v[0] for k, v in c.items()}},
        pk: pgd.pk(),
        **{k: v[1] for k, v in c.items()},
        **(extra or {}),
    }
    if constraints is not None:
        ns["__constraints__"] = classmethod(constraints)
    if generated is not None:
        ns["__generated__"] = classmethod(generated)
    with pytest.raises(exc, match=match):
        type(name, (pgd.Table,), ns, schema=kw.pop("schema", "public"), **kw)


def test_constraint_and_generated_lint_errors() -> None:
    de_id = DoorEvent.door_event_id
    bad_ref: Any = "email"
    no_act = _ON_DEL.NO_ACTION
    _bad_tbl(
        ValueError,
        "referenced columns",
        "BadFkEmpty",
        constraints=lambda c: (pgd.ForeignKey((c.bad_fk_empty_id,), (), on_delete=no_act),),
    )
    _bad_tbl(
        ValueError,
        "matching non-empty",
        "BadFkLen",
        {"a": (_C[int], pgd.col())},
        constraints=lambda c: (
            pgd.ForeignKey((c.bad_fk_len_id, c.a), (Region.region_id,), on_delete=no_act),
        ),
    )
    _bad_tbl(
        TypeError,
        "not-a-constraint",
        "UnitBrokenConstraint",
        {"label": (_C[str], pgd.col())},
        constraints=lambda _c: cast(tuple[pgd.Unique, ...], ("not-a-constraint",)),
    )
    _bad_tbl(
        _S,
        "must be declared as a `@classmethod`",
        "ClassAttrConstraint",
        {"label": (_C[str], pgd.col())},
        extra={"__constraints__": ()},
    )
    _bad_tbl(
        _S,
        r"`__indexes__` is not supported.*__constraints__",
        "TableWithIndexesHook",
        {"code": (_C[str], pgd.col())},
        extra={"__indexes__": classmethod(lambda c: (pgd.Index(c.code),))},
    )
    _bad_tbl(
        _S,
        r"Unique cannot be assigned.*__constraints__",
        "TableWithConstraintTupleAttr",
        {"code": (_C[str], pgd.col())},
        extra={"constraints": (pgd.Unique(de_id),)},
    )
    _bad_tbl(
        _S,
        "does not belong",
        "UnitBadConstraintCol",
        {"email": (_C[str], pgd.col())},
        constraints=lambda _c: (pgd.Unique(de_id),),
    )
    _bad_tbl(
        TypeError,
        "expects Col descriptors",
        "UnitStrConstraintCol",
        {"email": (_C[str], pgd.col())},
        constraints=lambda _c: (pgd.Unique(bad_ref),),
    )
    _bad_tbl(
        TypeError,
        "referenced columns must be Col",
        "UnitStrFkRef",
        {"email": (_C[str], pgd.col())},
        constraints=lambda c: (pgd.ForeignKey((c.email,), (bad_ref,), on_delete=no_act),),
    )
    _bad_tbl(
        _S,
        "duplicate PartitionBy",
        "UnitDupPart",
        {"ts": (_C[int], pgd.pk())},
        constraints=lambda c: (pgd.PartitionBy.range(c.ts), pgd.PartitionBy.range(c.ts)),
    )
    _bad_tbl(
        _S,
        "unknown column",
        "UnitBadPartCol",
        {"ts": (_C[int], pgd.pk())},
        constraints=lambda _c: (pgd.PartitionBy.range(de_id),),
    )
    _bad_tbl(
        TypeError,
        r"pg\.Generated",
        "UnitBadGenItem",
        {"x": (_C[int], pgd.generated())},
        generated=lambda _c: cast(tuple[pgd.Generated, ...], ("bad",)),
    )
    _bad_tbl(
        _S,
        "not declared with",
        "UnitGenNonGenCol",
        {"x": (_C[int], pgd.col())},
        generated=lambda c: (pgd.Generated(c.x, c.x + 1),),
    )
    _bad_tbl(
        _S,
        "duplicate expression",
        "UnitDupGen",
        {"a": (_C[int], pgd.col()), "x": (_C[int], pgd.generated())},
        generated=lambda c: (pgd.Generated(c.x, c.a + 1), pgd.Generated(c.x, c.a + 2)),
    )
    _bad_tbl(_S, "has no entry", "UnitMissingGen", {"x": (_C[int], pgd.generated())})
    for bad in (
        pgd.Unique(de_id),
        pgd.Index(de_id),
        pgd.Check(de_id > 0),
        pgd.ForeignKey((de_id,), (de_id,), on_delete=_ON_DEL.CASCADE),
        pgd.TemporalUnique(de_id, de_id),
        pgd.PartitionBy(strategy=pgd.enums.PartitionStrategy.RANGE, columns=("created_at",)),
    ):
        _bad_tbl(
            _S,
            r"cannot be assigned.*__constraints__",
            f"Bare{type(bad).__name__}Table",
            extra={"stray_constraint": bad},
        )
    with pytest.raises(_S, match="at least two columns"):
        pgd.TemporalUnique(de_id)
    with pytest.raises(_S, match="valid non-empty SQL expression"):
        pgd.ServerDefault(sql="'ok', smuggled_col text DEFAULT 'x'")
    assert pgd.ServerDefault(is_identity=True).sql is None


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

    payload: dict[str, object] = {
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

    with pytest.raises(pgd.errors.SchemaLintError, match="non-empty"):

        class UnitBadCustom(pgd.Table, schema="public"):
            unit_bad_custom_id: pgd.Col[int] = pgd.pk()
            c: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type="  ")]] = pgd.col()

    # pg.lit infers date, time, timedelta, IPv4/IPv6, dict -> jsonb, list -> array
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
        "BIGINT[]",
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
    with pytest.raises(pgd.errors.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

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

    with pytest.raises(pgd.errors.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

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


def _low(col: Any) -> Any:
    return pgd.func("lower", col, returns=str)


_VIRT_AI = {"a": (_C[int], pgd.col()), "v": (_C[int], pgd.generated())}
_VIRT_STR = {"raw": (_C[str], pgd.col()), "v": (_C[str], pgd.generated())}
_VIRT_UQ = {
    "a": (_C[int], pgd.col()),
    "v": (_C[int], dataclasses.replace(pgd.generated(), unique=True)),
}
_VIRT_IX = {
    "a": (_C[int], pgd.col()),
    "v": (_C[int], dataclasses.replace(pgd.generated(), index=True)),
}
_VIRT_TU = {"k": (_C[int], pgd.generated()), "span": (_C[pgd.types.Range[date]], pgd.col())}
_VIRT_EX = {"k": (_C[int], pgd.generated())}
_VIRT_BL = {"a": (_C[int], pgd.col()), "is_active": (_C[bool], pgd.generated())}
_GEN_A1 = lambda c: (pgd.Generated(c.v, c.a + 1),)  # noqa: E731
_GEN_LOW = lambda c: (pgd.Generated(c.v, _low(c.raw)),)  # noqa: E731
_GEN_K1 = lambda c: (pgd.Generated(c.k, pgd.lit(1)),)  # noqa: E731
_GEN_GT = lambda c: (pgd.Generated(c.is_active, c.a > 0),)  # noqa: E731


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
        ("unique_table", _VIRT_AI, _GEN_A1, lambda c: (pgd.Unique(c.v),)),
        ("index_col", _VIRT_AI, _GEN_A1, lambda c: (pgd.Index(c.v),)),
        ("index_expr", _VIRT_STR, _GEN_LOW, lambda c: (pgd.Index(_low(c.v)),)),
        (
            "index_ordered_expr",
            _VIRT_STR,
            _GEN_LOW,
            lambda c: (pgd.Index(pgd.Index.col(_low(c.v))),),
        ),
        ("index_include", _VIRT_AI, _GEN_A1, lambda c: (pgd.Index(c.a, include=(c.v,)),)),
        ("inline_unique", _VIRT_UQ, _GEN_A1, None),
        ("inline_index", _VIRT_IX, _GEN_A1, None),
        ("temporal_unique", _VIRT_TU, _GEN_K1, lambda c: (pgd.TemporalUnique(c.k, c.span),)),
        ("exclude_elem", _VIRT_EX, _GEN_K1, lambda c: (pgd.Exclude((c.k, "=")),)),
        ("partial_index_cmp", _VIRT_AI, _GEN_A1, lambda c: (pgd.Index(c.a, where=c.v > 0),)),
        ("partial_index_bool", _VIRT_BL, _GEN_GT, lambda c: (pgd.Index(c.a, where=c.is_active),)),
        (
            "partial_index_compound",
            _VIRT_AI,
            lambda c: (pgd.Generated(c.v, c.a * 2),),
            lambda c: (pgd.Index(c.a, where=(c.a > 0) & (c.v < 100)),),
        ),
        (
            "partial_exclude_bool",
            _VIRT_BL,
            _GEN_GT,
            lambda c: (pgd.Exclude((c.a, "="), where=c.is_active),),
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
    with pytest.raises(pgd.errors.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):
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

    ps = pgd.enums.PartitionStrategy
    with pytest.raises(TypeError, match=r"expects a callable"):
        pgd.generated("first_name || last_name")  # ty: ignore[invalid-argument-type]
    _bad_tbl(
        TypeError,
        r"must return a Col or Expr",
        "BadInlineGenReturn",
        {"val": (_C[int], pgd.generated(lambda _t: "raw-sql"))},  # ty: ignore[invalid-argument-type]
    )
    _bad_tbl(
        _S,
        "duplicate expression",
        "DualInlineAndHookGen",
        {"a": (_C[int], pgd.col()), "x": (_C[int], pgd.generated(lambda t: t.a + 1))},
        generated=lambda c: (pgd.Generated(c.x, c.a + 2),),
    )

    # 2. Single-site pgd.partition_key(strategy=...) synthesizes PartitionBy cleanly
    assert InlineRangePartLog.__pg_partition_by__ == pgd.PartitionBy(
        strategy=ps.RANGE,
        columns=("occurred_at",),
        col_refs=(InlineRangePartLog.occurred_at,),
    )
    assert InlineRangePartLog.__pg_pk_order__ == ("inline_range_part_log_id", "occurred_at")
    range_ddl = "\n".join(
        d.sql for d in CompiledDdl.create_table_from_ir(InlineRangePartLog._to_ir_spec())
    )
    assert "PARTITION BY RANGE (occurred_at)" in range_ddl
    assert InlineListPartNote.__pg_partition_by__ is not None
    assert InlineListPartNote.__pg_partition_by__.strategy is ps.LIST
    assert InlineListPartNote.__pg_partition_by__.columns == ("region_code",)
    assert InlineHashFkPartEvent.__pg_partition_by__ is not None
    assert InlineHashFkPartEvent.__pg_partition_by__.strategy is ps.HASH
    assert InlineHashFkPartEvent.guest_id.fk is not None
    assert InlineHashFkPartEvent.guest_id.fk.ref_table == "guest"

    with pytest.raises(_S, match="both positionally and via strategy="):
        pgd.partition_key(ps.RANGE, strategy=ps.LIST)
    with pytest.raises(TypeError, match=r"strategy=\.\.\..*PartitionStrategy"):
        pgd.partition_key(strategy="range")  # ty: ignore[invalid-argument-type]
    with pytest.raises(_S, match="only valid when `fk` is given"):
        pgd.partition_key(ps.RANGE, on_delete=_ON_DEL.CASCADE)
    _bad_tbl(
        _S,
        r"multiple inline pg\.partition_key",
        "MultiInlinePartKeys",
        {"a": (_C[int], pgd.partition_key(ps.RANGE)), "b": (_C[int], pgd.partition_key(ps.LIST))},
    )
    _bad_tbl(
        _S,
        "cannot combine inline",
        "InlineAndConstraintPartBy",
        {"ts": (_C[int], pgd.partition_key(ps.RANGE))},
        constraints=lambda c: (pgd.PartitionBy.range(c.ts),),
    )
    _bad_tbl(
        _S,
        "cannot combine inline",
        "InlineAndExternalPart",
        {"ts": (_C[int], pgd.partition_key(ps.RANGE))},
        constraints=lambda c: (pgd.ExternalPartition(TIMESCALEDB, c.ts),),
    )
    _bad_tbl(
        _S,
        "unlogged=True cannot be combined",
        "UnloggedInlinePart",
        {"ts": (_C[int], pgd.partition_key(ps.RANGE))},
        unlogged=True,
    )


def test_partition_key_default_and_created_at_partition_by() -> None:
    import importlib
    from datetime import datetime

    import pgdorm.migrate as pgdm

    compiled_ddl = importlib.import_module("pgdorm.query._internal").CompiledDdl
    ps = pgd.enums.PartitionStrategy

    ns_def: dict[str, object] = {
        "__annotations__": {
            "part_def_log_id": _C[int],
            "at": _C[datetime],
            "msg": _C[str],
        },
        "part_def_log_id": pgd.pk(),
        "at": pgd.partition_key(ps.RANGE, default=pgd.fn.now()),
        "msg": pgd.col(),
    }
    part_def_log: type[pgd.Table] = type("PartDefLog", (pgd.Table,), ns_def, schema="ops")
    assert part_def_log.__pg_meta__.pk_order == ("part_def_log_id", "at")
    assert part_def_log.__pg_meta__.columns["at"].default_sql == "now()"
    ddl_def = "\n".join(
        d.sql for d in compiled_ddl.create_table_from_ir(part_def_log._to_ir_spec())
    )
    assert "DEFAULT now()" in ddl_def
    assert "PARTITION BY RANGE (at)" in ddl_def
    ins_def = pgd.compile(pgd.insert(part_def_log).values(part_def_log(msg="hello"))).sql
    assert '"at"' not in ins_def
    assert "(msg)" in ins_def

    ns_ca: dict[str, object] = {
        "__annotations__": {
            "part_ca_log_id": _C[int],
            "created_at": _C[datetime],
            "msg": _C[str],
        },
        "part_ca_log_id": pgd.pk(),
        "created_at": pgd.created_at(),
        "msg": pgd.col(),
        "__constraints__": classmethod(lambda cls: (pgd.PartitionBy.range(cls.created_at),)),
    }
    part_ca_log: type[pgd.Table] = type("PartCaLog", (pgd.Table,), ns_ca, schema="ops")
    assert part_ca_log.__pg_meta__.pk_order == ("part_ca_log_id", "created_at")
    ca_col = part_ca_log.__pg_meta__.columns["created_at"]
    assert ca_col.primary_key is True
    assert ca_col.partition_key is True
    assert ca_col.default_sql == "now()"
    ddl_ca = "\n".join(d.sql for d in compiled_ddl.create_table_from_ir(part_ca_log._to_ir_spec()))
    assert "DEFAULT now()" in ddl_ca
    assert "PARTITION BY RANGE (created_at)" in ddl_ca
    ins_ca = pgd.compile(pgd.insert(part_ca_log).values(part_ca_log(msg="world"))).sql
    assert "created_at" not in ins_ca
    assert "(msg)" in ins_ca

    snap = pgdm.snapshot_from_tables(part_def_log, part_ca_log, schema="ops")
    def_cols = {c.name: c for c in snap.tables["part_def_log"].columns}
    ca_cols = {c.name: c for c in snap.tables["part_ca_log"].columns}
    assert def_cols["at"].default_sql == "now()"
    assert ca_cols["created_at"].default_sql == "now()"
    assert pgdm.diff_snapshots(snap, snap) == ()
