"""Typed PostgreSQL schema (`_pgdorm_codegraph`) for code graph storage."""

from pgdorm.enums import OnDelete
from pgdorm.model import (
    Col,
    Index,
    Registry,
    Table,
    TableConstraint,
    TypeTable,
    Unique,
    col,
    fk,
    pk,
)

CODEGRAPH_SCHEMA = "_pgdorm_codegraph"
CODEGRAPH_SCHEMA_VERSION = 1


class LanguageType(TypeTable, schema=CODEGRAPH_SCHEMA):
    PYTHON = 1
    RUST = 2
    MARKDOWN = 3


class NodeKindType(TypeTable, schema=CODEGRAPH_SCHEMA):
    FILE = 1
    MODULE = 2
    CLASS = 3
    STRUCT = 4
    ENUM = 5
    TRAIT = 6
    FUNCTION = 7
    METHOD = 8
    VARIABLE = 9
    TYPE_ALIAS = 10
    PG_TABLE = 11
    DOC_SECTION = 12


class EdgeKindType(TypeTable, schema=CODEGRAPH_SCHEMA):
    CONTAINS = 1
    IMPORTS = 2
    CALLS = 3
    REFERENCES = 4
    INSTANTIATES = 5
    EXTENDS = 6
    IMPLEMENTS = 7
    FFI_BINDS = 8
    QUERIES_TABLE = 9
    DOCUMENTS = 10


class ProvenanceType(TypeTable, schema=CODEGRAPH_SCHEMA):
    AST = 1
    STRUCTURAL = 2
    FFI_BRIDGE = 3
    DOC_LINK = 4


class CodeRepo(Table, schema=CODEGRAPH_SCHEMA):
    """Registered repository indexed into `_pgdorm_codegraph`."""

    code_repo_id: Col[int] = pk()
    repo_key: Col[str] = col(unique=True)
    root_path: Col[str] = col()
    schema_version: Col[int] = col(default=CODEGRAPH_SCHEMA_VERSION)


class CodeWorkspace(Table, schema=CODEGRAPH_SCHEMA):
    """Workspace overlay (`main` is base; secondary workspaces store CoW deltas)."""

    code_workspace_id: Col[int] = pk()
    code_repo_id: Col[int] = fk(CodeRepo, on_delete=OnDelete.CASCADE)
    name: Col[str] = col()
    is_base: Col[bool] = col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (Unique(cls.code_repo_id, cls.name),)


class GraphFile(Table, schema=CODEGRAPH_SCHEMA):
    """Indexed source file metadata and content hash per workspace."""

    graph_file_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    language_type_id: Col[LanguageType] = fk(LanguageType, on_delete=OnDelete.RESTRICT)
    content_hash: Col[str] = col()
    size_bytes: Col[int] = col()
    mtime_ns: Col[int] = col()
    is_tombstone: Col[bool] = col(default=False)
    source_text: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (Unique(cls.code_workspace_id, cls.file_path),)


class SymbolNode(Table, schema=CODEGRAPH_SCHEMA):
    """Canonical symbol node keyed by `(code_workspace_id, symbol_key)`."""

    symbol_node_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    symbol_key: Col[str] = col()
    node_kind_type_id: Col[NodeKindType] = fk(NodeKindType, on_delete=OnDelete.RESTRICT)
    language_type_id: Col[LanguageType] = fk(LanguageType, on_delete=OnDelete.RESTRICT)
    name: Col[str] = col()
    qualified_name: Col[str] = col()
    signature: Col[str] = col(default="")
    start_line: Col[int] = col()
    end_line: Col[int] = col()
    is_exported: Col[bool] = col(default=True)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_workspace_id, cls.symbol_key),
            Index(cls.code_workspace_id, cls.name),
            Index(cls.code_workspace_id, cls.file_path),
        )


class SymbolEdge(Table, schema=CODEGRAPH_SCHEMA):
    """Directed symbol relationship; `file_path` always tracks the source file for CoW swaps."""

    symbol_edge_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    source_key: Col[str] = col()
    target_key: Col[str] = col()
    edge_kind_type_id: Col[EdgeKindType] = fk(EdgeKindType, on_delete=OnDelete.RESTRICT)
    provenance_type_id: Col[ProvenanceType] = fk(ProvenanceType, on_delete=OnDelete.RESTRICT)
    line: Col[int] = col(default=1)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(cls.code_workspace_id, cls.source_key, cls.edge_kind_type_id),
            Index(cls.code_workspace_id, cls.target_key, cls.edge_kind_type_id),
            Index(cls.code_workspace_id, cls.file_path),
        )


CODEGRAPH_REGISTRY = Registry(
    LanguageType,
    NodeKindType,
    EdgeKindType,
    ProvenanceType,
    CodeRepo,
    CodeWorkspace,
    GraphFile,
    SymbolNode,
    SymbolEdge,
)
