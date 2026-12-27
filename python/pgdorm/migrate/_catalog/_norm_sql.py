"""SQL expression scanning, normalization, and EXCLUDE definition parsing."""

import re

from pgdorm.migrate._catalog._norm_types import PG_KEYWORDS

_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_EXCLUDE_RE = re.compile(
    r"^EXCLUDE\s+USING\s+(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))\s*\((.*)\)\s*"
    r"(?:WHERE\s*\((.*)\)\s*)?$",
    re.IGNORECASE | re.DOTALL,
)
_OP_WRAP_RE = re.compile(r"^OPERATOR\s*\((?:[^.)]+\.)?([^)]+)\)$", re.IGNORECASE)
_LITERAL_CAST_RE = re.compile(
    r"('(?:''|[^'])*')\s*::\s*(?:text|jsonb|json|character varying|varchar)\b(?!\s*\[)",
    re.IGNORECASE,
)
_PAREN_NUM_CAST_RE = re.compile(r"\(([a-z_][a-z0-9_]*)\)\s*::\s*numeric\b", re.IGNORECASE)
_TRAILING_CAST_RE = re.compile(
    r"^(.+?)\s*::\s*(?:text|jsonb|json|character varying|varchar)$",
    re.IGNORECASE,
)
_CONST_EXPR_MAP: dict[str, str] = {
    "CURRENT_TIMESTAMP": "now()",
    "TRUE": "true",
    "FALSE": "false",
}


def consume_quoted(src: str, start: int, quote: str, *, escape_backslash: bool) -> int:
    """Advance past a SQL single- or double-quoted literal starting at `start`."""
    i = start + 1
    n = len(src)
    while i < n:
        ch = src[i]
        if escape_backslash and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and src[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def next_quoted_end(src: str, pos: int) -> int | None:
    """If `src[pos]` starts a SQL quoted literal/ident, return its end index, else None."""
    ch = src[pos]
    if ch in ("E", "e") and pos + 1 < len(src) and src[pos + 1] == "'":
        return consume_quoted(src, pos + 1, "'", escape_backslash=True)
    if ch == "'":
        return consume_quoted(src, pos, "'", escape_backslash=False)
    if ch == '"':
        return consume_quoted(src, pos, '"', escape_backslash=False)
    return None


def _outer_parens_wrap_all(s: str) -> bool:
    depth = 0
    i = 0
    n = len(s)
    while i < n:
        q_end = next_quoted_end(s, i)
        if q_end is not None:
            i = q_end
            continue
        ch = s[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i < n - 1:
                return False
        i += 1
    return depth == 0


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")") and _outer_parens_wrap_all(s):
        s = s[1:-1].strip()
    return s


def _clean_double_quoted_ident(raw_ident: str) -> str:
    inner = raw_ident[1:-1].replace('""', '"')
    if _SIMPLE_IDENT_RE.match(inner) and inner not in PG_KEYWORDS:
        return inner
    return raw_ident


def _tokenize_and_clean(expr: str) -> str:
    expr = expr.strip()
    out: list[str] = []
    i = 0
    n = len(expr)
    pending_space = False
    while i < n:
        ch = expr[i]
        if ch.isspace():
            pending_space = True
            i += 1
            continue
        if pending_space:
            out.append(" ")
            pending_space = False
        q_end = next_quoted_end(expr, i)
        if q_end is not None:
            token = expr[i:q_end]
            out.append(_clean_double_quoted_ident(token) if ch == '"' else token)
            i = q_end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_redundant_literal_casts(expr: str) -> str:
    if "(" not in expr:
        return _LITERAL_CAST_RE.sub(r"\1", expr)
    m = _TRAILING_CAST_RE.match(expr)
    if m is not None:
        inner = _strip_outer_parens(m.group(1))
        if inner.startswith("'") and inner.endswith("'"):
            return inner
    return expr


def normalize_sql_expr(expr: str) -> str:
    """Normalize a PostgreSQL expression string for stable comparison."""
    cleaned = _strip_outer_parens(_tokenize_and_clean(expr.strip()))
    cleaned = _strip_outer_parens(_strip_redundant_literal_casts(cleaned))
    cleaned = _PAREN_NUM_CAST_RE.sub(r"(\1)", cleaned)
    return _CONST_EXPR_MAP.get(cleaned.upper(), cleaned)


def canonicalize_sql_expr_for_hash(expr: str | None) -> str | None:
    """Normalize and case-fold unquoted SQL for canonical snapshot hashing."""
    if expr is None:
        return None
    norm = normalize_sql_expr(expr)
    out: list[str] = []
    i = 0
    n = len(norm)
    while i < n:
        q_end = next_quoted_end(norm, i)
        if q_end is not None:
            out.append(norm[i:q_end])
            i = q_end
            continue
        out.append(norm[i].lower())
        i += 1
    return "".join(out)


def split_top_level_commas(text: str) -> list[str]:
    """Split `text` on commas outside parentheses and SQL quoted literals."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        q_end = next_quoted_end(text, i)
        if q_end is not None:
            i = q_end
            continue
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _unquote_ident(token: str) -> str:
    s = token.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _find_matching_paren(src: str, open_idx: int) -> int:
    depth = 0
    i = open_idx
    n = len(src)
    while i < n:
        q_end = next_quoted_end(src, i)
        if q_end is not None:
            i = q_end
            continue
        ch = src[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_exclude_element(item: str) -> tuple[str, str]:
    parts = re.split(r"\s+WITH\s+", item, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        raise ValueError(f"Invalid EXCLUDE element: {item!r}")
    col_name = _unquote_ident(parts[0])
    op = parts[1].strip()
    op_m = _OP_WRAP_RE.match(op)
    if op_m is not None:
        op = op_m.group(1).strip()
    return col_name, op


def parse_exclude_condef(condef: str) -> tuple[str, tuple[tuple[str, str], ...], str | None]:
    """Parse PostgreSQL `pg_get_constraintdef` output for an `EXCLUDE` constraint."""
    s = condef.strip()
    m = re.match(
        r"^EXCLUDE\s+(?:USING\s+(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))\s*)?\(",
        s,
        re.IGNORECASE,
    )
    if m is None:
        raise ValueError(f"Unable to parse EXCLUDE constraint definition: {condef!r}")
    using = (m.group(1) or m.group(2) or "gist").lower()
    open_idx = m.end() - 1
    end_idx = _find_matching_paren(s, open_idx)
    if end_idx == -1:
        raise ValueError(f"Unable to parse EXCLUDE constraint definition: {condef!r}")
    body = s[open_idx + 1 : end_idx]
    rest = s[end_idx + 1 :].strip()
    where_sql: str | None = None
    m_w = re.match(r"^WHERE\s*\((.+)\)\s*$", rest, re.IGNORECASE | re.DOTALL)
    if m_w is not None:
        where_sql = normalize_sql_expr(m_w.group(1))
    elements = tuple(_parse_exclude_element(item) for item in split_top_level_commas(body))
    return using, elements, where_sql
