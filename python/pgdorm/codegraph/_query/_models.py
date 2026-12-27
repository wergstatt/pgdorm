"""CodeGraph query result dataclasses and path/enum classifiers."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pgdorm._compat import frozendict
from pgdorm.codegraph._extract import EdgeKind, LanguageKind, NodeKind
from pgdorm.codegraph._schema import BASE_WORKSPACE, SymbolMeta


@dataclass(frozen=True, kw_only=True, slots=True)
class WorkspaceScope:
    repo_key: str
    workspace: str = BASE_WORKSPACE


@dataclass(frozen=True, kw_only=True, slots=True)
class PageSpec:
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class SymbolMatch:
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
    edge_kind: str = ""
    line: int = 0
    depth: int = 0
    metadata: SymbolMeta = field(default_factory=SymbolMeta)
    cognitive_complexity: int | None = None
    param_count: int | None = None
    hotspot_score: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class EscapeHatchRef:
    target_key: str
    detail: str = ""
    line: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupedNeighbor:
    symbol: SymbolMatch
    lines: tuple[int, ...] = ()
    edge_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class NodeDetail:
    symbol: SymbolMatch
    snippet: str
    members: tuple[SymbolMatch, ...]
    callers: tuple[SymbolMatch, ...]
    callees: tuple[SymbolMatch, ...]
    is_container: bool
    sql_shapes: tuple[SymbolMatch, ...] = ()
    escape_hatches: tuple[EscapeHatchRef, ...] = ()
    member_caller_counts: Mapping[str, int] = field(default_factory=frozendict)
    also_matched: tuple[SymbolMatch, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class GraphStatus:
    repo_key: str
    root_path: str
    workspace: str
    is_base: bool
    indexed: bool
    file_count: int
    node_count: int
    edge_count: int
    overlay_file_count: int = 0
    tombstone_count: int = 0
    fallback_to_base: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ImpactResult:
    focal_symbols: tuple[SymbolMatch, ...]
    impacted: tuple[SymbolMatch, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    affected_docs: tuple[SymbolMatch, ...]
    max_depth: int
    docs_tests: tuple[str, ...] = ()
    hub_damped: tuple[str, ...] = ()
    test_node_ids: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class AffectedResult:
    changed_files: tuple[str, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    affected_docs: tuple[SymbolMatch, ...]
    max_depth: int
    docs_tests: tuple[str, ...] = ()
    hub_damped: tuple[str, ...] = ()
    direct_unit_tests: tuple[str, ...] = ()
    direct_integration_tests: tuple[str, ...] = ()
    changed_symbols: tuple[SymbolMatch, ...] = ()
    unreferenced_changed: tuple[SymbolMatch, ...] = ()
    suggested_commands: tuple[str, ...] = ()
    test_node_ids: tuple[str, ...] = ()
    diff_range: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class TestSelectionResult:
    changed_files: tuple[str, ...]
    seed_symbols: tuple[str, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    docs_tests: tuple[str, ...]
    test_node_ids: tuple[str, ...] = ()
    diff_range: str = ""
    source: str = "offline"


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceOptions:
    direction: Literal["forward", "reverse", "both"] = "forward"
    max_depth: int = 6
    include_tests: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceStep:
    symbol: SymbolMatch
    edge_kind: str
    line: int
    depth: int


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceResult:
    source: SymbolMatch | None
    target: SymbolMatch | None
    steps: tuple[TraceStep, ...]
    found: bool
    max_depth: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeyInfo:
    column_name: str
    source_table: str
    target_table: str
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSchemaInfo:
    table: SymbolMatch
    columns: tuple[SymbolMatch, ...]
    constraints: tuple[SymbolMatch, ...]
    outgoing_fks: tuple[ForeignKeyInfo, ...]
    incoming_fks: tuple[ForeignKeyInfo, ...]
    readers: tuple[SymbolMatch, ...]
    writers: tuple[SymbolMatch, ...]
    escape_hatches: tuple[EscapeHatchRef, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaInspectResult:
    repo_key: str
    workspace: str
    indexed: bool
    tables: tuple[TableSchemaInfo, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class UntransactedWriteFinding:
    source: SymbolMatch
    target_table: str
    line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class EscapeHatchFinding:
    source_name: str
    file_path: str
    line: int
    hatch_target: str
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DuplicateTableFinding:
    schema_name: str
    table_name: str
    symbols: tuple[SymbolMatch, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class LiveModelInMigrationFinding:
    file_path: str
    line: int
    kind: str
    target: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AuditReport:
    repo_key: str
    workspace: str
    indexed: bool
    untransacted_writes: tuple[UntransactedWriteFinding, ...]
    escape_hatches: tuple[EscapeHatchFinding, ...]
    unreferenced_columns: tuple[SymbolMatch, ...]
    uncovered_sql_shapes: tuple[SymbolMatch, ...]
    top_hotspots: tuple[SymbolMatch, ...]
    duplicate_tables: tuple[DuplicateTableFinding, ...] = ()
    live_models_in_migrations: tuple[LiveModelInMigrationFinding, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class FreshnessResult:
    workspace: str
    synced: bool
    files_changed: int
    sync_ms: int
    from_cache: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class VizOptions:
    mode: str = "dataflow"
    target: str | None = None
    fmt: str = "dot"
    max_depth: int = 4


def normalize_rel_path(raw: str) -> str:
    norm = raw.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def is_doc_path(path: str) -> bool:
    norm = normalize_rel_path(path)
    return norm.endswith(".md") or norm.startswith("docs/")


def is_integration_test_path(path: str) -> bool:
    return normalize_rel_path(path).startswith("tests/integration/")


def is_docs_test_path(path: str) -> bool:
    return normalize_rel_path(path).startswith("tests/docs/")


def is_unit_test_path(path: str) -> bool:
    norm = normalize_rel_path(path)
    if is_integration_test_path(norm) or is_docs_test_path(norm):
        return False
    if norm.startswith(("tests/unit/", "tests/architecture/", "tests/typing/")):
        return True
    name = norm.rsplit("/", maxsplit=1)[-1]
    return name.startswith("test_") and name.endswith(".py")


def is_test_path(path: str) -> bool:
    norm = normalize_rel_path(path)
    return (
        norm.startswith("tests/")
        or is_unit_test_path(norm)
        or is_integration_test_path(norm)
        or is_docs_test_path(norm)
    )


def is_migration_path(path: str) -> bool:
    norm = normalize_rel_path(path)
    if is_test_path(norm):
        return False
    parts = norm.split("/")
    return "migrations" in parts[:-1] and norm.endswith(".py")


def docs_test_target_for_path(path: str) -> str | None:
    norm = normalize_rel_path(path)
    if is_docs_test_path(norm) and Path(norm).name.startswith("test_") and norm.endswith(".py"):
        return norm
    if norm.startswith("examples/") and norm.endswith(".py"):
        stem = Path(norm).stem
        if stem and not stem.startswith("_"):
            return f"tests/docs/test_examples.py -k {stem}"
    if norm.startswith("docs/") and norm.endswith(".md"):
        return "tests/docs/test_docsgen.py"
    return None


def file_priority_rank(path: str) -> int:
    norm = normalize_rel_path(path)
    if is_doc_path(norm):
        return 3
    if norm.startswith(("examples/", "bench/")):
        return 2
    if is_test_path(norm):
        return 1
    return 0


def kind_name(kind_id: int) -> str:
    try:
        return NodeKind(kind_id).name
    except ValueError:
        return str(kind_id)


def language_name(lang_id: int) -> str:
    try:
        return LanguageKind(lang_id).name
    except ValueError:
        return str(lang_id)


def edge_kind_name(edge_kind_id: int) -> str:
    try:
        return EdgeKind(edge_kind_id).name
    except ValueError:
        return str(edge_kind_id)


def partition_neighbors(
    items: Sequence[SymbolMatch],
) -> tuple[list[SymbolMatch], list[SymbolMatch], list[SymbolMatch]]:
    code: list[SymbolMatch] = []
    tests: list[SymbolMatch] = []
    docs: list[SymbolMatch] = []
    for item in items:
        if is_doc_path(item.file_path) or item.kind == "DOC_SECTION":
            docs.append(item)
        elif is_test_path(item.file_path):
            tests.append(item)
        else:
            code.append(item)
    return code, tests, docs


def filter_by_caller_scope(items: Sequence[SymbolMatch], scope: str) -> list[SymbolMatch]:
    if scope == "all":
        return list(items)
    code, tests, docs = partition_neighbors(items)
    buckets = {"code": code, "tests": tests, "docs": docs}
    return buckets.get(scope, list(items))
