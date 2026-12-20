"""Wheel-free loader for the pure-stdlib `pgdorm.codegraph._extract` layer.

Tier-0 CI jobs (`python-lint`, `docs-check`) run with `uv sync --no-install-project --no-build`,
where neither the editable `pgdorm` package nor the compiled `_pgdorm` Rust extension exists.
`pgdorm.codegraph._extract` is 100% pure Python stdlib (enforced by `import-linter`), so when
`pgdorm` is unavailable we temporarily register lightweight namespace stubs for `pgdorm` and
`pgdorm.codegraph`, import `pgdorm.codegraph._extract`, and restore `sys.modules`.
"""

import importlib
import sys
import types
from pathlib import Path

__all__ = [
    "EdgeKind",
    "ExtractedEdge",
    "ExtractedFile",
    "ExtractedSymbol",
    "ExtractionResult",
    "NodeKind",
    "extract_repository",
]

REPO_ROOT = Path(__file__).resolve().parent.parent
_PKG_DIR = REPO_ROOT / "python" / "pgdorm"


def _ensure_extract_loaded() -> tuple[bool, bool]:
    try:
        importlib.import_module("pgdorm.codegraph._extract")
    except ModuleNotFoundError:
        had_pg = "pgdorm" in sys.modules
        had_cg = "pgdorm.codegraph" in sys.modules
        pg_stub = types.ModuleType("pgdorm")
        pg_stub.__path__ = [str(_PKG_DIR)]
        cg_stub = types.ModuleType("pgdorm.codegraph")
        cg_stub.__path__ = [str(_PKG_DIR / "codegraph")]
        sys.modules.setdefault("pgdorm", pg_stub)
        sys.modules.setdefault("pgdorm.codegraph", cg_stub)
        importlib.import_module("pgdorm.codegraph._extract")
        return (not had_pg, not had_cg)
    return (False, False)


_drop_pg, _drop_cg = _ensure_extract_loaded()
try:
    from pgdorm.codegraph._extract import (
        EdgeKind,
        ExtractedEdge,
        ExtractedFile,
        ExtractedSymbol,
        ExtractionResult,
        NodeKind,
        extract_repository,
    )
finally:
    if _drop_cg:
        sys.modules.pop("pgdorm.codegraph", None)
    if _drop_pg:
        sys.modules.pop("pgdorm", None)
