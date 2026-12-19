"""Lexical stripper replacing Rust comments and literals with spaces."""

__all__ = ["strip_rust_comments_and_strings"]


def _skip_raw_string(text: str, pos: int, out: list[str]) -> int:
    n = len(text)
    hashes = 0
    while pos < n and text[pos] == "#":
        hashes += 1
        out.append(" ")
        pos += 1
    out.append(" ")
    pos += 1
    closing = '"' + ("#" * hashes)
    end = text.find(closing, pos)
    stop = n if end == -1 else end + len(closing)
    out.extend("\n" if ch == "\n" else " " for ch in text[pos:stop])
    return stop


def _skip_quoted(text: str, pos: int, quote: str, out: list[str]) -> int:
    n = len(text)
    out.append(" ")
    pos += 1
    while pos < n:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n:
            out.append(" ")
            out.append("\n" if text[pos + 1] == "\n" else " ")
            pos += 2
            continue
        out.append("\n" if ch == "\n" else " ")
        pos += 1
        if ch == quote:
            break
    return pos


def _skip_block_comment(text: str, pos: int, out: list[str]) -> int:
    n = len(text)
    out.extend((" ", " "))
    pos += 2
    depth = 1
    while pos < n and depth > 0:
        if text.startswith("/*", pos):
            out.extend((" ", " "))
            depth += 1
            pos += 2
        elif text.startswith("*/", pos):
            out.extend((" ", " "))
            depth -= 1
            pos += 2
        else:
            out.append("\n" if text[pos] == "\n" else " ")
            pos += 1
    return pos


def _skip_line_comment(text: str, pos: int, out: list[str]) -> int:
    n = len(text)
    while pos < n and text[pos] != "\n":
        out.append(" ")
        pos += 1
    return pos


def _is_char_literal(text: str, pos: int) -> bool:
    n = len(text)
    if pos + 2 < n and text[pos + 1] != "\\" and text[pos + 2] == "'":
        return True
    return pos + 3 < n and text[pos + 1] == "\\" and text[pos + 3] == "'"


def _is_raw_string_start(text: str, pos: int) -> int:
    if pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] == "_"):
        return 0
    if text.startswith('r"', pos) or (text.startswith("r#", pos) and _has_raw_quote(text, pos + 1)):
        return pos + 1
    if text.startswith('br"', pos) or (
        text.startswith("br#", pos) and _has_raw_quote(text, pos + 2)
    ):
        return pos + 2
    if text.startswith(('b"', "b'"), pos):
        return -1
    return 0


def _has_raw_quote(text: str, pos: int) -> bool:
    n = len(text)
    while pos < n and text[pos] == "#":
        pos += 1
    return pos < n and text[pos] == '"'


def strip_rust_comments_and_strings(text: str) -> str:
    """Replace comments and string/char literals with spaces while preserving line breaks."""
    n, pos, out = len(text), 0, []
    while pos < n:
        ch = text[pos]
        if text.startswith("//", pos):
            pos = _skip_line_comment(text, pos, out)
        elif text.startswith("/*", pos):
            pos = _skip_block_comment(text, pos, out)
        elif ch == '"':
            pos = _skip_quoted(text, pos, '"', out)
        elif ch == "'" and _is_char_literal(text, pos):
            pos = _skip_quoted(text, pos, "'", out)
        elif (raw_off := _is_raw_string_start(text, pos)) > 0:
            out.extend(" " for _ in range(raw_off - pos))
            pos = _skip_raw_string(text, raw_off, out)
        elif raw_off == -1:
            out.append(" ")
            pos = _skip_quoted(text, pos + 1, text[pos + 1], out)
        else:
            out.append(ch)
            pos += 1
    return "".join(out)
