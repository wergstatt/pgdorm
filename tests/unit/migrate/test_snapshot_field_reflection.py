"""Reflection-driven field-coverage invariant for TableSnapshot and ColumnSnapshot."""

from collections.abc import Callable
from dataclasses import fields, replace

import pytest

import pgdorm.migrate as pgm
from pgdorm.enums import PartitionStrategy

pytestmark = pytest.mark.unit


def _base_table_snapshot() -> pgm.TableSnapshot:
    base_col = pgm.ColumnSnapshot(
        name="note",
        pg_type="text",
        nullable=False,
        not_null_constraint="item_note_nn",
        not_null_validated=False,
        default_sql="'a'",
        generated_expr=None,
        generated_stored=False,
        comment="old",
        collation="C",
    )
    gen_col = pgm.ColumnSnapshot(
        name="computed",
        pg_type="text",
        nullable=False,
        generated_expr="upper(note)",
        generated_stored=True,
    )
    return pgm.TableSnapshot(
        name="item",
        schema="core",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            base_col,
            gen_col,
            pgm.ColumnSnapshot(name="span", pg_type="tstzrange"),
        ),
        primary_key_columns=("item_id",),
        primary_key_name="pk_item_old",
        type_seeds=(("1", "one"),),
    )


def _wrap(tbl: pgm.TableSnapshot) -> pgm.SchemaSnapshot:
    return pgm.SchemaSnapshot(schema="core", tables={"item": tbl})


def test_table_snapshot_field_reflection_invariant() -> None:
    """Every TableSnapshot field must emit diff ops, fail loudly, or sit in allowlist."""
    base_tbl = _base_table_snapshot()
    allowlist = frozenset({"name", "schema", "preserved_constraints"})
    diff_mutations: dict[str, Callable[[pgm.TableSnapshot], pgm.TableSnapshot]] = {
        "columns": lambda t: replace(
            t, columns=(*t.columns, pgm.ColumnSnapshot(name="extra", pg_type="text"))
        ),
        "primary_key_columns": lambda t: replace(t, primary_key_columns=("item_id", "note")),
        "primary_key_name": lambda t: replace(t, primary_key_name="pk_item_new"),
        "foreign_keys": lambda t: replace(
            t,
            foreign_keys=(
                pgm.FkSnapshot(
                    name="fk_self",
                    columns=("item_id",),
                    ref_table="item",
                    ref_columns=("item_id",),
                ),
            ),
        ),
        "unique_constraints": lambda t: replace(
            t, unique_constraints=(pgm.UniqueSnapshot(name="uq_note", columns=("note",)),)
        ),
        "checks": lambda t: replace(
            t, checks=(pgm.CheckSnapshot(name="ck_note", expr_sql="note <> ''"),)
        ),
        "temporal_constraints": lambda t: replace(
            t,
            temporal_constraints=(
                pgm.TemporalSnapshot(
                    name="uq_span",
                    columns=("item_id",),
                    range_column="span",
                    is_primary_key=False,
                ),
            ),
        ),
        "excludes": lambda t: replace(
            t, excludes=(pgm.ExcludeSnapshot(name="ex_span", elements=(("span", "&&"),)),)
        ),
        "indexes": lambda t: replace(
            t, indexes=(pgm.IndexSnapshot(name="ix_note", columns=("note",)),)
        ),
        "partition_by": lambda t: replace(
            t,
            partition_by=pgm.PartitionSnapshot(
                strategy=PartitionStrategy.RANGE, columns=("item_id",)
            ),
        ),
        "type_seeds": lambda t: replace(t, type_seeds=(("1", "one"), ("2", "two"))),
        "comment": lambda t: replace(t, comment="updated"),
        "rls_enabled": lambda t: replace(t, rls_enabled=True),
        "rls_forced": lambda t: replace(t, rls_enabled=True, rls_forced=True),
        "policies": lambda t: replace(
            t, policies=(pgm.PolicySnapshot(name="p_read", using_sql="true"),)
        ),
    }
    error_mutations: dict[str, Callable[[pgm.TableSnapshot], pgm.TableSnapshot]] = {
        "unlogged": lambda t: replace(t, unlogged=True),
    }
    all_fields = {f.name for f in fields(pgm.TableSnapshot)}
    assert all_fields == allowlist | set(diff_mutations) | set(error_mutations)
    for fname, mut in diff_mutations.items():
        assert pgm.diff_snapshots(_wrap(base_tbl), _wrap(mut(base_tbl))), fname
    for mut in error_mutations.values():
        with pytest.raises(pgm.MigrationError):
            pgm.diff_snapshots(_wrap(base_tbl), _wrap(mut(base_tbl)))


def test_column_snapshot_field_reflection_invariant() -> None:
    """Every ColumnSnapshot field must emit diff ops, fail loudly, or sit in allowlist."""
    base_tbl = _base_table_snapshot()

    def _mut_col(col_name: str, **changes: object) -> pgm.TableSnapshot:
        return replace(
            base_tbl,
            columns=tuple(
                replace(c, **changes) if c.name == col_name else c for c in base_tbl.columns
            ),
        )

    allowlist = frozenset({"name", "primary_key", "server_managed"})
    diff_mutations: dict[str, Callable[[], pgm.TableSnapshot]] = {
        "pg_type": lambda: _mut_col("note", pg_type="character varying(64)"),
        "nullable": lambda: _mut_col("note", nullable=True),
        "not_null_constraint": lambda: _mut_col("note", not_null_constraint="item_note_nn_v2"),
        "not_null_validated": lambda: _mut_col("note", not_null_validated=True),
        "default_sql": lambda: _mut_col("note", default_sql="'b'"),
        "generated_expr": lambda: _mut_col("computed", generated_expr="lower(note)"),
        "generated_stored": lambda: _mut_col("computed", generated_stored=False),
        "comment": lambda: _mut_col("note", comment="new"),
    }
    error_mutations: dict[str, Callable[[], pgm.TableSnapshot]] = {
        "identity": lambda: _mut_col("item_id", identity=False),
        "collation": lambda: _mut_col("note", collation="POSIX"),
    }
    all_fields = {f.name for f in fields(pgm.ColumnSnapshot)}
    assert all_fields == allowlist | set(diff_mutations) | set(error_mutations)
    for fname, make_tbl in diff_mutations.items():
        assert pgm.diff_snapshots(_wrap(base_tbl), _wrap(make_tbl())), fname
    for make_tbl in error_mutations.values():
        with pytest.raises(pgm.MigrationError):
            pgm.diff_snapshots(_wrap(base_tbl), _wrap(make_tbl()))
