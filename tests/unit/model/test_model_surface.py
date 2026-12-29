import json
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import CustomType, PgValue, UnsetType, dump_json, resolve_pg_type, to_svg_erd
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
    SpeciesType,
    StageGuestFeed,
    Task,
    TaskKindType,
)
from tests.test_support.model_fixtures import ExplicitNoneFilterTable


def test_column_descriptors_and_operators() -> None:
    g = Guest(email="Jumbo@Herd.Org", first_name="Jumbo", last_name="Savanna")
    assert g.first_name == "Jumbo"
    g.first_name = "Babar"
    assert g.first_name == "Babar"
    assert g.xmin is None
    assert "Guest(" in repr(g)
    assert g == Guest(email="Jumbo@Herd.Org", first_name="Babar", last_name="Savanna")
    assert (g == object()) is False

    r = Room(dormitory_id=1, number="101", floor=1, room_category_type_id=1, max_guests=2)
    assert r.amenities == []

    # Bound TypeDecorator, operators, ordering, range ops, and xmin helper
    assert "WHERE" in pgd.compile(pgd.select(Guest).where(Guest.email == "ABC@HERD.ORG")).sql
    assert "ORDER BY" in pgd.compile(pgd.select(Guest).order_by(Guest.first_name.desc())).sql
    assert (
        "&&"
        in pgd.compile(
            pgd.select(Booking).where(
                Booking.stay.overlaps(
                    pgd.types.Range(lower=date(2026, 1, 1), upper=date(2026, 1, 5))
                )
            )
        ).sql
    )
    assert "@>" in pgd.compile(pgd.select(Room).where(Room.amenities.contains(["mud"]))).sql
    xm = pgd.xmin(Guest)
    assert xm.name == "xmin"
    assert xm.pg_type == "xid"

    with pytest.raises(TypeError, match=r"Comparing .* == None is forbidden"):
        _ = Guest.phone == None  # noqa: E711 — tests TypeError guardrail on == None
    with pytest.raises(TypeError, match=r"Comparing .* != None is forbidden"):
        _ = Guest.phone != None  # noqa: E711 — tests TypeError guardrail on != None
    with pytest.raises(ValueError, match="param name must be non-empty"):
        pgd.param("   ", str)


def test_expr_operators_coercion_ordering_and_filters() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    uid = uuid4()
    # Trigger _infer_scalar_pg_type branches via pg.lit
    assert pgd.lit(1.5)._pg_type == "float8"
    assert pgd.lit(Decimal("1.25"))._pg_type == "numeric"
    assert pgd.lit(uid)._pg_type == "uuid"
    assert pgd.lit(now)._pg_type == "timestamptz"
    assert pgd.lit(b"raw")._pg_type == "bytea"

    from pgdorm import typing as pgt

    # Untyped / typed param slots in function args
    typed_p = pgd.param("lim", int)
    untyped_p = pgt.UntypedParamRef(name="raw")
    fn_typed = pgd.func("coalesce", Guest.guest_id, typed_p)
    assert fn_typed is not None
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        pgd.func("coalesce", untyped_p)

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
        assert isinstance(expr, pgd.Expr)

    aliased = pgd.fn.row_number().over(order_by=(Guest.guest_id.asc(),)).alias("rn")
    cond = (aliased <= 2) | ~(aliased >= 10)
    assert isinstance(cond, pgd.Expr)
    assert aliased.asc().descending is False
    assert aliased.desc().descending is True
    assert isinstance(pgd.fn.count().filter(Guest.marketing_opt_in), pgd.Expr)

    assert e_id.asc().expr is not None
    assert e_id.desc(nulls_first=True).nulls_first is True
    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):
        _ = e_id.asc(nulls_first=True, nulls_last=True)
    with pytest.raises(TypeError, match="aggregate expressions"):
        _ = e_id.filter(Guest.marketing_opt_in)


def test_create_and_patch_dtos_and_pydantic_integration() -> None:
    assert bool(pgd.UNSET) is False
    assert isinstance(pgd.UNSET, UnsetType)

    c1 = pgd.Create(Region, code="EU", name="Europe")
    c2 = pgd.Create(Region, code="EU", name="Europe")
    assert c1.target is Region
    assert c1.name == "Europe"
    assert c1.parent_region_id is pgd.UNSET
    assert c1 == c2
    assert (c1 == object()) is False
    assert "Create[Region]" in repr(c1)
    assert c1.to_model().name == "Europe"

    with pytest.raises(AttributeError):
        _ = c1.does_not_exist

    p0 = pgd.Patch(Region)
    assert not p0
    assert p0.get(Region.name) is pgd.UNSET
    assert p0.set(Region.name, pgd.UNSET) is p0
    p1 = p0.set(Region.name, "Africa").set(Region.parent_region_id, None)
    assert bool(p1)
    assert p1.get(Region.name) == "Africa"
    assert p1.name == "Africa"
    assert p1.dirty_fields() == ("name", "parent_region_id")
    assert p1 == pgd.Patch(Region, name="Africa", parent_region_id=None)
    assert (p1 == object()) is False
    assert "Patch[Region]" in repr(p1)

    with pytest.raises(AttributeError):
        _ = p1.does_not_exist
    with pytest.raises(TypeError, match="NOT NULL"):
        pgd.Patch(Region, name=None)
    with pytest.raises(ValueError, match="read-only"):
        p0.set(Region.region_id, 99)

    # Direct ColBase expression in pg.Generated(col, other_col)
    gen_direct = pgd.Generated(Guest.full_name, Guest.first_name)
    assert gen_direct.expr_sql == "first_name"

    # Pydantic TypeAdapter round-trips for Table (plain, generated, STI), Create, Patch
    ta_plain = TypeAdapter(Region)
    pw_obj = ta_plain.validate_python(
        {"region_id": 1, "code": "EU", "name": "Europe", "parent_region_id": None}
    )
    assert pw_obj.name == "Europe"
    assert ta_plain.dump_python(pw_obj)["name"] == "Europe"

    ta_gen = TypeAdapter(Charge)
    gen_payload = {
        "charge_id": 1,
        "booking_id": 1,
        "charge_kind_type_id": 1,
        "description": "Night",
        "quantity": 2,
        "unit_price": "10.00",
        "amount": "20.00",
    }
    w_with_gen = ta_gen.validate_json(json.dumps(gen_payload))
    assert w_with_gen.amount == Decimal("20.00")
    assert ta_gen.validate_python(w_with_gen) is w_with_gen
    with pytest.raises(ValidationError, match="Cannot manually assign generated column 'amount'"):
        ta_gen.validate_python(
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
    assert w_no_gen.amount is None
    assert ta_gen.dump_python(w_with_gen)["charge_id"] == 1

    ta_sti = TypeAdapter(Task)
    sti_obj = ta_sti.validate_python(
        {
            "task_id": 1,
            "task_kind_type_id": TaskKindType.CLEANING,
            "room_id": 1,
            "summary": "hi",
            "extra_towels": 4,
            "peanut_refill_kg": 2,
        }
    )
    assert isinstance(sti_obj, CleaningTask)
    assert sti_obj.extra_towels == 4
    assert ta_sti.dump_python(sti_obj)["summary"] == "hi"

    class CreateWrapper(BaseModel):
        item: pgd.Create[Region]

    cw = CreateWrapper.model_validate({"item": {"code": "EU", "name": "Europe"}})
    assert cw.item.name == "Europe"
    assert cw.model_dump()["item"] == {"code": "EU", "name": "Europe"}

    class PatchWrapper(BaseModel):
        item: pgd.Patch[Region]

    pw_wrap = PatchWrapper.model_validate({"item": {"name": "Europe", "parent_region_id": None}})
    assert pw_wrap.item.dirty_fields() == ("name", "parent_region_id")
    assert pw_wrap.model_dump()["item"] == {"name": "Europe", "parent_region_id": None}

    raw_create: Any = pgd.Create
    raw_patch: Any = pgd.Patch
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
    pb_list = pgd.PartitionBy.list(Payment.payment_method_type_id)
    pb_hash = pgd.PartitionBy.hash(Guest.guest_id)
    assert pb_list.strategy == "list"
    assert pb_hash.strategy == "hash"

    with pytest.raises(pgd.errors.SchemaLintError, match="non-empty"):

        class EmptyCustom(pgd.Table, schema="public"):
            empty_custom_id: pgd.Col[int] = pgd.pk()
            bad_col: pgd.Col[Annotated[str, CustomType(pg_type="  ")]] = pgd.col()

    NestedInt = Annotated[Annotated[int, pgd.types.Int4], pgd.types.BigInt]
    assert resolve_pg_type(pgd.Col[NestedInt], col_origin=pgd.Col).pg_type == "int8"
    assert resolve_pg_type(pgd.Col[pgd.types.Range[int]], col_origin=pgd.Col).pg_type == "int8range"
    assert "<svg" in to_svg_erd(SpeciesType, Region)

    # Abstract & read_only _to_ir_spec errors
    with pytest.raises(TypeError, match="abstract mixin"):
        SecurityDeskLog._to_ir_spec()

    with pytest.raises(pgd.errors.SchemaLintError, match="read_only=True"):
        DoorEventDefault._to_ir_spec()

    # __default_filter__ validation errors & inheritance on subclass
    with pytest.raises(pgd.errors.SchemaLintError, match="must be a"):
        type(
            "BadFilter1",
            (pgd.Table,),
            {
                "__annotations__": {"bad_filter1_id": pgd.Col[int]},
                "bad_filter1_id": pgd.pk(),
                "__default_filter__": 123,
            },
        )

    with pytest.raises(pgd.errors.SchemaLintError, match=r"must return pg\.Expr"):

        class BadFilter2(pgd.Table, schema="public"):
            bad_filter2_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __default_filter__(cls) -> Any:
                return "not-expr"

    class NoneFilterTable(pgd.Table, schema="public"):
        none_filter_table_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool] | None:
            return None

    assert len(NoneFilterTable.__pg_filters__) == 1
    assert NoneFilterTable.__pg_filters__[0](NoneFilterTable) is None
    assert "WHERE" not in pgd.compile(pgd.select(NoneFilterTable)).sql
    assert ExplicitNoneFilterTable.__pg_filters__ == ()
    # Single-column Table Pydantic serializer fast path (`len(col_names) == 1`)
    ta_single = TypeAdapter(NoneFilterTable)
    sc_obj = ta_single.validate_python({"none_filter_table_id": 7})
    assert ta_single.dump_python(sc_obj) == {"none_filter_table_id": 7}

    # Subclass concrete table without variant
    with pytest.raises(pgd.errors.SchemaLintError, match="Single-Table Inheritance"):

        class BadSub(Region):
            extra: pgd.Col[str] = pgd.col()

    # TypeTable enum= rejection, unknown codes key, duplicate variant
    with pytest.raises(pgd.errors.SchemaLintError, match="subclasses IntEnum directly"):

        class EnumKwBadType(pgd.TypeTable, enum=TaskKindType, schema="public"):
            A = 1

    with pytest.raises(pgd.errors.SchemaLintError, match="contains keys not in"):

        class BadCodesType(pgd.TypeTable, codes={"NOPE": "z"}, schema="public"):
            ALPHA = 1

    with pytest.raises(pgd.errors.SchemaLintError, match="Duplicate variant"):

        class DupSti(Payment, variant=PaymentMethodType.CARD):
            y: pgd.Col[str] = pgd.col()

    # Primary key lint branches: missing PK, composite PK, wrong PK name, partitioned PK mismatch
    with pytest.raises(pgd.errors.SchemaLintError, match="must declare primary key"):

        class NoPk(pgd.Table, schema="public"):
            val: pgd.Col[str] = pgd.col()

    with pytest.raises(pgd.errors.SchemaLintError, match="composite PK"):

        class CompPk(pgd.Table, schema="public"):
            a: pgd.Col[int] = pgd.pk()
            b: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.errors.SchemaLintError, match="primary key must be named"):

        class WrongPk(pgd.Table, schema="public"):
            id: pgd.Col[int] = pgd.pk()

    with pytest.raises(
        pgd.errors.SchemaLintError,
        match=r"Partitioned table .* must declare primary key \(bad_part_id, ts\)",
    ):

        class BadPart(pgd.Table, schema="public"):
            bad_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[date] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.ts),)

    # validate_schema_set exercises resolve_table_index_names on table without PK
    assert "<svg" in to_svg_erd(StageGuestFeed)
    _ = (CardPayment, GuestReview, RoomFixture)


def test_arbitrary_py_type_decorator_and_non_scalar_enum_json() -> None:
    # TypeDecorator-backed column flows cleanly through operators, in_any, ne_all, and Col.to(...)
    q = pgd.select(Guest).where(
        (Guest.email == "A@HERD.ORG")
        & (Guest.email >= "a@herd.org")
        & Guest.email.in_any(["A@HERD.ORG", "B@HERD.ORG"])
        & Guest.email.ne_all(["C@HERD.ORG"])
    )
    compiled = pgd.compile(q)
    assert "guest" in compiled.sql
    u = pgd.update(Guest).set(Guest.email.to("D@HERD.ORG")).where(Guest.guest_id == 1)
    assert "UPDATE" in pgd.compile(u).sql

    # Non-scalar Enum values (e.g. Decimal) serialize recursively via dump_json
    class Rate(Enum):
        STANDARD = Decimal("1.25")
        ZERO = 0

    assert dump_json({"rate": Rate.STANDARD, "zero": Rate.ZERO}) == '{"rate": "1.25", "zero": 0}'


def test_func_session_state_guardrails() -> None:
    # Transaction-local set_config and pg_advisory_xact_lock remain allowed.
    ok_cfg = pgd.func("set_config", "app.tenant", "lisbon", True)
    assert "set_config" in pgd.compile(pgd.select_expr(ok_cfg)).sql
    ok_lock = pgd.func("pg_advisory_xact_lock", 42)
    assert "pg_advisory_xact_lock" in pgd.compile(pgd.select_expr(ok_lock)).sql

    bad_calls: tuple[tuple[str, tuple[PgValue, ...]], ...] = (
        ("set_config", ("work_mem", "16MB", False)),
        ("pg_catalog.set_config", ("work_mem", "16MB")),
        ("pg_advisory_lock", (1,)),
        ("pg_catalog.pg_try_advisory_lock", (1,)),
        ("pg_advisory_unlock_all", ()),
        ("dblink_connect", ("dbname=x",)),
        ("lo_open", (1, 0)),
    )
    for fn_name, fn_args in bad_calls:
        with pytest.raises(pgd.errors.QueryBuildError):
            pgd.func(fn_name, *fn_args)

    assert pgd.Table.__constraints__() == ()
    assert pgd.Table.__generated__() == ()
    assert pgd.Table.__default_filter__() is None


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
    assert "<@" in pgd.compile(pgd.select(Room).where(Room.amenities.contained_by(["spa"]))).sql

    # constraint_name & index_name edge branches
    with pytest.raises(TypeError, match="Expected Col descriptors"):
        pgd.constraint_name(Guest, "email")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="ConstraintKind enum member"):
        pgd.constraint_name(Guest, Guest.email, kind="unique")  # ty: ignore[invalid-argument-type]
    assert pgd.constraint_name(Guest, Guest.email, kind=pgd.enums.ConstraintKind.UNIQUE).startswith(
        "uq__guest__email__"
    )
    assert pgd.constraint_name(Guest, kind=pgd.enums.ConstraintKind.PK).startswith("pk__guest__")
    assert pgd.enums.ConstraintKind is pgdm.enums.ConstraintKind
    with pytest.raises(ValueError, match="cannot combine"):
        pgd.constraint_name(Guest, Guest.email, check=Room.max_weight_kg >= 500)
    with pytest.raises(LookupError, match="no primary key"):
        pgd.constraint_name(StageGuestFeed, kind=pgd.enums.ConstraintKind.PK)
    with pytest.raises(ValueError, match="requires column"):
        pgd.constraint_name(Guest)
    with pytest.raises(ValueError, match="Multiple constraints"):
        pgd.constraint_name(Bath, Bath.room_fixture_id)

    with pytest.raises(LookupError):
        pgd.index_name(Room, pgd.Index.desc(Room.number))
    with pytest.raises(LookupError):
        pgd.index_name(Guest, pgd.Index.col(pgd.func("lower", Guest.email)))
    with pytest.raises(LookupError):
        pgd.index_name(Guest, pgd.func("lower", Guest.email))
    with pytest.raises(LookupError):
        pgd.index_name(PgClass, PgClass.relname)

    # Registry deduplication & NotImplemented fallback
    reg = pgd.Registry(pgd.Registry(Region), pgd.Registry(Region))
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

    ins_tbl = pgd.insert_many(
        GuestReviewArchive,
        [GuestReview(guest_id=1, title="t", body="b", score=Decimal("9.0"))],
        by_name=True,
        exclude=("body", "featured"),
    )
    assert "guest_review_id" not in pgd.compile(ins_tbl).sql
    ins_dto = pgd.insert_many(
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
    assert "amenities" in pgd.compile(ins_dto).sql

    # DML returning non-target column in UPDATE ... FROM + subquery() type check
    upd_ret = (
        pgd.update(Guest)
        .set(peanut_points=1)
        .from_(Region)
        .where(Guest.guest_id == 1)
        .returning(Region.code)
    )
    assert "RETURNING" in pgd.compile(upd_ret).sql
    with pytest.raises(TypeError, match="requires a Select"):
        pgd.subquery("not-a-select")  # ty: ignore[invalid-argument-type]

    # Hash partition modulus == 1 is the minimal valid lower bound
    h1 = pgd.PartitionBounds.hash(modulus=1, remainder=0)
    assert h1.values_sql == "WITH (MODULUS 1, REMAINDER 0)"
