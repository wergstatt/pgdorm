"""PL/pgSQL compiler and declarative trigger invariants."""

from datetime import date, time
from decimal import Decimal

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import plpgsql, triggers
from pgdorm.enums import TriggerEvent
from pgdorm.testing import TestDB
from pgdorm.trigger import TriggerContext, make_trigger
from tests.test_support.dorm import Dormitory, Region

pytestmark = pytest.mark.integration


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Unvalidated RecordRef.qualifier combined with the fixed '$$'/'$pgdorm$' "
        "delimiter toggle breaks out of CREATE FUNCTION and executes a second DDL statement"
    ),
)
async def test_plpgsql_record_ref_qualifier_blocks_multistatement_ddl(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    qualifier = (
        "NEW;\nEND;\n$pgdorm$;\nCREATE TABLE core.plpgsql_extra_table (id INT);\nSELECT $pgdorm$ $$"
    )
    body = plpgsql.block(plpgsql.return_(plpgsql.RecordRef(qualifier=qualifier)))

    async def _compile_and_apply() -> None:
        ddl = plpgsql.compile_trigger_function(schema="core", name="fn_record_ref_check", body=body)
        await pg_db._rust.execute_ddl(ddl)

    with pytest.raises((pg.QueryBuildError, ValueError)):
        await _compile_and_apply()

    created = await pg_db.all(
        pg.select(pgm.PgClass)
        .columns(pgm.PgClass.relname)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == "core") & (pgm.PgClass.relname == "plpgsql_extra_table"))
    )
    assert created == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "compile_trigger_function only toggles between '$$' and '$pgdorm$', so a "
        "raise_exception message containing both tokens breaks CREATE FUNCTION with 42601"
    ),
)
async def test_plpgsql_raise_exception_message_handles_both_dollar_delimiters(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    body = plpgsql.block(
        plpgsql.raise_exception("literal tokens $$ and $pgdorm$ rejected"),
        plpgsql.return_(plpgsql.RecordRef(qualifier="NEW")),
    )
    ddl = plpgsql.compile_trigger_function(schema="core", name="fn_delim_safe", body=body)
    await pg_db._rust.execute_ddl(ddl)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "PL/pgSQL expression emitter drops NEW./OLD. qualifiers and quotes TG_OP inside "
        "is_null(), func(), and ~ (NOT), failing at runtime with 42703"
    ),
)
async def test_plpgsql_preserves_record_qualifiers_and_tg_op_in_predicates_and_funcs(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)

    @pg.trigger_function
    def normalize_and_guard(tg: TriggerContext[Region]) -> plpgsql.Body:
        return plpgsql.block(
            plpgsql.if_(~tg.is_insert(), plpgsql.raise_exception("inserts only")),
            plpgsql.if_(
                tg.new.parent_region_id.is_null(),
                plpgsql.assign(tg.new.code, pg.func("lower", tg.new.code)),
            ),
            plpgsql.return_(tg.new),
        )

    tr = make_trigger(normalize_and_guard, events=[TriggerEvent.INSERT])
    fn_ddl, tr_ddl = tr.compile_ddl(Region)
    await pg_db._rust.execute_ddl(fn_ddl)
    await pg_db._rust.execute_ddl(tr_ddl)

    inserted = await pg_db.insert(Region(code="EU", name="Europe"))
    assert inserted.code == "eu"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "write_protect_when drops JOIN clauses in PL/pgSQL EXISTS subqueries, creating a "
        "trigger that fails with 42P01 missing FROM-clause entry on every write"
    ),
)
async def test_write_protect_when_preserves_join_clauses(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory)
    open_region = await pg_db.insert(Region(code="OPEN", name="Open Region"))
    locked_region = await pg_db.insert(Region(code="LOCKED", name="Locked Region"))

    tr = triggers.write_protect_when(
        pg.select(Dormitory).join(Region).where(Region.code == "LOCKED"),
        events=(TriggerEvent.INSERT,),
        name="protect_locked_region",
    )
    fn_ddl, tr_ddl = tr.compile_ddl(Dormitory)
    await pg_db._rust.execute_ddl(fn_ddl)
    await pg_db._rust.execute_ddl(tr_ddl)

    created = await pg_db.insert(
        Dormitory(
            region_id=open_region.region_id,
            code="D-OPEN",
            name="Open Dorm",
            city="Berlin",
            country="DE",
            timezone="UTC",
            check_in=time(14, 0),
            check_out=time(11, 0),
            city_tax=Decimal("2.00"),
            opened_on=date(2025, 1, 1),
        )
    )
    assert created.region_id == open_region.region_id
    assert locked_region.code == "LOCKED"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "triggers.forbid(TriggerEvent.TRUNCATE) hardcodes FOR EACH ROW, emitting invalid "
        "DDL rejected by PostgreSQL with 0A000"
    ),
)
async def test_forbid_truncate_preset_executes_on_live_pg(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    tr = triggers.forbid(TriggerEvent.TRUNCATE)
    fn_ddl, tr_ddl = tr.compile_ddl(Region)
    await pg_db._rust.execute_ddl(fn_ddl)
    await pg_db._rust.execute_ddl(tr_ddl)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Trigger.validate_for_table inspects function body accesses and update_of but "
        "skips columns referenced in when=, letting broken triggers reach CREATE TRIGGER"
    ),
)
async def test_trigger_validate_for_table_checks_when_predicate_columns(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)

    @pg.trigger_function
    def noop_guard(tg: TriggerContext[Region]) -> plpgsql.Body:
        return plpgsql.block(plpgsql.return_(tg.new))

    bad_when = pg.Expr(pg._pgdorm.RustExpr.column("nonexistent_col", "NEW")).is_not_null()
    tr = make_trigger(noop_guard, events=[TriggerEvent.INSERT], when=bad_when)

    with pytest.raises(pg.SchemaLintError, match="nonexistent_col"):
        tr.validate_for_table(Region)
