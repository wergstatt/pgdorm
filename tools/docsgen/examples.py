import ast
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from docsgen.paths import EXAMPLES_DIR

EXAMPLE_FILE_RE = re.compile(r"^([a-z][a-z0-9_]*)\.py$")
STANDALONE_EXAMPLES: frozenset[str] = frozenset({"try_pgdorm.py", "audit_postgres.py"})
EXPECT_RE = re.compile(r"^\s*# =>")


@dataclass(frozen=True, kw_only=True, slots=True)
class ExampleMeta:
    path: Path
    actual_loc: int
    slug: str
    headline: str


def count_lines(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def first_comment_headline(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
        break
    return path.stem


def discover_examples(examples_dir: Path = EXAMPLES_DIR) -> list[ExampleMeta]:
    items: list[ExampleMeta] = []
    for path in sorted(examples_dir.glob("*.py")):
        if path.name in STANDALONE_EXAMPLES:
            continue
        match = EXAMPLE_FILE_RE.match(path.name)
        if match is None:
            continue
        items.append(
            ExampleMeta(
                path=path,
                actual_loc=count_lines(path),
                slug=match.group(1),
                headline=first_comment_headline(path),
            )
        )
    return items


def find_example_by_slug(slug: str, examples_dir: Path = EXAMPLES_DIR) -> Path:
    matches = [ex.path for ex in discover_examples(examples_dir) if ex.slug == slug]
    if not matches:
        raise FileNotFoundError(f"No example script matching slug {slug!r} in {examples_dir}")
    if len(matches) > 1:
        raise ValueError(f"Duplicate example slug {slug!r}: {[p.name for p in matches]}")
    return matches[0]


def _symbol_bounds(node: ast.stmt, lines: list[str]) -> tuple[int, int]:
    start = node.lineno - 1
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (
        node.decorator_list
    ):
        start = min(start, *(d.lineno - 1 for d in node.decorator_list))
    # Pull immediately adjacent leading `#` comments (stops on blank line or code).
    while start > 0 and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    end = node.end_lineno or node.lineno
    while end < len(lines) and lines[end].lstrip().startswith("# =>"):
        end += 1
    return start, end


def _assigns(node: ast.stmt, symbol: str) -> bool:
    if isinstance(node, ast.AnnAssign):
        return isinstance(node.target, ast.Name) and node.target.id == symbol
    if isinstance(node, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == symbol for t in node.targets)
    return False


def extract_symbol_source(path: Path, symbol: str) -> str:
    """Extract a top-level def/class/assignment (with its leading comment block) via AST."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        ):
            start, end = _symbol_bounds(node, lines)
            return "\n".join(lines[start:end])
        if _assigns(node, symbol):
            start, end = _symbol_bounds(node, lines)
            return "\n".join(lines[start:end])
    raise KeyError(f"Symbol {symbol!r} not found in {path.name}")


def extract_schema_symbol(schema_path: Path, symbol: str) -> str:
    if not schema_path.is_dir():
        return extract_symbol_source(schema_path, symbol)
    subs = [p for p in sorted(schema_path.glob("*.py")) if p.name != "__init__.py"]
    init = schema_path / "__init__.py"
    if init.is_file():
        subs.append(init)
    for sub in subs:
        try:
            return extract_symbol_source(sub, symbol)
        except KeyError:
            continue
    raise KeyError(f"Symbol {symbol!r} not found in {schema_path}")


@cache
def expectation_count(path: Path) -> int:
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if EXPECT_RE.match(line))
