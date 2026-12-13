import pytest

import pgdorm as pg
from pgdorm.enums import TriggerEvent, TriggerLevel, TriggerTiming
from pgdorm.plpgsql import (
    RecordRef,
    assign,
    block,
    compile_trigger_function,
    if_,
    raise_exception,
    return_,
)
from pgdorm.trigger import Trigger, TriggerContext, make_trigger
from tests.test_support.dorm import (
    Booking,
    GuestReviewArchive,
    KeycardIssue,
    SecurityAlert,
    SecurityDeskLog,
    SecurityShift,
    closed_shift_guard,
)

pytestmark = pytest.mark.unit


def test_plpgsql_ast_and_compile_all_branches() -> None:
    ref: RecordRef[Booking] = RecordRef(qualifier="NEW")
    with pytest.raises(AttributeError):
        _ = ref._private
    assert ref.col(Booking.reference_code)._rust.to_plpgsql_sql() == "NEW.reference_code"
    assert ref.col("stay")._rust.to_plpgsql_sql() == "NEW.stay"

    with pytest.raises(pg.QueryBuildError, match="at least one statement"):
        if_(pg.lit(True))

    body = block(
        if_(
            ref.reference_code == "X",
            assign(Booking.reference_code, "Y"),
            else_=raise_exception("bad %", ref.reference_code, errcode="restrict_violation"),
        ),
        if_(
            ref.reference_code == "Z",
            return_(ref),
            else_=[return_(pg.lit(None)), return_(None)],
        ),
    )
    ddl = compile_trigger_function(
        schema="desk",
        name="sample_fn",
        body=body,
        or_replace=False,
        security_definer=True,
    )
    assert "CREATE FUNCTION desk.sample_fn()" in ddl.sql
    assert "SECURITY DEFINER" in ddl.sql
    assert "NEW.reference_code := 'Y';" in ddl.sql
    assert (
        "RAISE EXCEPTION 'bad %', NEW.reference_code USING ERRCODE = 'restrict_violation';"
        in ddl.sql
    )
    assert "RETURN NEW;" in ddl.sql
    assert "RETURN NULL;" in ddl.sql


def test_trigger_context_and_function_decorators() -> None:
    @pg.trigger_function
    def bare_fn(tg: TriggerContext[Booking]) -> pg.plpgsql.Body:
        _ = (tg.op, tg.table_name, tg.table_schema, tg.is_insert(), tg.is_update(), tg.is_delete())
        return block(return_(tg.new))

    assert bare_fn.resolve_schema() == "public"
    assert bare_fn.resolve_schema(default_schema="app") == "app"
    assert bare_fn.resolve_schema(table_cls=Booking) == "desk"
    assert "CREATE OR REPLACE FUNCTION desk.bare_fn()" in bare_fn.compile_ddl(table_cls=Booking).sql
    assert "DROP FUNCTION IF EXISTS desk.bare_fn()" in bare_fn.drop_ddl(table_cls=Booking).sql

    @pg.trigger_function(schema="security")
    def bad_fn(tg: TriggerContext[Booking]) -> pg.plpgsql.Body:
        return "not a body"  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.QueryBuildError, match=r"must return a pg\.plpgsql\.Body"):
        bad_fn.build_body(table_cls=Booking)


def test_trigger_validation_and_ddl() -> None:
    @pg.trigger_function
    def noop(tg: TriggerContext[Booking]) -> pg.plpgsql.Body:
        return block(return_(tg.new))

    with pytest.raises(pg.QueryBuildError, match="at least one TriggerEvent"):
        Trigger(fn=noop, timing=TriggerTiming.BEFORE, events=())

    tr = make_trigger(
        noop,
        timing=TriggerTiming.AFTER,
        events=(TriggerEvent.UPDATE,),
        for_each=TriggerLevel.ROW,
        update_of=(Booking.reference_code, "stay"),
        when=pg.lit(True),
    )
    assert tr.function_name == "noop"
    fn_ddl, tr_ddl = tr.compile_ddl(Booking)
    assert "CREATE OR REPLACE FUNCTION desk.noop()" in fn_ddl.sql
    assert "AFTER UPDATE OF reference_code, stay ON desk.booking" in tr_ddl.sql
    assert "WHEN (TRUE)" in tr_ddl.sql
    assert "DROP TRIGGER IF EXISTS tr_noop ON desk.booking" in tr.drop_ddl(Booking).sql


def test_mixin_trigger_missing_column_lints_at_subclass_creation() -> None:
    @pg.trigger_function
    def needs_missing_col(tg: TriggerContext[SecurityDeskLog]) -> pg.plpgsql.Body:
        return block(
            if_(tg.new.nonexistent_col == "x", raise_exception("boom")),
            return_(tg.new),
        )

    with pytest.raises(pg.SchemaLintError, match="missing column\\(s\\): nonexistent_col"):

        class BadTriggerTable(pg.Table, schema="public"):
            bad_trigger_table_id: pg.Col[int] = pg.pk(default=pg.identity())

            @classmethod
            def __triggers__(cls) -> tuple[Trigger, ...]:
                return (
                    Trigger(
                        fn=needs_missing_col,
                        timing=TriggerTiming.BEFORE,
                        events=(TriggerEvent.INSERT,),
                    ),
                )


def test_presets_and_dormitory_triggers() -> None:
    with pytest.raises(pg.QueryBuildError, match="forbid"):
        pg.triggers.forbid()
    with pytest.raises(pg.QueryBuildError, match="immutable_columns"):
        pg.triggers.immutable_columns()
    with pytest.raises(pg.QueryBuildError, match="mutable_only"):
        pg.triggers.mutable_only()
    with pytest.raises(pg.QueryBuildError, match="stamp"):
        pg.triggers.stamp(Booking.updated_at, on=())
    with pytest.raises(pg.QueryBuildError, match="write_protect_when"):
        pg.triggers.write_protect_when(pg.lit(True), events=())

    mut = pg.triggers.mutable_only(Booking.booking_status_type_id)
    with pytest.raises(pg.QueryBuildError, match="concrete Table"):
        mut.fn.build_body(table_cls=None)
    mut_fn_ddl, mut_tr_ddl = mut.compile_ddl(Booking)
    assert "NEW.reference_code IS DISTINCT FROM OLD.reference_code" in mut_fn_ddl.sql
    assert "NEW.booking_status_type_id" not in mut_fn_ddl.sql
    assert "BEFORE UPDATE ON desk.booking" in mut_tr_ddl.sql

    custom_stamp = pg.triggers.stamp("updated_at", value=pg.now())
    stamp_fn_ddl, _ = custom_stamp.compile_ddl(Booking)
    assert "NEW.updated_at := now();" in stamp_fn_ddl.sql

    wp_sel = pg.triggers.write_protect_when(pg.select(SecurityShift))
    wp_expr = pg.triggers.write_protect_when(pg.lit(True))
    wp_fn = pg.triggers.write_protect_when(lambda tg: tg.new.reference_code == "LOCKED")
    for wp in (wp_sel, wp_expr, wp_fn):
        fn_ddl, _ = wp.compile_ddl(Booking)
        assert "RAISE EXCEPTION" in fn_ddl.sql

    assert len(Booking.__pg_triggers__) == 2
    assert len(GuestReviewArchive.__pg_triggers__) == 1
    assert len(SecurityAlert.__pg_triggers__) == 1
    assert len(KeycardIssue.__pg_triggers__) == 1
    assert closed_shift_guard.schema == "security"
    assert closed_shift_guard.resolve_schema() == "security"


def test_trigger_and_plpgsql_validation_guardrails() -> None:
    with pytest.raises(pg.QueryBuildError, match=r"RecordRef\.qualifier"):
        compile_trigger_function(
            schema="core",
            name="fn_bad_qual",
            body=block(return_(RecordRef(qualifier="NEW; DROP TABLE x"))),
        )

    with pytest.raises(pg.SchemaLintError, match="_pgdorm"):

        @pg.trigger_function(schema="_pgdorm")
        def _bad_trig(tg: TriggerContext[Booking]) -> pg.plpgsql.Body:
            return block(return_(tg.new))

    @pg.trigger_function(schema="core")
    def _noop_trig(tg: TriggerContext[Booking]) -> pg.plpgsql.Body:
        return block(return_(tg.new))

    with pytest.raises(pg.SchemaLintError, match="TRUNCATE"):
        Trigger(
            fn=_noop_trig,
            timing=TriggerTiming.BEFORE,
            events=(TriggerEvent.TRUNCATE,),
            for_each=TriggerLevel.ROW,
        )

    tr_trunc = pg.triggers.forbid(TriggerEvent.TRUNCATE)
    assert tr_trunc.for_each is TriggerLevel.STATEMENT

    bad_when = pg.Expr(pg._pgdorm.RustExpr.column("no_such_col", "NEW")).is_not_null()
    with pytest.raises(pg.SchemaLintError, match="no_such_col"):
        make_trigger(_noop_trig, events=[TriggerEvent.INSERT], when=bad_when).validate_for_table(
            Booking
        )

    tg_ctx: TriggerContext[Booking] = TriggerContext(table=Booking)
    ok_when = tg_ctx.is_update() & tg_ctx.new.reference_code.is_not_null()
    make_trigger(_noop_trig, events=[TriggerEvent.UPDATE], when=ok_when).validate_for_table(Booking)
