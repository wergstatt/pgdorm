"""Table-definition and constraint SQL formatting helpers for `CompiledDdl`."""

from collections.abc import Sequence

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
from pgdorm.query._compile._ddl_alter import FkDdlOptions, sql_fk_constraint
from pgdorm.query._compile._ddl_validate import (
    qual_ident,
    quote_ident,
    validate_partition_strategy,
)


def _format_generated_clause(col: ColumnIrSpec) -> str | None:
    if col.generated_expr_sql:
        mode_s = col.generated_mode.value.upper()
        return f"GENERATED ALWAYS AS ({col.generated_expr_sql}) {mode_s}"
    return None


def _format_col_nullability_and_unique(col: ColumnIrSpec, table_name: str) -> list[str]:
    parts: list[str] = []
    if not col.nullable:
        parts.append(
            f"CONSTRAINT {quote_ident(col.not_null_name)} NOT NULL"
            if col.not_null_name
            else "NOT NULL"
        )
    if col.unique:
        uq_name = col.unique_name or (f"uq__{table_name}__{col.name}" if table_name else "")
        uq_prefix = f"CONSTRAINT {quote_ident(uq_name)} " if uq_name else ""
        nnd = " NULLS NOT DISTINCT" if col.nulls_not_distinct else ""
        parts.append(f"{uq_prefix}UNIQUE{nnd}")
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
        cols_s = _format_period_cols(spec.pk_order, without_overlaps=spec.pk_without_overlaps)
        prefix = f"CONSTRAINT {quote_ident(pk_name)} " if pk_name else ""
        constraints.append(f"{prefix}PRIMARY KEY ({cols_s})")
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


def _format_period_cols(cols: Sequence[str], *, without_overlaps: bool) -> str:
    if not without_overlaps or not cols:
        return ", ".join(quote_ident(c) for c in cols)
    head = [quote_ident(c) for c in cols[:-1]]
    head.append(f"{quote_ident(cols[-1])} WITHOUT OVERLAPS")
    return ", ".join(head)


def _format_unique_constraint(uq: ResolvedUnique) -> str:
    prefix = f"CONSTRAINT {quote_ident(uq.name)} " if uq.name else ""
    nulls_clause = "NULLS NOT DISTINCT " if uq.nulls_not_distinct else ""
    cols_s = _format_period_cols(uq.columns, without_overlaps=uq.without_overlaps)
    return f"{prefix}UNIQUE {nulls_clause}({cols_s})"


def _format_temporal_constraint(temp: ResolvedTemporal) -> str:
    if temp.kind.lower() == "fk":
        return _format_fk_from_spec(temp, force_period=True)
    cols = (*temp.columns, temp.range_column) if temp.range_column else temp.columns
    prefix = f"CONSTRAINT {quote_ident(temp.name)} " if temp.name else ""
    kw = "PRIMARY KEY" if temp.is_primary_key else "UNIQUE"
    return f"{prefix}{kw} ({_format_period_cols(cols, without_overlaps=True)})"


def _format_exclude_constraint(ex: ResolvedExclude) -> str:
    using = str(ex.using).lower()
    elems_s = ", ".join(f"{col} WITH {op}" for col, op in ex.elements)
    prefix = f"CONSTRAINT {quote_ident(ex.name)} " if ex.name else ""
    tail = f" WHERE ({ex.where_sql})" if ex.where_sql else ""
    return f"{prefix}EXCLUDE USING {using} ({elems_s}){tail}"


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
    prefix = f"CONSTRAINT {quote_ident(ck.name)} " if ck.name else ""
    tail = ""
    if not ck.enforced:
        tail += " NOT ENFORCED"
    if ck.not_valid:
        tail += " NOT VALID"
    return f"{prefix}CHECK ({ck.expr_sql}){tail}"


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
    if temp_mode is not None:
        tail_parts.append(
            "ON COMMIT DROP" if temp_mode is OnCommit.DROP else "ON COMMIT DELETE ROWS"
        )
    tail = (" " + " ".join(tail_parts)) if tail_parts else ""
    return f"{prefix}{ine}{qual_ident(schema, spec.name)} (\n{body}\n){tail}"


def build_table_ir_extra_sqls(spec: TableIrSpec, schema: str | None) -> list[str]:
    """Emit post-index table/column comment, RLS, policy, and append-only trigger SQL strings."""
    from pgdorm.query._compile._ddl_alter import sql_comment  # noqa: PLC0415
    from pgdorm.query._compile._ddl_rbac import (  # noqa: PLC0415
        sql_append_only_function,
        sql_append_only_trigger,
        sql_create_policy,
        sql_enable_rls,
    )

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
