"""Pure-Python Rust lexer that strips comments and string/char literals preserving lines."""


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _blank_slice(text: str, start: int, end: int, out: list[str]) -> None:
    for idx in range(start, end):
        out.append("\n" if text[idx] == "\n" else " ")


def _scan_line_comment(src: str, pos: int, out: list[str]) -> int:
    end = src.find("\n", pos)
    if end == -1:
        _blank_slice(src, pos, len(src), out)
        return len(src)
    _blank_slice(src, pos, end, out)
    out.append("\n")
    return end + 1


def _scan_block_comment(src: str, pos: int, out: list[str]) -> int:
    n = len(src)
    depth = 1
    out.append("  ")
    i = pos + 2
    while i < n and depth > 0:
        pair = src[i : i + 2]
        if pair == "/*":
            depth += 1
            out.append("  ")
            i += 2
        elif pair == "*/":
            depth -= 1
            out.append("  ")
            i += 2
        else:
            out.append("\n" if src[i] == "\n" else " ")
            i += 1
    return i


def _try_raw_string(src: str, pos: int, out: list[str]) -> int | None:
    n = len(src)
    if pos > 0 and _is_ident_char(src[pos - 1]):
        return None
    j = pos
    if src[j] in ("b", "c") and j + 1 < n and src[j + 1] == "r":
        j += 2
    elif src[j] == "r":
        j += 1
    else:
        return None
    hashes = 0
    while j < n and src[j] == "#":
        hashes += 1
        j += 1
    if j >= n or src[j] != '"':
        return None
    _blank_slice(src, pos, j + 1, out)
    i = j + 1
    closing = '"' + ("#" * hashes)
    close_len = len(closing)
    while i < n:
        if src.startswith(closing, i):
            out.append(" " * close_len)
            return i + close_len
        out.append("\n" if src[i] == "\n" else " ")
        i += 1
    return n


def _scan_quoted_string(src: str, pos: int, out: list[str]) -> int:
    n = len(src)
    out.append(" ")
    i = pos + 1
    while i < n:
        ch = src[i]
        if ch == "\\":
            out.append(" ")
            i += 1
            if i < n:
                out.append("\n" if src[i] == "\n" else " ")
                i += 1
        elif ch == '"':
            out.append(" ")
            return i + 1
        else:
            out.append("\n" if ch == "\n" else " ")
            i += 1
    return n


def _try_char_literal(src: str, pos: int, out: list[str]) -> int | None:
    n = len(src)
    i = pos + 1
    if i >= n:
        return None
    if src[i] == "\\":
        i += 2
        while i < n and src[i] not in ("'", "\n"):
            i += 1
        if i < n and src[i] == "'":
            _blank_slice(src, pos, i + 1, out)
            return i + 1
        return None
    if i + 1 < n and src[i] != "\n" and src[i + 1] == "'":
        _blank_slice(src, pos, i + 2, out)
        return i + 2
    return None


def _try_prefixed_literal(src: str, pos: int, out: list[str]) -> int | None:
    raw_next = _try_raw_string(src, pos, out)
    if raw_next is not None:
        return raw_next
    if pos > 0 and _is_ident_char(src[pos - 1]):
        return None
    ch = src[pos]
    nxt = src[pos + 1] if pos + 1 < len(src) else ""
    if ch in ("b", "c") and nxt == '"':
        out.append(" ")
        return _scan_quoted_string(src, pos + 1, out)
    if ch == "b" and nxt == "'":
        char_next = _try_char_literal(src, pos + 1, out)
        if char_next is not None:
            out.append(" ")
            return char_next
    return None


def _step_lexer(source: str, pos: int, out: list[str]) -> int:
    ch = source[pos]
    nxt = source[pos + 1] if pos + 1 < len(source) else ""
    if ch == "/" and nxt == "/":
        return _scan_line_comment(source, pos, out)
    if ch == "/" and nxt == "*":
        return _scan_block_comment(source, pos, out)
    if ch in ("r", "b", "c"):
        hit = _try_prefixed_literal(source, pos, out)
        if hit is not None:
            return hit
    if ch == '"':
        return _scan_quoted_string(source, pos, out)
    if ch == "'":
        hit = _try_char_literal(source, pos, out)
        if hit is not None:
            return hit
    out.append(ch)
    return pos + 1


def strip_rust_comments_and_strings(source: str) -> str:
    n = len(source)
    out: list[str] = []
    i = 0
    while i < n:
        i = _step_lexer(source, i, out)
    return "".join(out)
