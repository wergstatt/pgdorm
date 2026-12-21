import re

_SQL_QUOTED_OR_IDENT_RE = re.compile(
    r"(?<![A-Za-z0-9_$])[Ee]'(?:\\.|[^'\\]|'')*'|'(?:[^']|'')*'|\"((?:[^\"]|\"\")*)\""
)
_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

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
    """Strip redundant double quotes from simple lowercase SQL identifiers outside literals."""
    if '"' not in expr:
        return expr

    def _replace(match: re.Match[str]) -> str:
        ident = match.group(1)
        if ident is None or not _SIMPLE_IDENT_RE.match(ident) or ident in _PRESERVED_QUOTED_IDENTS:
            return match.group(0)
        return ident

    return _SQL_QUOTED_OR_IDENT_RE.sub(_replace, expr)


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


_BUILTIN_PG_TYPE_BASES: frozenset[str] = frozenset(
    {
        "bigint",
        "bigserial",
        "bit",
        "bit varying",
        "boolean",
        "box",
        "bytea",
        "character",
        "character varying",
        "cidr",
        "circle",
        "date",
        "daterange",
        "datemultirange",
        "double precision",
        "inet",
        "int4multirange",
        "int4range",
        "int8multirange",
        "int8range",
        "integer",
        "interval",
        "json",
        "jsonb",
        "line",
        "lseg",
        "macaddr",
        "macaddr8",
        "money",
        "name",
        "numeric",
        "nummultirange",
        "numrange",
        "oid",
        "oid8",
        "path",
        "pg_lsn",
        "point",
        "polygon",
        "real",
        "regclass",
        "regconfig",
        "regnamespace",
        "regoper",
        "regoperator",
        "regproc",
        "regprocedure",
        "regrole",
        "regtype",
        "serial",
        "smallint",
        "smallserial",
        "text",
        "tid",
        "time with time zone",
        "time without time zone",
        "timestamp with time zone",
        "timestamp without time zone",
        "tsmultirange",
        "tsquery",
        "tsrange",
        "tstzmultirange",
        "tstzrange",
        "tsvector",
        "uuid",
        "xid",
        "xid8",
        "xml",
    }
)


def peel_array_suffix(pg_type: str) -> tuple[str, str]:
    dims = 0
    base = pg_type
    while base.endswith("[]"):
        dims += 1
        base = base[:-2]
    return base, "[]" * dims


def split_type_schema(base: str) -> tuple[str | None, str]:
    """Split a leading `schema.` prefix outside quotes and before type modifiers `(...)`."""
    in_quotes = False
    for idx, ch in enumerate(base):
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes:
            if ch == "(":
                return None, base
            if ch == ".":
                raw_nsp = base[:idx].strip()
                nsp = (
                    raw_nsp[1:-1].replace('""', '"')
                    if len(raw_nsp) >= 2 and raw_nsp[0] == '"' and raw_nsp[-1] == '"'
                    else raw_nsp.lower()
                )
                return nsp, base[idx + 1 :].strip()
    return None, base


def is_builtin_pg_type_base(norm_pg_type: str) -> bool:
    """Return True when normalized `norm_pg_type` names a core `pg_catalog` PostgreSQL type."""
    base, _ = peel_array_suffix(norm_pg_type)
    nsp, rest = split_type_schema(base)
    if nsp is not None and nsp != "pg_catalog":
        return False
    head = rest.split("(", 1)[0].strip()
    return head in ("time", "timestamp") or head in _BUILTIN_PG_TYPE_BASES


def normalize_opclass(
    opclass: str | None,
    *,
    table_schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
) -> str | None:
    """Canonicalize schema-qualified index opclasses (`public.vector_cosine_ops` -> bare)."""
    if opclass is None:
        return None
    cleaned = opclass.strip()
    if "." in cleaned:
        nsp, bare = cleaned.split(".", 1)
        nsp_low = nsp.strip().lower()
        bare_low = bare.strip().lower()
        visible = {
            "pg_catalog",
            "public",
            table_schema.lower(),
            *(s.lower() for s in extra_schemas),
        }
        return bare_low if nsp_low in visible else f"{nsp_low}.{bare_low}"
    return cleaned.lower()


def _unquote_ident(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def normalize_collation(collation: str | None, *, table_schema: str = "public") -> str | None:
    """Canonicalize PostgreSQL collation identifiers across model and catalog representations."""
    if collation is None:
        return None
    nsp, bare = split_type_schema(collation.strip())
    bare_clean = _unquote_ident(bare)
    if nsp is None or nsp == "pg_catalog":
        return None if bare_clean == "default" else bare_clean
    if nsp == table_schema.lower():
        return bare_clean
    return f"{nsp}.{bare_clean}"
