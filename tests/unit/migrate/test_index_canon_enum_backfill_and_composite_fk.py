from dataclasses import replace

import pytest

import pgdorm.migrate as pgm

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool = False,
    primary_key: bool = False,
    not_null_constraint: str | None = None,
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=nullable,
        primary_key=primary_key,
        not_null_constraint=not_null_constraint,
    )


def test_timestamp6_and_time6_types_equal_unparameterized_defaults() -> None:
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(
                    _col("event_id", primary_key=True),
                    _col("ts_tz", "timestamp(6) with time zone"),
                    _col("ts_ntz", "timestamp(6) without time zone"),
                    _col("t_ntz", "time(6) without time zone"),
                    _col("t_tz", "time(6) with time zone"),
                    _col("ts_arr", "timestamp(6) with time zone[]"),
                    _col("ts_p3", "timestamp(3) with time zone"),
                ),
            )
        },
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "event": pgm.TableSnapshot(
                name="event",
                columns=(
                    _col("event_id", primary_key=True),
                    _col("ts_tz", "timestamp with time zone"),
                    _col("ts_ntz", "timestamp without time zone"),
                    _col("t_ntz", "time without time zone"),
                    _col("t_tz", "time with time zone"),
                    _col("ts_arr", "timestamp with time zone[]"),
                    _col("ts_p3", "timestamp with time zone"),
                ),
            )
        },
    )
    ops = pgm.diff_snapshots(cur, des)
    assert len(ops) == 1
    assert isinstance(ops[0], pgm.AlterColumnType)
    assert ops[0].column == "ts_p3"


def test_diff_table_indexes_uses_canonicalized_where_and_exprs() -> None:
    cols = (
        _col("account_id", primary_key=True),
        _col("tenant_id", "bigint"),
        _col("status", "text"),
        _col("email", "character varying(255)"),
    )
    live_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active",
            columns=("tenant_id",),
            where_sql="((status)::text = 'active'::text)",
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_deadbeef"),
            exprs=(None, "lower((email)::text)"),
        ),
    )
    des_indexes = (
        pgm.IndexSnapshot(
            name="ix_account_active",
            columns=("tenant_id",),
            where_sql="status = 'active'",
        ),
        pgm.IndexSnapshot(
            name="ix_account_email_lower",
            columns=("tenant_id", "expr_cafebabe"),
            exprs=(None, "lower(email)"),
        ),
    )
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=live_indexes)},
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={"account": pgm.TableSnapshot(name="account", columns=cols, indexes=des_indexes)},
    )
    canon_des = replace(
        des,
        tables={
            "account": replace(
                des.tables["account"],
                indexes=(
                    replace(
                        des_indexes[0],
                        where_sql="((status)::text = 'active'::text)",
                    ),
                    replace(
                        des_indexes[1],
                        exprs=(None, "lower((email)::text)"),
                    ),
                ),
            )
        },
    )

    assert pgm.diff_snapshots(cur, des, canonical_desired=canon_des) == ()
