import pytest

from pgdorm.migrate import (
    AddColumn,
    ColumnSnapshot,
    CreateTable,
    SchemaSnapshot,
    TableSnapshot,
    compile_plan,
    diff_snapshots,
)

pytestmark = pytest.mark.unit


def test_create_table_and_add_column_emit_sequence_ddls() -> None:
    seq_col = ColumnSnapshot(
        name="item_id",
        pg_type="bigint",
        nullable=False,
        primary_key=True,
        default_sql="nextval('item_item_id_seq'::regclass)",
    )
    plain_col = ColumnSnapshot(name="label", pg_type="text", nullable=False)
    tbl = TableSnapshot(name="item", schema="app", columns=(seq_col, plain_col))

    plan = compile_plan([CreateTable(table=tbl)], schema="app")
    sqls = [s.sql for s in plan.steps]
    assert sqls[0] == 'CREATE SEQUENCE IF NOT EXISTS "app"."item_item_id_seq" AS BIGINT'
    assert sqls[1] is not None
    assert sqls[1].startswith('CREATE TABLE IF NOT EXISTS "app"."item"')
    assert sqls[2] == 'ALTER SEQUENCE "app"."item_item_id_seq" OWNED BY "app"."item"."item_id"'

    for pg_type, expected_seq_type, default_sql, expected_seq in (
        ("smallint", "SMALLINT", "nextval('app.s_col_seq'::regclass)", '"app"."s_col_seq"'),
        (
            "integer",
            "INTEGER",
            """nextval('"MySchema"."My""Seq"'::regclass)""",
            '"MySchema"."My""Seq"',
        ),
        ("int4", "INTEGER", "nextval('plain_seq'::regclass)", '"app"."plain_seq"'),
    ):
        col = ColumnSnapshot(
            name="seq_num", pg_type=pg_type, nullable=False, default_sql=default_sql
        )
        add_plan = compile_plan([AddColumn(table="item", column=col)], schema="app")
        add_sqls = [s.sql for s in add_plan.steps]
        assert add_sqls[0] == f"CREATE SEQUENCE IF NOT EXISTS {expected_seq} AS {expected_seq_type}"
        assert add_sqls[1] is not None
        assert add_sqls[1].startswith('ALTER TABLE "app"."item" ADD COLUMN')
        assert add_sqls[2] == f'ALTER SEQUENCE {expected_seq} OWNED BY "app"."item"."seq_num"'

    # Non-nextval / malformed defaults emit no sequence DDL.
    for bad_default in (
        None,
        "0",
        "nextval('a.b.c'::regclass)",
        "nextval('a b'::regclass)",
        "nextval('\"unterminated'::regclass)",
    ):
        col = ColumnSnapshot(name="x", pg_type="bigint", nullable=False, default_sql=bad_default)
        p = compile_plan([AddColumn(table="item", column=col)], schema="app")
        assert len(p.steps) == 1

    # Sanity check diff_snapshots produces CreateTable with sequence steps.
    empty = SchemaSnapshot(schema="app", tables={})
    desired = SchemaSnapshot(schema="app", tables={"item": tbl})
    ops = diff_snapshots(empty, desired)
    assert len(ops) == 1
