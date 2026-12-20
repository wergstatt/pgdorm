"""Frozen DTOs and classification helpers for `pgdorm.codegraph._query`."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._schema import EdgeKindType, LanguageType, NodeKindType, SymbolMeta

_EMPTY_META = SymbolMeta()

CONTAINER_KIND_IDS: frozenset[int] = frozenset(
    {
        int(NodeKindType.CLASS),
        int(NodeKindType.STRUCT),
        int(NodeKindType.ENUM),
        int(NodeKindType.TRAIT),
        int(NodeKindType.MODULE),
        int(NodeKindType.PG_TABLE),
    }
)

REVERSE_IMPACT_EDGE_IDS: tuple[EdgeKindType, ...] = (
    EdgeKindType.CALLS,
    EdgeKindType.REFERENCES,
    EdgeKindType.INSTANTIATES,
    EdgeKindType.EXTENDS,
    EdgeKindType.IMPLEMENTS,
    EdgeKindType.READS_TABLE,
    EdgeKindType.WRITES_TABLE,
    EdgeKindType.READS_COLUMN,
    EdgeKindType.WRITES_COLUMN,
    EdgeKindType.FK_REFERENCES,
    EdgeKindType.REGISTERS_IN,
    EdgeKindType.EXECUTES_SHAPE,
    EdgeKindType.DOCUMENTS,
)

NEIGHBORHOOD_EDGE_IDS: tuple[EdgeKindType, ...] = (
    *REVERSE_IMPACT_EDGE_IDS,
    EdgeKindType.FFI_BINDS,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PageSpec:
    """Pagination window (`limit`, `offset`) for list queries."""

    limit: int = 20
    offset: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class GraphStatus:
    """Summary counts for a repository workspace in `cg`."""

    repo_key: str
    root_path: str
    workspace: str
    is_base: bool
    indexed: bool
    file_count: int
    node_count: int
    edge_count: int
    overlay_file_count: int
    tombstone_count: int
    fallback_to_base: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SymbolMatch:
    """Symbol metadata returned by search, neighborhood, and impact queries."""

    symbol_key: str
    name: str
    qualified_name: str
    kind: str
    language: str
    file_path: str
    start_line: int
    end_line: int
    signature: str
    is_exported: bool
    depth: int = 0
    edge_kind: str = ""
    line: int = 0
    cognitive_complexity: int | None = None
    param_count: int | None = None
    hotspot_score: int | None = None
    metadata: SymbolMeta = _EMPTY_META


@dataclass(frozen=True, kw_only=True, slots=True)
class EscapeHatchRef:
    """Recorded Rung-2 escape hatch usage on a symbol."""

    target_key: str
    detail: str
    line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class NodeDetail:
    """Detailed view of one symbol with outline/snippet, neighbors, and telemetry."""

    symbol: SymbolMatch
    snippet: str
    members: tuple[SymbolMatch, ...]
    callers: tuple[SymbolMatch, ...]
    callees: tuple[SymbolMatch, ...]
    is_container: bool
    sql_shapes: tuple[SymbolMatch, ...] = ()
    escape_hatches: tuple[EscapeHatchRef, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ImpactResult:
    """Categorized downstream impact of changing a symbol."""

    focal_symbols: tuple[SymbolMatch, ...]
    impacted: tuple[SymbolMatch, ...]
    rust_crates: tuple[str, ...]
    rust_files: tuple[str, ...]
    ffi_hops: tuple[SymbolMatch, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    affected_docs: tuple[SymbolMatch, ...]
    max_depth: int
    hub_damped: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class AffectedResult:
    """Categorized downstream impact of modifying one or more file paths or spans."""

    changed_files: tuple[str, ...]
    rust_crates: tuple[str, ...]
    ffi_hops: tuple[SymbolMatch, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    affected_docs: tuple[SymbolMatch, ...]
    max_depth: int
    hub_damped: tuple[str, ...] = ()
    direct_unit_tests: tuple[str, ...] = ()
    direct_integration_tests: tuple[str, ...] = ()


def is_doc_path(file_path: str) -> bool:
    return file_path.startswith("docs/") or file_path.endswith(".md")


def is_integration_test_path(file_path: str) -> bool:
    return file_path.startswith("tests/integration/")


def is_unit_test_path(file_path: str) -> bool:
    if is_integration_test_path(file_path):
        return False
    if file_path.startswith("tests/unit/"):
        return True
    name = file_path.rsplit("/", maxsplit=1)[-1]
    return name.startswith("test_") and name.endswith(".py")


def is_test_path(file_path: str) -> bool:
    return file_path.startswith("tests/") or is_unit_test_path(file_path)


def is_migration_path(file_path: str) -> bool:
    """Return True for non-test Python modules located under a `migrations/` directory."""
    if is_test_path(file_path):
        return False
    return "migrations" in file_path.split("/")[:-1]


def extract_rust_crate(file_path: str) -> str | None:
    if not file_path.endswith(".rs"):
        return None
    parts = file_path.split("/")
    if len(parts) >= 3 and parts[0] == "crates":
        return parts[1]
    return None


def file_priority_rank(file_path: str) -> int:
    """Rank implementation files ahead of tests, examples/benchmarks, and docs."""
    if is_doc_path(file_path):
        return 3
    if file_path.startswith(("examples/", "bench/")):
        return 2
    if is_test_path(file_path):
        return 1
    return 0


def normalize_rel_path(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def kind_name(raw: int | NodeKindType) -> str:
    return NodeKindType(int(raw)).name


def language_name(raw: int | LanguageType) -> str:
    return LanguageType(int(raw)).name


def edge_kind_name(raw: int | EdgeKindType) -> str:
    return EdgeKindType(int(raw)).name


@dataclass(frozen=True, kw_only=True, slots=True)
class NeighborGroup:
    """Deduplicated neighbor entry with sorted unique call-site lines."""

    symbol: SymbolMatch
    lines: tuple[int, ...]


def neighbor_label(sym: SymbolMatch) -> str:
    """Render `FILE`-kind symbols as `<module>` so paths are never repeated."""
    return "<module>" if sym.kind == NodeKindType.FILE.name else sym.name


def group_neighbors(items: Sequence[SymbolMatch]) -> tuple[NeighborGroup, ...]:
    """Deduplicate by `(file_path, symbol_key, edge_kind)` with sorted unique call-site lines."""
    buckets: dict[tuple[str, str, str], tuple[SymbolMatch, set[int]]] = {}
    for item in items:
        key = (item.file_path, item.symbol_key, item.edge_kind)
        entry = buckets.get(key)
        if entry is None:
            line_set: set[int] = set()
            buckets[key] = (item, line_set)
        else:
            line_set = entry[1]
        if item.line > 0:
            line_set.add(item.line)
    return tuple(
        NeighborGroup(symbol=buckets[k][0], lines=tuple(sorted(buckets[k][1])))
        for k in sorted(buckets)
    )


def format_callsite_lines(lines: Sequence[int], *, max_shown: int = 5) -> str:
    """Format sorted unique call-site lines as `@L1,L2,...` with optional `,+N`."""
    if not lines:
        return ""
    shown = ",".join(f"L{ln}" for ln in lines[:max_shown])
    extra = len(lines) - max_shown
    return f"@{shown},+{extra}" if extra > 0 else f"@{shown}"


def format_health_badges(
    sym: SymbolMatch,
    *,
    sql_shapes: Sequence[SymbolMatch] = (),
    escape_hatches: Sequence[EscapeHatchRef] = (),
) -> str:
    """Render compact complexity/params/hotspot/SQL-shape/escape-hatch badges."""
    parts: list[str] = []
    if sym.cognitive_complexity is not None:
        parts.append(f"complexity={sym.cognitive_complexity}")
    if sym.param_count is not None:
        parts.append(f"params={sym.param_count}")
    if sym.hotspot_score is not None:
        parts.append(f"hotspot={sym.hotspot_score}")
    if sql_shapes:
        parts.append(f"sql_shapes={len(sql_shapes)}")
    if escape_hatches:
        parts.append(f"escape_hatches={len(escape_hatches)}")
    return " ".join(parts)


def _format_explore_neighbors(items: Sequence[SymbolMatch], *, callee: bool) -> str:
    parts: list[str] = []
    for g in group_neighbors(items)[:8]:
        cs = format_callsite_lines(g.lines)
        if callee:
            called = f" called {cs}" if cs else ""
            loc = f"{g.symbol.file_path}:{g.symbol.start_line}-{g.symbol.end_line}{called}"
        else:
            loc = f"{g.symbol.file_path} {cs}" if cs else g.symbol.file_path
        parts.append(f"{neighbor_label(g.symbol)} ({loc})")
    return ", ".join(parts)


def format_explore_block(detail: NodeDetail) -> str:
    """Render one symbol detail block for `explore_area` with separated def/callsite lines."""
    s = detail.symbol
    header = f"### {s.qualified_name} ({s.kind}) — `{s.file_path}:{s.start_line}-{s.end_line}`"
    lines = [header]
    if s.signature:
        lines.append(f"sig: `{s.signature}`")
    health = format_health_badges(
        s, sql_shapes=detail.sql_shapes, escape_hatches=detail.escape_hatches
    )
    if health:
        lines.append(f"health: {health}")
    if detail.is_container and detail.members:
        member_list = ", ".join(f"{m.name}:{m.start_line}" for m in detail.members[:15])
        lines.append(f"members: {member_list}")
    elif detail.snippet:
        lines.append(f"```\n{detail.snippet}\n```")
    if detail.callers:
        lines.append(f"callers: {_format_explore_neighbors(detail.callers, callee=False)}")
    if detail.callees:
        lines.append(f"callees: {_format_explore_neighbors(detail.callees, callee=True)}")
    return "\n".join(lines)
