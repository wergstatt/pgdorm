import inspect

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.typing as pgt


@pytest.mark.unit
def test_database_ddl_is_pool_only_with_expected_signatures() -> None:
    assert hasattr(pgd.Pool, "create_database")
    assert hasattr(pgd.Pool, "drop_database")
    assert not hasattr(pgt.ReadPool, "create_database")
    assert not hasattr(pgt.ReadPool, "drop_database")
    assert not hasattr(pgd.Transaction, "create_database")
    assert not hasattr(pgd.Transaction, "drop_database")

    create_sig = inspect.signature(pgd.Pool.create_database)
    assert list(create_sig.parameters) == ["self", "name", "template", "strategy"]
    assert create_sig.parameters["template"].kind is inspect.Parameter.KEYWORD_ONLY
    assert create_sig.parameters["template"].default is None
    assert create_sig.parameters["strategy"].kind is inspect.Parameter.KEYWORD_ONLY
    assert create_sig.parameters["strategy"].default is None

    dual_sig = inspect.signature(pgd.DualPool.create_database)
    assert list(dual_sig.parameters) == ["self", "name", "template", "strategy"]
    assert dual_sig.parameters["strategy"].kind is inspect.Parameter.KEYWORD_ONLY
    assert dual_sig.parameters["strategy"].default is None

    from pgdorm.query._internal import CompiledDdl

    assert CompiledDdl.create_database("app_db").sql == "CREATE DATABASE app_db"
    assert (
        CompiledDdl.create_database("app_db", template="tpl_db", strategy="file_copy").sql
        == "CREATE DATABASE app_db TEMPLATE tpl_db STRATEGY = FILE_COPY"
    )
    assert (
        CompiledDdl.create_database("app_db", strategy="wal_log").sql
        == "CREATE DATABASE app_db STRATEGY = WAL_LOG"
    )
    with pytest.raises(ValueError, match="strategy must be 'wal_log', 'file_copy', or None"):
        CompiledDdl.create_database("app_db", strategy="bogus")  # ty: ignore[invalid-argument-type]

    drop_sig = inspect.signature(pgd.Pool.drop_database)
    assert list(drop_sig.parameters) == ["self", "name", "if_exists", "force"]
    assert drop_sig.parameters["if_exists"].kind is inspect.Parameter.KEYWORD_ONLY
    assert drop_sig.parameters["if_exists"].default is True
    assert drop_sig.parameters["force"].kind is inspect.Parameter.KEYWORD_ONLY
    assert drop_sig.parameters["force"].default is False

    part_sig = inspect.signature(pgd.Pool.create_partition)
    assert "if_not_exists" in part_sig.parameters
    assert part_sig.parameters["if_not_exists"].kind is inspect.Parameter.KEYWORD_ONLY
    assert part_sig.parameters["if_not_exists"].default is True


@pytest.mark.unit
def test_add_foreign_key_ddl_canonicalizes_on_delete_actions() -> None:
    fk_snake = pgdm.FkSnapshot(
        name="fk_room_dorm_cycle",
        columns=("dormitory_id",),
        ref_schema="dorm",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
        on_delete="set_null",
    )
    fk_cols = pgdm.FkSnapshot(
        name="fk_room_dorm_partial",
        columns=("dormitory_id",),
        ref_schema="dorm",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
        on_delete="SET NULL (dormitory_id)",
    )
    plan = pgdm.compile_plan(
        (
            pgdm.AddForeignKey(table="room", fk=fk_snake, schema="dorm"),
            pgdm.AddForeignKey(table="room", fk=fk_cols, schema="dorm"),
        ),
        schema="dorm",
        online=False,
    )
    assert len(plan.steps) == 2
    plain_sql = plan.steps[0].sql
    cols_sql = plan.steps[1].sql
    assert plain_sql is not None
    assert cols_sql is not None
    assert "ON DELETE SET NULL" in plain_sql
    assert "ON DELETE set_null" not in plain_sql
    assert "ON DELETE SET NULL (dormitory_id)" in cols_sql
