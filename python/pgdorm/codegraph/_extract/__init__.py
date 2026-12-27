"""Pure-stdlib multi-language CodeGraph extractor facade."""

from pgdorm.codegraph._extract._discover import discover_source_files, discover_source_stats
from pgdorm.codegraph._extract._linker import (
    extract_changed_files,
    extract_incremental,
    extract_repository,
    scan_changed_files,
)
from pgdorm.codegraph._extract._md_extract import extract_markdown_file
from pgdorm.codegraph._extract._py_extract import extract_python_file
from pgdorm.codegraph._extract._rs_extract import extract_rust_file
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExistingFileMeta,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    IncrementalExtractionResult,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    SeedSymbol,
    detect_language,
)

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
    "detect_language",
    "discover_source_files",
    "discover_source_stats",
    "extract_changed_files",
    "extract_incremental",
    "extract_markdown_file",
    "extract_python_file",
    "extract_repository",
    "extract_rust_file",
    "scan_changed_files",
]
