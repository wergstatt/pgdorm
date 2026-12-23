"""Typed PostgreSQL schema (`cg`) for code graph storage."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from pgdorm.enums import GeneratedMode, IndexMethod, OnDelete
from pgdorm.model import (
    Col,
    Generated,
    Index,
    Registry,
    Table,
    TableConstraint,
    TsVector,
    TypeTable,
    Unique,
    col,
    fk,
    generated,
    jsonb,
    now,
    pk,
    to_tsvector,
)

CODEGRAPH_SCHEMA = "cg"
CODEGRAPH_SCHEMA_VERSION = 3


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
    PG_COLUMN = 13
    PG_CONSTRAINT = 14
    ENTRYPOINT = 15
    SQL_SHAPE = 16


class EdgeKindType(TypeTable, schema=CODEGRAPH_SCHEMA):
    CONTAINS = 1
    IMPORTS = 2
    CALLS = 3
    REFERENCES = 4
    INSTANTIATES = 5
    EXTENDS = 6
    IMPLEMENTS = 7
    FFI_BINDS = 8
    READS_TABLE = 9
    DOCUMENTS = 10
    WRITES_TABLE = 11
    READS_COLUMN = 12
    WRITES_COLUMN = 13
    FK_REFERENCES = 14
    WITHIN_CONTEXT = 15
    USES_ESCAPE_HATCH = 16
    REGISTERS_IN = 17
    EXECUTES_SHAPE = 18
    TYPE_ONLY_IMPORT = 19


class ProvenanceType(TypeTable, schema=CODEGRAPH_SCHEMA):
    AST = 1
    STRUCTURAL = 2
    FFI_BRIDGE = 3
    DOC_LINK = 4
    ORM_SCHEMA = 5
    TYPE_RESOLVED = 6
    RUNTIME_OBSERVED = 7
    HEURISTIC = 8


@dataclass(frozen=True, kw_only=True, slots=True)
class SymbolMeta:
    """Typed JSONB payload describing ORM schema, entrypoint, or SQL telemetry metadata."""

    sql_type: str = ""
    is_pk: bool = False
    is_fk: bool = False
    is_unique: bool = False
    is_nullable: bool = False
    fk_target: str = ""
    schema_name: str = ""
    is_abstract_table: bool = False
    is_read_only: bool = False
    is_property: bool = False
    constraint_kind: str = ""
    entrypoint_kind: str = ""
    route_path: str = ""
    shape_hash: str = ""
    compiled_sql: str = ""
    total_branches: int = 0
    covered_branches: int = 0
    missed_branches: int = 0
    executions: int = 0


def _meta_str(raw: Mapping[str, object], key: str) -> str:
    val = raw.get(key)
    return val if isinstance(val, str) else ""


def _meta_bool(raw: Mapping[str, object], key: str) -> bool:
    val = raw.get(key)
    return val if isinstance(val, bool) else False


def _meta_int(raw: Mapping[str, object], key: str) -> int:
    val = raw.get(key)
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def symbol_meta_from_raw(raw: object) -> SymbolMeta:
    """Hydrate a `SymbolMeta` from a dataclass instance, mapping, or key-value pair sequence."""
    if isinstance(raw, SymbolMeta):
        return raw
    if not isinstance(raw, Mapping):
        return SymbolMeta()
    return SymbolMeta(
        sql_type=_meta_str(raw, "sql_type"),
        is_pk=_meta_bool(raw, "is_pk"),
        is_fk=_meta_bool(raw, "is_fk"),
        is_unique=_meta_bool(raw, "is_unique"),
        is_nullable=_meta_bool(raw, "is_nullable"),
        fk_target=_meta_str(raw, "fk_target"),
        schema_name=_meta_str(raw, "schema_name"),
        is_abstract_table=_meta_bool(raw, "is_abstract_table"),
        is_read_only=_meta_bool(raw, "is_read_only"),
        is_property=_meta_bool(raw, "is_property"),
        constraint_kind=_meta_str(raw, "constraint_kind"),
        entrypoint_kind=_meta_str(raw, "entrypoint_kind"),
        route_path=_meta_str(raw, "route_path"),
        shape_hash=_meta_str(raw, "shape_hash"),
        compiled_sql=_meta_str(raw, "compiled_sql"),
        total_branches=_meta_int(raw, "total_branches"),
        covered_branches=_meta_int(raw, "covered_branches"),
        missed_branches=_meta_int(raw, "missed_branches"),
        executions=_meta_int(raw, "executions"),
    )


class CodeRepo(Table, schema=CODEGRAPH_SCHEMA):
    """Registered repository indexed into `cg`."""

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
    metadata_json: Col[SymbolMeta] = jsonb(default_factory=SymbolMeta)
    cognitive_complexity: Col[int | None] = col(default=None)
    param_count: Col[int | None] = col(default=None)
    hotspot_score: Col[int | None] = col(default=None)
    search_tsv: Col[TsVector] = generated(mode=GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        doc = (
            cls.name.concat(" ")
            .concat(cls.qualified_name)
            .concat(" ")
            .concat(cls.file_path)
            .concat(" ")
            .concat(cls.signature)
        )
        return (Generated(cls.search_tsv, to_tsvector(doc, config="simple")),)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_workspace_id, cls.symbol_key),
            Index(cls.code_workspace_id, cls.name),
            Index(cls.code_workspace_id, cls.file_path),
            Index(cls.search_tsv, using=IndexMethod.GIN),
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
    confidence: Col[int] = col(default=100)
    detail: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(cls.code_workspace_id, cls.source_key, cls.edge_kind_type_id),
            Index(cls.code_workspace_id, cls.target_key, cls.edge_kind_type_id),
            Index(cls.code_workspace_id, cls.file_path),
        )


class QueryLog(Table, schema=CODEGRAPH_SCHEMA):
    """Lightweight query telemetry tracking tool usage, latency, and zero-hit misses."""

    query_log_id: Col[int] = pk()
    repo_key: Col[str] = col()
    workspace: Col[str] = col()
    surface: Col[str] = col()
    tool_name: Col[str] = col()
    query_text: Col[str] = col(default="")
    sync_ms: Col[int] = col(default=0)
    query_ms: Col[int] = col(default=0)
    files_synced: Col[int] = col(default=0)
    result_count: Col[int] = col(default=0)
    is_empty: Col[bool] = col(default=False)
    is_error: Col[bool] = col(default=False)
    created_at: Col[datetime] = col(default=now(), server_managed=True)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (Index(cls.repo_key, cls.created_at),)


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
    QueryLog,
)
