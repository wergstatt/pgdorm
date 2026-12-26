"""Render ``<!-- dorm:test-code ... -->`` and ``<!-- dorm:foreign ... -->`` regions."""

import ast
import io
import re
import textwrap
import tokenize
from collections.abc import Callable
from pathlib import Path

from _compat import frozendict
from docsgen.examples import EXPECT_RE
from docsgen.paths import REPO_ROOT
from docsgen.regions import Region

_ALLOWED_PREFIXES = ("tests/", "examples/")
_MARKER_START_TEMPLATE = r"^[ \t]*# --- doc:{name} ---[ \t]*$"
_MARKER_END_TEMPLATE = r"^[ \t]*# --- /doc:{name} ---[ \t]*$"
_NOQA_COMMENT_RE = re.compile(r"^#\s*(?:ruff\s*:\s*)?noqa(?:\b|:|\s|$)", re.IGNORECASE)
_TRAILING_NOQA_RE = re.compile(r"\s*#\s*(?:ruff\s*:\s*)?noqa(?:\b|:|\s|$).*$", re.IGNORECASE)


def strip_noqa_comments(source: str) -> str:
    """Strip `# noqa` / `# ruff: noqa` directives while preserving real comments and strings."""
    if not source or "noqa" not in source.lower():
        return source
    lines = source.splitlines()
    drop_lines: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type != tokenize.COMMENT:
                continue
            row = tok.start[0] - 1
            col = tok.start[1]
            prefix = lines[row][:col]
            if _NOQA_COMMENT_RE.match(tok.string):
                if prefix.strip():
                    lines[row] = prefix.rstrip()
                else:
                    drop_lines.add(row)
            elif _TRAILING_NOQA_RE.search(tok.string):
                cleaned = _TRAILING_NOQA_RE.sub("", tok.string).rstrip()
                lines[row] = f"{prefix}{cleaned}".rstrip()
    except tokenize.TokenError, IndentationError:
        pass
    return "\n".join(line for idx, line in enumerate(lines) if idx not in drop_lines)


def _resolve_source(repo_rel_path: str) -> Path:
    if not repo_rel_path.startswith(_ALLOWED_PREFIXES):
        msg = f"dorm:test-code path must start with {_ALLOWED_PREFIXES}: {repo_rel_path!r}"
        raise ValueError(msg)
    path = (REPO_ROOT / repo_rel_path).resolve()
    if not path.is_relative_to(REPO_ROOT.resolve()) or not path.is_file():
        msg = f"dorm:test-code source file not found: {repo_rel_path!r}"
        raise FileNotFoundError(msg)
    return path


def _is_import_only(chunk: str) -> bool:
    try:
        tree = ast.parse(chunk)
    except SyntaxError:
        return False
    return bool(tree.body) and all(isinstance(s, (ast.Import, ast.ImportFrom)) for s in tree.body)


def _join_marked_sections(sections: list[str]) -> str:
    if len(sections) == 1:
        return sections[0]
    out = [sections[0]]
    prev_is_import = _is_import_only(sections[0])
    for chunk in sections[1:]:
        cur_is_import = _is_import_only(chunk)
        sep = "\n\n\n" if (prev_is_import and not cur_is_import) else "\n\n"
        out.append(sep)
        out.append(chunk)
        prev_is_import = cur_is_import
    return "".join(out)


def _extract_marked(source: str, target: str) -> str | None:
    escaped = re.escape(target)
    start_re = re.compile(_MARKER_START_TEMPLATE.format(name=escaped))
    end_re = re.compile(_MARKER_END_TEMPLATE.format(name=escaped))
    lines = source.splitlines()
    sections: list[str] = []
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if start_idx is None:
            if start_re.match(line):
                start_idx = idx + 1
        elif end_re.match(line):
            sections.append(textwrap.dedent("\n".join(lines[start_idx:idx])).strip("\n"))
            start_idx = None
    if start_idx is not None:
        msg = f"unclosed '# --- doc:{target} ---' marker"
        raise ValueError(msg)
    return _join_marked_sections(sections) if sections else None


def _find_ast_node(
    body: list[ast.stmt],
    parts: list[str],
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    name, *rest = parts
    for node in body:
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.name == name
        ):
            if not rest:
                return node
            if isinstance(node, ast.ClassDef):
                return _find_ast_node(node.body, rest)
    return None


def _extract_ast_symbol(source: str, target: str) -> str | None:
    tree = ast.parse(source)
    node = _find_ast_node(tree.body, target.split("."))
    if node is None or node.end_lineno is None:
        return None
    start_line = min(
        [node.lineno, *(dec.lineno for dec in node.decorator_list)],
    )
    lines = source.splitlines()[start_line - 1 : node.end_lineno]
    return textwrap.dedent("\n".join(lines)).strip("\n")


def extract_snippet(repo_rel_path: str, target: str) -> str:
    """Extract a dedented Python snippet by ``# --- doc:<target> ---`` marker or AST symbol."""
    path = _resolve_source(repo_rel_path)
    source = path.read_text(encoding="utf-8")
    snippet = _extract_marked(source, target)
    if snippet is None:
        snippet = _extract_ast_symbol(source, target)
    if snippet is None:
        msg = f"dorm:test-code target {target!r} not found in {repo_rel_path!r}"
        raise LookupError(msg)
    return strip_noqa_comments(snippet).strip("\n")


def _parse_spec(region: Region) -> tuple[str, str]:
    pos = region.positional
    if len(pos) != 1 or "#" not in pos[0]:
        msg = f"dorm:test-code expects '<path>#<target>', got: {region.arg!r}"
        raise ValueError(msg)
    repo_rel_path, target = pos[0].split("#", 1)
    if not repo_rel_path or not target:
        msg = f"dorm:test-code expects non-empty '<path>#<target>', got: {region.arg!r}"
        raise ValueError(msg)
    return repo_rel_path, target


def render_test_code(_ctx: object, region: Region) -> str:
    """Render a ``<!-- dorm:test-code <path>#<target> [title="..."] [quote=true] -->`` region."""
    repo_rel_path, target = _parse_spec(region)
    body = extract_snippet(repo_rel_path, target)
    title = region.option("title") or f"{repo_rel_path} · {target}"
    hl = [str(i) for i, line in enumerate(body.splitlines(), start=1) if EXPECT_RE.match(line)]
    info = f'title="{title}"' + (f' hl_lines="{" ".join(hl)}"' if hl else "")
    fence = f"```python {info}\n{body}\n```"
    if region.option("quote") == "true":
        return "\n".join(f"> {line}" if line else ">" for line in fence.splitlines())
    return fence


def render_foreign(_ctx: object, region: Region) -> str | None:
    """Validate a ``<!-- dorm:foreign reason="..." -->`` region and preserve its body unchanged."""
    reason = region.option("reason")
    if not reason or not reason.strip():
        msg = f'dorm:foreign requires a non-empty reason="...", got: {region.arg!r}'
        raise ValueError(msg)
    return None


RENDERERS: frozendict[str, Callable[[object, Region], str | None]] = frozendict(
    {
        "test-code": render_test_code,
        "foreign": render_foreign,
    }
)
