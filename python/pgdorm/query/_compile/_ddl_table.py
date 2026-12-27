"""Table-definition and constraint SQL formatting helpers for `CompiledDdl`."""

from collections.abc import Sequence

from pgdorm.model import PgType
from pgdorm.query._compile._ddl_alter import FkDdlOptions, sql_fk_constraint
from pgdorm.query._compile._ddl_validate import (
    qual_ident,
    quote_ident,
    validate_partition_strategy,
)


def req_str(obj: object, attr: str) -> str:
    return str(getattr(obj, attr, ""))


def _format_generated_clause(col: object) -> str | None:
    gen = getattr(col, "generated", None)
    if gen is not None:
        expr_sql = getattr(gen, "expr_sql", None)
        if expr_sql:
            mode = getattr(gen, "mode", "virtual")
            mode_s = str(getattr(mode, "value", mode)).upper()
            return f"GENERATED ALWAYS AS ({expr_sql}) {mode_s}"
    gen_expr = getattr(col, "generated_expr_sql", None) or getattr(col, "generated_sql", None)
    if gen_expr:
        gen_mode = getattr(col, "generated_mode", "virtual")
        mode_s = str(getattr(gen_mode, "value", gen_mode)).upper()
        return f"GENERATED ALWAYS AS ({gen_expr}) {mode_s}"
    return None


def _format_col_nullability_and_unique(col: object, name: str, table_name: str) -> list[str]:
    parts: list[str] = []
    if not getattr(col, "nullable", True):
        not_null_name = getattr(col, "not_null_name", None)
        parts.append(
            f"CONSTRAINT {quote_ident(str(not_null_name))} NOT NULL"
            if not_null_name
            else "NOT NULL"
        )
    if getattr(col, "unique", False):
        uq_name = getattr(col, "unique_name", None) or (
            f"uq__{table_name}__{name}" if table_name else ""
        )
        uq_prefix = f"CONSTRAINT {quote_ident(str(uq_name))} " if uq_name else ""
        nnd = " NULLS NOT DISTINCT" if getattr(col, "nulls_not_distinct", False) else ""
        parts.append(f"{uq_prefix}UNIQUE{nnd}")
    return parts


def format_column_def(col: object, *, table_name: str = "") -> str:
    name = req_str(col, "name")
    raw_pg = req_str(col, "pg_type")
    pg_type = PgType.parse(raw_pg).sql if raw_pg else raw_pg
    parts = [quote_ident(name), pg_type]
    collation = getattr(col, "collation", None)
    if collation:
        parts.append(f"COLLATE {collation}")
    if getattr(col, "identity", False):
        id_kind = "ALWAYS" if getattr(col, "identity_always", False) else "BY DEFAULT"
        parts.append(f"GENERATED {id_kind} AS IDENTITY")
    gen_clause = _format_generated_clause(col)
    if gen_clause:
        parts.append(gen_clause)
    parts.extend(_format_col_nullability_and_unique(col, name, table_name))
    default_sql = getattr(col, "default_sql", None)
    if default_sql is not None:
        parts.append(f"DEFAULT {default_sql}")
    return " ".join(parts)


def format_table_constraints(spec: object) -> list[str]:
    constraints: list[str] = []
    table_name = req_str(spec, "name")
    pk_cols: Sequence[str] = getattr(spec, "pk_order", ()) or getattr(spec, "pk_columns", ())
    pk_name = getattr(spec, "pk_name", None) or (f"pk__{table_name}" if table_name else None)
    pk_period = bool(getattr(spec, "pk_without_overlaps", False))
    if pk_cols:
        cols_s = _format_period_cols(pk_cols, without_overlaps=pk_period)
        prefix = f"CONSTRAINT {quote_ident(str(pk_name))} " if pk_name else ""
        constraints.append(f"{prefix}PRIMARY KEY ({cols_s})")
    for uq in getattr(spec, "unique_constraints", ()) or getattr(spec, "uniques", ()):
        constraints.append(_format_unique_constraint(uq))
    for temp in getattr(spec, "temporal_constraints", ()) or getattr(spec, "temporals", ()):
        constraints.append(_format_temporal_constraint(temp))
    for ex in getattr(spec, "excludes", ()):
        constraints.append(_format_exclude_constraint(ex))
    for fk in getattr(spec, "foreign_keys", ()) or getattr(spec, "fks", ()):
        constraints.append(_format_fk_from_spec(fk))
    for ck in getattr(spec, "checks", ()):
        constraints.append(_format_check_constraint(ck))
    return constraints


def _format_period_cols(cols: Sequence[str], *, without_overlaps: bool) -> str:
    if not without_overlaps or not cols:
        return ", ".join(quote_ident(c) for c in cols)
    head = [quote_ident(c) for c in cols[:-1]]
    head.append(f"{quote_ident(cols[-1])} WITHOUT OVERLAPS")
    return ", ".join(head)


def _format_unique_constraint(uq: object) -> str:
    name = getattr(uq, "name", None)
    cols: Sequence[str] = getattr(uq, "columns", ())
    nnd = bool(getattr(uq, "nulls_not_distinct", False))
    wo = bool(getattr(uq, "without_overlaps", False))
    prefix = f"CONSTRAINT {quote_ident(str(name))} " if name else ""
    nulls_clause = "NULLS NOT DISTINCT " if nnd else ""
    cols_s = _format_period_cols(cols, without_overlaps=wo)
    return f"{prefix}UNIQUE {nulls_clause}({cols_s})"


def _format_temporal_constraint(temp: object) -> str:
    name = getattr(temp, "name", None)
    kind = str(getattr(temp, "kind", "unique")).lower()
    if kind == "fk":
        return _format_fk_from_spec(temp, force_period=True)
    base_cols: tuple[str, ...] = tuple(getattr(temp, "columns", ()))
    range_col = getattr(temp, "range_column", None)
    cols = (*base_cols, str(range_col)) if range_col else base_cols
    prefix = f"CONSTRAINT {quote_ident(str(name))} " if name else ""
    kw = "PRIMARY KEY" if getattr(temp, "is_primary_key", False) else "UNIQUE"
    return f"{prefix}{kw} ({_format_period_cols(cols, without_overlaps=True)})"


def _format_exclude_constraint(ex: object) -> str:
    name = getattr(ex, "name", None)
    using = str(getattr(ex, "using", "gist")).lower()
    elements: Sequence[tuple[str, str]] = getattr(ex, "elements", ())
    elems_s = ", ".join(f"{col} WITH {op}" for col, op in elements)
    where_sql = getattr(ex, "where_sql", None)
    prefix = f"CONSTRAINT {quote_ident(str(name))} " if name else ""
    tail = f" WHERE ({where_sql})" if where_sql else ""
    return f"{prefix}EXCLUDE USING {using} ({elems_s}){tail}"


def _format_fk_from_spec(fk: object, *, force_period: bool = False) -> str:
    opts = FkDdlOptions(
        on_delete=getattr(fk, "on_delete", None),
        on_delete_columns=tuple(getattr(fk, "on_delete_columns", ())),
        deferrable=bool(getattr(fk, "deferrable", False)),
        initially_deferred=bool(getattr(fk, "initially_deferred", False)),
        enforced=bool(getattr(fk, "enforced", True)),
        period=force_period or bool(getattr(fk, "period", False)),
    )
    return sql_fk_constraint(
        req_str(fk, "name"),
        tuple(getattr(fk, "columns", ())),
        getattr(fk, "ref_schema", None),
        req_str(fk, "ref_table"),
        tuple(getattr(fk, "ref_columns", ())),
        options=opts,
    )


def _format_check_constraint(ck: object) -> str:
    name = getattr(ck, "name", None)
    expr_sql = req_str(ck, "expr_sql")
    enforced = bool(getattr(ck, "enforced", True))
    not_valid = bool(getattr(ck, "not_valid", False))
    prefix = f"CONSTRAINT {quote_ident(str(name))} " if name else ""
    tail = ""
    if not enforced:
        tail += " NOT ENFORCED"
    if not_valid:
        tail += " NOT VALID"
    return f"{prefix}CHECK ({expr_sql}){tail}"


def build_create_table_sql(spec: object, *, if_not_exists: bool = True) -> str:
    temp_mode = getattr(spec, "temp", None)
    unlogged = bool(getattr(spec, "unlogged", False))
    schema = None if temp_mode else getattr(spec, "schema", None)
    name = req_str(spec, "name")
    ine = "IF NOT EXISTS " if if_not_exists else ""
    prefix = (
        "CREATE TEMP TABLE "
        if temp_mode
        else ("CREATE UNLOGGED TABLE " if unlogged else "CREATE TABLE ")
    )
    col_lines = [f"  {format_column_def(c, table_name=name)}" for c in getattr(spec, "columns", ())]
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
    part = getattr(spec, "partition_by", None)
    if part is not None:
        raw_strat = getattr(part, "strategy", "")
        strategy = validate_partition_strategy(str(getattr(raw_strat, "value", raw_strat)))
        p_cols = ", ".join(quote_ident(str(c)) for c in getattr(part, "columns", ()))
        tail_parts.append(f"PARTITION BY {strategy} ({p_cols})")
    if temp_mode:
        mode_s = str(getattr(temp_mode, "value", temp_mode)).lower()
        tail_parts.append("ON COMMIT DROP" if mode_s == "drop" else "ON COMMIT DELETE ROWS")
    tail = (" " + " ".join(tail_parts)) if tail_parts else ""
    return f"{prefix}{ine}{qual_ident(schema, name)} (\n{body}\n){tail}"
