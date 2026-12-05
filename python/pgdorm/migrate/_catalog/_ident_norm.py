import re

_SIMPLE_QUOTED_IDENT_RE = re.compile(r'"([a-z_][a-z0-9_]*)"')

# SQL grammar type names and PostgreSQL reserved keywords whose meaning changes
# (or which fail to parse) if double quotes are stripped (e.g. `'A'::"char"`).
_PRESERVED_QUOTED_IDENTS: frozenset[str] = frozenset(
    {
        # SQL grammar type names (PG parser treats unquoted forms specially)
        "bigint",
        "bit",
        "boolean",
        "char",
        "character",
        "dec",
        "decimal",
        "double",
        "float",
        "int",
        "integer",
        "interval",
        "national",
        "nchar",
        "numeric",
        "precision",
        "real",
        "smallint",
        "time",
        "timestamp",
        "varchar",
        "varying",
        # PostgreSQL reserved keywords (non-exhaustive core set commonly used as identifiers)
        "all",
        "analyse",
        "analyze",
        "and",
        "any",
        "array",
        "as",
        "asc",
        "asymmetric",
        "both",
        "case",
        "cast",
        "check",
        "collate",
        "column",
        "constraint",
        "create",
        "current_catalog",
        "current_date",
        "current_role",
        "current_time",
        "current_timestamp",
        "current_user",
        "default",
        "deferrable",
        "desc",
        "distinct",
        "do",
        "else",
        "end",
        "except",
        "false",
        "fetch",
        "for",
        "foreign",
        "from",
        "grant",
        "group",
        "having",
        "in",
        "initially",
        "intersect",
        "into",
        "lateral",
        "leading",
        "limit",
        "localtime",
        "localtimestamp",
        "not",
        "null",
        "offset",
        "on",
        "only",
        "or",
        "order",
        "placing",
        "primary",
        "references",
        "returning",
        "select",
        "session_user",
        "some",
        "symmetric",
        "system_user",
        "table",
        "then",
        "to",
        "trailing",
        "true",
        "union",
        "unique",
        "user",
        "using",
        "variadic",
        "when",
        "where",
        "window",
        "with",
    }
)


def _replace_ident(match: re.Match[str]) -> str:
    ident = match.group(1)
    if ident in _PRESERVED_QUOTED_IDENTS:
        return match.group(0)
    return ident


def unquote_simple_idents(expr: str) -> str:
    """Strip redundant double quotes from simple lowercase SQL identifiers.

    Preserves quotes around SQL grammar type names (such as ``"char"``) and
    PostgreSQL reserved keywords where unquoting would alter semantics or syntax.
    """
    return _SIMPLE_QUOTED_IDENT_RE.sub(_replace_ident, expr)


def collapse_ws_outside_quotes(raw: str) -> str:
    # String literals and quoted identifiers keep their exact bytes (e.g. a newline in a CHECK).
    out: list[str] = []
    quote: str | None = None
    pending_space = False
    for ch in raw.strip():
        if quote is None and ch.isspace():
            pending_space = True
            continue
        if pending_space:
            out.append(" ")
            pending_space = False
        out.append(ch)
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
    return "".join(out)
