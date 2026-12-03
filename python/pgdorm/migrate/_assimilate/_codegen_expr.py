"""Best-effort translator from PostgreSQL catalog SQL expressions to typed `cls.<col>` AST."""

import re
from collections.abc import Mapping

from pgdorm.migrate._catalog import TableSnapshot, normalize_pg_type

_QUOTED_IDENT_RE = re.compile(r'^"?([a-z_][a-z0-9_]*)"?$')
_IS_SUFFIX_RE = re.compile(
    r'^"?([a-z_][a-z0-9_]*)"?\s+IS\s+(NOT\s+)?(NULL|TRUE|FALSE)$',
    re.IGNORECASE,
)
_CMP_RE = re.compile(r"^(.+?)\s*(>=|<=|<>|!=|=|>|<)\s*(.+)$")
_ARITH_RE = re.compile(r'^"?([a-z_][a-z0-9_]*)"?\s*([+\-*])\s*"?([a-z_][a-z0-9_]*)"?$')
_ANY_ARRAY_RE = re.compile(
    r'^"?([a-z_][a-z0-9_]*)"?\s*=\s*ANY\s*\(\s*\(?\s*ARRAY\[(.+?)\](?:::[a-z0-9_\s\[\]]+)?\s*\)?\s*\)$',
    re.IGNORECASE,
)
_STR_LIT_RE = re.compile(r"^'((?:[^']|'')*)'(?:::[a-z0-9_\s\(\)]+)?$", re.IGNORECASE)
_INT_LIT_RE = re.compile(r"^\(?(-?\d+)\)?(?:::[a-z0-9_\s]+)?$", re.IGNORECASE)
_DEC_LIT_RE = re.compile(r"^\(?(-?\d+(?:\.\d+)?)\)?(?:::[a-z0-9_\s\(\),]+)?$", re.IGNORECASE)

_INT_TYPES = frozenset({"smallint", "integer", "bigint"})
_STR_TYPES = frozenset({"text", "character varying"})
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
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif depth == 0 and upper[i : i + kw_len] == kw:
                parts.append(s[start:i].strip())
                i += kw_len
                start = i
                continue
        i += 1
    if not parts:
        return None
    parts.append(s[start:].strip())
    return parts


def _col_name(atom: str, col_types: Mapping[str, str]) -> str | None:
    m = _QUOTED_IDENT_RE.match(_strip_parens(atom))
    return m.group(1) if m and m.group(1) in col_types else None


def _is_str_type(pg_ty: str) -> bool:
    return pg_ty in _STR_TYPES or pg_ty.startswith("character varying(")


def _is_numeric_type(pg_ty: str) -> bool:
    return pg_ty == "numeric" or pg_ty.startswith("numeric(")


def _render_rhs_literal(raw: str, lhs_ty: str, imports: set[str]) -> str | None:
    s = _strip_parens(raw)
    if lhs_ty in _INT_TYPES and (m := _INT_LIT_RE.match(s)):
        return str(int(m.group(1)))
    if _is_numeric_type(lhs_ty) and (m := _DEC_LIT_RE.match(s)):
        imports.add("from decimal import Decimal")
        return f"Decimal({m.group(1)!r})"
    if lhs_ty == "boolean" and s.lower() in ("true", "false"):
        return "True" if s.lower() == "true" else "False"
    if _is_str_type(lhs_ty) and (m := _STR_LIT_RE.match(s)):
        return repr(m.group(1).replace("''", "'"))
    return None


def _translate_any_array(s: str, col_types: Mapping[str, str], imports: set[str]) -> str | None:
    m = _ANY_ARRAY_RE.match(s)
    if not m or m.group(1) not in col_types:
        return None
    cname, raw_items = m.group(1), m.group(2)
    lhs_ty = col_types[cname]
    items: list[str] = []
    for raw in raw_items.split(","):
        lit = _render_rhs_literal(raw, lhs_ty, imports)
        if lit is None:
            return None
        items.append(lit)
    return f"cls.{cname}.in_any([{', '.join(items)}])"


def _translate_cmp(s: str, col_types: Mapping[str, str], imports: set[str]) -> str | None:
    m = _CMP_RE.match(s)
    if not m:
        return None
    lhs_raw, op, rhs_raw = m.group(1), m.group(2), m.group(3)
    lhs = _col_name(lhs_raw, col_types)
    if lhs is None:
        return None
    py_op = _OP_PY[op]
    if (rhs_col := _col_name(rhs_raw, col_types)) is not None:
        if col_types[lhs] == col_types[rhs_col]:
            return f"cls.{lhs} {py_op} cls.{rhs_col}"
        return None
    rhs_lit = _render_rhs_literal(rhs_raw, col_types[lhs], imports)
    return f"cls.{lhs} {py_op} {rhs_lit}" if rhs_lit is not None else None


def translate_pg_predicate(
    expr_sql: str, col_types: Mapping[str, str], imports: set[str]
) -> str | None:
    """Translate simple PG boolean SQL into typed `cls.<col>` Python, or `None` for legacy."""
    s = _strip_parens(expr_sql)
    for kw, py_comb in ((" AND ", " & "), (" OR ", " | ")):
        if (parts := _split_top_level(s, kw)) is not None:
            rendered = [translate_pg_predicate(p, col_types, imports) for p in parts]
            if all(r is not None for r in rendered):
                return py_comb.join(f"({r})" for r in rendered if r is not None)
            return None
    if m := _IS_SUFFIX_RE.match(s):
        cname = m.group(1)
        if cname in col_types:
            method = _IS_METHOD[(m.group(2) is not None, m.group(3).upper())]
            return f"cls.{cname}.{method}()"
        return None
    if (any_expr := _translate_any_array(s, col_types, imports)) is not None:
        return any_expr
    return _translate_cmp(s, col_types, imports)


def translate_pg_generated(
    expr_sql: str, target_pg_type: str, col_types: Mapping[str, str]
) -> str | None:
    """Translate simple PG generated-column SQL into typed `cls.<col>` Python, or `None`."""
    s = _strip_parens(expr_sql)
    if m := _ARITH_RE.match(s):
        c1, op, c2 = m.group(1), m.group(2), m.group(3)
        if c1 in col_types and c2 in col_types and col_types[c1] == col_types[c2] == target_pg_type:
            return f"cls.{c1} {op} cls.{c2}"
    return None


def render_index_col(col: str, order: str) -> str:
    if order == "DESC":
        return f"cls.{col}.desc()"
    if order == "DESC NULLS LAST":
        return f"cls.{col}.desc(nulls_last=True)"
    if order == "ASC NULLS FIRST":
        return f"cls.{col}.asc(nulls_first=True)"
    return f"cls.{col}"


def render_table_generated(tbl: TableSnapshot, legacy_flag: list[bool]) -> list[str]:
    col_types = {c.name: normalize_pg_type(c.pg_type) for c in tbl.columns}
    items: list[str] = []
    for c in tbl.columns:
        if c.generated_expr is None:
            continue
        expr_py = translate_pg_generated(c.generated_expr, col_types[c.name], col_types)
        if expr_py is not None:
            items.append(f"pg.Generated(cls.{c.name}, {expr_py})")
        else:
            legacy_flag.append(True)
            items.append(f"pgm.legacy_generated(cls.{c.name}, {c.generated_expr!r})")
    return items
