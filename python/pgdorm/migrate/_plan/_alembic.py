"""Pure-AST Alembic `versions/` directory parser and multi-head lineage resolver."""

import ast
import heapq
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError

_CREATE_DATE_RE = re.compile(r"^\s*Create Date:\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True, kw_only=True, slots=True)
class AlembicRevision:
    """Parsed metadata for a single Alembic migration revision file."""

    revision: str
    down_revision: tuple[str, ...] = ()
    branch_labels: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    title: str = ""
    create_date: datetime | None = None
    source_file: str = ""


def _parse_str_or_tuple(node: ast.expr | None) -> tuple[str, ...]:
    if node is None:
        return ()
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str) and node.value:
            return (node.value,)
        return ()
    if isinstance(node, (ast.Tuple, ast.List)):
        out = [
            elt.value
            for elt in node.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value
        ]
        return tuple(out)
    return ()


def _parse_docstring_meta(doc: str | None) -> tuple[str, datetime | None]:
    if not doc:
        return "", None
    title = ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped:
            title = stripped
            break
    create_date: datetime | None = None
    m = _CREATE_DATE_RE.search(doc)
    if m is not None:
        raw_dt = m.group(1).strip()
        try:
            dt = datetime.fromisoformat(raw_dt)
            create_date = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            create_date = None
    return title, create_date


def _extract_assignments(tree: ast.Module) -> dict[str, ast.expr]:
    vals: dict[str, ast.expr] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            tgt = stmt.targets[0]
            if isinstance(tgt, ast.Name):
                vals[tgt.id] = stmt.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.value is not None
        ):
            vals[stmt.target.id] = stmt.value
    return vals


def parse_alembic_versions_dir(versions_dir: Path | str) -> dict[str, AlembicRevision]:
    """Parse an Alembic `versions/` directory via Python AST without importing user code."""
    root = Path(versions_dir)
    if not root.is_dir():
        raise MigrationError(f"Alembic versions directory does not exist: {root}")
    revs: dict[str, AlembicRevision] = {}
    for path in sorted(root.glob("*.py")):
        if path.name.startswith("__"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            raise MigrationError(f"Failed to parse Alembic file {path.name}: {exc}") from exc
        assigns = _extract_assignments(tree)
        rev_ids = _parse_str_or_tuple(assigns.get("revision"))
        if not rev_ids:
            continue
        rev_id = rev_ids[0]
        if rev_id in revs:
            raise MigrationError(f"Duplicate Alembic revision '{rev_id}' in {path.name}")
        title, create_date = _parse_docstring_meta(ast.get_docstring(tree))
        revs[rev_id] = AlembicRevision(
            revision=rev_id,
            down_revision=_parse_str_or_tuple(assigns.get("down_revision")),
            branch_labels=_parse_str_or_tuple(assigns.get("branch_labels")),
            depends_on=_parse_str_or_tuple(assigns.get("depends_on")),
            title=title,
            create_date=create_date,
            source_file=path.name,
        )
    return revs


def _enqueue_parents(
    cur: str,
    revisions: Mapping[str, AlembicRevision],
    reachable: set[str],
    stack: list[str],
) -> None:
    rev = revisions[cur]
    for parent in (*rev.down_revision, *rev.depends_on):
        if parent not in revisions:
            raise MigrationError(f"Alembic revision '{cur}' references missing parent '{parent}'")
        if parent not in reachable:
            stack.append(parent)


def _collect_reachable(revisions: Mapping[str, AlembicRevision], heads: Iterable[str]) -> set[str]:
    reachable: set[str] = set()
    stack: list[str] = []
    for head in heads:
        if head not in revisions:
            raise MigrationError(f"Alembic head '{head}' not found in parsed versions directory")
        stack.append(head)
    while stack:
        cur = stack.pop()
        if cur in reachable:
            continue
        reachable.add(cur)
        _enqueue_parents(cur, revisions, reachable, stack)
    return reachable


def _sort_key(rev: AlembicRevision) -> tuple[int, float, str]:
    if rev.create_date is None:
        return (0, 0.0, rev.revision)
    return (1, rev.create_date.timestamp(), rev.revision)


def resolve_alembic_lineage(
    revisions: Mapping[str, AlembicRevision],
    heads: Iterable[str],
) -> tuple[AlembicRevision, ...]:
    """Topologically sort all Alembic revisions reachable from `heads`."""
    reachable = _collect_reachable(revisions, heads)
    in_degree: dict[str, int] = dict.fromkeys(reachable, 0)
    children: dict[str, list[str]] = {r: [] for r in reachable}
    for r in reachable:
        rev = revisions[r]
        parents = {*rev.down_revision, *rev.depends_on} & reachable
        in_degree[r] = len(parents)
        for p in parents:
            children[p].append(r)

    heap: list[tuple[tuple[int, float, str], str]] = [
        (_sort_key(revisions[r]), r) for r, deg in in_degree.items() if deg == 0
    ]
    heapq.heapify(heap)
    ordered: list[AlembicRevision] = []
    while heap:
        _, cur = heapq.heappop(heap)
        ordered.append(revisions[cur])
        for child in children[cur]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                heapq.heappush(heap, (_sort_key(revisions[child]), child))
    if len(ordered) != len(reachable):
        raise MigrationError("Cycle detected in Alembic revision graph")
    return tuple(ordered)
