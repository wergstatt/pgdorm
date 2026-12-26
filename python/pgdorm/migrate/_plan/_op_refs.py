"""Table/column reference resolution, expression analysis, and DDL spec builders."""

import re
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm._pgdorm import lookup_builtin_func
from pgdorm.enums import IndexOrder, OnDelete
from pgdorm.migrate._catalog import (
    NUMERIC_PREC_RE,
    VARCHAR_LEN_RE,
    ColumnSnapshot,
    CreateIndexDdlSpec,
    DdlColSpec,
    FkSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    normalize_pg_type,
    validate_opclass,
    validate_sql_fragment,
)
from pgdorm.model import AnyTable, ColBase, DdlFkSpec, Expr, SchemaLintError, Table, TypeTable

type TableRef = AnyTable | str
type ColumnRef = ColBase | str

_IDENT_RE = re.compile(r'"([^"]+)"|\b([a-z_][a-z0-9_]*)\b', re.IGNORECASE)
_SINGLE_QUOTED_RE = re.compile(r"'(?:[^']|'')*'")
_CALL_IDENT_RE = re.compile(r"\b([a-z_][a-z0-9_$]*(?:\.[a-z_][a-z0-9_$]*)?)\s*\(", re.IGNORECASE)
_NON_FUNC_CALL_TOKENS = frozenset(
    {
        "all",
        "and",
        "any",
        "array",
        "as",
        "bit",
        "by",
        "case",
        "cast",
        "char",
        "character",
        "decimal",
        "distinct",
        "double",
        "else",
        "except",
        "exists",
        "filter",
        "float",
        "from",
        "having",
        "in",
        "intersect",
        "interval",
        "into",
        "join",
        "not",
        "numeric",
        "on",
        "or",
        "over",
        "partition",
        "returning",
        "row",
        "select",
        "set",
        "some",
        "then",
        "time",
        "timestamp",
        "timestamptz",
        "union",
        "using",
        "values",
        "varbit",
        "varchar",
        "varying",
        "when",
        "where",
        "with",
    }
)

NORM_TO_WIRE_TYPE: frozendict[str, str] = frozendict(
    {"smallint": "int2", "integer": "int4", "bigint": "int8", "uuid": "uuid", "text": "text"}
)


def index_opclasses(idx: IndexSnapshot) -> tuple[str | None, ...]:
    """Return normalized per-column opclasses for `idx`."""
    return idx.opclasses


def index_include(idx: IndexSnapshot) -> tuple[str, ...]:
    """Return covering `INCLUDE (...)` column names for `idx`."""
    return idx.include


def resolve_table_ref(table: TableRef) -> str:
    """Resolve a `pg.Table` / `pg.TypeTable` subclass or string into a canonical table key."""
    if isinstance(table, str):
        return table
    if (
        isinstance(table, type)
        and issubclass(table, (Table, TypeTable))
        and table not in (Table, TypeTable)
    ):
        if table.__pg_abstract__:
            raise SchemaLintError(
                f"Cannot target abstract Table {table.__name__!r} in a migration op."
            )
        if table.__pg_schema__ and table.__pg_schema__ != "public":
            return f"{table.__pg_schema__}.{table.__pg_table__}"
        return table.__pg_table__
    raise TypeError(f"Expected a pg.Table or pg.TypeTable subclass or str, got {table!r}")


def resolve_column_ref(column: ColumnRef, table: str) -> str:
    """Resolve a typed `pg.Col` or string into a column name, verifying table ownership."""
    if isinstance(column, str):
        return column
    if not isinstance(column, ColBase):
        raise TypeError(f"Expected a pg.Col or str, got {column!r}")
    owner = column.owner
    if "." in table:
        tbl_schema, bare_table = table.split(".", 1)
        owner_schema = owner.__pg_schema__ or "public"
        if bare_table != owner.__pg_table__ or tbl_schema != owner_schema:
            raise SchemaLintError(
                f"Column {owner.__name__}.{column.name} ({owner_schema}.{owner.__pg_table__}) "
                f"does not belong to target table {table!r}."
            )
    elif table != owner.__pg_table__:
        raise SchemaLintError(
            f"Column {owner.__name__}.{column.name} ({owner.__pg_table__!r}) "
            f"does not belong to target table {table!r}."
        )
    return column.name


def compile_policy_expr(expr: Expr[bool] | None, *, label: str) -> str | None:
    """Compile a typed `pg.Expr[bool]` RLS policy predicate via the Rust policy expression AST."""
    if expr is None:
        return None
    if not isinstance(expr, Expr):
        raise TypeError(
            f"CreatePolicy({label}=...) requires a typed pg.Expr[bool], got {type(expr).__name__}."
        )
    return expr._rust.to_policy_sql()


def split_table(
    table: str, default_schema: str, explicit_schema: str | None = None
) -> tuple[str, str]:
    if explicit_schema:
        return explicit_schema, table.rsplit(".", 1)[-1]
    if "." in table:
        sch, bare = table.split(".", 1)
        return sch, bare
    return default_schema, table


def uq_cols_key(cols: tuple[str, ...]) -> str:
    return ",".join(sorted(cols))


def expr_referenced_columns(expr_sql: str, known_columns: set[str]) -> frozenset[str]:
    """Extract column names from `known_columns` referenced in a SQL expression."""
    return frozenset(
        ident
        for m in _IDENT_RE.finditer(expr_sql)
        if (ident := m.group(1) or m.group(2)) in known_columns
    )


def _iter_default_callees(default_sql: str) -> tuple[str, ...]:
    stripped_lower = _SINGLE_QUOTED_RE.sub("''", default_sql).lower()
    return tuple(
        name
        for match in _CALL_IDENT_RE.finditer(stripped_lower)
        if (name := match.group(1)) not in _NON_FUNC_CALL_TOKENS
    )


def is_volatile_default(default_sql: str | None) -> bool:
    if not default_sql:
        return False
    return any(lookup_builtin_func(name) is None for name in _iter_default_callees(default_sql))


def _is_safe_varchar_widening(old_n: str, new_n: str) -> bool:
    if old_n == "character varying" and new_n == "text":
        return True
    old_vc = VARCHAR_LEN_RE.match(old_n)
    if not old_vc:
        return False
    if new_n == "text":
        return True
    new_vc = VARCHAR_LEN_RE.match(new_n)
    return bool(new_vc and int(new_vc.group(1)) >= int(old_vc.group(1)))


def _is_safe_numeric_widening(old_n: str, new_n: str) -> bool:
    old_num = NUMERIC_PREC_RE.match(old_n)
    if not old_num:
        return False
    if new_n == "numeric":
        return True
    new_num = NUMERIC_PREC_RE.match(new_n)
    if not new_num:
        return False
    return int(new_num.group(2) or 0) == int(old_num.group(2) or 0) and int(
        new_num.group(1)
    ) >= int(old_num.group(1))


def is_safe_type_widening(old_type: str | None, new_type: str) -> bool:
    """Return True for PostgreSQL zero-rewrite binary-compatible type widenings."""
    if not old_type:
        return False
    old_n, new_n = normalize_pg_type(old_type), normalize_pg_type(new_type)
    return (
        old_n == new_n
        or _is_safe_varchar_widening(old_n, new_n)
        or _is_safe_numeric_widening(old_n, new_n)
    )


def resolve_table_key(snap: SchemaSnapshot, table: str, schema: str | None = None) -> str:
    if table in snap.tables:
        return table
    eff_schema = schema or snap.schema
    if "." in table:
        tbl_schema, bare = table.split(".", 1)
        if tbl_schema == eff_schema and bare in snap.tables:
            return bare
    qualified = f"{eff_schema}.{table}"
    return qualified if qualified in snap.tables else table


def col_spec(col: ColumnSnapshot) -> DdlColSpec:
    validate_sql_fragment(col.default_sql, label=f"default on {col.name!r}")
    validate_sql_fragment(col.generated_expr, label=f"generated expression on {col.name!r}")
    return DdlColSpec(
        name=col.name,
        pg_type=col.pg_type,
        nullable=col.nullable,
        identity=col.identity,
        default_sql=col.default_sql,
        generated_expr=col.generated_expr,
        generated_stored=col.generated_stored,
        collation=col.collation,
    )


def _parse_on_delete(raw: str | None) -> tuple[OnDelete | None, tuple[str, ...]]:
    if not raw:
        return None, ()
    s = raw.strip()
    if s.upper().startswith("SET NULL") and "(" in s and s.endswith(")"):
        inner = s[s.index("(") + 1 : -1]
        cols = tuple(
            p[1:-1].replace('""', '"') if len(p) >= 2 and p[0] == p[-1] == '"' else p
            for part in inner.split(",")
            if (p := part.strip())
        )
        return OnDelete.SET_NULL, cols
    return OnDelete(s.lower().replace(" ", "_")), ()


def normalize_index_order(raw: str) -> IndexOrder:
    """Normalize index sort-order strings (mapping explicit `'ASC'` to `IndexOrder.ASC`)."""
    cleaned = " ".join(raw.strip().upper().split())
    if cleaned in ("", "ASC"):
        return IndexOrder.ASC
    return IndexOrder(cleaned)


def fk_spec(fk: FkSnapshot) -> DdlFkSpec:
    on_del, on_del_cols = _parse_on_delete(fk.on_delete)
    return DdlFkSpec(
        name=fk.name,
        columns=list(fk.columns),
        ref_schema=fk.ref_schema,
        ref_table=fk.ref_table,
        ref_columns=list(fk.ref_columns),
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        deferrable=fk.deferrable,
        initially_deferred=fk.initially_deferred,
        enforced=fk.enforced,
        period=fk.period,
    )


def index_ddl_spec(
    schema: str,
    table: str,
    idx: IndexSnapshot,
    *,
    concurrently: bool = False,
    only: bool = False,
) -> CreateIndexDdlSpec:
    opclasses = index_opclasses(idx)
    for oc in opclasses:
        validate_opclass(oc)
    validate_sql_fragment(idx.where_sql, label=f"index WHERE on {idx.name!r}")
    for e in idx.exprs:
        validate_sql_fragment(e, label=f"index expression on {idx.name!r}")
    return CreateIndexDdlSpec(
        schema=schema,
        table=table,
        name=idx.name,
        columns=list(idx.columns),
        unique=idx.unique,
        nulls_not_distinct=idx.nulls_not_distinct,
        concurrently=concurrently,
        only=only,
        where_sql=idx.where_sql,
        column_orders=list(idx.column_orders) or None,
        using=idx.using,
        opclasses=opclasses,
        include=index_include(idx),
        exprs=list(idx.exprs),
        storage_params=idx.storage_params,
    )


def parse_seed_pk(raw: str, pg_type: str) -> int | UUID | str:
    if pg_type in ("smallint", "integer", "bigint"):
        return int(raw)
    return UUID(raw) if pg_type == "uuid" else raw


def as_str(val: object) -> str:
    assert isinstance(val, str)
    return val
