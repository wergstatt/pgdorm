"""Reflection-driven field-coverage invariant for TableSnapshot and ColumnSnapshot."""

from collections.abc import Callable
from dataclasses import fields, replace

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import PartitionStrategy

pytestmark = pytest.mark.unit


def _base_table_snapshot() -> pgdm.TableSnapshot:
    base_col = pgdm.ColumnSnapshot(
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
    gen_col = pgdm.ColumnSnapshot(
        name="computed",
        pg_type="text",
        nullable=False,
        generated_expr="upper(note)",
        generated_stored=True,
    )
    return pgdm.TableSnapshot(
        name="item",
        schema="core",
        columns=(
            pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            base_col,
            gen_col,
            pgdm.ColumnSnapshot(name="span", pg_type="tstzrange"),
        ),
        primary_key_columns=("item_id",),
        primary_key_name="pk_item_old",
        type_seeds=(("1", "one"),),
    )


def _wrap(tbl: pgdm.TableSnapshot) -> pgdm.SchemaSnapshot:
    return pgdm.SchemaSnapshot(schema="core", tables={"item": tbl})


def test_table_snapshot_field_reflection_invariant() -> None:
    """Every TableSnapshot field must emit diff ops, fail loudly, or sit in allowlist."""
    base_tbl = _base_table_snapshot()
    allowlist = frozenset({"name", "schema", "preserved_constraints"})
    diff_mutations: dict[str, Callable[[pgdm.TableSnapshot], pgdm.TableSnapshot]] = {
        "columns": lambda t: replace(
            t, columns=(*t.columns, pgdm.ColumnSnapshot(name="extra", pg_type="text"))
        ),
        "primary_key_columns": lambda t: replace(t, primary_key_columns=("item_id", "note")),
        "primary_key_name": lambda t: replace(t, primary_key_name="pk_item_new"),
        "foreign_keys": lambda t: replace(
            t,
            foreign_keys=(
                pgdm.FkSnapshot(
                    name="fk_self",
                    columns=("item_id",),
                    ref_table="item",
                    ref_columns=("item_id",),
                ),
            ),
        ),
        "unique_constraints": lambda t: replace(
            t, unique_constraints=(pgdm.UniqueSnapshot(name="uq_note", columns=("note",)),)
        ),
        "checks": lambda t: replace(
            t, checks=(pgdm.CheckSnapshot(name="ck_note", expr_sql="note <> ''"),)
        ),
        "temporal_constraints": lambda t: replace(
            t,
            temporal_constraints=(
                pgdm.TemporalSnapshot(
                    name="uq_span",
                    columns=("item_id",),
                    range_column="span",
                    is_primary_key=False,
                ),
            ),
        ),
        "excludes": lambda t: replace(
            t, excludes=(pgdm.ExcludeSnapshot(name="ex_span", elements=(("span", "&&"),)),)
        ),
        "indexes": lambda t: replace(
            t, indexes=(pgdm.IndexSnapshot(name="ix_note", columns=("note",)),)
        ),
        "type_seeds": lambda t: replace(t, type_seeds=(("1", "one"), ("2", "two"))),
        "comment": lambda t: replace(t, comment="updated"),
        "rls_enabled": lambda t: replace(t, rls_enabled=True),
        "rls_forced": lambda t: replace(t, rls_enabled=True, rls_forced=True),
        "policies": lambda t: replace(
            t, policies=(pgdm.PolicySnapshot(name="p_read", using_sql="true"),)
        ),
        "storage_params": lambda t: replace(t, storage_params=(("fillfactor", "70"),)),
        "append_only": lambda t: replace(t, append_only=True),
    }
    error_mutations: dict[str, Callable[[pgdm.TableSnapshot], pgdm.TableSnapshot]] = {
        "unlogged": lambda t: replace(t, unlogged=True),
        "partition_by": lambda t: replace(
            t,
            partition_by=pgdm.PartitionSnapshot(
                strategy=PartitionStrategy.RANGE, columns=("item_id",)
            ),
        ),
    }
    all_fields = {f.name for f in fields(pgdm.TableSnapshot)}
    assert all_fields == allowlist | set(diff_mutations) | set(error_mutations)
    for fname, mut in diff_mutations.items():
        assert pgdm.diff_snapshots(_wrap(base_tbl), _wrap(mut(base_tbl))), fname
    for mut in error_mutations.values():
        with pytest.raises(pgdm.MigrationError):
            pgdm.diff_snapshots(_wrap(base_tbl), _wrap(mut(base_tbl)))


def test_column_snapshot_field_reflection_invariant() -> None:
    """Every ColumnSnapshot field must emit diff ops, fail loudly, or sit in allowlist."""
    base_tbl = _base_table_snapshot()

    def _mut_col(col_name: str, **changes: object) -> pgdm.TableSnapshot:
        return replace(
            base_tbl,
            columns=tuple(
                replace(c, **changes) if c.name == col_name else c for c in base_tbl.columns
            ),
        )

    allowlist = frozenset({"name", "primary_key", "server_managed"})
    diff_mutations: dict[str, Callable[[], pgdm.TableSnapshot]] = {
        "pg_type": lambda: _mut_col("note", pg_type="character varying(64)"),
        "nullable": lambda: _mut_col("note", nullable=True),
        "not_null_constraint": lambda: _mut_col("note", not_null_constraint="item_note_nn_v2"),
        "not_null_validated": lambda: _mut_col("note", not_null_validated=True),
        "default_sql": lambda: _mut_col("note", default_sql="'b'"),
        "generated_expr": lambda: _mut_col("computed", generated_expr="lower(note)"),
        "generated_stored": lambda: _mut_col("computed", generated_stored=False),
        "comment": lambda: _mut_col("note", comment="new"),
    }
    error_mutations: dict[str, Callable[[], pgdm.TableSnapshot]] = {
        "identity": lambda: _mut_col("item_id", identity=False),
        "collation": lambda: _mut_col("note", collation="POSIX"),
    }
    all_fields = {f.name for f in fields(pgdm.ColumnSnapshot)}
    assert all_fields == allowlist | set(diff_mutations) | set(error_mutations)
    for fname, make_tbl in diff_mutations.items():
        assert pgdm.diff_snapshots(_wrap(base_tbl), _wrap(make_tbl())), fname
    for make_tbl in error_mutations.values():
        with pytest.raises(pgdm.MigrationError):
            pgdm.diff_snapshots(_wrap(base_tbl), _wrap(make_tbl()))
