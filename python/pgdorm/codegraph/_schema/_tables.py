"""Declarative PostgreSQL 18+ ORM schema (`cg`) for CodeGraph."""

from datetime import datetime

from pgdorm.codegraph._schema._meta import (
    BASE_WORKSPACE,
    CODEGRAPH_SCHEMA,
    CODEGRAPH_SCHEMA_VERSION,
    SymbolMeta,
)
from pgdorm.enums import GeneratedMode, IndexMethod, OnDelete
from pgdorm.model import (
    Check,
    Col,
    Extension,
    Generated,
    Index,
    Registry,
    Table,
    TableConstraint,
    TsVector,
    TypeTable,
    Unique,
    col,
    created_at,
    fk,
    func,
    generated,
    jsonb,
    pk,
    setweight,
    to_tsvector,
    tsvector_concat,
    updated_at,
)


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
    EXTENDS = 4
    IMPLEMENTS = 5
    INSTANTIATES = 6
    REFERENCES = 7
    FFI_BINDS = 8
    READS_TABLE = 9
    DOCUMENTS = 10
    WRITES_TABLE = 11
    READS_COLUMN = 12
    WRITES_COLUMN = 13
    FK_REFERENCES = 14
    REGISTERS_IN = 15
    WITHIN_CONTEXT = 16
    USES_ESCAPE_HATCH = 17
    EXECUTES_SQL_SHAPE = 18
    TYPE_ONLY_IMPORT = 19


class ProvenanceType(TypeTable, schema=CODEGRAPH_SCHEMA):
    AST = 1
    IMPORT_RESOLVED = 2
    FFI_ATTR = 3
    DOC_LINK = 4
    TYPE_RESOLVED = 5
    ORM_CONTRACT = 6
    SQL_TELEMETRY = 7
    HEURISTIC = 8


class CodeRepo(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    code_repo_id: Col[int] = pk()
    repo_key: Col[str] = col(unique=True)
    root_path: Col[str] = col()
    schema_version: Col[int] = col(default=CODEGRAPH_SCHEMA_VERSION)
    updated_at: Col[datetime] = updated_at()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Check(func("length", cls.repo_key) > 0),
            Check(cls.schema_version > 0),
        )


class CodeWorkspace(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    code_workspace_id: Col[int] = pk()
    code_repo_id: Col[int] = fk(CodeRepo, on_delete=OnDelete.CASCADE)
    name: Col[str] = col()
    is_base: Col[bool] = col(default=False)
    updated_at: Col[datetime] = updated_at()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_repo_id, cls.name),
            Index(cls.code_repo_id, unique=True, where=cls.is_base.is_true()),
            Check(func("length", cls.name) > 0),
        )


class GraphFile(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    graph_file_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    language_type_id: Col[LanguageType] = fk(LanguageType, on_delete=OnDelete.RESTRICT)
    content_hash: Col[str] = col(default="")
    size_bytes: Col[int] = col(default=0)
    mtime_ns: Col[int] = col(default=0)
    is_tombstone: Col[bool] = col(default=False)
    source_text: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_workspace_id, cls.file_path),
            Check(func("length", cls.file_path) > 0),
            Check(cls.size_bytes >= 0),
            Check(cls.mtime_ns >= 0),
            Check(cls.is_tombstone.is_false() | (cls.source_text == "")),
        )


class SymbolNode(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    symbol_node_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    symbol_key: Col[str] = col()
    node_kind_type_id: Col[NodeKindType] = fk(NodeKindType, on_delete=OnDelete.RESTRICT)
    language_type_id: Col[LanguageType] = fk(LanguageType, on_delete=OnDelete.RESTRICT)
    name: Col[str] = col()
    qualified_name: Col[str] = col()
    signature: Col[str] = col(default="")
    start_line: Col[int] = col(default=1)
    end_line: Col[int] = col(default=1)
    is_exported: Col[bool] = col(default=True)
    metadata_json: Col[SymbolMeta | None] = jsonb(default=None)
    cognitive_complexity: Col[int | None] = col(default=None)
    param_count: Col[int | None] = col(default=None)
    hotspot_score: Col[int | None] = col(default=None)
    line_span: Col[int] = generated(mode=GeneratedMode.VIRTUAL)
    search_tsv: Col[TsVector] = generated(mode=GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return (
            Generated(cls.line_span, (cls.end_line - cls.start_line) + 1),
            Generated(
                cls.search_tsv,
                tsvector_concat(
                    setweight(to_tsvector(cls.name, config="simple"), "A"),
                    setweight(to_tsvector(cls.qualified_name, config="simple"), "B"),
                    setweight(to_tsvector(cls.file_path, config="simple"), "C"),
                ),
            ),
        )

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_workspace_id, cls.symbol_key),
            Index(cls.code_workspace_id, cls.file_path),
            Index(cls.code_workspace_id, cls.name),
            Index(
                Index.col(cls.name, opclass="gin_trgm_ops"),
                Index.col(cls.qualified_name, opclass="gin_trgm_ops"),
                using=IndexMethod.GIN,
            ),
            Index(cls.search_tsv, using=IndexMethod.GIN),
            Check(func("length", cls.file_path) > 0),
            Check(func("length", cls.symbol_key) > 0),
            Check(func("length", cls.name) > 0),
            Check(cls.start_line >= 1),
            Check(cls.end_line >= cls.start_line),
            Check(cls.cognitive_complexity.is_null() | (cls.cognitive_complexity >= 0)),
            Check(cls.param_count.is_null() | (cls.param_count >= 0)),
            Check(cls.hotspot_score.is_null() | (cls.hotspot_score >= 0)),
        )


class SymbolEdge(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    symbol_edge_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    file_path: Col[str] = col()
    source_key: Col[str] = col()
    target_key: Col[str] = col()
    edge_kind_type_id: Col[EdgeKindType] = fk(EdgeKindType, on_delete=OnDelete.RESTRICT)
    provenance_type_id: Col[ProvenanceType] = fk(ProvenanceType, on_delete=OnDelete.RESTRICT)
    line: Col[int] = col(default=0)
    confidence: Col[int] = col(default=100)
    detail: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(cls.code_workspace_id, cls.source_key),
            Index(cls.code_workspace_id, cls.target_key),
            Index(cls.code_workspace_id, cls.file_path),
            Check(func("length", cls.file_path) > 0),
            Check(func("length", cls.source_key) > 0),
            Check(func("length", cls.target_key) > 0),
            Check(cls.line >= 0),
            Check((cls.confidence >= 0) & (cls.confidence <= 100)),
        )


class QueryLog(Table, schema=CODEGRAPH_SCHEMA):
    query_log_id: Col[int] = pk()
    repo_key: Col[str] = col()
    workspace: Col[str] = col(default=BASE_WORKSPACE)
    surface: Col[str] = col()
    tool_name: Col[str] = col()
    query_text: Col[str] = col(default="")
    sync_ms: Col[int] = col(default=0)
    query_ms: Col[int] = col(default=0)
    total_ms: Col[int] = generated(mode=GeneratedMode.VIRTUAL)
    files_synced: Col[int] = col(default=0)
    result_count: Col[int] = col(default=0)
    is_empty: Col[bool] = col(default=False)
    is_error: Col[bool] = col(default=False)
    created_at: Col[datetime] = created_at()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return (Generated(cls.total_ms, cls.sync_ms + cls.query_ms),)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(cls.repo_key, cls.created_at),
            Check(func("length", cls.repo_key) > 0),
            Check(cls.surface.in_any(("mcp", "cli"))),
            Check(cls.sync_ms >= 0),
            Check(cls.query_ms >= 0),
            Check(cls.files_synced >= 0),
            Check(cls.result_count >= 0),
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
    QueryLog,
    extensions=(Extension("pg_trgm"),),
)
