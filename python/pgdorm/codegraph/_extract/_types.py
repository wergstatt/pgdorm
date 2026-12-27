"""Core data structures and enums for the pure-stdlib CodeGraph extractor."""

import hashlib
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path

_EXT_LANG: dict[str, int] = {
    ".py": 1,
    ".pyi": 1,
    ".md": 2,
}


class LanguageKind(IntEnum):
    PYTHON = 1
    MARKDOWN = 2


class NodeKind(IntEnum):
    FILE = 1
    MODULE = 2
    CLASS = 3
    ENUM = 4
    FUNCTION = 5
    METHOD = 6
    VARIABLE = 7
    TYPE_ALIAS = 8
    PG_TABLE = 9
    DOC_SECTION = 10
    PG_COLUMN = 11
    PG_CONSTRAINT = 12
    ENTRYPOINT = 13
    SQL_SHAPE = 14


class EdgeKind(IntEnum):
    CONTAINS = 1
    IMPORTS = 2
    CALLS = 3
    EXTENDS = 4
    INSTANTIATES = 5
    REFERENCES = 6
    READS_TABLE = 7
    DOCUMENTS = 8
    WRITES_TABLE = 9
    READS_COLUMN = 10
    WRITES_COLUMN = 11
    FK_REFERENCES = 12
    REGISTERS_IN = 13
    WITHIN_CONTEXT = 14
    USES_ESCAPE_HATCH = 15
    EXECUTES_SQL_SHAPE = 16
    TYPE_ONLY_IMPORT = 17


class ProvenanceKind(IntEnum):
    AST = 1
    IMPORT_RESOLVED = 2
    DOC_LINK = 3
    TYPE_RESOLVED = 4
    ORM_CONTRACT = 5
    SQL_TELEMETRY = 6
    HEURISTIC = 7


def detect_language(path: str | Path) -> LanguageKind | None:
    suffix = Path(path).suffix.lower()
    raw = _EXT_LANG.get(suffix)
    return LanguageKind(raw) if raw is not None else None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def camel_to_snake(name: str) -> str:
    out: list[str] = []
    for idx, ch in enumerate(name):
        if (
            ch.isupper()
            and idx > 0
            and (name[idx - 1].islower() or (idx + 1 < len(name) and name[idx + 1].islower()))
        ):
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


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
    is_fixture: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class IncrementalExtractionResult:
    present_paths: frozenset[str]
    changed_files: tuple[ExtractedFile, ...]
    symbols: tuple[ExtractedSymbol, ...]
    edges: tuple[ExtractedEdge, ...]
    unchanged_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class RepoState:
    root: Path
    py_roots: tuple[str, ...]
    py_symbols: dict[str, str] = field(default_factory=dict)
    py_sym_keys: set[str] = field(default_factory=set)
    py_modules: dict[str, str] = field(default_factory=dict)
    py_reexports: dict[str, dict[str, str]] = field(default_factory=dict)
    py_star_reexports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    py_exports: dict[str, frozenset[str]] = field(default_factory=dict)
    py_seed_exports: dict[str, set[str]] = field(default_factory=dict)
    py_file_stars: dict[str, tuple[str, ...]] = field(default_factory=dict)
    api_short_names: dict[str, str | None] = field(default_factory=dict)
    unique_methods: dict[str, str | None] = field(default_factory=dict)
    py_fixtures: dict[tuple[str, str], str] = field(default_factory=dict)
    pg_table_by_sql_name: dict[tuple[str, str], str] = field(default_factory=dict)
    doc_anchors: dict[tuple[str, str], str] = field(default_factory=dict)
    file_symbols: dict[str, str] = field(default_factory=dict)
    file_symbol_names: dict[tuple[str, str], str] = field(default_factory=dict)
    abstract_tables: dict[str, str] = field(default_factory=dict)
    concrete_tables: dict[str, str] = field(default_factory=dict)
    class_bases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    class_files: dict[str, str] = field(default_factory=dict)
    class_schema_override: dict[str, str] = field(default_factory=dict)
    class_is_abstract: set[str] = field(default_factory=set)
