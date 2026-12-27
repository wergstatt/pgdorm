from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pgd
from pgdorm import Col, Table
from pgdorm.enums import OnDelete
from pgdorm.model import (
    CustomType,
    Exclude,
    Extension,
    ExternalPartition,
    IndexAccessMethod,
    InfixOp,
    TemporalForeignKey,
    coerce_bool_predicate,
    required_extension_specs,
    required_extensions,
    resolve_pg_type,
)
from pgdorm.query._internal import compile_statement as compile_stmt
from tests.test_support.dorm import Booking, DoorEvent, Dormitory, Guest, Payment, Region
from tests.test_support.model_fixtures import (
    CUSTOM_GIST,
    GEO_OVERLAP,
    HNSW,
    L2_DIST,
    PGVECTOR,
    POSTGIS,
    TIMESCALEDB,
    AltVectorDoc,
    ExtItemBase,
    ExtItemKindType,
    GeoRegion,
    MetricSample,
    MetricSampleByName,
    RangeOnlyBooking,
    RangeOnlySlot,
    ScheduleBooking,
    ScheduleSlot,
    TrigramDoc,
    VectorDoc,
)

pytestmark = pytest.mark.unit


def test_leading_underscore_columns_rejected_and_private_attrs_ignored() -> None:
    assert "first_name" in Guest.__pg_columns__
    assert "last_name" in Guest.__pg_columns__
    assert "_col_first_name" in Guest.__slots__
    row = Guest(email="anne@dorm.pt", first_name="Anne", last_name="Herd")
    assert row.first_name == "Anne"
    assert row.last_name == "Herd"
    with pytest.raises(pgd.SchemaLintError, match="lowercase snake_case"):

        class BadLeadingUnderscore(Table, schema="public"):
            bad_leading_underscore_id: Col[int] = pgd.pk()
            _private_helper: int = 42
            __dunder__: Col[str] = pgd.col(default="x")
            _user: Annotated[Col[str], "meta"]


def test_column_alias_projection_on_table_and_table_alias() -> None:
    aliased = Dormitory.opened_on.alias("start")
    assert isinstance(aliased, pgd.Expr)
    q = compile_stmt(pgd.select(Dormitory).columns(aliased))
    assert "opened_on AS start" in q.sql

    d = Dormitory.alias("d")
    q2 = compile_stmt(pgd.select(d).columns(d.opened_on.alias("start")))
    assert "d.opened_on AS start" in q2.sql


def test_temporal_arithmetic_type_promotion() -> None:
    days = Dormitory.opened_on - Dormitory.opened_on
    assert days._pg_type == "int4"
    cost = days * 25
    assert cost._pg_type == "int4"

    next_week = Dormitory.opened_on + 7
    assert next_week._pg_type == "date"
    prev_day = Dormitory.opened_on - 1
    assert prev_day._pg_type == "date"

    elapsed = Payment.paid_at - Payment.paid_at
    assert elapsed._pg_type == "interval"
    assert (Dormitory.opened_on - date(2026, 1, 1))._pg_type == "int4"
    assert (Payment.paid_at - datetime(2026, 1, 1, tzinfo=UTC))._pg_type == "interval"
    assert (pgd.func("coalesce", Dormitory.opened_on, Dormitory.opened_on) + 1)._pg_type is None
    assert (Dormitory.opened_on + pgd.lit("x"))._pg_type == "date"  # ty: ignore[unsupported-operator]
    assert (Payment.paid_at + pgd.lit("x"))._pg_type == "timestamptz"  # ty: ignore[unsupported-operator]
    later = Payment.paid_at + timedelta(hours=1)
    assert later._pg_type == "timestamptz"
    earlier = Payment.paid_at - timedelta(minutes=5)
    assert earlier._pg_type == "timestamptz"


def test_now_serves_as_column_default_and_scalar_expr() -> None:
    assert Payment.paid_at.default_sql == "now()"
    now_expr = pgd.now()
    assert isinstance(now_expr, pgd.Expr)
    assert now_expr._pg_type == "timestamptz"
    q = compile_stmt(pgd.select(Payment).where(Payment.paid_at <= now_expr))
    assert "paid_at <= now()" in q.sql


def test_bare_bool_col_in_boolean_expressions() -> None:
    cases = (
        (DoorEvent.granted & (DoorEvent.dormitory_id == 1), "granted AND dormitory_id = $1"),
        ((DoorEvent.dormitory_id == 1) & DoorEvent.granted, "dormitory_id = $1 AND granted"),
        (DoorEvent.granted | (DoorEvent.dormitory_id == 1), "granted OR dormitory_id = $1"),
        ((DoorEvent.dormitory_id == 1) | DoorEvent.granted, "dormitory_id = $1 OR granted"),
        (DoorEvent.granted & DoorEvent.granted, "granted AND granted"),
        (DoorEvent.granted | DoorEvent.granted, "granted OR granted"),
        (~DoorEvent.granted, "NOT (granted)"),
        (pgd.and_(DoorEvent.granted), "granted"),
        (pgd.and_(DoorEvent.granted, DoorEvent.dormitory_id == 1), "granted AND dormitory_id = $1"),
        (pgd.or_(DoorEvent.granted, DoorEvent.dormitory_id == 1), "granted OR dormitory_id = $1"),
    )
    for pred, expected_sql in cases:
        compiled = compile_stmt(pgd.select(DoorEvent).where(pred))
        assert expected_sql in compiled.sql

    q_guests = compile_stmt(
        pgd.select(Guest).where(
            Guest.reinforced_floor & Guest.extra_peanuts | ~Guest.marketing_opt_in
        )
    )
    assert "reinforced_floor AND extra_peanuts OR NOT (marketing_opt_in)" in q_guests.sql

    q_filter = compile_stmt(pgd.select(DoorEvent).columns(pgd.count().filter(DoorEvent.granted)))
    assert "FILTER (WHERE granted)" in q_filter.sql


def test_range_contains_scalar_binds_element_type_and_positional_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d_start = date(2026, 3, 1)
    d_end = date(2026, 3, 5)
    assert pgd.Range(d_start, d_end) == pgd.Range(lower=d_start, upper=d_end)
    assert pgd.Range(d_start, d_end, lower_inc=False, upper_inc=True) == pgd.Range(
        lower=d_start, upper=d_end, lower_inc=False, upper_inc=True
    )
    empty_r: pgd.Range[date] = pgd.Range(empty=True)
    assert empty_r.empty is True
    assert (empty_r.lower, empty_r.upper, empty_r.lower_inc, empty_r.upper_inc) == (
        None,
        None,
        False,
        False,
    )
    assert pgd.Range(d_start, d_end, lower_inc=True, upper_inc=True, empty=True) == empty_r
    rust_empty_r = pgd.compile(pgd.select_expr(pgd.lit(empty_r, pg_type="daterange"))).params[0]
    assert rust_empty_r == empty_r
    with pytest.raises(TypeError):
        pgd.Range(d_start, d_end, False)  # ty: ignore[too-many-positional-arguments]

    q_scalar = pgd.compile(pgd.select(Booking).where(Booking.stay.contains(d_start)))
    assert "stay @> $1" in q_scalar.sql
    assert q_scalar.param_types == ("DATE",)
    assert Booking.stay.contains(d_start).to_ddl_sql() == "stay @> '2026-03-01'::date"

    q_range = pgd.compile(
        pgd.select(Booking).where(Booking.stay.contains(pgd.Range(d_start, d_end)))
    )
    assert q_range.param_types == ("DATERANGE",)

    # Scalar range element must bypass any TypeDecorator attached to the Range column itself.
    class _RangeOnlyDecorator(pgd.TypeDecorator[pgd.Range[date], pgd.Range[date]]):
        impl = "daterange"

        def process_bind_param(self, value: pgd.Range[date]) -> pgd.Range[date]:
            raise AssertionError(f"Range decorator must not run for scalar element {value!r}")

    monkeypatch.setattr(Booking.stay, "type_decorator", _RangeOnlyDecorator())
    q_bypass = pgd.compile(pgd.select(Booking).where(Booking.stay.contains(d_start)))
    assert q_bypass.param_types == ("DATE",)

    # numrange and tsrange scalar element binding
    num_resolved = resolve_pg_type(Col[pgd.Range[Decimal]], col_origin=Col)
    num_col: Col[pgd.Range[Decimal]] = Col(
        name="bounds",
        resolved=num_resolved,
        owner=Region,
        spec=pgd.col(),
    )
    assert num_col.contains(Decimal("12.50")).to_ddl_sql() == "bounds @> 12.50"

    ts_col: Col[pgd.Range[pgd.Timestamp]] = Col(
        name="active_span",
        resolved=resolve_pg_type(Col[pgd.Range[pgd.Timestamp]], col_origin=Col),
        owner=Region,
        spec=pgd.col(),
    )
    assert (
        ts_col.contains(datetime(2026, 3, 1, 9, 30)).to_ddl_sql()
        == "active_span @> '2026-03-01 09:30:00'::timestamp"
    )
    assert num_resolved.pg_type == "numrange"


def test_lit_none_emits_untyped_sql_null_literal() -> None:
    null_lit = pgd.lit(None)
    assert null_lit._is_null_lit is True
    assert null_lit._pg_type is None
    assert null_lit.to_ddl_sql() == "NULL"

    q_sel = pgd.compile(pgd.select(Guest).columns(Guest.guest_id, pgd.lit(None)))
    assert "SELECT guest_id, NULL" in q_sel.sql
    assert q_sel.param_types == ()

    q_ins = pgd.compile(
        pgd.insert(Guest).from_select(
            pgd.select(Guest).columns(
                Guest.email, Guest.first_name, Guest.last_name, pgd.lit(None)
            ),
            columns=(Guest.email, Guest.first_name, Guest.last_name, Guest.phone),
        )
    )
    assert "NULL" in q_ins.sql
    assert q_ins.param_types == ()

    q_coalesce = pgd.compile(pgd.select(Guest).columns(pgd.coalesce(Guest.phone, pgd.lit(None))))
    assert "coalesce(phone, NULL)" in q_coalesce.sql
    assert q_coalesce.param_types == ()

    q_case = pgd.compile(
        pgd.select(Guest).columns(
            pgd.case((Guest.guest_id == 1, Guest.guest_id), else_=pgd.lit(None))
        )
    )
    assert "ELSE NULL" in q_case.sql

    # Explicit pg_type still binds a typed NULL parameter; == None comparisons remain forbidden.
    typed_null = pgd.lit(None, pg_type="text")
    assert typed_null._is_null_lit is True
    assert typed_null._pg_type == "text"
    q_typed = pgd.compile(pgd.select(Guest).columns(typed_null))
    assert q_typed.param_types == ("TEXT",)
    with pytest.raises(TypeError, match="is_null"):
        _ = Guest.phone == pgd.lit(None)


def test_missing_attr_in_any_dx_hints_and_string_fk_rejection() -> None:
    hint = r"Did you mean '\.in_any\(\)'\? \(pgdorm emits '= ANY\(\$1\)' for constant SQL shape\)"
    for target in (Guest.email, Guest.guest_id == 1):
        for bad_attr in ("in_", "is_in"):
            with pytest.raises(AttributeError, match=hint):
                getattr(target, bad_attr)
        missing_attr = "no_such_method"
        with pytest.raises(AttributeError, match="no_such_method") as exc_info:
            getattr(target, missing_attr)
        assert "in_any" not in str(exc_info.value)

    for bad_call in (
        lambda: pgd.fk(
            "core.region",  # ty: ignore[invalid-argument-type]
            on_delete=pgd.enums.OnDelete.RESTRICT,
        ),
        lambda: pgd.partition_key(
            "core.region",  # ty: ignore[invalid-argument-type]
            on_delete=pgd.enums.OnDelete.RESTRICT,
        ),
    ):
        with pytest.raises(
            pgd.SchemaLintError,
            match=r"string foreign-key targets are forbidden.*pg\.self_fk\(.*bridge table",
        ):
            bad_call()


def test_extension_toolkit_custom_index_ops_and_registry_extensions() -> None:
    assert str(HNSW) == "hnsw"
    assert Extension("vector", schema="public", version="0.8.0") == PGVECTOR
    assert InfixOp("~+", returns=bool).symbol == "~+"

    from pgdorm.query._internal import CompiledDdl

    ddl_cls = CompiledDdl
    ddls = [d.sql for d in ddl_cls.create_table_from_ir(VectorDoc._to_ir_spec())]
    assert any("USING hnsw" in s and "vector_l2_ops" in s and "m = 16" in s for s in ddls)
    assert any("WHERE is_active" in s for s in ddls)
    assert any("CHECK (is_active)" in s for s in ddls)
    assert "WHERE is_active" in pgd.compile(pgd.select(VectorDoc)).sql
    assert pgd.index_name(VectorDoc, VectorDoc.embedding, using=HNSW, where=VectorDoc.is_active)
    assert pgd.constraint_name(VectorDoc, check=VectorDoc.is_active)

    sub_expr = pgd.subquery(pgd.select(VectorDoc).columns(VectorDoc.embedding).limit(1))
    q_op = pgd.compile(
        pgd.select(VectorDoc)
        .columns(
            VectorDoc.embedding.op(L2_DIST, "[1,0,0,0,0,0,0,0]"),
            VectorDoc.embedding.op(L2_DIST, sub_expr),
            VectorDoc.embedding.op(L2_DIST, "[0,0,0,0,0,0,0,0]") < 0.5,
            VectorDoc.bounds.op(
                GEO_OVERLAP,
                pgd.cast("POLYGON((0 0,1 0,1 1,0 0))", "geometry(Polygon, 4326)", returns=str),
            ),
        )
        .where(VectorDoc.bounds.op(GEO_OVERLAP, "POLYGON((0 0,1 0,1 1,0 0))"))
    )
    assert "<->" in q_op.sql
    assert "&&" in q_op.sql

    carrier = VectorDoc.embedding.op(L2_DIST, sub_expr)
    assert pgd.compile(pgd.select(VectorDoc).columns(carrier), search_path="alt_schema").sql

    assert required_extensions((VectorDoc, TrigramDoc)) == ("vector", "postgis", "pg_trgm")
    assert required_extensions((ScheduleSlot, ScheduleBooking)) == ("btree_gist",)
    assert required_extensions((RangeOnlySlot, RangeOnlyBooking)) == ()
    assert required_extensions((GeoRegion,)) == ("postgis",)
    assert required_extensions((MetricSample, MetricSampleByName)) == ("timescaledb",)
    assert required_extension_specs((VectorDoc,)) == (PGVECTOR, POSTGIS)

    reg_a = pgd.Registry(VectorDoc, extensions=(PGVECTOR, "pg_trgm"))
    reg_b = pgd.Registry(MetricSample, extensions=(TIMESCALEDB, PGVECTOR))
    merged = reg_a | reg_b
    assert [e.name for e in merged.extensions] == ["vector", "pg_trgm", "timescaledb"]
    frozen = merged.freeze()
    assert frozen.extensions == merged.extensions
    assert frozen.replace(VectorDoc).extensions == merged.extensions
    assert merged.replace(VectorDoc).extensions == merged.extensions

    bad: Any = 123
    with pytest.raises(TypeError, match="Extension name must be a str"):
        Extension(bad)
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL extension name"):
        Extension("bad ext;")
    with pytest.raises(TypeError, match="Extension schema must be a str"):
        Extension("vector", schema=bad)
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL extension schema"):
        Extension("vector", schema="_pgdm")
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL extension schema"):
        Extension("vector", schema="_pgdc")
    with pytest.raises(TypeError, match="Extension version must be a str or None"):
        Extension("vector", version=bad)
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL extension version"):
        Extension("vector", version="1.0; DROP")
    with pytest.raises(TypeError, match="IndexAccessMethod name must be a str"):
        IndexAccessMethod(bad)
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL index access method"):
        IndexAccessMethod("Bad-AM")
    with pytest.raises(TypeError, match=r"expects a pg\.Extension or None"):
        IndexAccessMethod("hnsw", extension=bad)
    with pytest.raises(TypeError, match="operator symbol must be a str"):
        InfixOp(bad, returns=bool)
    for bad_op in ("", "a", "--", "/*", "*/", "<+", "+-"):
        with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL operator symbol"):
            InfixOp(bad_op, returns=bool)
    with pytest.raises(TypeError, match=r"returns=.*must be a Python type"):
        InfixOp("<->", returns=bad)
    with pytest.raises(TypeError, match=r"requires a typed pg\.InfixOp"):
        VectorDoc.embedding.op(bad, "x")
    with pytest.raises(TypeError, match=r"expects a pg\.Extension or None"):
        CustomType("vector(8)", extension=bad)
    with pytest.raises(TypeError, match="not a bare str"):
        pgd.Registry(VectorDoc, extensions="pg_trgm")
    with pytest.raises(pgd.SchemaLintError, match=r"must be pg\.Extension or str"):
        pgd.Registry(VectorDoc, extensions=(bad,))
    with pytest.raises(pgd.SchemaLintError, match=r"Conflicting pg\.Extension"):
        pgd.Registry(VectorDoc, extensions=(PGVECTOR, Extension("vector", version="0.9.0")))

    with pytest.raises(TypeError, match=r"with_=.*expects a Mapping"):
        pgd.Index(VectorDoc.embedding, with_=bad)
    with pytest.raises(TypeError, match="parameter key must be str"):
        pgd.Index(VectorDoc.embedding, with_={bad: 1})
    with pytest.raises(pgd.SchemaLintError, match="Invalid index storage parameter key"):
        pgd.Index(VectorDoc.embedding, with_={"Bad-Key": 1})
    with pytest.raises(ValueError, match="finite float"):
        pgd.Index(VectorDoc.embedding, with_={"ratio": float("nan")})
    with pytest.raises(TypeError, match=r"bool \| int \| float \| str"):
        pgd.Index(VectorDoc.embedding, with_={"m": [1]})  # ty: ignore[invalid-argument-type]
    for bad_sv in ("", "a\x00b", "1; DROP TABLE x", "'unterminated", "'bad'quote'", "'a\x00b'"):
        with pytest.raises(pgd.SchemaLintError, match="Invalid index storage parameter"):
            pgd.Index(VectorDoc.embedding, with_={"mode": bad_sv})

    with pytest.raises(pgd.SchemaLintError, match=r"Conflicting pg\.Extension"):
        required_extension_specs((VectorDoc, AltVectorDoc))


def test_temporal_fk_exclude_external_partition_and_bool_predicate() -> None:
    from pgdorm.query._internal import CompiledDdl

    ddl_cls = CompiledDdl
    booking_ddls = [d.sql for d in ddl_cls.create_table_from_ir(ScheduleBooking._to_ir_spec())]
    assert any("PERIOD during" in s and "FOREIGN KEY" in s for s in booking_ddls)
    assert any("EXCLUDE USING gist" in s and "WHERE (confirmed)" in s for s in booking_ddls)

    tfk = TemporalForeignKey(
        (ScheduleBooking.resource_id, ScheduleBooking.during),
        (ScheduleSlot.resource_id, ScheduleSlot.during),
        on_delete=OnDelete.NO_ACTION,
    )
    fk_err = pgd.ForeignKeyViolationError("boom")
    fk_err.constraint_name = ScheduleBooking.__pg_resolved_fks__[0].name
    fk_err.table_name = ScheduleBooking.__pg_table__
    assert fk_err.matches(tfk) is True

    tfk_sn = TemporalForeignKey(
        (ScheduleBooking.resource_id, ScheduleBooking.during),
        (ScheduleSlot.resource_id, ScheduleSlot.during),
        on_delete=pgd.SetNull(ScheduleBooking.resource_id),
    )
    assert isinstance(tfk_sn.on_delete, pgd.SetNull)

    sample_ddls = [d.sql for d in ddl_cls.create_table_from_ir(MetricSample._to_ir_spec())]
    assert sample_ddls
    assert "PARTITION BY" not in sample_ddls[0]
    assert MetricSample._to_ir_spec().external_partition is True
    assert MetricSampleByName._to_ir_spec().external_partition is True
    assert MetricSample.__pg_pk_order__ == ("metric_sample_id", "recorded_at")

    geo_ddls = [d.sql for d in ddl_cls.create_table_from_ir(GeoRegion._to_ir_spec())]
    assert any("EXCLUDE USING custom_gist" in s for s in geo_ddls)

    assert coerce_bool_predicate(VectorDoc.is_active, context="ctx")._pg_type == "bool"
    assert coerce_bool_predicate(VectorDoc.vector_doc_id == 1, context="ctx") is not None
    bad: Any = VectorDoc.vector_doc_id
    with pytest.raises(TypeError, match=r"boolean pg\.Expr\[bool\] or pg\.Col\[bool\]"):
        coerce_bool_predicate(bad, context="ctx")
    with pytest.raises(TypeError, match=r"typed pg\.Expr\[bool\] or pg\.Col\[bool\]"):
        coerce_bool_predicate("true", context="ctx")  # ty: ignore[invalid-argument-type]

    with pytest.raises(pgd.SchemaLintError, match=r"OnDelete\.RESTRICT.*OnDelete\.NO_ACTION"):
        TemporalForeignKey(
            (ScheduleBooking.resource_id, ScheduleBooking.during),
            (ScheduleSlot.resource_id, ScheduleSlot.during),
            on_delete=OnDelete.RESTRICT,
        )
    with pytest.raises(pgd.SchemaLintError, match="at least two columns"):
        TemporalForeignKey(
            (ScheduleBooking.during,),
            (ScheduleSlot.during,),
            on_delete=OnDelete.NO_ACTION,
        )
    with pytest.raises(pgd.SchemaLintError, match="trailing local column"):

        class BadTfkLocal(pgd.Table, schema="ext"):
            bad_tfk_local_id: pgd.Col[int] = pgd.pk()
            resource_id: pgd.Col[int] = pgd.col()
            during: pgd.Col[int] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    TemporalForeignKey(
                        (cls.resource_id, cls.during),
                        (ScheduleSlot.resource_id, ScheduleSlot.during),
                        on_delete=OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="trailing referenced column"):

        class BadTfkRef(pgd.Table, schema="ext"):
            bad_tfk_ref_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str] = pgd.col()
            first_name: pgd.Col[pgd.Range[date]] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    TemporalForeignKey(
                        (cls.email, cls.first_name),
                        (Guest.email, Guest.first_name),
                        on_delete=OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="requires at least one"):
        Exclude()
    with pytest.raises(TypeError, match="2-tuples"):
        Exclude(bad)
    with pytest.raises(TypeError, match=r"operator must be str or pg\.InfixOp"):
        Exclude((VectorDoc.embedding, bad))
    with pytest.raises(TypeError, match=r"expects a pg\.Extension"):
        ExternalPartition(bad, VectorDoc.embedding)
    with pytest.raises(pgd.SchemaLintError, match="requires at least one column"):
        ExternalPartition(TIMESCALEDB)
    with pytest.raises(TypeError, match="Col descriptors or non-empty str"):
        ExternalPartition(TIMESCALEDB, 123)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.SchemaLintError, match="unknown column"):

        class BadExtPartUnknown(pgd.Table, schema="ext"):
            bad_ext_part_unknown_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (ExternalPartition(TIMESCALEDB, "missing_col"),)

    with pytest.raises(
        pgd.SchemaLintError, match="cannot combine PartitionBy and ExternalPartition"
    ):

        class BadBothPart(pgd.Table, schema="ext"):
            bad_both_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[datetime] = pgd.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    ExternalPartition(TIMESCALEDB, cls.ts),
                    pgd.PartitionBy.range(cls.ts),
                )

    with pytest.raises(pgd.SchemaLintError, match="multiple PartitionBy/ExternalPartition"):

        class BadDupExtPart(pgd.Table, schema="ext"):
            bad_dup_ext_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[datetime] = pgd.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.PartitionBy.range(cls.ts),
                    ExternalPartition(TIMESCALEDB, cls.ts),
                )

    with pytest.raises(pgd.SchemaLintError, match=r"STI variant .* cannot declare Exclude"):

        class BadStiExclude(ExtItemBase, variant=ExtItemKindType.PRIMARY):
            span: pgd.Col[pgd.Range[date]] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (Exclude((cls.span, "&&")),)

    _ = CUSTOM_GIST
