from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pg
from pgdorm.model import CustomType, TypeDecorator, UnsetType, dump_json, to_svg_erd
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    Charge,
    CleaningTask,
    DoorEventDefault,
    Guest,
    GuestReview,
    MudBath,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomFixture,
    SecurityDeskLog,
    StageGuestFeed,
    Task,
    TaskKindType,
)


class KindCodeType(pg.TypeTable, codes={"ALPHA": "a_code"}, schema="public"):
    ALPHA = 1
    BETA = 2


class SingleCol(pg.Table, schema="public"):
    single_col_id: pg.Col[int] = pg.pk()


class StiEvent(pg.Table, schema="public"):
    sti_event_id: pg.Col[int] = pg.pk()
    task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)


class StiAlpha(StiEvent, variant=TaskKindType.CLEANING):
    payload: pg.Col[str] = pg.col()
    computed: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.computed, cls.payload),)


def test_column_descriptors_and_operators() -> None:
    g = Guest(email="Jumbo@Herd.Org", first_name="Jumbo", last_name="Savanna")
    assert g.first_name == "Jumbo"
    g.first_name = "Babar"
    assert g.first_name == "Babar"
    assert g.xmin is None
    assert "Guest(" in repr(g)
    assert g == Guest(email="Jumbo@Herd.Org", first_name="Babar", last_name="Savanna")
    assert (g == object()) is False

    r = Room(dormitory_id=1, number="101", floor=1, room_category_type_id=1, max_guests=2)  # ty: ignore[invalid-argument-type]
    assert r.amenities == []

    # Bound TypeDecorator, operators, ordering, range ops, and xmin helper
    assert "WHERE" in pg.compile(pg.select(Guest).where(Guest.email == "ABC@HERD.ORG")).sql
    assert "ORDER BY" in pg.compile(pg.select(Guest).order_by(Guest.first_name.desc())).sql
    assert (
        "&&"
        in pg.compile(
            pg.select(Booking).where(
                Booking.stay.overlaps(pg.Range(lower=date(2026, 1, 1), upper=date(2026, 1, 5)))
            )
        ).sql
    )
    assert "@>" in pg.compile(pg.select(Room).where(Room.amenities.contains(["mud"]))).sql
    xm = pg.xmin(Guest)
    assert xm.name == "xmin"
    assert xm.pg_type == "xid"

    with pytest.raises(TypeError, match=r"Comparing .* == None is forbidden"):
        _ = Guest.phone == None  # noqa: E711
    with pytest.raises(TypeError, match=r"Comparing .* != None is forbidden"):
        _ = Guest.phone != None  # noqa: E711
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
    fn_typed = pg.func("coalesce", Guest.guest_id, typed_p)
    assert fn_typed is not None
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        pg.func("coalesce", untyped_p)

    # Expr comparison operators, NULL/distinct/LIKE, boolean combinators, filter/over, ordering
    e_id = Guest.guest_id + 1
    for expr in (
        e_id <= 10,
        e_id >= 1,
        e_id != 5,
        e_id.is_null(),
        e_id.is_not_null(),
        e_id.is_distinct_from(Guest.guest_id),
        e_id.is_not_distinct_from(e_id),
        Guest.first_name.like("a%"),
        Guest.first_name.not_like("b%"),
        Guest.first_name.ilike("c%"),
    ):
        assert isinstance(expr, pg.Expr)

    aliased = pg.row_number().over(order_by=(Guest.guest_id.asc(),)).alias("rn")
    cond = (aliased <= 2) | ~(aliased >= 10)
    assert isinstance(cond, pg.Expr)
    assert aliased.asc().descending is False
    assert aliased.desc().descending is True
    assert isinstance(pg.count().filter(Guest.marketing_opt_in == True), pg.Expr)  # noqa: E712

    assert e_id.asc().expr is not None
    assert e_id.desc(nulls_first=True).nulls_first is True
    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):
        _ = e_id.asc(nulls_first=True, nulls_last=True)
    with pytest.raises(TypeError, match="aggregate expressions"):
        _ = e_id.filter(Guest.marketing_opt_in == True)  # noqa: E712


def test_create_and_patch_dtos_and_pydantic_integration() -> None:
    assert bool(pg.UNSET) is False
    assert isinstance(pg.UNSET, UnsetType)

    c1 = pg.Create(Region, code="EU", name="Europe")
    c2 = pg.Create(Region, code="EU", name="Europe")
    assert c1.target is Region
    assert c1.name == "Europe"
    assert c1.parent_region_id is pg.UNSET
    assert c1 == c2
    assert (c1 == object()) is False
    assert "Create[Region]" in repr(c1)
    assert c1.to_model().name == "Europe"

    with pytest.raises(AttributeError):
        _ = c1.does_not_exist

    p0 = pg.Patch(Region)
    assert not p0
    assert p0.get(Region.name) is pg.UNSET
    assert p0.set(Region.name, pg.UNSET) is p0
    p1 = p0.set(Region.name, "Africa").set(Region.parent_region_id, None)
    assert bool(p1)
    assert p1.get(Region.name) == "Africa"
    assert p1.name == "Africa"
    assert p1.dirty_fields() == ("name", "parent_region_id")
    assert p1 == pg.Patch(Region, name="Africa", parent_region_id=None)
    assert (p1 == object()) is False
    assert "Patch[Region]" in repr(p1)

    with pytest.raises(AttributeError):
        _ = p1.does_not_exist
    with pytest.raises(TypeError, match="NOT NULL"):
        pg.Patch(Region, name=None)
    with pytest.raises(ValueError, match="read-only"):
        p0.set(Region.region_id, 99)

    # Pydantic TypeAdapter round-trips for Table (plain, generated, single-col, STI), Create, Patch
    ta_plain = TypeAdapter(Region)
    pw_obj = ta_plain.validate_python(
        {"region_id": 1, "code": "EU", "name": "Europe", "parent_region_id": None}
    )
    assert pw_obj.name == "Europe"
    assert ta_plain.dump_python(pw_obj)["name"] == "Europe"

    ta_single = TypeAdapter(SingleCol)
    sc_obj = ta_single.validate_python({"single_col_id": 7})
    assert ta_single.dump_python(sc_obj) == {"single_col_id": 7}

    ta_gen = TypeAdapter(Charge)
    w_with_gen = ta_gen.validate_python(
        {
            "charge_id": 1,
            "booking_id": 1,
            "charge_kind_type_id": 1,
            "description": "Night",
            "quantity": 2,
            "unit_price": Decimal("10.00"),
            "amount": Decimal("20.00"),
        }
    )
    assert w_with_gen.amount == Decimal("20.00")
    w_no_gen = ta_gen.validate_python(
        {
            "charge_id": 2,
            "booking_id": 1,
            "charge_kind_type_id": 1,
            "description": "Tax",
            "unit_price": Decimal("5.00"),
        }
    )
    assert w_no_gen.description == "Tax"
    assert ta_gen.dump_python(w_with_gen)["charge_id"] == 1

    ta_sti = TypeAdapter(StiEvent)
    sti_obj = ta_sti.validate_python(
        {
            "sti_event_id": 1,
            "task_kind_type_id": TaskKindType.CLEANING,
            "payload": "hi",
            "computed": "HI",
        }
    )
    assert isinstance(sti_obj, StiAlpha)
    assert sti_obj.computed == "HI"
    assert ta_sti.dump_python(sti_obj)["payload"] == "hi"

    class CreateWrapper(BaseModel):
        item: pg.Create[Region]

    cw = CreateWrapper.model_validate({"item": {"code": "EU", "name": "Europe"}})
    assert cw.item.name == "Europe"
    assert cw.model_dump()["item"] == {"code": "EU", "name": "Europe"}

    class PatchWrapper(BaseModel):
        item: pg.Patch[Region]

    pw_wrap = PatchWrapper.model_validate({"item": {"name": "Europe", "parent_region_id": None}})
    assert pw_wrap.item.dirty_fields() == ("name", "parent_region_id")
    assert pw_wrap.model_dump()["item"] == {"name": "Europe", "parent_region_id": None}

    raw_create: Any = pg.Create
    raw_patch: Any = pg.Patch
    with pytest.raises(TypeError, match="Create must be parameterized"):
        TypeAdapter(raw_create)
    with pytest.raises(TypeError, match="Patch must be parameterized"):
        TypeAdapter(raw_patch)


def test_inheritance_rules_meta_and_schema_validation_edge_cases() -> None:
    # Nested CTI disjoint inheritance & fixed_variant auto-population via __init__
    c_alpha = CleaningTask(room_id=1, summary="d")
    assert c_alpha.task_kind_type_id == TaskKindType.CLEANING
    assert MudBath.__pg_table__ == "mud_bath"
    assert Task._to_ir_spec().checks  # STI variant IN (...) check
    assert CleaningTask._to_ir_spec().columns
    task_cls: Any = Task
    root_task = task_cls(task_kind_type_id=TaskKindType.CLEANING, room_id=1, summary="root")
    assert root_task.summary == "root"
    with pytest.raises(TypeError, match="Cannot set variant-only column"):
        task_cls(task_kind_type_id=TaskKindType.CLEANING, room_id=1, summary="root", extra_towels=3)

    # TableAlias __name__ and __pg_columns__
    w_alias: Any = Guest.alias("g2")
    assert w_alias.__name__ == "Guest(g2)"
    assert "first_name" in w_alias.__pg_columns__

    # PartitionBy list / hash + CustomType + Nested Annotated + int8range + to_svg_erd
    pb_list = pg.PartitionBy.list(Payment.payment_method_type_id)
    pb_hash = pg.PartitionBy.hash(Guest.guest_id)
    assert pb_list.strategy == "list"
    assert pb_hash.strategy == "hash"

    with pytest.raises(pg.SchemaLintError, match="non-empty"):

        class EmptyCustom(pg.Table, schema="public"):
            empty_custom_id: pg.Col[int] = pg.pk()
            bad_col: pg.Col[Annotated[str, CustomType(pg_type="  ")]] = pg.col()

    NestedInt = Annotated[Annotated[int, pg.Int4], pg.BigInt]

    class NestedIntTable(pg.Table, schema="public"):
        nested_int_table_id: pg.Col[int] = pg.pk()
        val: pg.Col[NestedInt] = pg.col()
        rng: pg.Col[pg.Range[int]] = pg.col()

    assert NestedIntTable.val.pg_type == "int8"
    assert NestedIntTable.rng.pg_type == "int8range"
    assert "<svg" in to_svg_erd(KindCodeType, Region)

    # Abstract & read_only _to_ir_spec errors
    with pytest.raises(TypeError, match="abstract mixin"):
        SecurityDeskLog._to_ir_spec()

    with pytest.raises(pg.SchemaLintError, match="read_only=True"):
        DoorEventDefault._to_ir_spec()

    # __default_filter__ validation errors & inheritance on subclass
    with pytest.raises(pg.SchemaLintError, match="must be a"):
        type(
            "BadFilter1",
            (pg.Table,),
            {
                "__annotations__": {"bad_filter1_id": pg.Col[int]},
                "bad_filter1_id": pg.pk(),
                "__default_filter__": 123,
            },
        )

    with pytest.raises(pg.SchemaLintError, match=r"must return pg\.Expr"):

        class BadFilter2(pg.Table, schema="public"):
            bad_filter2_id: pg.Col[int] = pg.pk()

            @classmethod
            def __default_filter__(cls) -> Any:
                return "not-expr"

    class FilterMix(pg.Table, abstract=True):
        active: pg.Col[bool] = pg.col(default=True)

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool]:
            return cls.active == True  # noqa: E712

    class InheritedFilterTable(FilterMix, schema="public"):
        inherited_filter_table_id: pg.Col[int] = pg.pk()

    assert len(InheritedFilterTable.__pg_filters__) == 1

    class NoneFilterTable(pg.Table, schema="public"):
        none_filter_table_id: pg.Col[int] = pg.pk()

        @classmethod
        def __default_filter__(cls) -> pg.Expr[bool] | None:
            return None

    assert len(NoneFilterTable.__pg_filters__) == 1
    assert NoneFilterTable.__pg_filters__[0](NoneFilterTable) is None
    assert "WHERE" not in pg.compile(pg.select(NoneFilterTable)).sql

    # Subclass concrete table without variant
    with pytest.raises(pg.SchemaLintError, match="Single-Table Inheritance"):

        class BadSub(Region):
            extra: pg.Col[str] = pg.col()

    # Discriminated root with zero STI variants exercises build_inheritance_checks empty path
    class LonelyRoot(pg.Table, schema="public"):
        lonely_root_id: pg.Col[int] = pg.pk()
        task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

    assert LonelyRoot._to_ir_spec().checks == ()

    # TypeTable enum= rejection, unknown codes key, duplicate variant
    with pytest.raises(pg.SchemaLintError, match="subclasses IntEnum directly"):

        class EnumKwBadType(pg.TypeTable, enum=TaskKindType, schema="public"):
            A = 1

    with pytest.raises(pg.SchemaLintError, match="contains keys not in"):

        class BadCodesType(pg.TypeTable, codes={"NOPE": "z"}, schema="public"):
            ALPHA = 1

    with pytest.raises(pg.SchemaLintError, match="Duplicate variant"):

        class DupSti(Payment, variant=PaymentMethodType.CARD):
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

    with pytest.raises(
        pg.SchemaLintError,
        match=r"Partitioned table .* must declare primary key \(bad_part_id, ts\)",
    ):

        class BadPart(pg.Table, schema="public"):
            bad_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[date] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(cls.ts),)

    # validate_schema_set exercises resolve_table_index_names on table without PK
    assert "<svg" in to_svg_erd(StageGuestFeed)
    _ = (CardPayment, GuestReview, RoomFixture)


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


def test_inspect_registry_expr_and_query_boundary_branches() -> None:
    from dataclasses import dataclass

    from pgdorm.migrate._catalog import PgClass
    from tests.test_support.dorm import (
        Bath,
        GuestReview,
        GuestReviewArchive,
        Room,
        RoomCategory,
        StageGuestFeed,
    )

    # Expr.contained_by
    assert "<@" in pg.compile(pg.select(Room).where(Room.amenities.contained_by(["spa"]))).sql

    # constraint_name & index_name edge branches
    with pytest.raises(TypeError, match="Expected Col descriptors"):
        pg.constraint_name(Guest, "email")  # ty: ignore[invalid-argument-type]
    assert pg.constraint_name(Guest, Guest.email, kind="unique").startswith("uq_")
    with pytest.raises(ValueError, match="cannot combine"):
        pg.constraint_name(Guest, Guest.email, check=Room.max_weight_kg >= 500)
    with pytest.raises(LookupError, match="no primary key"):
        pg.constraint_name(StageGuestFeed, kind="pk")
    with pytest.raises(ValueError, match="requires column"):
        pg.constraint_name(Guest)
    with pytest.raises(ValueError, match="Multiple constraints"):
        pg.constraint_name(Bath, Bath.room_fixture_id)

    with pytest.raises(LookupError):
        pg.index_name(Room, pg.Index.desc(Room.number))
    with pytest.raises(LookupError):
        pg.index_name(Room, Room.number.desc())
    with pytest.raises(LookupError):
        pg.index_name(Guest, pg.func("lower", Guest.email))
    with pytest.raises(LookupError):
        pg.index_name(PgClass, PgClass.relname)

    # Registry deduplication & NotImplemented fallback
    reg = pg.Registry(pg.Registry(Region), pg.Registry(Region))
    assert reg.tables == (Region,)
    reg.register(Region)
    assert reg.tables == (Region,)
    with pytest.raises(TypeError):
        _ = reg | 123  # ty: ignore[unsupported-operator]
    assert "<svg" in to_svg_erd(Region, Region)

    # by_name insert_many omitted Table column + default_factory column
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomIn:
        dormitory_id: int
        number: str
        floor: int
        room_category_type_id: RoomCategory
        max_guests: int

    ins_tbl = pg.insert_many(
        GuestReviewArchive,
        [GuestReview(guest_id=1, title="t", body="b", score=Decimal("9.0"))],
        by_name=True,
        exclude=("body", "featured"),
    )
    assert "guest_review_id" not in pg.compile(ins_tbl).sql
    ins_dto = pg.insert_many(
        Room,
        [
            _RoomIn(
                dormitory_id=1,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
            )
        ],
        by_name=True,
    )
    assert "amenities" in pg.compile(ins_dto).sql

    # DML returning non-target column in UPDATE ... FROM + scalar() type check
    upd_ret = (
        pg.update(Guest)
        .set(peanut_points=1)
        .from_(Region)
        .where(Guest.guest_id == 1)
        .returning(Region.code)
    )
    assert "RETURNING" in pg.compile(upd_ret).sql
    with pytest.raises(TypeError, match="requires a Select"):
        pg.scalar("not-a-select")  # ty: ignore[invalid-argument-type]
