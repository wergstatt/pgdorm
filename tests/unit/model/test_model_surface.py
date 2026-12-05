from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pg
from pgdorm.model import CustomType, TypeDecorator, UnsetType, dump_json, to_svg_erd


class UpperText(TypeDecorator[str, str]):
    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.upper()

    def process_result_value(self, value: str) -> str:
        return value.lower()


class KindCodeType(pg.TypeTable, codes={"ALPHA": "a_code"}, schema="public"):
    ALPHA = 1
    BETA = 2


KindCode = KindCodeType


class Widget(pg.Table, schema="public"):
    widget_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[Annotated[str, UpperText()]] = pg.col()
    note: pg.Col[str | None] = pg.col(default=None)
    active: pg.Col[bool] = pg.col(default=True)
    tags: pg.Col[list[str]] = pg.col(default_factory=list)
    span: pg.Col[pg.Range[int]] = pg.col(default=pg.Range(lower=0, upper=10))
    payload: pg.Col[pg.Json[dict[str, str]]] = pg.col(default_factory=dict)
    custom_tag: pg.Col[Annotated[str, CustomType(pg_type="citext")]] = pg.col(default="x")
    full_label: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_label, cls.name),)

    @classmethod
    def __default_filter__(cls) -> pg.Expr[bool]:
        return cls.active == True  # noqa: E712


class SingleCol(pg.Table, schema="public"):
    single_col_id: pg.Col[int] = pg.pk(default=pg.identity())


class PlainWidget(pg.Table, schema="public"):
    plain_widget_id: pg.Col[int] = pg.pk(default=pg.identity())
    title: pg.Col[str] = pg.col()
    note: pg.Col[str | None] = pg.col(default=None)


class StiEvent(pg.Table, schema="public"):
    sti_event_id: pg.Col[int] = pg.pk(default=pg.identity())
    kind_code_type_id: pg.Col[KindCode] = pg.discriminator(KindCodeType)


class StiAlpha(StiEvent, variant=KindCode.ALPHA):
    payload: pg.Col[str] = pg.col()
    computed: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.computed, cls.payload),)


class CtiBase(pg.Table, schema="public"):
    cti_base_id: pg.Col[int] = pg.pk(default=pg.identity())
    kind_code_type_id: pg.Col[KindCode] = pg.discriminator(KindCodeType)


class CtiAlpha(CtiBase, joined=True, variant=KindCode.ALPHA):
    detail: pg.Col[str] = pg.col()


class CtiAlphaChild(CtiAlpha, joined=True, variant=KindCode.BETA):
    extra: pg.Col[str] = pg.col()


def test_column_descriptors_and_operators() -> None:
    w = Widget(name="bolt")
    assert w.name == "bolt"
    w.name = "nut"
    assert w.name == "nut"
    assert w.tags == []
    assert w.xmin is None
    assert "Widget(" in repr(w)
    assert w == Widget(name="nut")
    assert (w == object()) is False

    # Bound TypeDecorator, operators, ordering, range ops, and xmin helper
    assert "WHERE" in pg.compile(pg.select(Widget).where(Widget.name == "abc")).sql
    assert "ORDER BY" in pg.compile(pg.select(Widget).order_by(Widget.name.desc())).sql
    assert (
        "&&"
        in pg.compile(pg.select(Widget).where(Widget.span.overlaps(pg.Range(lower=1, upper=5)))).sql
    )
    assert "@>" in pg.compile(pg.select(Widget).where(Widget.tags.contains(["a"]))).sql
    xm = pg.xmin(Widget)
    assert xm.name == "xmin"
    assert xm.pg_type == "xid"

    with pytest.raises(TypeError, match=r"Comparing .* == None is forbidden"):
        _ = Widget.note == None  # noqa: E711
    with pytest.raises(TypeError, match=r"Comparing .* != None is forbidden"):
        _ = Widget.note != None  # noqa: E711
    with pytest.raises(ValueError, match="param name must be non-empty"):
        pg.param("   ")


def test_expr_operators_coercion_ordering_and_filters() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    uid = uuid4()
    # Trigger _infer_scalar_pg_type branches via pg.lit
    assert pg.lit(1.5)._pg_type == "float8"
    assert pg.lit(Decimal("1.25"))._pg_type == "numeric"
    assert pg.lit(uid)._pg_type == "uuid"
    assert pg.lit(now)._pg_type == "timestamptz"
    assert pg.lit(b"raw")._pg_type == "bytea"

    # Untyped / typed param slots in function args
    typed_p = pg.param("lim", int)
    untyped_p = pg.param("raw")
    fn_typed = pg.func("coalesce", Widget.widget_id, typed_p)
    assert fn_typed is not None
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        pg.func("coalesce", untyped_p)

    # Expr comparison operators, NULL/distinct/LIKE, boolean combinators, filter/over, ordering
    e_id = Widget.widget_id + 1
    for expr in (
        e_id <= 10,
        e_id >= 1,
        e_id != 5,
        e_id.is_null(),
        e_id.is_not_null(),
        e_id.is_distinct_from(Widget.widget_id),
        e_id.is_not_distinct_from(e_id),
        Widget.name.like("a%"),
        Widget.name.not_like("b%"),
        Widget.name.ilike("c%"),
    ):
        assert isinstance(expr, pg.Expr)

    aliased = pg.row_number().over(order_by=(Widget.widget_id.asc(),)).alias("rn")
    cond = (aliased <= 2) | ~(aliased >= 10)
    assert isinstance(cond, pg.Expr)
    assert aliased.asc().descending is False
    assert aliased.desc().descending is True
    assert isinstance(pg.count().filter(Widget.active == True), pg.Expr)  # noqa: E712

    assert e_id.asc().expr is not None
    assert e_id.desc(nulls_first=True).nulls_first is True
    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):
        _ = e_id.asc(nulls_first=True, nulls_last=True)
    with pytest.raises(TypeError, match="aggregate expressions"):
        _ = e_id.filter(Widget.active == True)  # noqa: E712


def test_create_and_patch_dtos_and_pydantic_integration() -> None:
    assert bool(pg.UNSET) is False
    assert isinstance(pg.UNSET, UnsetType)

    c1 = pg.Create(PlainWidget, title="Hammer")
    c2 = pg.Create(PlainWidget, title="Hammer")
    assert c1.target is PlainWidget
    assert c1.title == "Hammer"
    assert c1.note is pg.UNSET
    assert c1 == c2
    assert (c1 == object()) is False
    assert "Create[PlainWidget]" in repr(c1)
    assert c1.to_model().title == "Hammer"

    with pytest.raises(AttributeError):
        _ = c1.does_not_exist

    p0 = pg.Patch(PlainWidget)
    assert not p0
    assert p0.get(PlainWidget.title) is pg.UNSET
    assert p0.set(PlainWidget.title, pg.UNSET) is p0
    p1 = p0.set(PlainWidget.title, "Wrench").set(PlainWidget.note, None)
    assert bool(p1)
    assert p1.get(PlainWidget.title) == "Wrench"
    assert p1.title == "Wrench"
    assert p1.dirty_fields() == ("title", "note")
    assert p1 == pg.Patch(PlainWidget, title="Wrench", note=None)
    assert (p1 == object()) is False
    assert "Patch[PlainWidget]" in repr(p1)

    with pytest.raises(AttributeError):
        _ = p1.does_not_exist
    with pytest.raises(TypeError, match="NOT NULL"):
        pg.Patch(PlainWidget, title=None)
    with pytest.raises(ValueError, match="read-only"):
        p0.set(PlainWidget.plain_widget_id, 99)

    # Pydantic TypeAdapter round-trips for Table (plain, generated, single-col, STI), Create, Patch
    ta_plain = TypeAdapter(PlainWidget)
    pw_obj = ta_plain.validate_python({"plain_widget_id": 1, "title": "Saw", "note": None})
    assert pw_obj.title == "Saw"
    assert ta_plain.dump_python(pw_obj)["title"] == "Saw"

    ta_single = TypeAdapter(SingleCol)
    sc_obj = ta_single.validate_python({"single_col_id": 7})
    assert ta_single.dump_python(sc_obj) == {"single_col_id": 7}

    ta_gen = TypeAdapter(Widget)
    w_with_gen = ta_gen.validate_python(
        {"widget_id": 1, "name": "gear", "full_label": "GEAR", "custom_tag": "c"}
    )
    assert w_with_gen.full_label == "GEAR"
    w_no_gen = ta_gen.validate_python({"widget_id": 2, "name": "pin"})
    assert w_no_gen.name == "pin"
    assert ta_gen.dump_python(w_with_gen)["widget_id"] == 1

    ta_sti = TypeAdapter(StiEvent)
    sti_obj = ta_sti.validate_python(
        {"sti_event_id": 1, "kind_code_type_id": KindCode.ALPHA, "payload": "hi", "computed": "HI"}
    )
    assert isinstance(sti_obj, StiAlpha)
    assert sti_obj.computed == "HI"
    assert ta_sti.dump_python(sti_obj)["payload"] == "hi"

    class CreateWrapper(BaseModel):
        item: pg.Create[PlainWidget]

    cw = CreateWrapper.model_validate({"item": {"title": "Bolt"}})
    assert cw.item.title == "Bolt"
    assert cw.model_dump()["item"] == {"title": "Bolt"}

    class PatchWrapper(BaseModel):
        item: pg.Patch[PlainWidget]

    pw_wrap = PatchWrapper.model_validate({"item": {"title": "Bolt", "note": None}})
    assert pw_wrap.item.dirty_fields() == ("title", "note")
    assert pw_wrap.model_dump()["item"] == {"title": "Bolt", "note": None}

    raw_create: Any = pg.Create
    raw_patch: Any = pg.Patch
    with pytest.raises(TypeError, match="Create must be parameterized"):
        TypeAdapter(raw_create)
    with pytest.raises(TypeError, match="Patch must be parameterized"):
        TypeAdapter(raw_patch)


def test_inheritance_rules_meta_and_schema_validation_edge_cases() -> None:
    # Nested CTI disjoint inheritance & fixed_variant auto-population via __init__
    c_alpha = CtiAlpha(detail="d")
    assert c_alpha.kind_code_type_id == KindCode.ALPHA
    assert CtiAlphaChild.__pg_table__ == "cti_alpha_child"
    assert CtiBase._to_ir_spec().checks  # CTI variant IN (...) check
    assert CtiAlpha._to_ir_spec().columns

    # TableAlias __name__ and __pg_columns__
    w_alias: Any = Widget.alias("w2")
    assert w_alias.__name__ == "Widget(w2)"
    assert "name" in w_alias.__pg_columns__

    # PartitionBy list / hash + CustomType + Nested Annotated + int8range + to_svg_erd
    pb_list = pg.PartitionBy.list(StiEvent.kind_code_type_id)
    pb_hash = pg.PartitionBy.hash(Widget.widget_id)
    assert pb_list.strategy == "list"
    assert pb_hash.strategy == "hash"

    with pytest.raises(pg.SchemaLintError, match="non-empty"):

        class EmptyCustom(pg.Table, schema="public"):
            empty_custom_id: pg.Col[int] = pg.pk(default=pg.identity())
            bad_col: pg.Col[Annotated[str, CustomType(pg_type="  ")]] = pg.col()

    NestedInt = Annotated[Annotated[int, pg.Int4], pg.BigInt]

    class NestedIntTable(pg.Table, schema="public"):
        nested_int_table_id: pg.Col[int] = pg.pk(default=pg.identity())
        val: pg.Col[NestedInt] = pg.col()
        rng: pg.Col[pg.Range[int]] = pg.col()

    assert NestedIntTable.val.pg_type == "int8"
    assert NestedIntTable.rng.pg_type == "int8range"
    assert "<svg" in to_svg_erd(KindCodeType, PlainWidget)

    # Abstract & read_only _to_ir_spec errors
    class MyMixin(pg.Table, abstract=True):
        tag: pg.Col[str] = pg.col(default="a")

    with pytest.raises(TypeError, match="abstract mixin"):
        MyMixin._to_ir_spec()

    class ReadonlyView(pg.Table, read_only=True, schema="public"):
        label: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="read_only=True"):
        ReadonlyView._to_ir_spec()

    # __default_filter__ validation errors & inheritance on subclass
    with pytest.raises(pg.SchemaLintError, match="must be a"):
        type(
            "BadFilter1",
            (pg.Table,),
            {
                "__annotations__": {"bad_filter1_id": pg.Col[int]},
                "bad_filter1_id": pg.pk(default=pg.identity()),
                "__default_filter__": 123,
            },
        )

    with pytest.raises(pg.SchemaLintError, match=r"must return pg\.Expr"):

        class BadFilter2(pg.Table, schema="public"):
            bad_filter2_id: pg.Col[int] = pg.pk(default=pg.identity())

            @classmethod
            def __default_filter__(cls) -> Any:
                return "not-expr"

    class FilterMix(pg.Table, abstract=True):
        active: pg.Col[bool] = pg.col(default=True)

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool]:
            return cls.active == True  # noqa: E712

    class InheritedFilterTable(FilterMix, schema="public"):
        inherited_filter_table_id: pg.Col[int] = pg.pk(default=pg.identity())

    assert len(InheritedFilterTable.__pg_filters__) == 1

    class NoneFilterTable(pg.Table, schema="public"):
        none_filter_table_id: pg.Col[int] = pg.pk(default=pg.identity())

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool] | None:
            return None

    assert len(NoneFilterTable.__pg_filters__) == 1
    assert NoneFilterTable.__pg_filters__[0](NoneFilterTable) is None

    # Subclass concrete table without joined/variant
    with pytest.raises(pg.SchemaLintError, match="specify `joined=True`"):

        class BadSub(PlainWidget):
            extra: pg.Col[str] = pg.col()

    # CTI errors: missing variant, extra variant on plain parent, redeclared col
    with pytest.raises(pg.SchemaLintError, match="pass `variant=<EnumMember>`"):

        class MissingVar(CtiBase, joined=True):
            x: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match=r"requires parent .* to declare"):

        class ExtraVar(PlainWidget, joined=True, variant=KindCode.ALPHA):
            x: pg.Col[str] = pg.col()

    # Discriminated root with zero STI/CTI variants exercises build_inheritance_checks empty path
    class LonelyRoot(pg.Table, schema="public"):
        lonely_root_id: pg.Col[int] = pg.pk(default=pg.identity())
        kind_code_type_id: pg.Col[KindCode] = pg.discriminator(KindCodeType)

    assert LonelyRoot._to_ir_spec().checks == ()

    with pytest.raises(pg.SchemaLintError, match="cannot re-declare inherited column"):

        class RedeclCti(PlainWidget, joined=True):
            title: pg.Col[str] = pg.col()

    # TypeTable enum= rejection, unknown codes key, duplicate variant
    with pytest.raises(pg.SchemaLintError, match="subclasses IntEnum directly"):

        class EnumKwBadType(pg.TypeTable, enum=KindCode, schema="public"):
            A = 1

    with pytest.raises(pg.SchemaLintError, match="contains keys not in"):

        class BadCodesType(pg.TypeTable, codes={"NOPE": "z"}, schema="public"):
            ALPHA = 1

    with pytest.raises(pg.SchemaLintError, match="Duplicate variant"):

        class DupSti(StiEvent, variant=KindCode.ALPHA):
            y: pg.Col[str] = pg.col()

    # Primary key lint branches: missing PK, composite PK, wrong PK name, partitioned PK mismatch
    with pytest.raises(pg.SchemaLintError, match="must declare primary key"):

        class NoPk(pg.Table, schema="public"):
            val: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="composite PK"):

        class CompPk(pg.Table, schema="public"):
            a: pg.Col[int] = pg.pk()
            b: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="primary key must be named"):

        class WrongPk(pg.Table, schema="public"):
            id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match=r"Partitioned table .* must declare"):

        class BadPart(pg.Table, schema="public"):
            bad_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[date] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(cls.ts),)

    # validate_schema_set exercises resolve_table_index_names on table without PK + with unique
    class NoPkTemp(pg.Table, temp=True):
        a: pg.Col[int] = pg.col()
        b: pg.Col[int] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.a, cls.b),)

    assert "<svg" in to_svg_erd(NoPkTemp)


def test_arbitrary_py_type_decorator_and_non_scalar_enum_json() -> None:
    class Cents:
        def __init__(self, amount: int) -> None:
            self.amount = amount

    class CentsCodec(TypeDecorator[Cents, int]):
        impl = "int4"

        def process_bind_param(self, value: Cents) -> int:
            return value.amount

        def process_result_value(self, value: int) -> Cents:
            return Cents(value)

    class LedgerEntry(pg.Table, schema="public"):
        ledger_entry_id: pg.Col[int] = pg.pk()
        amount: pg.Col[Annotated[Cents, CentsCodec()]] = pg.col()

    # Custom non-PgValue PyT flows cleanly through operators, in_any, ne_all, and Col.to(...)
    q = pg.select(LedgerEntry).where(
        (LedgerEntry.amount == Cents(150))
        & (LedgerEntry.amount >= Cents(100))
        & LedgerEntry.amount.in_any([Cents(150), Cents(200)])
        & LedgerEntry.amount.ne_all([Cents(0)])
    )
    compiled = pg.compile(q)
    assert "ledger_entry" in compiled.sql
    u = (
        pg.update(LedgerEntry)
        .set(LedgerEntry.amount.to(Cents(250)))
        .where(LedgerEntry.ledger_entry_id == 1)
    )
    assert "UPDATE" in pg.compile(u).sql

    # Non-scalar Enum values (e.g. Decimal) serialize recursively via dump_json
    class Rate(Enum):
        STANDARD = Decimal("1.25")
        ZERO = 0

    assert dump_json({"rate": Rate.STANDARD, "zero": Rate.ZERO}) == '{"rate": "1.25", "zero": 0}'


def test_func_session_state_guardrails() -> None:
    # Transaction-local set_config and pg_advisory_xact_lock remain allowed.
    ok_cfg = pg.func("set_config", "app.tenant", "lisbon", True)
    assert "set_config" in pg.compile(pg.select_expr(ok_cfg)).sql
    ok_lock = pg.func("pg_advisory_xact_lock", 42)
    assert "pg_advisory_xact_lock" in pg.compile(pg.select_expr(ok_lock)).sql

    bad_calls: tuple[tuple[str, tuple[pg.PgValue, ...]], ...] = (
        ("set_config", ("work_mem", "16MB", False)),
        ("pg_catalog.set_config", ("work_mem", "16MB")),
        ("pg_advisory_lock", (1,)),
        ("pg_catalog.pg_try_advisory_lock", (1,)),
        ("pg_advisory_unlock_all", ()),
        ("dblink_connect", ("dbname=x",)),
        ("lo_open", (1, 0)),
    )
    for fn_name, fn_args in bad_calls:
        with pytest.raises(pg.QueryBuildError):
            pg.func(fn_name, *fn_args)

    assert pg.Table.__constraints__() == ()
    assert pg.Table.__generated__() == ()
    assert pg.Table.__default_filter__() is None
