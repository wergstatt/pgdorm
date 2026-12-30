"""ALTER TABLE, constraint, index-rename, and storage-parameter DDL mixin for `CompiledDdl`."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from pgdorm.model import QueryBuildError, validate_storage_param_key
from pgdorm.query._clauses import qual_ident, quote_ident
from pgdorm.query._compile._ddl_alter import (
    FkDdlOptions,
    format_storage_params_sql,
    sql_fk_constraint,
)
from pgdorm.query._compile._sql_fmt import (
    format_constraint_prefix,
    format_ddl_drop,
    format_period_cols,
)

type _S = str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class FkAddTarget:
    """Target and referenced table columns for `ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY`."""

    name: str
    columns: Sequence[str]
    ref_schema: _S
    ref_table: str
    ref_columns: Sequence[str]
    options: FkDdlOptions | None = None
    not_valid: bool = False


class TableOpsDdlMixin:
    """Mixin supplying ALTER TABLE, constraint, index rename/attach, and storage param DDL."""

    __slots__ = ()

    def __init__(self, *, sql: str) -> None:
        raise NotImplementedError

    @classmethod
    def _alter(cls, schema: _S, table: str, clause: str) -> Self:
        return cls(sql=f"ALTER TABLE {qual_ident(schema, table)}\n  {clause}")

    @classmethod
    def rename_table(cls, schema: _S, old_name: str, new_name: str) -> Self:
        return cls._alter(schema, old_name, f"RENAME TO {quote_ident(new_name)}")

    @classmethod
    def add_column(
        cls, schema: _S, table: str, col_def: str, *, if_not_exists: bool = False
    ) -> Self:
        ine = "IF NOT EXISTS " if if_not_exists else ""
        return cls._alter(schema, table, f"ADD COLUMN {ine}{col_def}")

    @classmethod
    def drop_column(
        cls,
        schema: _S,
        table: str,
        column: str,
        *,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> Self:
        clause = format_ddl_drop(
            "COLUMN", quote_ident(column), if_exists=if_exists, cascade=cascade
        )
        return cls._alter(schema, table, clause)

    @classmethod
    def rename_column(cls, schema: _S, table: str, old_col: str, new_col: str) -> Self:
        return cls._alter(
            schema, table, f"RENAME COLUMN {quote_ident(old_col)} TO {quote_ident(new_col)}"
        )

    @classmethod
    def alter_column_type(
        cls,
        schema: _S,
        table: str,
        column: str,
        pg_type: str,
        *,
        using_sql: _S = None,
    ) -> Self:
        using = f" USING {using_sql}" if using_sql else ""
        return cls._alter(
            schema, table, f"ALTER COLUMN {quote_ident(column)} TYPE {pg_type}{using}"
        )

    @classmethod
    def alter_column_expression(cls, schema: _S, table: str, column: str, expr_sql: str) -> Self:
        return cls._alter(
            schema, table, f"ALTER COLUMN {quote_ident(column)} SET EXPRESSION AS ({expr_sql})"
        )

    @classmethod
    def set_column_default(cls, schema: _S, table: str, column: str, default_sql: str) -> Self:
        return cls._alter(
            schema, table, f"ALTER COLUMN {quote_ident(column)} SET DEFAULT {default_sql}"
        )

    @classmethod
    def drop_column_default(cls, schema: _S, table: str, column: str) -> Self:
        return cls._alter(schema, table, f"ALTER COLUMN {quote_ident(column)} DROP DEFAULT")

    @classmethod
    def set_not_null(
        cls,
        schema: _S,
        table: str,
        column: str,
        *,
        constraint_name: _S = None,
        not_valid: bool = False,
    ) -> Self:
        if constraint_name or not_valid:
            nv = " NOT VALID" if not_valid else ""
            clause = (
                f"ADD {format_constraint_prefix(constraint_name)}NOT NULL {quote_ident(column)}{nv}"
            )
            return cls._alter(schema, table, clause)
        return cls._alter(schema, table, f"ALTER COLUMN {quote_ident(column)} SET NOT NULL")

    @classmethod
    def drop_not_null(cls, schema: _S, table: str, column: str) -> Self:
        return cls._alter(schema, table, f"ALTER COLUMN {quote_ident(column)} DROP NOT NULL")

    @classmethod
    def drop_identity(cls, schema: _S, table: str, column: str, *, if_exists: bool = False) -> Self:
        ie = " IF EXISTS" if if_exists else ""
        return cls._alter(schema, table, f"ALTER COLUMN {quote_ident(column)} DROP IDENTITY{ie}")

    @classmethod
    def add_primary_key(
        cls,
        schema: _S,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        without_overlaps: bool = False,
        using_index: _S = None,
    ) -> Self:
        c_prefix = format_constraint_prefix(name)
        if using_index:
            return cls._alter(
                schema, table, f"ADD {c_prefix}PRIMARY KEY USING INDEX {quote_ident(using_index)}"
            )
        cols = format_period_cols(columns, without_overlaps=without_overlaps)
        return cls._alter(schema, table, f"ADD {c_prefix}PRIMARY KEY ({cols})")

    @classmethod
    def add_unique(
        cls,
        schema: _S,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        nulls_not_distinct: bool = False,
        using_index: _S = None,
        without_overlaps: bool = False,
    ) -> Self:
        c_prefix = format_constraint_prefix(name)
        if using_index:
            return cls._alter(
                schema, table, f"ADD {c_prefix}UNIQUE USING INDEX {quote_ident(using_index)}"
            )
        nnd = "NULLS NOT DISTINCT " if nulls_not_distinct else ""
        cols = format_period_cols(columns, without_overlaps=without_overlaps)
        return cls._alter(schema, table, f"ADD {c_prefix}UNIQUE {nnd}({cols})")

    @classmethod
    def add_check(
        cls,
        schema: _S,
        table: str,
        name: str,
        expr_sql: str,
        *,
        not_valid: bool = False,
        enforced: bool = True,
    ) -> Self:
        tail = ("" if enforced else " NOT ENFORCED") + (" NOT VALID" if not_valid else "")
        return cls._alter(
            schema, table, f"ADD {format_constraint_prefix(name)}CHECK ({expr_sql}){tail}"
        )

    @classmethod
    def add_exclude(
        cls,
        schema: _S,
        table: str,
        name: str,
        using: str,
        elements: Sequence[tuple[str, str]],
        *,
        where_sql: _S = None,
    ) -> Self:
        elems = ", ".join(f"{col} WITH {op}" for col, op in elements)
        tail = f" WHERE ({where_sql})" if where_sql else ""
        clause = (
            f"ADD {format_constraint_prefix(name)}EXCLUDE USING {using.lower()} ({elems}){tail}"
        )
        return cls._alter(schema, table, clause)

    @classmethod
    def add_foreign_key(cls, schema: _S, table: str, fk: FkAddTarget) -> Self:
        fk_sql = sql_fk_constraint(
            fk.name, fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns, options=fk.options
        )
        return cls._alter(schema, table, f"ADD {fk_sql}{' NOT VALID' if fk.not_valid else ''}")

    @classmethod
    def add_temporal_constraint(
        cls,
        schema: _S,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        is_pk: bool = False,
    ) -> Self:
        fn = cls.add_primary_key if is_pk else cls.add_unique
        return fn(schema, table, name, columns, without_overlaps=True)

    @classmethod
    def drop_constraint(
        cls,
        schema: _S,
        table: str,
        name: str,
        *,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> Self:
        clause = format_ddl_drop(
            "CONSTRAINT", quote_ident(name), if_exists=if_exists, cascade=cascade
        )
        return cls._alter(schema, table, clause)

    @classmethod
    def rename_constraint(cls, schema: _S, table: str, old_name: str, new_name: str) -> Self:
        return cls._alter(
            schema, table, f"RENAME CONSTRAINT {quote_ident(old_name)} TO {quote_ident(new_name)}"
        )

    @classmethod
    def validate_constraint(cls, schema: _S, table: str, name: str) -> Self:
        return cls._alter(schema, table, f"VALIDATE CONSTRAINT {quote_ident(name)}")

    @classmethod
    def alter_constraint_enforced(
        cls, schema: _S, table: str, name: str, *, enforced: bool
    ) -> Self:
        state = "ENFORCED" if enforced else "NOT ENFORCED"
        return cls._alter(schema, table, f"ALTER CONSTRAINT {quote_ident(name)} {state}")

    @classmethod
    def alter_constraint_deferrable(
        cls,
        schema: _S,
        table: str,
        name: str,
        *,
        deferrable: bool,
        initially_deferred: bool = False,
    ) -> Self:
        if deferrable:
            init = "INITIALLY DEFERRED" if initially_deferred else "INITIALLY IMMEDIATE"
            state = f"DEFERRABLE {init}"
        else:
            state = "NOT DEFERRABLE"
        return cls._alter(schema, table, f"ALTER CONSTRAINT {quote_ident(name)} {state}")

    @classmethod
    def rename_index(cls, schema: _S, old_name: str, new_name: str) -> Self:
        return cls(
            sql=f"ALTER INDEX {qual_ident(schema, old_name)}\n  RENAME TO {quote_ident(new_name)}"
        )

    @classmethod
    def attach_index_partition(
        cls,
        parent_schema: _S,
        parent_index: str,
        child_schema: _S,
        child_index: str,
    ) -> Self:
        p, c = qual_ident(parent_schema, parent_index), qual_ident(child_schema, child_index)
        return cls(sql=f"ALTER INDEX {p} ATTACH PARTITION {c}")

    @classmethod
    def alter_table_storage_params(
        cls,
        schema: _S,
        table: str,
        *,
        set_params: Sequence[tuple[str, str]] = (),
        reset_params: Sequence[str] = (),
    ) -> Self:
        actions: list[str] = []
        if set_params:
            actions.append(f"SET ({format_storage_params_sql(set_params)})")
        if reset_params:
            reset_sql = ", ".join(quote_ident(validate_storage_param_key(k)) for k in reset_params)
            actions.append(f"RESET ({reset_sql})")
        if not actions:
            raise QueryBuildError("alter_table_storage_params requires set_params or reset_params")
        return cls._alter(schema, table, ", ".join(actions))
