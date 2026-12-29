"""PostgreSQL 18+ identifier validation, quoting, and 63-byte deterministic naming."""

import hashlib
import math
import re
from collections.abc import Sequence

from pgdorm.model._expr._errors import SchemaLintError

MAX_PG_IDENT_BYTES = 63

PG_KEYWORDS: frozenset[str] = frozenset(
    {
        "all",
        "analyse",
        "analyze",
        "and",
        "any",
        "array",
        "as",
        "asc",
        "asymmetric",
        "authorization",
        "between",
        "bigint",
        "binary",
        "bit",
        "boolean",
        "both",
        "case",
        "cast",
        "char",
        "character",
        "check",
        "coalesce",
        "collate",
        "collation",
        "column",
        "concurrently",
        "constraint",
        "create",
        "cross",
        "current_catalog",
        "current_date",
        "current_role",
        "current_schema",
        "current_time",
        "current_timestamp",
        "current_user",
        "dec",
        "decimal",
        "default",
        "deferrable",
        "desc",
        "distinct",
        "do",
        "else",
        "end",
        "except",
        "exists",
        "extract",
        "false",
        "fetch",
        "float",
        "for",
        "foreign",
        "freeze",
        "from",
        "full",
        "grant",
        "greatest",
        "group",
        "grouping",
        "having",
        "ilike",
        "in",
        "initially",
        "inner",
        "inout",
        "int",
        "integer",
        "intersect",
        "interval",
        "into",
        "is",
        "isnull",
        "join",
        "json",
        "json_array",
        "json_arrayagg",
        "json_exists",
        "json_object",
        "json_objectagg",
        "json_query",
        "json_scalar",
        "json_serialize",
        "json_table",
        "json_value",
        "lateral",
        "leading",
        "least",
        "left",
        "like",
        "limit",
        "localtime",
        "localtimestamp",
        "merge_action",
        "national",
        "natural",
        "nchar",
        "none",
        "normalize",
        "not",
        "notnull",
        "null",
        "nullif",
        "numeric",
        "offset",
        "on",
        "only",
        "or",
        "order",
        "out",
        "outer",
        "overlaps",
        "overlay",
        "placing",
        "position",
        "precision",
        "primary",
        "real",
        "references",
        "returning",
        "right",
        "row",
        "select",
        "session_user",
        "setof",
        "similar",
        "smallint",
        "some",
        "substring",
        "symmetric",
        "system_user",
        "table",
        "tablesample",
        "then",
        "time",
        "timestamp",
        "to",
        "trailing",
        "treat",
        "trim",
        "true",
        "union",
        "unique",
        "user",
        "using",
        "values",
        "varchar",
        "variadic",
        "verbose",
        "when",
        "where",
        "window",
        "with",
        "xmlattributes",
        "xmlconcat",
        "xmlelement",
        "xmlexists",
        "xmlforest",
        "xmlnamespaces",
        "xmlparse",
        "xmlpi",
        "xmlroot",
        "xmlserialize",
        "xmltable",
    }
)

RESERVED_INTERNAL_SCHEMAS: frozenset[str] = frozenset({"_pgdm"})

_SNAKE_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_CAMEL_1_RE = re.compile(r"(.)([A-Z][a-z]+)")

_CAMEL_2_RE = re.compile(r"([a-z0-9])([A-Z])")

_SLUG_RE = re.compile(r"[^a-z0-9]+")

_GUC_PART_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

_OPCLASS_RE = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)?$")

_EXT_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_\-]*$")

_EXT_VER_RE = re.compile(r"^[a-zA-Z0-9._\-]+$")

_STORAGE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_STORAGE_UNQUOTED_VAL_RE = re.compile(r"^[a-zA-Z0-9._\-]+$")

_STORAGE_FLOAT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

_COLLATION_SIMPLE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)?$")

_COLLATION_QUOTED_RE = re.compile(r'^"(?:[^"\x00]|"")+"(?:\."(?:[^"\x00]|"")+")?$')

_PG_OP_CHARS = frozenset("+-*/<>=~!@#%^&|`?")

_PG_OP_TAIL_FORBIDDEN = frozenset("+-")

_PG_OP_EXTRA_FOR_TAIL = frozenset("~!@#%^&|`?")

_SQL_FUNC_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)?$")


def to_snake_case(name: str) -> str:
    s1 = _CAMEL_1_RE.sub(r"\1_\2", name)
    return _CAMEL_2_RE.sub(r"\1_\2", s1).lower()


def quote_ident(name: str) -> str:
    if "\x00" in name:
        raise ValueError("PostgreSQL identifier cannot contain NUL bytes")
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def maybe_quote_ident(name: str) -> str:
    if _SNAKE_IDENT_RE.match(name) and name not in PG_KEYWORDS:
        return name
    return quote_ident(name)


def quote_literal(value: str) -> str:
    if "\x00" in value:
        raise ValueError("SQL string literal cannot contain NUL bytes")
    return "'" + value.replace("'", "''") + "'"


def validate_snake_ident(name: str, *, kind: str = "identifier") -> str:
    if not isinstance(name, str) or not name or not _SNAKE_IDENT_RE.match(name):
        raise SchemaLintError(
            f"Invalid PostgreSQL {kind} {name!r}: must be lowercase snake_case "
            "(matching ^[a-z][a-z0-9_]*$)."
        )
    if name in PG_KEYWORDS:
        raise SchemaLintError(f"PostgreSQL {kind} cannot use PostgreSQL keyword '{name}'.")
    return name


def validate_schema_name(schema: str, *, allow_reserved: bool = False) -> str:
    if not isinstance(schema, str) or not schema.strip():
        raise SchemaLintError('An explicit `schema="..."` is required on managed tables.')
    if schema in RESERVED_INTERNAL_SCHEMAS:
        if not allow_reserved:
            raise SchemaLintError(f"Schema {schema!r} is reserved for pgdorm internal metadata.")
        return schema
    if not allow_reserved and schema.startswith("pg_"):
        raise SchemaLintError(f"Schema {schema!r} cannot use the reserved 'pg_' prefix.")
    return validate_snake_ident(schema, kind="schema name")


def validate_comment(comment: object) -> str | None:
    if comment is None:
        return None
    if not isinstance(comment, str):
        raise TypeError(f"comment must be str or None, got {type(comment).__name__}")
    if comment == "":
        raise SchemaLintError("empty string comment is forbidden; pass None to omit comment")
    if "\x00" in comment:
        raise SchemaLintError("SQL comment cannot contain NUL bytes")
    return comment


def validate_guc_name(name: str) -> str:
    if not isinstance(name, str) or not name or "\x00" in name:
        raise SchemaLintError(f"Invalid PostgreSQL GUC setting name: {name!r}")
    parts = name.split(".")
    if len(parts) > 2 or any(not _GUC_PART_RE.match(p) for p in parts):
        raise SchemaLintError(f"Invalid PostgreSQL GUC setting name: {name!r}")
    return name


def validate_opclass(opclass: str) -> str:
    if not isinstance(opclass, str) or not _OPCLASS_RE.match(opclass):
        raise SchemaLintError(f"Invalid index opclass: {opclass!r}")
    return opclass


def validate_collation(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError(f"Collate name must be a str, got {type(name).__name__}")
    if "\x00" in name or not name:
        raise SchemaLintError(f"Invalid PostgreSQL collation name: {name!r}")
    if _COLLATION_SIMPLE_RE.match(name) or _COLLATION_QUOTED_RE.match(name):
        return name
    raise SchemaLintError(
        f"Invalid PostgreSQL collation name {name!r}: use an unquoted identifier or "
        "a double-quoted ICU tag (e.g. '\"en-US-x-icu\"')."
    )


def validate_pg_operator(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise TypeError(f"PostgreSQL operator symbol must be a str, got {type(symbol).__name__}")
    bad = (
        not symbol
        or len(symbol) > MAX_PG_IDENT_BYTES
        or any(ch not in _PG_OP_CHARS for ch in symbol)
        or "--" in symbol
        or "/*" in symbol
        or "*/" in symbol
        or (
            len(symbol) > 1
            and symbol[-1] in _PG_OP_TAIL_FORBIDDEN
            and not any(ch in _PG_OP_EXTRA_FOR_TAIL for ch in symbol)
        )
    )
    if bad:
        raise SchemaLintError(f"Invalid PostgreSQL operator symbol: {symbol!r}")
    return symbol


def validate_extension_name(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError(f"Extension name must be a str, got {type(name).__name__}")
    if not _EXT_NAME_RE.match(name):
        raise SchemaLintError(f"Invalid PostgreSQL extension name: {name!r}")
    return name


def validate_extension_version(version: str | None) -> str | None:
    if version is None:
        return None
    if not isinstance(version, str):
        raise TypeError(f"Extension version must be a str or None, got {type(version).__name__}")
    if not _EXT_VER_RE.match(version):
        raise SchemaLintError(f"Invalid PostgreSQL extension version: {version!r}")
    return version


def validate_index_am(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError(f"IndexAccessMethod name must be a str, got {type(name).__name__}")
    if not _STORAGE_KEY_RE.match(name):
        raise SchemaLintError(f"Invalid PostgreSQL index access method: {name!r}")
    return name


def validate_storage_param_key(key: str) -> str:
    if not isinstance(key, str):
        raise TypeError(f"Index storage parameter key must be str, got {type(key).__name__}")
    if not _STORAGE_KEY_RE.match(key):
        raise SchemaLintError(f"Invalid index storage parameter key: {key!r}")
    return key


def validate_storage_param_value(val: str) -> str:
    """Validate a pre-formatted PostgreSQL storage-parameter SQL literal (fail-closed)."""
    if not isinstance(val, str):
        raise TypeError(f"Storage parameter value must be str, got {type(val).__name__}")
    if not val or "\x00" in val:
        raise SchemaLintError(f"Invalid storage parameter value: {val!r}")
    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        if "'" in val[1:-1].replace("''", ""):
            raise SchemaLintError(f"Invalid storage parameter value: {val!r}")
        return val
    if "--" in val:
        raise SchemaLintError(f"Invalid storage parameter value: {val!r}")
    if _STORAGE_UNQUOTED_VAL_RE.match(val) or _STORAGE_FLOAT_RE.match(val):
        return val
    raise SchemaLintError(f"Invalid storage parameter value: {val!r}")


def format_storage_param_value(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Index storage parameter must be a finite float, got {val!r}")
        return repr(val)
    if isinstance(val, str):
        return _format_storage_str_value(val)
    raise TypeError(
        f"Index storage parameter value must be bool | int | float | str, got {type(val).__name__}"
    )


def _format_storage_str_value(val: str) -> str:
    if not val or "\x00" in val:
        raise SchemaLintError(f"Invalid index storage parameter string: {val!r}")
    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        inner = val[1:-1]
        if "'" in inner.replace("''", ""):
            raise SchemaLintError(f"Invalid index storage parameter string: {val!r}")
        return val
    if _STORAGE_UNQUOTED_VAL_RE.match(val):
        return f"'{val}'"
    raise SchemaLintError(f"Invalid index storage parameter string: {val!r}")


def validate_sql_func_name(name: str) -> str:
    if not isinstance(name, str) or not _SQL_FUNC_NAME_RE.match(name):
        raise ValueError(f"Invalid SQL function name: {name!r}")
    return name


def _base26_hash6(canonical: str) -> str:
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    num = int.from_bytes(digest[:8], "big")
    chars: list[str] = []
    for _ in range(6):
        chars.append(chr(ord("a") + (num % 26)))
        num //= 26
    return "".join(chars)


def _clamp_ident(prefix: str, canonical: str) -> str:
    tag = _base26_hash6(canonical)
    full = f"{prefix}__{tag}"
    if len(full.encode("utf-8")) <= MAX_PG_IDENT_BYTES:
        return full
    budget = MAX_PG_IDENT_BYTES - len("___") - len(tag)
    trimmed = prefix.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip("_")
    return f"{trimmed}___{tag}"


def _slug(text: str, *, max_len: int = 32) -> str:
    s = _SLUG_RE.sub("_", text.lower()).strip("_")
    return (s[:max_len].rstrip("_")) or "expr"


def auto_pk_ident(table: str, columns: Sequence[str] = ()) -> str:
    cols = tuple(columns)
    canonical = f"pk|{table}|{'|'.join(cols)}"
    prefix = f"pk__{table}" if not cols else f"pk__{table}__{'__'.join(cols)}"
    return _clamp_ident(prefix, canonical)


def auto_fk_ident(
    table: str,
    columns: Sequence[str],
    ref_table: str,
    ref_columns: Sequence[str],
    *,
    ref_schema: str | None = None,
) -> str:
    _ = ref_schema
    cols = tuple(columns)
    rcols = tuple(ref_columns)
    canonical = f"fk|{table}|{'|'.join(cols)}|{ref_table}|{'|'.join(rcols)}"
    prefix = f"fk__{table}__{'__'.join(cols)}__{ref_table}"
    return _clamp_ident(prefix, canonical)


def auto_uq_ident(
    table: str,
    columns: Sequence[str],
    *,
    nulls_not_distinct: bool = False,
) -> str:
    cols = tuple(columns)
    canonical = f"uq|{table}|{'|'.join(cols)}|{int(nulls_not_distinct)}"
    prefix = f"uq__{table}__{'__'.join(cols)}"
    return _clamp_ident(prefix, canonical)


def auto_ck_ident(table: str, expr_sql: str) -> str:
    canonical = f"ck|{table}|{expr_sql}"
    prefix = f"ck__{table}__{_slug(expr_sql)}"
    return _clamp_ident(prefix, canonical)


def auto_nn_ident(table: str, column: str) -> str:
    canonical = f"nn|{table}|{column}"
    return _clamp_ident(f"nn__{table}__{column}", canonical)


def auto_ix_ident(
    table: str,
    columns: Sequence[str],
    *,
    where_sql: str | None = None,
    unique: bool = False,
    using: str | None = None,
    opclasses: Sequence[str | None] = (),
    include: Sequence[str] = (),
    column_orders: Sequence[str] = (),
) -> str:
    cols = tuple(columns)
    norm_using = (str(using).strip().lower() if using is not None else "") or "btree"
    norm_ops = [((o or "").strip() if o is not None else "") for o in opclasses]
    while norm_ops and not norm_ops[-1]:
        norm_ops.pop()
    norm_ord = [(o or "").strip().upper() for o in column_orders]
    while norm_ord and not norm_ord[-1]:
        norm_ord.pop()
    parts = [
        "ix",
        table,
        ",".join(cols),
        where_sql or "",
        "1" if unique else "0",
        "" if norm_using == "btree" else norm_using,
        ",".join(norm_ops),
        ",".join(include),
        ",".join(norm_ord),
    ]
    canonical = "|".join(parts)
    slug_cols = "__".join(_slug(c, max_len=24) for c in cols) if cols else "expr"
    return _clamp_ident(f"ix__{table}__{slug_cols}", canonical)


def auto_temporal_ident(
    table: str,
    columns: Sequence[str],
    range_column: str,
    *,
    is_pk: bool = False,
) -> str:
    kind = "tp" if is_pk else "tu"
    cols = tuple(columns)
    canonical = f"{kind}|{table}|{'|'.join(cols)}|{range_column}"
    prefix = f"{kind}__{table}__{'__'.join(cols)}__{range_column}"
    return _clamp_ident(prefix, canonical)


def auto_ex_ident(
    table: str,
    using: str,
    elements: Sequence[tuple[str, str]],
    where_sql: str | None = None,
) -> str:
    norm_using = str(using).strip().lower() or "gist"
    elem_str = ",".join(f"{col}:{op}" for col, op in elements)
    canonical = f"ex|{table}|{norm_using}|{elem_str}|{where_sql or ''}"
    col_slug = "__".join(_slug(col, max_len=16) for col, _ in elements) or "expr"
    return _clamp_ident(f"ex__{table}__{col_slug}", canonical)
