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


class EdgeKind(IntEnum):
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


class ProvenanceKind(IntEnum):
    AST = 1
    STRUCTURAL = 2
    FFI_BRIDGE = 3
    DOC_LINK = 4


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


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtractedEdge:
    file_path: str
    source_key: str
    target_key: str
    kind_id: int
    provenance_id: int
    line: int = 1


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
