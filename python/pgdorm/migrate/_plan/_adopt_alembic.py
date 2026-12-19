"""Pure stdlib AST parser and multi-head DAG sorter for Alembic `versions/*.py` files."""

import ast
import heapq
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError

__all__ = [
    "AlembicRevision",
    "parse_alembic_revision_file",
    "parse_alembic_versions_dir",
    "resolve_alembic_lineage",
]

_CREATE_DATE_RE = re.compile(r"^\s*Create Date:\s*(.+?)\s*$", re.MULTILINE)
_MIN_SORT_DT = datetime(1, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, kw_only=True, slots=True)
class AlembicRevision:
    """Metadata extracted purely via `ast` from one Alembic revision file."""

    revision: str
    down_revision: tuple[str, ...] = ()
    branch_labels: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    create_date: datetime | None = None
    title: str = ""
    source_file: str = ""


def _parse_str_or_seq(node: ast.expr | None) -> tuple[str, ...]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, (ast.Tuple, ast.List)):
        items: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                items.append(elt.value)
        return tuple(items)
    return ()


def _parse_docstring_meta(doc: str | None) -> tuple[str, datetime | None]:
    if not doc:
        return "", None
    title = doc.splitlines()[0].strip()
    create_date: datetime | None = None
    if match := _CREATE_DATE_RE.search(doc):
        raw = match.group(1).strip()
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            create_date = None
        else:
            create_date = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return title, create_date


def iter_top_level_assigns(tree: ast.Module) -> list[tuple[ast.Name, ast.expr]]:
    out: list[tuple[ast.Name, ast.expr]] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            out.extend((t, stmt.value) for t in stmt.targets if isinstance(t, ast.Name))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            out.append((stmt.target, stmt.value))
    return out


def _extract_top_level_assigns(tree: ast.Module) -> dict[str, ast.expr]:
    return {target.id: value for target, value in iter_top_level_assigns(tree)}


def parse_alembic_revision_file(path: Path) -> AlembicRevision | None:
    """Parse one Alembic revision script using stdlib `ast` only (never executes user code)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        raise MigrationError(f"Failed to parse Alembic revision file {path}: {exc}") from exc

    assigns = _extract_top_level_assigns(tree)
    rev_node = assigns.get("revision")
    if not (isinstance(rev_node, ast.Constant) and isinstance(rev_node.value, str)):
        return None
    title, create_date = _parse_docstring_meta(ast.get_docstring(tree))
    return AlembicRevision(
        revision=rev_node.value,
        down_revision=_parse_str_or_seq(assigns.get("down_revision")),
        branch_labels=_parse_str_or_seq(assigns.get("branch_labels")),
        depends_on=_parse_str_or_seq(assigns.get("depends_on")),
        create_date=create_date,
        title=title,
        source_file=path.name,
    )


def parse_alembic_versions_dir(directory: Path) -> dict[str, AlembicRevision]:
    """Scan `*.py` files in `directory` via `ast` and return `{revision_id: AlembicRevision}`."""
    if not directory.is_dir():
        raise MigrationError(f"Alembic versions directory does not exist: {directory}")
    revisions: dict[str, AlembicRevision] = {}
    for path in sorted(directory.glob("*.py")):
        if (parsed := parse_alembic_revision_file(path)) is None:
            continue
        if parsed.revision in revisions:
            raise MigrationError(
                f"Duplicate Alembic revision {parsed.revision!r} in "
                f"{revisions[parsed.revision].source_file!r} and {parsed.source_file!r}."
            )
        revisions[parsed.revision] = parsed
    return revisions


def _collect_reachable_subgraph(
    revisions: Mapping[str, AlembicRevision], heads: Sequence[str]
) -> set[str]:
    reachable: set[str] = set()
    stack = list(heads)
    while stack:
        rev_id = stack.pop()
        if rev_id in reachable:
            continue
        if rev_id not in revisions:
            raise MigrationError(
                f"Alembic revision {rev_id!r} not found in parsed versions directory."
            )
        reachable.add(rev_id)
        rev = revisions[rev_id]
        for parent in (*rev.down_revision, *rev.depends_on):
            if parent not in revisions:
                raise MigrationError(
                    f"Alembic revision {rev_id!r} references missing parent {parent!r}."
                )
            if parent not in reachable:
                stack.append(parent)
    return reachable


def resolve_alembic_lineage(
    revisions: Mapping[str, AlembicRevision], heads: Sequence[str]
) -> tuple[AlembicRevision, ...]:
    """Topologically sort all ancestors of `heads` (supporting branched/multi-head DAGs)."""
    reachable = _collect_reachable_subgraph(revisions, heads)
    children: dict[str, list[str]] = {rev_id: [] for rev_id in reachable}
    indegree: dict[str, int] = dict.fromkeys(reachable, 0)

    for rev_id in reachable:
        rev = revisions[rev_id]
        parents = tuple(dict.fromkeys((*rev.down_revision, *rev.depends_on)))
        indegree[rev_id] = len(parents)
        for parent in parents:
            children[parent].append(rev_id)

    def _sort_key(rev_id: str) -> tuple[datetime, str]:
        return (revisions[rev_id].create_date or _MIN_SORT_DT, rev_id)

    heap: list[tuple[datetime, str]] = [
        _sort_key(rev_id) for rev_id, deg in indegree.items() if deg == 0
    ]
    heapq.heapify(heap)
    ordered: list[AlembicRevision] = []

    while heap:
        _, rev_id = heapq.heappop(heap)
        ordered.append(revisions[rev_id])
        for child in children[rev_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(heap, _sort_key(child))

    if len(ordered) != len(reachable):
        raise MigrationError("Cycle detected in Alembic revision graph.")
    return tuple(ordered)
