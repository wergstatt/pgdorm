"""Lexical stripper replacing Rust comments and literals with spaces."""

__all__ = [
    "collect_use_stmt",
    "expand_use_bindings",
    "strip_rust_comments_and_strings",
]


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


def _split_top_commas(text: str) -> list[str]:
    parts: list[str] = []
    depth, start = 0, 0
    for idx, ch in enumerate(text):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def _bind_use_leaf(item: str, prefix: str) -> tuple[str, str] | None:
    leaf_part, sep, alias_part = item.partition(" as ")
    leaf = leaf_part.strip()
    if leaf == "self" and prefix:
        local = alias_part.strip() if sep else prefix.rsplit("::", maxsplit=1)[-1]
        return (local, prefix)
    if leaf and leaf != "self":
        full = f"{prefix}::{leaf}" if prefix else leaf
        return (alias_part.strip() if sep else leaf, full)
    return None


def _bind_plain_use(text: str) -> list[tuple[str, str]]:
    full_part, sep, alias_part = text.partition(" as ")
    full = full_part.strip()
    local = alias_part.strip() if sep else full.rsplit("::", maxsplit=1)[-1]
    return [(local, full)] if full else []


def expand_use_bindings(expr: str) -> list[tuple[str, str]]:
    text = expr.strip()
    if "{" not in text or "}" not in text:
        return _bind_plain_use(text)
    head, rest = text.split("{", maxsplit=1)
    inner = rest.rsplit("}", maxsplit=1)[0]
    prefix = head.strip().rstrip(":")
    bindings: list[tuple[str, str]] = []
    for raw_item in _split_top_commas(inner):
        if not (item := raw_item.strip()):
            continue
        if "{" in item:
            bindings.extend(expand_use_bindings(f"{prefix}::{item}" if prefix else item))
        elif (pair := _bind_use_leaf(item, prefix)) is not None:
            bindings.append(pair)
    return bindings


def collect_use_stmt(clean_lines: list[str], start_idx: int, rest: str) -> tuple[str, int]:
    parts = [rest]
    idx = start_idx
    while ";" not in parts[-1] and idx + 1 < len(clean_lines):
        idx += 1
        parts.append(clean_lines[idx].strip())
    return " ".join(parts).split(";", maxsplit=1)[0], idx + 1
