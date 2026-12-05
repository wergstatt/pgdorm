"""Count table classes tests declare locally instead of importing from the Elephant Dormitory.

Tests share `examples/schema.py` (via `tests/test_support/dorm.py`) so a gap in coverage grows the
Dormitory, and with it the story, ERDs, docs and wire transcripts. A table declared lexically
inside `with pytest.raises(...)` is a negative test of the schema rules and does not count.
"""

import ast
from functools import cache
from pathlib import Path

from archmap.paths import REPO_ROOT, rel

TEST_TREES = (REPO_ROOT / "tests" / "unit", REPO_ROOT / "tests" / "integration")
_TABLE_BASES = frozenset({"Table", "TypeTable"})
_SUBTYPE_KEYWORDS = frozenset({"joined", "variant"})


def _base_name(node: ast.expr) -> str | None:
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
        case _:
            return None


def _is_raises(item: ast.withitem) -> bool:
    expr = item.context_expr
    return isinstance(expr, ast.Call) and _base_name(expr.func) == "raises"


def _declares_table(bases: list[ast.expr], keywords: set[str], tables: set[str]) -> bool:
    names = {_base_name(b) for b in bases}
    return bool(names & _TABLE_BASES or names & tables or keywords & _SUBTYPE_KEYWORDS)


class _Counter(ast.NodeVisitor):
    def __init__(self) -> None:
        self.tables: set[str] = set()
        self.count = 0
        self._negative = 0

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        negative = any(_is_raises(item) for item in node.items)
        self._negative += negative
        self.generic_visit(node)
        self._negative -= negative

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        keywords = {k.arg for k in node.keywords if k.arg is not None}
        if _declares_table(node.bases, keywords, self.tables):
            self.tables.add(node.name)
            self.count += not self._negative
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        # `types.new_class(name, (pg.Table,))` / `type(name, (pg.Table,), ns)` builders.
        if _base_name(node.func) in {"new_class", "type"} and len(node.args) >= 2:
            bases = node.args[1]
            if isinstance(bases, ast.Tuple) and _declares_table(bases.elts, set(), self.tables):
                self.count += not self._negative
        self.generic_visit(node)


def count_local_tables(source: str) -> int:
    counter = _Counter()
    counter.visit(ast.parse(source))
    return counter.count


@cache
def local_table_counts() -> dict[str, int]:
    """`tests/unit` + `tests/integration` files declaring local tables: path = count."""
    counts: dict[str, int] = {}
    for tree in TEST_TREES:
        for path in sorted(tree.rglob("*.py")):
            n = count_local_tables(Path(path).read_text(encoding="utf-8"))
            if n:
                counts[rel(path)] = n
    return counts
