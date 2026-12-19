"""Frozen DTOs and classification helpers for `pgdorm.codegraph._query`."""

from dataclasses import dataclass

from pgdorm.codegraph._schema import EdgeKindType, LanguageType, NodeKindType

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
    EdgeKindType.QUERIES_TABLE,
    EdgeKindType.DOCUMENTS,
)

NEIGHBORHOOD_EDGE_IDS: tuple[EdgeKindType, ...] = (
    *REVERSE_IMPACT_EDGE_IDS,
    EdgeKindType.FFI_BINDS,
)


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


@dataclass(frozen=True, kw_only=True, slots=True)
class NodeDetail:
    """Detailed view of one symbol with outline/snippet and direct neighbors."""

    symbol: SymbolMatch
    snippet: str
    members: tuple[SymbolMatch, ...]
    callers: tuple[SymbolMatch, ...]
    callees: tuple[SymbolMatch, ...]
    is_container: bool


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


@dataclass(frozen=True, kw_only=True, slots=True)
class AffectedResult:
    """Categorized downstream impact of modifying one or more file paths."""

    changed_files: tuple[str, ...]
    rust_crates: tuple[str, ...]
    ffi_hops: tuple[SymbolMatch, ...]
    python_files: tuple[str, ...]
    unit_tests: tuple[str, ...]
    integration_tests: tuple[str, ...]
    affected_docs: tuple[SymbolMatch, ...]
    max_depth: int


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
    return is_integration_test_path(file_path) or is_unit_test_path(file_path)


def extract_rust_crate(file_path: str) -> str | None:
    if not file_path.endswith(".rs"):
        return None
    parts = file_path.split("/")
    if len(parts) >= 3 and parts[0] == "crates":
        return parts[1]
    return None


def file_priority_rank(file_path: str) -> int:
    """Rank non-test, non-doc implementation files ahead of tests and documentation."""
    if is_doc_path(file_path):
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
