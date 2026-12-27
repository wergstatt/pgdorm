"""Rust `use`-tree parsing, block-end scanning, and PyO3 attribute parsing."""

import re

USE_RE = re.compile(r"^(pub(?:\([^)]*\))?\s+)?use\s+")
_PYO3_NAME_RE = re.compile(r'name\s*=\s*"([^"]+)"')


def rs_qname(prefix: str, *names: str) -> str:
    return "::".join([prefix, *names] if prefix else list(names))


def is_pub(line: str) -> bool:
    return line.startswith(("pub ", "pub("))


def find_block_end(lines: list[str], start_idx: int) -> int:
    depth = 0
    seen_brace = False
    for idx in range(start_idx, len(lines)):
        for ch in lines[idx]:
            if ch == "{":
                depth += 1
                seen_brace = True
            elif ch == "}":
                depth -= 1
                if seen_brace and depth <= 0:
                    return idx
        if not seen_brace and ";" in lines[idx]:
            return idx
    return len(lines) - 1


def collect_attr_block(raw_lines: list[str], start_idx: int) -> tuple[str, int]:
    depth = 0
    buf: list[str] = []
    idx = start_idx
    while idx < len(raw_lines):
        line = raw_lines[idx]
        buf.append(line.strip())
        depth += line.count("[") - line.count("]")
        if depth <= 0:
            return " ".join(buf), idx + 1
        idx += 1
    return " ".join(buf), len(raw_lines)


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(text[start:idx].strip())
            start = idx + 1
    parts.append(text[start:].strip())
    return parts


def _expand_leaf_use(prefix: str, text: str) -> list[tuple[str, str]]:
    alias = ""
    if " as " in text:
        target_part, alias_part = text.split(" as ", maxsplit=1)
        text, alias = target_part.strip(), alias_part.strip()
    if text == "self":
        if not prefix:
            return []
        return [(prefix, alias or prefix.rsplit("::", maxsplit=1)[-1])]
    full = f"{prefix}::{text}" if prefix else text
    return [(full, alias or full.rsplit("::", maxsplit=1)[-1])]


def expand_use_tree(prefix: str, expr: str) -> list[tuple[str, str]]:
    text = expr.strip()
    if not text:
        return []
    brace_idx = text.find("{")
    if brace_idx == -1:
        return _expand_leaf_use(prefix, text)
    close_idx = text.rfind("}")
    if close_idx <= brace_idx:
        return []
    head = text[:brace_idx].strip().rstrip(":")
    sub_prefix = f"{prefix}::{head}" if (prefix and head) else (head or prefix)
    out: list[tuple[str, str]] = []
    for item in _split_top_level_commas(text[brace_idx + 1 : close_idx]):
        out.extend(expand_use_tree(sub_prefix, item))
    return out


def parse_use_statement(
    stripped_lines: list[str], start_idx: int
) -> tuple[bool, list[tuple[str, str]], int]:
    buf: list[str] = []
    idx = start_idx
    while idx < len(stripped_lines):
        buf.append(stripped_lines[idx].strip())
        if ";" in stripped_lines[idx]:
            idx += 1
            break
        idx += 1
    joined = " ".join(buf)
    m = USE_RE.match(joined)
    if m is None:
        return False, [], idx
    body = joined[m.end() :].split(";", maxsplit=1)[0].strip()
    return bool(m.group(1)), expand_use_tree("", body), idx


def parse_pyo3_attrs(attrs: list[str]) -> tuple[bool, bool, bool, str]:
    is_pyclass = any("pyclass" in a for a in attrs)
    is_pymethods = any("pymethods" in a for a in attrs)
    is_pyfunction = any("pyfunction" in a for a in attrs)
    py_name = ""
    for attr in attrs:
        if any(t in attr for t in ("pyclass", "pyo3", "pyfunction")) and (
            m := _PYO3_NAME_RE.search(attr)
        ):
            py_name = m.group(1)
    return is_pyclass, is_pymethods, is_pyfunction, py_name
