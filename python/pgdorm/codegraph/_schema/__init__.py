"""CodeGraph PostgreSQL schema (`_pgdc`), type tables, and typed metadata facade."""

from pgdorm.codegraph._schema._meta import (
    BASE_WORKSPACE,
    CODEGRAPH_SCHEMA,
    CODEGRAPH_SCHEMA_VERSION,
    ENV_DSN_VAR,
    ENV_WORKSPACE_VAR,
    SymbolMeta,
    symbol_meta_from_raw,
    symbol_meta_to_sparse_dict,
)
from pgdorm.codegraph._schema._tables import (
    CODEGRAPH_REGISTRY,
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    GraphFile,
    LanguageType,
    NodeKindType,
    ProvenanceType,
    QueryLog,
    SymbolEdge,
    SymbolNode,
)

__all__ = [
    "BASE_WORKSPACE",
    "CODEGRAPH_REGISTRY",
    "CODEGRAPH_SCHEMA",
    "CODEGRAPH_SCHEMA_VERSION",
    "ENV_DSN_VAR",
    "ENV_WORKSPACE_VAR",
    "CodeRepo",
    "CodeWorkspace",
    "EdgeKindType",
    "GraphFile",
    "LanguageType",
    "NodeKindType",
    "ProvenanceType",
    "QueryLog",
    "SymbolEdge",
    "SymbolMeta",
    "SymbolNode",
    "symbol_meta_from_raw",
    "symbol_meta_to_sparse_dict",
]
