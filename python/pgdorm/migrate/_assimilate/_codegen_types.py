"""Best-effort translator from PostgreSQL catalog SQL expressions to typed `cls.<col>` AST."""

import keyword
import re
from collections.abc import Mapping, Sequence

from pgdorm.migrate._assimilate._adoption import AdoptionMap, TableMapping, is_legacy_uuid_default
from pgdorm.migrate._catalog import ColumnSnapshot, TableSnapshot, normalize_pg_type
from pgdorm.migrate.enums import PkStrategy, SurrogatePkType

_VARCHAR_RE = re.compile(r"^character varying\((\d+)\)$")
_CHAR_RE = re.compile(r"^character\((\d+)\)$")
_NUMERIC_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")
_INTERVAL_RE = re.compile(r"^interval(?:\s+[a-z]+(?:\s+to\s+[a-z]+)?)?(?:\s*\(\d+\))?$")
_TEMPORAL_PREC_RE = re.compile(r"^(timestamp|time)\(6\)( (?:with|without) time zone)$")
_STR_LIT_RE = re.compile(r"^'((?:[^']|'')*)'(?:::[a-zA-Z0-9_.\"\s\[\]()]+)?$")
_INT_LIT_RE = re.compile(r"^\(?(-?\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_FLOAT_LIT_RE = re.compile(r"^\(?(-?\d+\.\d+)\)?(?:::[a-zA-Z0-9_.\s]+)?$")
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")
_SIGNED_INT_RE = re.compile(r"^-?\d+$")
_SIGNED_DEC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_QUOTED_IDENT_RE = re.compile(r'^"?([a-z_][a-z0-9_]*)"?$')
_IS_SUFFIX_RE = re.compile(
    r'^"?([a-z_][a-z0-9_]*)"?\s+IS\s+(NOT\s+)?(NULL|TRUE|FALSE)$', re.IGNORECASE
)
_CMP_RE = re.compile(r"^(.+?)\s*(>=|<=|<>|!=|=|>|<)\s*(.+)$")
_ARITH_RE = re.compile(r'^"?([a-z_][a-z0-9_]*)"?\s*([+\-*])\s*"?([a-z_][a-z0-9_]*)"?$')
_ANY_ARRAY_RE = re.compile(
    r'^"?([a-z_][a-z0-9_]*)"?\s*=\s*ANY\s*\(\s*\(?\s*ARRAY\[(.+?)\]'
    r"(?:::[a-z0-9_\s\[\]]+)?\s*\)?\s*\)$",
    re.IGNORECASE,
)
_DEC_LIT_RE = re.compile(r"^\(?(-?\d+(?:\.\d+)?)\)?(?:::[a-z0-9_\s\(\),]+)?$", re.IGNORECASE)

_DT_IMP = ("import datetime as _dt",)
_SCALAR_TYPE_MAP: frozendict[str, tuple[str, tuple[str, ...]]] = frozendict(
    {
        "bigint": ("int", ()),
        "integer": ("pg.Int4", ()),
        "smallint": ("pg.Int2", ()),
        "real": ("pg.Float4", ()),
        "double precision": ("float", ()),
        "boolean": ("bool", ()),
        "text": ("str", ()),
        "character varying": ("str", ()),
        "bytea": ("bytes", ()),
        "uuid": ("_uuid.UUID", ("import uuid as _uuid",)),
        "date": ("_dt.date", _DT_IMP),
        "time without time zone": ("_dt.time", _DT_IMP),
        "timestamp with time zone": ("_dt.datetime", _DT_IMP),
        "timestamp without time zone": ("pg.Timestamp", ()),
        "interval": ("_dt.timedelta", _DT_IMP),
        "numeric": ("_decimal.Decimal", ("import decimal as _decimal",)),
        "json": ("pg.Json[pg.JsonValue]", ()),
        "jsonb": ("pg.Jsonb[pg.JsonValue]", ()),
        "inet": ("pg.Inet", ()),
        "cidr": ("pg.Cidr", ()),
        "int4range": ("pg.Range[pg.Int4]", ()),
        "int8range": ("pg.Range[int]", ()),
        "daterange": ("pg.Range[_dt.date]", _DT_IMP),
        "tstzrange": ("pg.Range[_dt.datetime]", _DT_IMP),
        "tsvector": ("pg.TsVector", ()),
    }
)

SERVER_MANAGED_DEFAULT = "__server_managed__"

_SIMPLE_DEFAULTS: frozendict[str, str] = frozendict(
    {
        "now()": "pg.now()",
        "current_timestamp": "pg.now()",
        "current_date": "pg.current_date()",
        "uuidv7()": "pg.uuidv7()",
        "gen_random_uuid()": "pg.uuidv4()",
        "true": "True",
        "false": "False",
    }
)

_INT_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint"})
_FLOAT_TYPES: frozenset[str] = frozenset({"real", "double precision"})
_STR_TYPES: frozenset[str] = frozenset({"text", "character varying"})
_IS_METHOD: frozendict[tuple[bool, str], str] = frozendict(
    {
        (False, "NULL"): "is_null",
        (True, "NULL"): "is_not_null",
        (False, "TRUE"): "is_true",
        (True, "TRUE"): "is_not_true",
        (False, "FALSE"): "is_false",
        (True, "FALSE"): "is_not_false",
    }
)
_OP_PY: frozendict[str, str] = frozendict(
    {">=": ">=", "<=": "<=", "<>": "!=", "!=": "!=", "=": "==", ">": ">", "<": "<"}
)
ORDER_METHOD_SUFFIX: frozendict[str, str] = frozendict(
    {
        "DESC": ".desc()",
        "DESC NULLS LAST": ".desc(nulls_last=True)",
        "ASC NULLS FIRST": ".asc(nulls_first=True)",
    }
)


def _enum_member_name(raw_code: str, used: set[str]) -> str:
    cleaned = _NON_IDENT_RE.sub("_", raw_code.strip()).strip("_").upper()
    if not cleaned or cleaned[0].isdigit() or keyword.iskeyword(cleaned.lower()):
        cleaned = f"V_{cleaned}" if cleaned else "V_EMPTY"
    cand, n = cleaned, 2
    while cand in used:
        cand = f"{cleaned}_{n}"
        n += 1
    used.add(cand)
    return cand


def _map_custom_or_parametric(
    norm: str, pg_type: str, imports: set[str], warnings: list[str], col_label: str
) -> str:
    imports.add("from typing import Annotated")
    if m := _VARCHAR_RE.match(norm):
        return f"Annotated[str, pg.MaxLen({m.group(1)})]"
    if m := _CHAR_RE.match(norm):
        return f"Annotated[str, pg.CustomType(pg_type='character({m.group(1)})')]"
    if m := _NUMERIC_RE.match(norm):
        imports.add("import decimal as _decimal")
        scale = m.group(2)
        args = f"{m.group(1)}, {scale}" if scale and scale != "0" else m.group(1)
        return f"Annotated[_decimal.Decimal, pg.Numeric({args})]"
    warnings.append(
        f"Column {col_label} uses custom/unmapped PostgreSQL type {pg_type!r}; "
        "emitted Annotated[str, pg.CustomType(...)]."
    )
    return f"Annotated[str, pg.CustomType(pg_type={norm!r})]"


def map_pg_type(pg_type: str, imports: set[str], warnings: list[str], col_label: str) -> str:
    norm = normalize_pg_type(pg_type)
    if norm.endswith("[]"):
        return f"list[{map_pg_type(norm[:-2], imports, warnings, col_label)}]"
    lookup = (
        f"{m.group(1)}{m.group(2)}"
        if (m := _TEMPORAL_PREC_RE.match(norm)) and f"{m.group(1)}{m.group(2)}" in _SCALAR_TYPE_MAP
        else norm
    )
    if lookup in _SCALAR_TYPE_MAP:
        py_ty, req_imports = _SCALAR_TYPE_MAP[lookup]
        imports.update(req_imports)
        return py_ty
    if _INTERVAL_RE.match(norm):
        imports.add("import datetime as _dt")
        return "_dt.timedelta"
    return _map_custom_or_parametric(norm, pg_type, imports, warnings, col_label)


def map_col_type_and_mods(
    pg_type: str,
    imports: set[str],
    warnings: list[str],
    col_label: str,
    *,
    allow_inline_mods: bool = True,
) -> tuple[str, tuple[str, ...]]:
    """Map a PG column type, extracting `max_len`/`precision`/`scale` kwargs when inlinable."""
    if allow_inline_mods:
        norm = normalize_pg_type(pg_type)
        if m := _VARCHAR_RE.match(norm):
            return "str", (f"max_len={m.group(1)}",)
        if m := _NUMERIC_RE.match(norm):
            imports.add("import decimal as _decimal")
            scale = m.group(2)
            mods = (
                (f"precision={m.group(1)}", f"scale={scale}")
                if scale and scale != "0"
                else (f"precision={m.group(1)}",)
            )
            return "_decimal.Decimal", mods
    return map_pg_type(pg_type, imports, warnings, col_label), ()


def _render_str_literal_default(unescaped: str, norm_ty: str, imports: set[str]) -> str:
    if norm_ty in _INT_TYPES and _SIGNED_INT_RE.match(unescaped):
        return str(int(unescaped))
    if norm_ty.startswith("numeric") and _SIGNED_DEC_RE.match(unescaped):
        imports.add("import decimal as _decimal")
        return f"_decimal.Decimal({unescaped!r})"
    if norm_ty in _FLOAT_TYPES and _SIGNED_DEC_RE.match(unescaped):
        return repr(float(unescaped))
    if norm_ty == "bytea":
        return repr(
            bytes.fromhex(unescaped[2:])
            if unescaped.startswith("\\x")
            else unescaped.encode("utf-8")
        )
    if norm_ty in ("json", "jsonb") and unescaped in ("{}", "[]"):
        return unescaped
    return "[]" if (norm_ty.endswith("[]") and unescaped == "{}") else repr(unescaped)


def _render_literal_default(raw: str, pg_type: str, imports: set[str]) -> str:
    norm_ty = normalize_pg_type(pg_type)
    if m := _INT_LIT_RE.match(raw):
        return str(int(m.group(1)))
    if m := _FLOAT_LIT_RE.match(raw):
        if norm_ty.startswith("numeric"):
            imports.add("import decimal as _decimal")
            return f"_decimal.Decimal({m.group(1)!r})"
        return repr(float(m.group(1)))
    if m := _STR_LIT_RE.match(raw):
        return _render_str_literal_default(m.group(1).replace("''", "'"), norm_ty, imports)
    imports.add("import pgdorm.migrate as pgm")
    return f"pgm.legacy_default({raw!r})"


def render_default_arg(
    col: ColumnSnapshot,
    *,
    migrate_serial_to_identity: bool,
    migrate_uuid_to_uuidv7: bool = False,
    is_type_table: bool = False,
    imports: set[str],
) -> str | None:
    _ = is_type_table
    if col.identity:
        return "pg.identity()"
    if col.default_sql is None:
        return None
    raw = col.default_sql.strip()
    low = raw.lower()
    if migrate_serial_to_identity and col.primary_key and low.startswith("nextval("):
        return "pg.identity()"
    if migrate_uuid_to_uuidv7 and col.primary_key and is_legacy_uuid_default(raw):
        return "pg.uuidv7()"
    if simple := _SIMPLE_DEFAULTS.get(low):
        return simple
    return (
        SERVER_MANAGED_DEFAULT
        if col.primary_key
        else _render_literal_default(raw, col.pg_type, imports)
    )


def render_type_table_block(
    cls_name: str,
    rows: Sequence[tuple[str, str]],
    warnings: list[str],
    src_name: str,
    *,
    schema: str = "public",
) -> str:
    """Render a unified `class <Name>Type(pg.TypeTable, schema=...[, codes=...]):` IntEnum block."""
    if not rows:
        warnings.append(
            f"TypeTable {cls_name!r} (from {src_name!r}) has no seeded rows; "
            "emitted placeholder enum member UNKNOWN."
        )
        return f"class {cls_name}(pg.TypeTable, schema={schema!r}):\n    UNKNOWN = 0"
    member_lines: list[str] = []
    custom_codes: list[tuple[str, str]] = []
    used: set[str] = set()
    for pk_val, code_val in rows:
        member = _enum_member_name(code_val, used)
        member_lines.append(f"    {member} = {int(pk_val)}")
        if code_val != member.lower():
            custom_codes.append((member, code_val))
    codes_kw = (
        f", codes={{{', '.join(f'{m!r}: {c!r}' for m, c in custom_codes)}}}" if custom_codes else ""
    )
    return "\n".join(
        [f"class {cls_name}(pg.TypeTable, schema={schema!r}{codes_kw}):", *member_lines]
    )


def _format_table_mapping(m: TableMapping) -> str:
    parts = [f"target={m.target!r}"]
    if m.columns:
        parts.append(
            f"columns={{{', '.join(f'{k!r}: {v!r}' for k, v in sorted(m.columns.items()))}}}"
        )
    if m.as_type_table:
        parts.append("as_type_table=True")
    if m.pk_strategy is not PkStrategy.KEEP:
        parts.append(f"pk_strategy=pgm.enums.PkStrategy.{m.pk_strategy.name}")
    if m.migrate_serial_to_identity:
        parts.append("migrate_serial_to_identity=True")
    if m.migrate_uuid_to_uuidv7:
        parts.append("migrate_uuid_to_uuidv7=True")
    if m.surrogate_pk is not SurrogatePkType.BIGINT:
        parts.append(f"surrogate_pk=pgm.enums.SurrogatePkType.{m.surrogate_pk.name}")
    return f"pgm.TableMapping({', '.join(parts)})"


def render_adoption_map(adoption: AdoptionMap) -> str:
    lines = ["ADOPTION_MAP = pgm.AdoptionMap("]
    if adoption.tables:
        lines.extend(
            [
                "    tables={",
                *(
                    f"        {src!r}: {_format_table_mapping(adoption.tables[src])},"
                    for src in sorted(adoption.tables)
                ),
                "    },",
            ]
        )
    if adoption.ignore_tables:
        ign = ", ".join(repr(t) for t in sorted(adoption.ignore_tables))
        lines.append(f"    ignore_tables=frozenset({{{ign}}}),")
    if adoption.enum_types:
        lines.extend(
            [
                "    enum_types={",
                *(
                    f"        {ename!r}: {tuple(labels)!r},"
                    for ename, labels in sorted(adoption.enum_types.items())
                ),
                "    },",
            ]
        )
    lines.append(")")
    return "\n".join(lines)


def _is_outer_wrapped(s: str) -> bool:
    depth, in_str = 0, False
    for i, ch in enumerate(s):
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            depth += (ch == "(") - (ch == ")")
            if depth == 0 and i < len(s) - 1:
                return False
    return depth == 0


def _strip_parens(s: str) -> str:
    s = " ".join(s.strip().split())
    while s.startswith("(") and s.endswith(")") and _is_outer_wrapped(s):
        s = s[1:-1].strip()
    return s


def _split_top_level(s: str, kw: str) -> list[str] | None:
    parts: list[str] = []
    depth, in_str, start = 0, False, 0
    upper, kw_len = s.upper(), len(kw)
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            depth += (ch == "(") - (ch == ")")
            if depth == 0 and upper[i : i + kw_len] == kw:
                parts.append(s[start:i].strip())
                i += kw_len
                start = i
                continue
        i += 1
    return [*parts, s[start:].strip()] if parts else None


def _col_name(atom: str, col_types: Mapping[str, str]) -> str | None:
    m = _QUOTED_IDENT_RE.match(_strip_parens(atom))
    return m.group(1) if m and m.group(1) in col_types else None


def _render_rhs_literal(raw: str, lhs_ty: str, imports: set[str]) -> str | None:
    s = _strip_parens(raw)
    if lhs_ty in _INT_TYPES and (m := _INT_LIT_RE.match(s)):
        return str(int(m.group(1)))
    if (lhs_ty == "numeric" or lhs_ty.startswith("numeric(")) and (m := _DEC_LIT_RE.match(s)):
        imports.add("import decimal as _decimal")
        return f"_decimal.Decimal({m.group(1)!r})"
    if lhs_ty == "boolean" and s.lower() in ("true", "false"):
        return "True" if s.lower() == "true" else "False"
    if (lhs_ty in _STR_TYPES or lhs_ty.startswith("character varying(")) and (
        m := _STR_LIT_RE.match(s)
    ):
        return repr(m.group(1).replace("''", "'"))
    return None


def _translate_any_array(s: str, col_types: Mapping[str, str], imports: set[str]) -> str | None:
    m = _ANY_ARRAY_RE.match(s)
    if not m or m.group(1) not in col_types:
        return None
    cname, lhs_ty = m.group(1), col_types[m.group(1)]
    items = [_render_rhs_literal(raw, lhs_ty, imports) for raw in m.group(2).split(",")]
    return (
        f"cls.{cname}.in_any([{', '.join(i for i in items if i is not None)}])"
        if all(items)
        else None
    )


def _translate_cmp(s: str, col_types: Mapping[str, str], imports: set[str]) -> str | None:
    m = _CMP_RE.match(s)
    if not m or (lhs := _col_name(m.group(1), col_types)) is None:
        return None
    py_op = _OP_PY[m.group(2)]
    if (rhs_col := _col_name(m.group(3), col_types)) is not None:
        return f"cls.{lhs} {py_op} cls.{rhs_col}" if col_types[lhs] == col_types[rhs_col] else None
    rhs_lit = _render_rhs_literal(m.group(3), col_types[lhs], imports)
    return f"cls.{lhs} {py_op} {rhs_lit}" if rhs_lit is not None else None


def translate_pg_predicate(
    expr_sql: str, col_types: Mapping[str, str], imports: set[str]
) -> str | None:
    """Translate simple PG boolean SQL into typed `cls.<col>` Python, or `None` for legacy."""
    s = _strip_parens(expr_sql)
    # Split lowest-precedence OR before AND so `a OR b AND c` parses as `a | (b & c)`.
    for kw, py_comb in ((" OR ", " | "), (" AND ", " & ")):
        if (parts := _split_top_level(s, kw)) is not None:
            rendered = [translate_pg_predicate(p, col_types, imports) for p in parts]
            return (
                py_comb.join(f"({r})" for r in rendered if r is not None) if all(rendered) else None
            )
    if m := _IS_SUFFIX_RE.match(s):
        cname = m.group(1)
        if cname in col_types:
            return f"cls.{cname}.{_IS_METHOD[(m.group(2) is not None, m.group(3).upper())]}()"
        return None
    return _translate_any_array(s, col_types, imports) or _translate_cmp(s, col_types, imports)


def translate_pg_generated(
    expr_sql: str, target_pg_type: str, col_types: Mapping[str, str]
) -> str | None:
    """Translate simple PG generated-column SQL into typed `cls.<col>` Python, or `None`."""
    if m := _ARITH_RE.match(_strip_parens(expr_sql)):
        c1, op, c2 = m.group(1), m.group(2), m.group(3)
        if c1 in col_types and c2 in col_types and col_types[c1] == col_types[c2] == target_pg_type:
            return f"cls.{c1} {op} cls.{c2}"
    return None


def render_index_col(col: str, order: str) -> str:
    return f"cls.{col}{ORDER_METHOD_SUFFIX.get(order, '')}"


def render_table_generated(tbl: TableSnapshot, legacy_flag: list[bool]) -> list[str]:
    col_types = {c.name: normalize_pg_type(c.pg_type) for c in tbl.columns}
    items: list[str] = []
    for c in tbl.columns:
        if c.generated_expr is None:
            continue
        if (
            expr_py := translate_pg_generated(c.generated_expr, col_types[c.name], col_types)
        ) is not None:
            items.append(f"pg.Generated(cls.{c.name}, {expr_py})")
        else:
            legacy_flag.append(True)
            items.append(f"pgm.legacy_generated(cls.{c.name}, {c.generated_expr!r})")
    return items
