"""Shared fixture builders for CodeGraph unit tests."""

import pgdorm.codegraph as cg


def _sym(
    name: str,
    *,
    path: str = "python/pkg/mod.py",
    kind: str = "FUNCTION",
    qname: str | None = None,
    sig: str = "() -> None",
    start: int = 1,
    edge_kind: str = "",
    line: int = 0,
) -> cg.SymbolMatch:
    return cg.SymbolMatch(
        symbol_key=f"{path}::{qname or name}",
        name=name,
        qualified_name=qname or f"pkg.{name}",
        kind=kind,
        language="PYTHON",
        file_path=path,
        start_line=start,
        end_line=start + 2,
        signature=sig,
        is_exported=True,
        edge_kind=edge_kind,
        line=line,
    )
