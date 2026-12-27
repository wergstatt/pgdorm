"""Core data structures and enums for the pure-stdlib CodeGraph extractor."""

import hashlib
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

_EXT_LANG: dict[str, int] = {
    ".py": 1,
    ".pyi": 1,
    ".rs": 2,
    ".md": 3,
}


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


class ProvenanceKind(IntEnum):
    AST = 1
    IMPORT_RESOLVED = 2
    FFI_ATTR = 3
    DOC_LINK = 4
    TYPE_RESOLVED = 5
    ORM_CONTRACT = 6
    SQL_TELEMETRY = 7
    HEURISTIC = 8


def detect_language(path: str | Path) -> LanguageKind | None:
    suffix = Path(path).suffix.lower()
    raw = _EXT_LANG.get(suffix)
    return LanguageKind(raw) if raw is not None else None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def make_file_record(
    file_path: str,
    language_id: int,
    source_text: str,
    *,
    mtime_ns: int = 0,
) -> ExtractedFile:
    raw = source_text.encode("utf-8", errors="replace")
    return ExtractedFile(
        file_path=file_path,
        language_id=language_id,
        content_hash=hashlib.sha256(raw).hexdigest(),
        size_bytes=len(raw),
        mtime_ns=mtime_ns,
        source_text=source_text,
    )


def make_file_symbol(
    file_path: str,
    language_id: int,
    source_text: str,
) -> ExtractedSymbol:
    end_line = max(1, len(source_text.splitlines()))
    return ExtractedSymbol(
        file_path=file_path,
        symbol_key=f"file:{file_path}",
        kind_id=int(NodeKind.FILE),
        language_id=language_id,
        name=Path(file_path).name,
        qualified_name=file_path,
        signature="",
        start_line=1,
        end_line=end_line,
        is_exported=True,
    )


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
    signature: str = ""
    start_line: int = 1
    end_line: int = 1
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
    provenance_id: int = int(ProvenanceKind.AST)
    line: int = 0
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
