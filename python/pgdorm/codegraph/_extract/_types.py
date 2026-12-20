"""Shared enums and frozen DTOs for `pgdorm.codegraph._extract`."""

import hashlib
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

__all__ = [
    "EdgeKind",
    "ExistingFileMeta",
    "ExtractedEdge",
    "ExtractedFile",
    "ExtractedSymbol",
    "ExtractionResult",
    "IncrementalExtractionResult",
    "LanguageKind",
    "NodeKind",
    "ProvenanceKind",
    "SeedSymbol",
    "content_hash_sha256",
    "detect_language",
    "file_symbol_key",
]


class LanguageKind(IntEnum):
    PYTHON = 1
    RUST = 2
    MARKDOWN = 3


class NodeKind(IntEnum):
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


class EdgeKind(IntEnum):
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


class ProvenanceKind(IntEnum):
    AST = 1
    STRUCTURAL = 2
    FFI_BRIDGE = 3
    DOC_LINK = 4
    ORM_SCHEMA = 5
    TYPE_RESOLVED = 6
    RUNTIME_OBSERVED = 7
    HEURISTIC = 8


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractedFile:
    file_path: str
    language_id: int
    content_hash: str
    size_bytes: int
    mtime_ns: int
    source_text: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractedSymbol:
    file_path: str
    symbol_key: str
    kind_id: int
    language_id: int
    name: str
    qualified_name: str
    signature: str
    start_line: int
    end_line: int
    is_exported: bool = True
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractedEdge:
    file_path: str
    source_key: str
    target_key: str
    kind_id: int
    provenance_id: int
    line: int = 1
    confidence: int = 100
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractionResult:
    files: tuple[ExtractedFile, ...]
    symbols: tuple[ExtractedSymbol, ...]
    edges: tuple[ExtractedEdge, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class ExistingFileMeta:
    file_path: str
    content_hash: str
    size_bytes: int
    mtime_ns: int
    language_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class SeedSymbol:
    file_path: str
    symbol_key: str
    kind_id: int
    language_id: int
    name: str
    qualified_name: str
    schema_name: str = ""
    is_abstract_table: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class IncrementalExtractionResult:
    present_paths: frozenset[str]
    changed_files: tuple[ExtractedFile, ...]
    symbols: tuple[ExtractedSymbol, ...]
    edges: tuple[ExtractedEdge, ...]
    unchanged_count: int


_SUFFIX_LANGUAGES: dict[str, LanguageKind] = {
    ".py": LanguageKind.PYTHON,
    ".pyi": LanguageKind.PYTHON,
    ".rs": LanguageKind.RUST,
    ".md": LanguageKind.MARKDOWN,
}


def detect_language(path: Path | str) -> LanguageKind | None:
    return _SUFFIX_LANGUAGES.get(Path(path).suffix.lower())


def content_hash_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_symbol_key(file_path: str) -> str:
    return f"file:{file_path}"
