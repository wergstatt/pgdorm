import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass

_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DOLLAR_TAG_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


@dataclass(frozen=True, kw_only=True, slots=True)
class _Token:
    kind: str  # "ident", "qident", "dot", "cast", "lparen", "ws", "other"
    raw: str
    value: str = ""


def _scan_single_quoted(sql: str, pos: int, *, escape: bool) -> int:
    n = len(sql)
    i = pos + 1
    while i < n:
        ch = sql[i]
        if escape and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            if i + 1 < n and sql[i + 1] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _scan_double_quoted(sql: str, pos: int) -> int:
    n = len(sql)
    i = pos + 1
    while i < n:
        if sql[i] == '"':
            if i + 1 < n and sql[i + 1] == '"':
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _scan_block_comment(sql: str, pos: int) -> int:
    n = len(sql)
    i = pos + 2
    depth = 1
    while i < n and depth > 0:
        if sql[i : i + 2] == "/*":
            depth += 1
            i += 2
        elif sql[i : i + 2] == "*/":
            depth -= 1
            i += 2
        else:
            i += 1
    return i


def _scan_dollar_quoted(sql: str, pos: int) -> int | None:
    m = _DOLLAR_TAG_RE.match(sql, pos)
    if m is None:
        return None
    tag = m.group(0)
    end = sql.find(tag, m.end())
    return len(sql) if end == -1 else end + len(tag)


def _scan_ident(sql: str, pos: int) -> int:
    n = len(sql)
    i = pos + 1
    while i < n and (sql[i].isalnum() or sql[i] in ("_", "$")):
        i += 1
    return i


def _try_ws_or_comment(sql: str, pos: int) -> tuple[_Token, int] | None:
    n = len(sql)
    ch = sql[pos]
    if ch.isspace():
        i = pos + 1
        while i < n and sql[i].isspace():
            i += 1
        return _Token(kind="ws", raw=sql[pos:i]), i
    if sql[pos : pos + 2] == "--":
        end = sql.find("\n", pos + 2)
        nxt = n if end == -1 else end + 1
        return _Token(kind="ws", raw=sql[pos:nxt]), nxt
    if sql[pos : pos + 2] == "/*":
        nxt = _scan_block_comment(sql, pos)
        return _Token(kind="ws", raw=sql[pos:nxt]), nxt
    return None


def _try_literal(sql: str, pos: int) -> tuple[_Token, int] | None:
    ch = sql[pos]
    if ch in ("E", "e") and pos + 1 < len(sql) and sql[pos + 1] == "'":
        nxt = _scan_single_quoted(sql, pos + 1, escape=True)
        return _Token(kind="other", raw=sql[pos:nxt]), nxt
    if ch == "'":
        nxt = _scan_single_quoted(sql, pos, escape=False)
        return _Token(kind="other", raw=sql[pos:nxt]), nxt
    if ch == "$" and (dq_end := _scan_dollar_quoted(sql, pos)) is not None:
        return _Token(kind="other", raw=sql[pos:dq_end]), dq_end
    return None


def _next_token(sql: str, pos: int) -> tuple[_Token, int]:
    if (res := _try_ws_or_comment(sql, pos)) is not None:
        return res
    if (res := _try_literal(sql, pos)) is not None:
        return res
    ch = sql[pos]
    if ch == '"':
        nxt = _scan_double_quoted(sql, pos)
        raw = sql[pos:nxt]
        return _Token(kind="qident", raw=raw, value=raw[1:-1].replace('""', '"')), nxt
    if sql[pos : pos + 2] == "::":
        return _Token(kind="cast", raw="::"), pos + 2
    if ch == ".":
        return _Token(kind="dot", raw="."), pos + 1
    if ch == "(":
        return _Token(kind="lparen", raw="("), pos + 1
    if ch.isalpha() or ch == "_":
        nxt = _scan_ident(sql, pos)
        raw = sql[pos:nxt]
        return _Token(kind="ident", raw=raw, value=raw.lower()), nxt
    return _Token(kind="other", raw=ch), pos + 1


def _tokenize_sql(sql: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    n = len(sql)
    while pos < n:
        tok, pos = _next_token(sql, pos)
        tokens.append(tok)
    return tokens


def _format_ident(name: str) -> str:
    if _SIMPLE_IDENT_RE.match(name):
        return name
    return '"' + name.replace('"', '""') + '"'


def _next_sig_idx(tokens: list[_Token], start: int) -> int | None:
    for idx in range(start, len(tokens)):
        if tokens[idx].kind != "ws":
            return idx
    return None


def _is_ident(tok: _Token) -> bool:
    return tok.kind in ("ident", "qident")


def _rewrite_qualified(
    tokens: list[_Token],
    out: list[str],
    idx: int,
    dot_idx: int,
    *,
    col_renames: Mapping[str, str],
    allowed_tables: set[str],
    table_rename: tuple[str, str] | None,
) -> int:
    col_idx = _next_sig_idx(tokens, dot_idx + 1)
    if col_idx is None or not _is_ident(tokens[col_idx]):
        return dot_idx
    if tokens[idx].value not in allowed_tables:
        return col_idx
    if table_rename is not None and tokens[idx].value == table_rename[0].lower():
        out[idx] = _format_ident(table_rename[1])
    after_col = _next_sig_idx(tokens, col_idx + 1)
    is_call = after_col is not None and tokens[after_col].kind == "lparen"
    if not is_call and tokens[col_idx].value in col_renames:
        out[col_idx] = _format_ident(col_renames[tokens[col_idx].value])
    return col_idx


def _rewrite_ident_token(
    tokens: list[_Token],
    out: list[str],
    idx: int,
    prev_sig: int | None,
    *,
    col_renames: Mapping[str, str],
    allowed_tables: set[str],
    table_rename: tuple[str, str] | None,
) -> int:
    prev_kind = tokens[prev_sig].kind if prev_sig is not None else None
    if prev_kind == "cast":
        return -1
    nxt_idx = _next_sig_idx(tokens, idx + 1)
    nxt_kind = tokens[nxt_idx].kind if nxt_idx is not None else None
    if nxt_kind == "dot" and nxt_idx is not None:
        return _rewrite_qualified(
            tokens,
            out,
            idx,
            nxt_idx,
            col_renames=col_renames,
            allowed_tables=allowed_tables,
            table_rename=table_rename,
        )
    if prev_kind != "dot" and nxt_kind != "lparen" and tokens[idx].value in col_renames:
        out[idx] = _format_ident(col_renames[tokens[idx].value])
    return -1


def rewrite_table_column_refs(
    expr: str,
    col_renames: Mapping[str, str],
    *,
    table_names: Collection[str] = (),
    table_rename: tuple[str, str] | None = None,
) -> str:
    """Rewrite column (and optional table) identifiers in a PostgreSQL SQL expression."""
    tokens = _tokenize_sql(expr)
    out = [t.raw for t in tokens]
    allowed_tables = {t.lower() for t in table_names}
    if table_rename is not None:
        allowed_tables.add(table_rename[0].lower())
    prev_sig: int | None = None
    skip_until = -1

    for idx, tok in enumerate(tokens):
        if tok.kind == "ws":
            continue
        if idx > skip_until and _is_ident(tok):
            skip_until = _rewrite_ident_token(
                tokens,
                out,
                idx,
                prev_sig,
                col_renames=col_renames,
                allowed_tables=allowed_tables,
                table_rename=table_rename,
            )
        prev_sig = idx

    return "".join(out)
