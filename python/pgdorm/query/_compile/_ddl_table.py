"""Table-definition and constraint SQL formatting helpers for `CompiledDdl`."""

from collections.abc import Sequence
from typing import Self

from pgdorm.enums import OnCommit
from pgdorm.model import (
    ColumnIrSpec,
    PgType,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from pgdorm.query._compile._ddl_alter import FkDdlOptions, sql_comment, sql_fk_constraint
from pgdorm.query._compile._ddl_rbac import (
    sql_append_only_function,
    sql_append_only_trigger,
    sql_create_policy,
    sql_drop_append_only_trigger,
    sql_drop_function,
    sql_enable_rls,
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
    sql_alter_table_storage_params,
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
from pgdorm.query._compile._ddl_validate import (
    qual_ident,
    quote_ident,
    validate_partition_strategy,
)
from pgdorm.query._compile._sql_fmt import format_constraint_prefix, format_period_cols


class TableOpsDdlMixin:
    """Mixin supplying ALTER TABLE, index rename, and RBAC grant DDL classmethods."""

    __slots__ = ()

    def __init__(self, *, sql: str) -> None:
        raise NotImplementedError

    @classmethod
    def _mk(cls, sql: str) -> Self:
        return cls(sql=sql)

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
        cls,
        schema: str | None,
        table: str,
        role: str,
        privileges: Sequence[str],
        *,
        columns: Sequence[str] = (),
    ) -> Self:
        return cls._mk(
            sql_grant_table(privileges, schema, table, role, revoke=False, columns=columns)
        )

    @classmethod
    def revoke_table(
        cls,
        schema: str | None,
        table: str,
        role: str,
        privileges: Sequence[str],
        *,
        columns: Sequence[str] = (),
    ) -> Self:
        return cls._mk(
            sql_grant_table(privileges, schema, table, role, revoke=True, columns=columns)
        )

    @classmethod
    def alter_table_storage_params(
        cls,
        schema: str | None,
        table: str,
        *,
        set_params: Sequence[tuple[str, str]] = (),
        reset_params: Sequence[str] = (),
    ) -> Self:
        return cls._mk(
            sql_alter_table_storage_params(
                schema, table, set_params=set_params, reset_params=reset_params
            )
        )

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


def _format_generated_clause(col: ColumnIrSpec) -> str | None:
    if col.generated_expr_sql:
        mode_s = col.generated_mode.value.upper()
        return f"GENERATED ALWAYS AS ({col.generated_expr_sql}) {mode_s}"
    return None


def _format_col_nullability_and_unique(col: ColumnIrSpec, table_name: str) -> list[str]:
    parts: list[str] = []
    if not col.nullable:
        parts.append(f"{format_constraint_prefix(col.not_null_name)}NOT NULL")
    if col.unique:
        uq_name = col.unique_name or (f"uq__{table_name}__{col.name}" if table_name else "")
        nnd = " NULLS NOT DISTINCT" if col.nulls_not_distinct else ""
        parts.append(f"{format_constraint_prefix(uq_name)}UNIQUE{nnd}")
    return parts


def format_column_def(col: ColumnIrSpec, *, table_name: str = "") -> str:
    pg_type = PgType.parse(col.pg_type).sql if col.pg_type else col.pg_type
    parts = [quote_ident(col.name), pg_type]
    if col.collation:
        parts.append(f"COLLATE {col.collation}")
    if col.identity:
        id_kind = "ALWAYS" if col.identity_always else "BY DEFAULT"
        parts.append(f"GENERATED {id_kind} AS IDENTITY")
    gen_clause = _format_generated_clause(col)
    if gen_clause:
        parts.append(gen_clause)
    parts.extend(_format_col_nullability_and_unique(col, table_name))
    if col.default_sql is not None:
        parts.append(f"DEFAULT {col.default_sql}")
    return " ".join(parts)


def format_table_constraints(spec: TableIrSpec) -> list[str]:
    constraints: list[str] = []
    pk_name = spec.pk_name or (f"pk__{spec.name}" if spec.name else None)
    if spec.pk_order:
        cols_s = format_period_cols(spec.pk_order, without_overlaps=spec.pk_without_overlaps)
        constraints.append(f"{format_constraint_prefix(pk_name)}PRIMARY KEY ({cols_s})")
    for uq in spec.unique_constraints:
        constraints.append(_format_unique_constraint(uq))
    for temp in spec.temporal_constraints:
        constraints.append(_format_temporal_constraint(temp))
    for ex in spec.excludes:
        constraints.append(_format_exclude_constraint(ex))
    for fk in spec.foreign_keys:
        constraints.append(_format_fk_from_spec(fk))
    for ck in spec.checks:
        constraints.append(_format_check_constraint(ck))
    return constraints


def _format_unique_constraint(uq: ResolvedUnique) -> str:
    nulls_clause = "NULLS NOT DISTINCT " if uq.nulls_not_distinct else ""
    cols_s = format_period_cols(uq.columns, without_overlaps=uq.without_overlaps)
    return f"{format_constraint_prefix(uq.name)}UNIQUE {nulls_clause}({cols_s})"


def _format_temporal_constraint(temp: ResolvedTemporal) -> str:
    if temp.kind.lower() == "fk":
        return _format_fk_from_spec(temp, force_period=True)
    cols = (*temp.columns, temp.range_column) if temp.range_column else temp.columns
    kw = "PRIMARY KEY" if temp.is_primary_key else "UNIQUE"
    cols_s = format_period_cols(cols, without_overlaps=True)
    return f"{format_constraint_prefix(temp.name)}{kw} ({cols_s})"


def _format_exclude_constraint(ex: ResolvedExclude) -> str:
    using = str(ex.using).lower()
    elems_s = ", ".join(f"{col} WITH {op}" for col, op in ex.elements)
    tail = f" WHERE ({ex.where_sql})" if ex.where_sql else ""
    return f"{format_constraint_prefix(ex.name)}EXCLUDE USING {using} ({elems_s}){tail}"


def _format_fk_from_spec(
    fk: ResolvedForeignKey | ResolvedTemporal, *, force_period: bool = False
) -> str:
    is_period = force_period or (isinstance(fk, ResolvedForeignKey) and fk.period)
    opts = FkDdlOptions(
        on_delete=fk.on_delete,
        on_delete_columns=fk.on_delete_columns,
        deferrable=fk.deferrable,
        initially_deferred=fk.initially_deferred,
        enforced=fk.enforced,
        period=is_period,
    )
    return sql_fk_constraint(
        fk.name or "",
        fk.columns,
        fk.ref_schema,
        fk.ref_table,
        fk.ref_columns,
        options=opts,
    )


def _format_check_constraint(ck: ResolvedCheck) -> str:
    tail = ""
    if not ck.enforced:
        tail += " NOT ENFORCED"
    if ck.not_valid:
        tail += " NOT VALID"
    return f"{format_constraint_prefix(ck.name)}CHECK ({ck.expr_sql}){tail}"


def build_create_table_sql(spec: TableIrSpec, *, if_not_exists: bool = True) -> str:
    temp_mode = spec.temp_mode
    schema = None if temp_mode is not None else spec.schema
    ine = "IF NOT EXISTS " if if_not_exists else ""
    prefix = (
        "CREATE TEMP TABLE "
        if temp_mode is not None
        else ("CREATE UNLOGGED TABLE " if spec.unlogged else "CREATE TABLE ")
    )
    col_lines = [f"  {format_column_def(c, table_name=spec.name)}" for c in spec.columns]
    constraint_lines = [f"  {c}" for c in format_table_constraints(spec)]
    body_blocks: list[str] = []
    if col_lines and constraint_lines:
        body_blocks.append(",\n".join(col_lines) + ",\n\n" + ",\n".join(constraint_lines))
    elif col_lines:
        body_blocks.append(",\n".join(col_lines))
    elif constraint_lines:
        body_blocks.append(",\n".join(constraint_lines))
    body = "\n".join(body_blocks)
    tail_parts: list[str] = []
    if spec.partition_by is not None:
        strategy = validate_partition_strategy(spec.partition_by.strategy.value)
        p_cols = ", ".join(quote_ident(c) for c in spec.partition_by.columns)
        tail_parts.append(f"PARTITION BY {strategy} ({p_cols})")
    if spec.storage_params:
        params_s = ", ".join(f"{quote_ident(k)} = {v}" for k, v in spec.storage_params)
        tail_parts.append(f"WITH ({params_s})")
    if temp_mode is not None:
        tail_parts.append(
            "ON COMMIT DROP" if temp_mode is OnCommit.DROP else "ON COMMIT DELETE ROWS"
        )
    tail = (" " + " ".join(tail_parts)) if tail_parts else ""
    return f"{prefix}{ine}{qual_ident(schema, spec.name)} (\n{body}\n){tail}"


def build_table_ir_extra_sqls(spec: TableIrSpec, schema: str | None) -> list[str]:
    """Emit post-index table/column comment, RLS, policy, and append-only trigger SQL strings."""
    sqls: list[str] = []
    if spec.comment is not None:
        sqls.append(sql_comment("TABLE", qual_ident(schema, spec.name), spec.comment))
    for col in spec.columns:
        if col.comment is not None:
            target = f"{qual_ident(schema, spec.name)}.{quote_ident(col.name)}"
            sqls.append(sql_comment("COLUMN", target, col.comment))
    if spec.rls_enabled:
        sqls.append(sql_enable_rls(schema, spec.name, force=False))
    if spec.rls_forced:
        sqls.append(sql_enable_rls(schema, spec.name, force=True))
    for pol in spec.policies:
        sqls.append(
            sql_create_policy(
                schema,
                spec.name,
                pol.name,
                cmd=str(pol.cmd),
                roles=pol.roles,
                using_sql=pol.using_sql,
                with_check_sql=pol.with_check_sql,
                permissive=pol.permissive,
            )
        )
    if spec.append_only and schema:
        sqls.append(sql_append_only_function(schema))
        sqls.append(sql_append_only_trigger(schema, spec.name))
    return sqls
