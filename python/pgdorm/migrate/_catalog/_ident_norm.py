import re

_SIMPLE_QUOTED_IDENT_RE = re.compile(r'"([a-z_][a-z0-9_]*)"')

# SQL grammar type names and PostgreSQL reserved keywords whose meaning changes
# (or which fail to parse) if double quotes are stripped (e.g. `'A'::"char"`).
# fmt: off
_PRESERVED_QUOTED_IDENTS: frozenset[str] = frozenset({
    "bigint", "bit", "boolean", "char", "character", "dec", "decimal", "double", "float",
    "int", "integer", "interval", "national", "nchar", "numeric", "precision", "real",
    "smallint", "time", "timestamp", "varchar", "varying", "all", "analyse", "analyze",
    "and", "any", "array", "as", "asc", "asymmetric", "both", "case", "cast", "check",
    "collate", "column", "constraint", "create", "current_catalog", "current_date",
    "current_role", "current_time", "current_timestamp", "current_user", "default",
    "deferrable", "desc", "distinct", "do", "else", "end", "except", "false", "fetch",
    "for", "foreign", "from", "grant", "group", "having", "in", "initially", "intersect",
    "into", "lateral", "leading", "limit", "localtime", "localtimestamp", "not", "null",
    "offset", "on", "only", "or", "order", "placing", "primary", "references",
    "returning", "select", "session_user", "some", "symmetric", "system_user", "table",
    "then", "to", "trailing", "true", "union", "unique", "user", "using", "variadic",
    "when", "where", "window", "with",
})
# fmt: on


def unquote_simple_idents(expr: str) -> str:
    """Strip redundant double quotes from simple lowercase SQL identifiers."""
    return _SIMPLE_QUOTED_IDENT_RE.sub(
        lambda m: m.group(0) if m.group(1) in _PRESERVED_QUOTED_IDENTS else m.group(1),
        expr,
    )


def collapse_ws_outside_quotes(raw: str) -> str:
    # String literals and quoted identifiers keep their exact bytes (e.g. a newline in a CHECK).
    out: list[str] = []
    quote = ""
    pending_space = False
    for ch in raw.strip():
        if not quote and ch.isspace():
            pending_space = True
            continue
        if pending_space:
            out.append(" ")
            pending_space = False
        out.append(ch)
        if not quote and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = ""
    return "".join(out)


def lowercase_outside_quotes(raw: str) -> str:
    """Lowercase SQL text while preserving case inside single- and double-quoted segments."""
    if "'" not in raw and '"' not in raw:
        return raw.lower()
    out: list[str] = []
    quote = ""
    for ch in raw:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        else:
            out.append(ch.lower())
    return "".join(out)
