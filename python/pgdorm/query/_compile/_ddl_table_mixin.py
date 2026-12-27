"""Mixin providing ALTER TABLE, index rename, and RBAC grant classmethods on `CompiledDdl`."""

from collections.abc import Sequence
from typing import Self

from pgdorm.query._compile._ddl_rbac import (
    sql_append_only_function,
    sql_append_only_trigger,
    sql_drop_append_only_trigger,
    sql_drop_function,
)
from pgdorm.query._compile._ddl_table_ops import (
    FkAddTarget,
    sql_add_check,
    sql_add_column,
    sql_add_exclude,
    sql_add_foreign_key,
    sql_add_primary_key,
    sql_add_unique,
    sql_alter_column_expression,
    sql_alter_column_type,
    sql_alter_constraint_enforced,
    sql_attach_index_partition,
    sql_drop_column,
    sql_drop_column_default,
    sql_drop_constraint,
    sql_drop_not_null,
    sql_grant_role,
    sql_grant_schema,
    sql_grant_schema_sequences,
    sql_grant_table,
    sql_rename_column,
    sql_rename_constraint,
    sql_rename_index,
    sql_rename_table,
    sql_set_column_default,
    sql_set_not_null,
    sql_validate_constraint,
)


class TableOpsDdlMixin:
    """Mixin supplying ALTER TABLE, index rename, and RBAC grant DDL classmethods."""

    __slots__ = ()

    @classmethod
    def _mk(cls, sql: str) -> Self:
        return cls(sql=sql)  # ty: ignore[unknown-argument]

    @classmethod
    def rename_table(cls, schema: str | None, old_name: str, new_name: str) -> Self:
        return cls._mk(sql_rename_table(schema, old_name, new_name))

    @classmethod
    def add_column(
        cls, schema: str | None, table: str, col_def: str, *, if_not_exists: bool = False
    ) -> Self:
        return cls._mk(sql_add_column(schema, table, col_def, if_not_exists=if_not_exists))

    @classmethod
    def drop_column(
        cls,
        schema: str | None,
        table: str,
        column: str,
        *,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> Self:
        return cls._mk(sql_drop_column(schema, table, column, if_exists=if_exists, cascade=cascade))

    @classmethod
    def rename_column(cls, schema: str | None, table: str, old_col: str, new_col: str) -> Self:
        return cls._mk(sql_rename_column(schema, table, old_col, new_col))

    @classmethod
    def alter_column_type(
        cls,
        schema: str | None,
        table: str,
        column: str,
        pg_type: str,
        *,
        using_sql: str | None = None,
    ) -> Self:
        return cls._mk(sql_alter_column_type(schema, table, column, pg_type, using_sql=using_sql))

    @classmethod
    def alter_column_expression(
        cls, schema: str | None, table: str, column: str, expr_sql: str
    ) -> Self:
        return cls._mk(sql_alter_column_expression(schema, table, column, expr_sql))

    @classmethod
    def set_column_default(
        cls, schema: str | None, table: str, column: str, default_sql: str
    ) -> Self:
        return cls._mk(sql_set_column_default(schema, table, column, default_sql))

    @classmethod
    def drop_column_default(cls, schema: str | None, table: str, column: str) -> Self:
        return cls._mk(sql_drop_column_default(schema, table, column))

    @classmethod
    def set_not_null(
        cls,
        schema: str | None,
        table: str,
        column: str,
        *,
        constraint_name: str | None = None,
        not_valid: bool = False,
    ) -> Self:
        return cls._mk(
            sql_set_not_null(
                schema, table, column, constraint_name=constraint_name, not_valid=not_valid
            )
        )

    @classmethod
    def drop_not_null(cls, schema: str | None, table: str, column: str) -> Self:
        return cls._mk(sql_drop_not_null(schema, table, column))

    @classmethod
    def add_primary_key(
        cls,
        schema: str | None,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        without_overlaps: bool = False,
    ) -> Self:
        return cls._mk(
            sql_add_primary_key(schema, table, name, columns, without_overlaps=without_overlaps)
        )

    @classmethod
    def add_unique(
        cls,
        schema: str | None,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        nulls_not_distinct: bool = False,
        using_index: str | None = None,
        without_overlaps: bool = False,
    ) -> Self:
        return cls._mk(
            sql_add_unique(
                schema,
                table,
                name,
                columns,
                nulls_not_distinct=nulls_not_distinct,
                using_index=using_index,
                without_overlaps=without_overlaps,
            )
        )

    @classmethod
    def add_check(
        cls,
        schema: str | None,
        table: str,
        name: str,
        expr_sql: str,
        *,
        not_valid: bool = False,
        enforced: bool = True,
    ) -> Self:
        return cls._mk(
            sql_add_check(schema, table, name, expr_sql, not_valid=not_valid, enforced=enforced)
        )

    @classmethod
    def add_exclude(
        cls,
        schema: str | None,
        table: str,
        name: str,
        using: str,
        elements: Sequence[tuple[str, str]],
        *,
        where_sql: str | None = None,
    ) -> Self:
        return cls._mk(sql_add_exclude(schema, table, name, using, elements, where_sql=where_sql))

    @classmethod
    def add_foreign_key(cls, schema: str | None, table: str, fk: FkAddTarget) -> Self:
        return cls._mk(sql_add_foreign_key(schema, table, fk))

    @classmethod
    def add_temporal_constraint(
        cls,
        schema: str | None,
        table: str,
        name: str,
        columns: Sequence[str],
        *,
        is_pk: bool = False,
    ) -> Self:
        if is_pk:
            return cls.add_primary_key(schema, table, name, columns, without_overlaps=True)
        return cls.add_unique(schema, table, name, columns, without_overlaps=True)

    @classmethod
    def drop_constraint(
        cls,
        schema: str | None,
        table: str,
        name: str,
        *,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> Self:
        return cls._mk(
            sql_drop_constraint(schema, table, name, if_exists=if_exists, cascade=cascade)
        )

    @classmethod
    def rename_constraint(
        cls, schema: str | None, table: str, old_name: str, new_name: str
    ) -> Self:
        return cls._mk(sql_rename_constraint(schema, table, old_name, new_name))

    @classmethod
    def validate_constraint(cls, schema: str | None, table: str, name: str) -> Self:
        return cls._mk(sql_validate_constraint(schema, table, name))

    @classmethod
    def alter_constraint_enforced(
        cls, schema: str | None, table: str, name: str, *, enforced: bool
    ) -> Self:
        return cls._mk(sql_alter_constraint_enforced(schema, table, name, enforced=enforced))

    @classmethod
    def rename_index(cls, schema: str | None, old_name: str, new_name: str) -> Self:
        return cls._mk(sql_rename_index(schema, old_name, new_name))

    @classmethod
    def attach_index_partition(
        cls,
        parent_schema: str | None,
        parent_index: str,
        child_schema: str | None,
        child_index: str,
    ) -> Self:
        return cls._mk(
            sql_attach_index_partition(parent_schema, parent_index, child_schema, child_index)
        )

    @classmethod
    def grant_role(cls, role: str, member: str) -> Self:
        return cls._mk(sql_grant_role(role, member, revoke=False))

    @classmethod
    def revoke_role(cls, role: str, member: str) -> Self:
        return cls._mk(sql_grant_role(role, member, revoke=True))

    @classmethod
    def grant_schema(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls._mk(sql_grant_schema(privileges, schema, role, revoke=False))

    @classmethod
    def revoke_schema(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls._mk(sql_grant_schema(privileges, schema, role, revoke=True))

    @classmethod
    def grant_table(
        cls, schema: str | None, table: str, role: str, privileges: Sequence[str]
    ) -> Self:
        return cls._mk(sql_grant_table(privileges, schema, table, role, revoke=False))

    @classmethod
    def revoke_table(
        cls, schema: str | None, table: str, role: str, privileges: Sequence[str]
    ) -> Self:
        return cls._mk(sql_grant_table(privileges, schema, table, role, revoke=True))

    @classmethod
    def grant_schema_sequences(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls._mk(sql_grant_schema_sequences(privileges, schema, role, revoke=False))

    @classmethod
    def revoke_schema_sequences(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls._mk(sql_grant_schema_sequences(privileges, schema, role, revoke=True))

    @classmethod
    def create_append_only_function(
        cls,
        schema: str,
        *,
        function_name: str = "_pgdorm_forbid_mutation",
        message: str | None = None,
    ) -> Self:
        return cls._mk(
            sql_append_only_function(schema, function_name=function_name, message=message)
        )

    @classmethod
    def create_append_only_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: str | None = None,
        function_name: str = "_pgdorm_forbid_mutation",
    ) -> Self:
        return cls._mk(
            sql_append_only_trigger(
                schema, table, trigger_name=trigger_name, function_name=function_name
            )
        )

    @classmethod
    def drop_append_only_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: str | None = None,
        if_exists: bool = True,
    ) -> Self:
        return cls._mk(
            sql_drop_append_only_trigger(
                schema, table, trigger_name=trigger_name, if_exists=if_exists
            )
        )

    @classmethod
    def drop_function(cls, schema: str, name: str, *, if_exists: bool = True) -> Self:
        return cls._mk(sql_drop_function(schema, name, if_exists=if_exists))
