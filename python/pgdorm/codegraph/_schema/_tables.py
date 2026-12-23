"""Typed PostgreSQL schema (`cg`) for code graph storage."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from pgdorm.enums import GeneratedMode, IndexMethod, OnDelete
from pgdorm.model import (
    Check,
    Col,
    Expr,
    FkOptions,
    Generated,
    Index,
    Int2,
    Int4,
    Registry,
    Table,
    TableConstraint,
    TsVector,
    TypeTable,
    Unique,
    col,
    fk,
    func,
    generated,
    jsonb,
    lit,
    now,
    pk,
    to_tsvector,
)

CODEGRAPH_SCHEMA = "cg"
CODEGRAPH_SCHEMA_VERSION = 4
_NO_AUTO_INDEX = FkOptions(auto_index=False)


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
    comment: str = ""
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
        comment=_meta_str(raw, "comment"),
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


class CodeRepo(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    """Registered repository indexed into `cg` (disposable unlogged index cache)."""

    code_repo_id: Col[int] = pk()
    schema_version: Col[Int4] = col(default=CODEGRAPH_SCHEMA_VERSION)
    repo_key: Col[str] = col(unique=True)
    root_path: Col[str] = col()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Check(cls.repo_key != ""),
            Check(cls.schema_version > 0),
        )


class CodeWorkspace(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    """Workspace overlay (`main` is base; secondary workspaces store CoW deltas)."""

    code_workspace_id: Col[int] = pk()
    code_repo_id: Col[int] = fk(CodeRepo, on_delete=OnDelete.CASCADE)
    is_base: Col[bool] = col(default=False)
    name: Col[str] = col()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_repo_id, cls.name),
            Index(cls.code_repo_id, unique=True, where=cls.is_base),
            Check(cls.name != ""),
        )


class GraphFile(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    """Indexed source file metadata and content hash per workspace."""

    graph_file_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    size_bytes: Col[int] = col()
    mtime_ns: Col[int] = col()
    language_type_id: Col[LanguageType] = fk(
        LanguageType, on_delete=OnDelete.RESTRICT, options=_NO_AUTO_INDEX
    )
    is_tombstone: Col[bool] = col(default=False)
    file_path: Col[str] = col()
    content_hash: Col[str] = col()
    source_text: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(
                cls.code_workspace_id,
                cls.file_path,
                unique=True,
                include=(
                    cls.content_hash,
                    cls.size_bytes,
                    cls.mtime_ns,
                    cls.language_type_id,
                    cls.is_tombstone,
                ),
            ),
            Index(cls.code_workspace_id, cls.file_path, where=cls.is_tombstone),
            Check(cls.file_path != ""),
            Check(cls.size_bytes >= 0),
            Check(cls.mtime_ns >= 0),
            Check(~cls.is_tombstone | (cls.source_text == "")),
        )


class SymbolNode(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    """Canonical symbol node keyed by `(code_workspace_id, symbol_key)`."""

    symbol_node_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    node_kind_type_id: Col[NodeKindType] = fk(
        NodeKindType, on_delete=OnDelete.RESTRICT, options=_NO_AUTO_INDEX
    )
    language_type_id: Col[LanguageType] = fk(
        LanguageType, on_delete=OnDelete.RESTRICT, options=_NO_AUTO_INDEX
    )
    start_line: Col[Int4] = col()
    end_line: Col[Int4] = col()
    cognitive_complexity: Col[Int4 | None] = col(default=None)
    param_count: Col[Int4 | None] = col(default=None)
    hotspot_score: Col[Int4 | None] = col(default=None)
    is_exported: Col[bool] = col(default=True)
    file_path: Col[str] = col()
    symbol_key: Col[str] = col()
    name: Col[str] = col()
    qualified_name: Col[str] = col()
    signature: Col[str] = col(default="")
    metadata_json: Col[SymbolMeta | None] = jsonb(default=None)
    line_span: Col[Int4] = generated(mode=GeneratedMode.VIRTUAL)
    search_tsv: Col[TsVector] = generated(mode=GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        def _w(col_ref: Col[str], weight: str) -> Expr[str]:
            return func(
                "setweight",
                to_tsvector(col_ref, config="simple"),
                lit(weight),
                pg_type="tsvector",
                returns=str,
            )

        tsv = (
            _w(cls.name, "A")
            .concat(_w(cls.qualified_name, "B"))
            .concat(_w(cls.file_path, "C"))
            .concat(_w(cls.signature, "D"))
        )
        return (
            Generated(cls.line_span, cls.end_line - cls.start_line + 1),
            Generated(cls.search_tsv, tsv),
        )

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Unique(cls.code_workspace_id, cls.symbol_key),
            Index(cls.code_workspace_id, cls.name),
            Index(cls.code_workspace_id, cls.qualified_name),
            Index(cls.code_workspace_id, cls.file_path),
            Index(cls.search_tsv, using=IndexMethod.GIN),
            Index(
                Index.col(cls.name, opclass="gin_trgm_ops"),
                Index.col(cls.qualified_name, opclass="gin_trgm_ops"),
                Index.col(cls.file_path, opclass="gin_trgm_ops"),
                using=IndexMethod.GIN,
            ),
            Index(
                cls.code_workspace_id,
                cls.node_kind_type_id,
                where=cls.node_kind_type_id.in_any(
                    (
                        NodeKindType.PG_TABLE,
                        NodeKindType.PG_COLUMN,
                        NodeKindType.PG_CONSTRAINT,
                        NodeKindType.SQL_SHAPE,
                    )
                ),
            ),
            Index(
                cls.code_workspace_id,
                Index.desc(cls.hotspot_score),
                where=cls.hotspot_score.is_not_null(),
            ),
            Check(cls.file_path != ""),
            Check(cls.symbol_key != ""),
            Check(cls.name != ""),
            Check(cls.start_line >= 1),
            Check(cls.end_line >= cls.start_line),
            Check(cls.cognitive_complexity.is_null() | (cls.cognitive_complexity >= 0)),
            Check(cls.param_count.is_null() | (cls.param_count >= 0)),
            Check(cls.hotspot_score.is_null() | (cls.hotspot_score >= 0)),
        )


class SymbolEdge(Table, schema=CODEGRAPH_SCHEMA, unlogged=True):
    """Directed symbol relationship; `file_path` always tracks the source file for CoW swaps."""

    symbol_edge_id: Col[int] = pk()
    code_workspace_id: Col[int] = fk(CodeWorkspace, on_delete=OnDelete.CASCADE)
    edge_kind_type_id: Col[EdgeKindType] = fk(
        EdgeKindType, on_delete=OnDelete.RESTRICT, options=_NO_AUTO_INDEX
    )
    provenance_type_id: Col[ProvenanceType] = fk(
        ProvenanceType, on_delete=OnDelete.RESTRICT, options=_NO_AUTO_INDEX
    )
    line: Col[Int4] = col(default=1)
    confidence: Col[Int2] = col(default=100)
    file_path: Col[str] = col()
    source_key: Col[str] = col()
    target_key: Col[str] = col()
    detail: Col[str] = col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(
                cls.code_workspace_id,
                cls.source_key,
                cls.edge_kind_type_id,
                include=(cls.target_key, cls.line, cls.file_path),
            ),
            Index(
                cls.code_workspace_id,
                cls.target_key,
                cls.edge_kind_type_id,
                include=(cls.source_key, cls.line, cls.file_path),
            ),
            Index(cls.code_workspace_id, cls.file_path),
            Index(
                cls.code_workspace_id,
                cls.source_key,
                where=cls.edge_kind_type_id == EdgeKindType.USES_ESCAPE_HATCH,
            ),
            Check(cls.file_path != ""),
            Check(cls.source_key != ""),
            Check(cls.target_key != ""),
            Check(cls.line >= 0),
            Check((cls.confidence >= 0) & (cls.confidence <= 100)),
        )


class QueryLog(Table, schema=CODEGRAPH_SCHEMA):
    """Durable logged telemetry tracking tool usage, latency, and zero-hit misses."""

    query_log_id: Col[int] = pk()
    created_at: Col[datetime] = col(default=now(), server_managed=True)
    sync_ms: Col[Int4] = col(default=0)
    query_ms: Col[Int4] = col(default=0)
    files_synced: Col[Int4] = col(default=0)
    result_count: Col[Int4] = col(default=0)
    is_empty: Col[bool] = col(default=False)
    is_error: Col[bool] = col(default=False)
    repo_key: Col[str] = col()
    workspace: Col[str] = col()
    surface: Col[str] = col()
    tool_name: Col[str] = col()
    query_text: Col[str] = col(default="")
    total_ms: Col[Int4] = generated(mode=GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return (Generated(cls.total_ms, cls.sync_ms + cls.query_ms),)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return (
            Index(cls.repo_key, Index.desc(cls.created_at)),
            Check(cls.repo_key != ""),
            Check(cls.surface.in_any(("cli", "mcp"))),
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
)
