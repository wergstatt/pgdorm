"""Structural protocols and summary dataclasses for codegraph synchronization."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class FileRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def language_id(self) -> int: ...
    @property
    def content_hash(self) -> str: ...
    @property
    def size_bytes(self) -> int: ...
    @property
    def mtime_ns(self) -> int: ...
    @property
    def source_text(self) -> str: ...


class SymbolRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def symbol_key(self) -> str: ...
    @property
    def kind_id(self) -> int: ...
    @property
    def language_id(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def qualified_name(self) -> str: ...
    @property
    def signature(self) -> str: ...
    @property
    def start_line(self) -> int: ...
    @property
    def end_line(self) -> int: ...
    @property
    def is_exported(self) -> bool: ...
    @property
    def metadata(self) -> tuple[tuple[str, str | int | bool], ...]: ...
    @property
    def cognitive_complexity(self) -> int | None: ...
    @property
    def param_count(self) -> int | None: ...


class EdgeRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def source_key(self) -> str: ...
    @property
    def target_key(self) -> str: ...
    @property
    def kind_id(self) -> int: ...
    @property
    def provenance_id(self) -> int: ...
    @property
    def line(self) -> int: ...
    @property
    def confidence(self) -> int: ...
    @property
    def detail(self) -> str: ...


class ExtractionResultProto(Protocol):
    @property
    def files(self) -> Sequence[FileRecordProto]: ...
    @property
    def symbols(self) -> Sequence[SymbolRecordProto]: ...
    @property
    def edges(self) -> Sequence[EdgeRecordProto]: ...


class ExistingFileMetaProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def content_hash(self) -> str: ...
    @property
    def size_bytes(self) -> int: ...
    @property
    def mtime_ns(self) -> int: ...
    @property
    def language_id(self) -> int: ...


class SeedSymbolProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def symbol_key(self) -> str: ...
    @property
    def kind_id(self) -> int: ...
    @property
    def language_id(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def qualified_name(self) -> str: ...
    @property
    def schema_name(self) -> str: ...
    @property
    def is_abstract_table(self) -> bool: ...


class DeltaBatchProto(Protocol):
    @property
    def present_paths(self) -> frozenset[str]: ...
    @property
    def changed_files(self) -> Sequence[FileRecordProto]: ...
    @property
    def symbols(self) -> Sequence[SymbolRecordProto]: ...
    @property
    def edges(self) -> Sequence[EdgeRecordProto]: ...


class IncrementalExtractionResultProto(DeltaBatchProto, Protocol):
    @property
    def unchanged_count(self) -> int: ...


class IncrementalExtractorFn(Protocol):
    def __call__(
        self,
        root: Path,
        *,
        existing_files: Mapping[str, ExistingFileMetaProto],
        seed_symbols: Sequence[SeedSymbolProto] = (),
        paths: Sequence[str] | None = None,
    ) -> IncrementalExtractionResultProto: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class ExistingFileMetaSeed:
    """Lightweight metadata snapshot fed into an incremental extractor."""

    file_path: str
    content_hash: str
    size_bytes: int
    mtime_ns: int
    language_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class SeedSymbolSeed:
    """Lightweight symbol snapshot fed into an incremental extractor."""

    file_path: str
    symbol_key: str
    kind_id: int
    language_id: int
    name: str
    qualified_name: str
    schema_name: str = ""
    is_abstract_table: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DeltaBatch:
    """Incremental extraction delta payload passed to `sync_delta_extraction`."""

    present_paths: frozenset[str]
    changed_files: Sequence[FileRecordProto]
    symbols: Sequence[SymbolRecordProto]
    edges: Sequence[EdgeRecordProto]


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncStats:
    """Counters returned by `sync_extraction` and `sync_delta_extraction`."""

    workspace: str
    is_base: bool
    files_upserted: int
    files_tombstoned: int
    files_deleted: int
    files_unchanged: int
    symbols_written: int
    edges_written: int
