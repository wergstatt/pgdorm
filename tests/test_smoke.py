from datetime import datetime

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import PgContainerInfo, TestDB


def test_pyo3_extension_loaded() -> None:
    assert pg.engine_version() == "0.1.0"
    assert pg.min_postgres_version() == 180_000


def test_schema_hygiene_singular_names_and_own_pk_lint() -> None:
    class WorkOrder(pg.Table):
        work_order_id: Col[int] = pg.pk(default=pg.identity())
        code: Col[str] = pg.col()

    assert WorkOrder.__pg_table__ == "work_order"

    # Explicit `name=` overrides are forbidden (strict 1-to-1 ClassName <-> snake_case)
    with pytest.raises(pg.SchemaLintError, match="name="):

        class CustomNamed(pg.Table, name="billing_item"):
            billing_item_id: Col[int] = pg.pk(default=pg.identity())

    # Non-TypeTable ending in `Type` is forbidden
    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class DeviceType(pg.Table):
            device_type_id: Col[int] = pg.pk(default=pg.identity())

    # Missing PK rejected
    with pytest.raises(pg.SchemaLintError, match="no_pk_id"):

        class NoPk(pg.Table):
            title: Col[str] = pg.col()

    # Bare `id` instead of `<table_name>_id` rejected
    with pytest.raises(pg.SchemaLintError, match="widget_id"):

        class Widget(pg.Table):
            id: Col[int] = pg.pk(default=pg.identity())

    # Composite PK on regular table rejected (guides user toward own PK + pg.Unique)
    with pytest.raises(pg.SchemaLintError, match=r"pg\.Unique"):

        class LineItem(pg.Table):
            order_id: Col[int] = pg.pk()
            line_no: Col[int] = pg.pk()

    # Partitioned table must include both `<table_name>_id` and partition key in PK
    with pytest.raises(pg.SchemaLintError, match="sensor_log_id"):

        class SensorLog(pg.Table, partition_by=pg.PartitionBy.range("logged_at")):
            event_id: Col[int] = pg.pk(default=pg.identity())
            logged_at: Col[datetime] = pg.pk()

    # Explicit opt-out for composite PK schemas works cleanly
    class LegacyJoins(pg.Table, strict_pk=False):
        left_id: Col[int] = pg.pk()
        right_id: Col[int] = pg.pk()

    assert LegacyJoins.__pg_table__ == "legacy_joins"


async def test_postgres_container_ready(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    rows = await pg_db.all(
        pg.select_expr(pg.cast(pg.func("current_setting", pg.lit("server_version_num")), "int4"))
    )
    ver = rows[0][0]
    assert isinstance(ver, int)
    assert ver >= pg.min_postgres_version()
    assert pg_db.schema.startswith("t_")
    assert pg_info.major_version >= 18


def test_dry_run_compile_guardrails_unset_and_null_safety() -> None:
    class Item(pg.Table):
        item_id: Col[int] = pg.pk(default=pg.identity())
        label: Col[str] = pg.col()
        note: Col[str | None] = pg.col(default=None)
        active: Col[bool] = pg.col(default=True)
        count: Col[int] = pg.col(default=0)

    # 1. `Col == None` / `Col != None` are forbidden (prevents shape splits & SQL NULL bugs)
    with pytest.raises(TypeError, match="is_not_distinct_from"):
        _ = Item.note == None  # noqa: E711
    with pytest.raises(TypeError, match="is_distinct_from"):
        _ = Item.note != None  # noqa: E711

    # 2. `IS NOT DISTINCT FROM` keeps 1 constant SQL shape & shape_hash for None vs non-None
    c_null = pg.compile(pg.select(Item).where(Item.note.is_not_distinct_from(None)))
    c_val = pg.compile(pg.select(Item).where(Item.note.is_not_distinct_from("hello")))
    assert c_null.sql == c_val.sql
    assert c_null.shape_hash == c_val.shape_hash
    assert '"note" IS NOT DISTINCT FROM $1' in c_null.sql
    assert c_null.param_types == ("TEXT",)
    assert c_null.cacheable is True
    assert c_null.requires_pg19 is False

    # 3. Trailing `/* op:... */` tag comment (preserved by PG 18 pg_stat_statements)
    tagged = pg.compile(pg.select(Item).where(Item.item_id == 1).tag("smoke.get_item"))
    assert tagged.sql.endswith("\n/* op:smoke.get_item */")

    # 4. `WHERE`-less UPDATE / DELETE blocked unless `.allow_full_table(reason=...)` is given
    with pytest.raises(pg.UnsafeDmlError, match="allow_full_table"):
        pg.compile(pg.update(Item).set(active=False))
    with pytest.raises(pg.UnsafeDmlError, match="allow_full_table"):
        pg.compile(pg.delete(Item))
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.delete(Item).allow_full_table(reason="   ")
    c_del_all = pg.compile(pg.delete(Item).allow_full_table(reason="test cleanup"))
    assert c_del_all.sql == 'DELETE FROM "item"'

    # 5. 3-state `pg.UNSET` skips omitted fields while keeping None / False / 0 / ""
    assert not bool(pg.UNSET)
    assert repr(pg.UNSET) == "UNSET"
    with pytest.raises(AttributeError, match="Unknown columns"):
        pg.update(Item).set(nonexistent=pg.UNSET)
    with pytest.raises(ValueError, match="at least one"):
        pg.compile(pg.update(Item).set(label=pg.UNSET).where(Item.item_id == 1))

    c_patch = pg.compile(
        pg.update(Item)
        .set(label=pg.UNSET, note=None, active=False, count=0)
        .where(Item.item_id == 1)
    )
    assert '"label"' not in c_patch.sql
    assert '"note" = $1' in c_patch.sql
    assert '"active" = $2' in c_patch.sql
    assert '"count" = $3' in c_patch.sql
    assert c_patch.param_types == ("TEXT", "BOOLEAN", "BIGINT", "BIGINT")

    # 6. Typed scalar expressions (`select_expr`, `cast`, `like`) compile with zero raw SQL
    c_scalar = pg.compile(
        pg.select_expr(pg.cast(pg.func("current_setting", pg.lit("server_version_num")), "int4"))
    )
    assert c_scalar.sql == "SELECT CAST(current_setting($1) AS INTEGER)"
    assert c_scalar.param_types == ("TEXT",)
    assert c_scalar.cacheable is True

    c_like = pg.compile(pg.select(Item).where(Item.label.like("pg_%") & Item.label.not_like("%x")))
    assert 'LIKE $1 AND "label" NOT LIKE $2' in c_like.sql
