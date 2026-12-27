"""Python import statement resolution and `ImportCtx` helpers."""

import ast
from dataclasses import dataclass

from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge


@dataclass(frozen=True, kw_only=True, slots=True)
class ImportCtx:
    file_path: str
    module_name: str
    is_init: bool
    source_key: str
    aliases: dict[str, str]
    reexports: dict[str, str] | None
    star_imports: list[str] | None
    edges: list[ExtractedEdge]
    force_type_only: bool = False
    type_only_names: set[str] | None = None


def resolve_relative_module(module_name: str, is_init: bool, level: int, mod: str | None) -> str:
    if level <= 0:
        return mod or ""
    pkg_parts = module_name.split(".") if module_name else []
    if not is_init and pkg_parts:
        pkg_parts = pkg_parts[:-1]
    ascend = level - 1
    base_parts: list[str] = (
        []
        if ascend >= len(pkg_parts)
        else (pkg_parts[: len(pkg_parts) - ascend] if ascend else pkg_parts)
    )
    if mod:
        base_parts.extend(mod.split("."))
    return ".".join(p for p in base_parts if p)


def _import_edge_kind(ctx: ImportCtx, local: str) -> int:
    is_to = ctx.force_type_only or (
        ctx.type_only_names is not None and local in ctx.type_only_names
    )
    return int(EdgeKind.TYPE_ONLY_IMPORT if is_to else EdgeKind.IMPORTS)


def _process_plain_import(stmt: ast.Import, ctx: ImportCtx) -> None:
    for alias in stmt.names:
        local = alias.asname or alias.name.split(".", maxsplit=1)[0]
        ctx.aliases[local] = alias.name if alias.asname else local
        if ctx.is_init and ctx.reexports is not None and alias.asname:
            ctx.reexports[alias.asname] = alias.name
        ctx.edges.append(
            ExtractedEdge(
                file_path=ctx.file_path,
                source_key=ctx.source_key,
                target_key=f"py:{alias.name}",
                kind_id=_import_edge_kind(ctx, local),
                line=stmt.lineno,
            )
        )


def _process_star_alias(base_mod: str, lineno: int, ctx: ImportCtx) -> None:
    if not base_mod:
        return
    if ctx.star_imports is not None:
        ctx.star_imports.append(base_mod)
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=ctx.source_key,
            target_key=f"py:{base_mod}",
            kind_id=int(EdgeKind.IMPORTS),
            line=lineno,
        )
    )


def process_import_stmt(stmt: ast.Import | ast.ImportFrom, ctx: ImportCtx) -> None:
    if isinstance(stmt, ast.Import):
        _process_plain_import(stmt, ctx)
        return
    base_mod = resolve_relative_module(ctx.module_name, ctx.is_init, stmt.level, stmt.module)
    for alias in stmt.names:
        if alias.name == "*":
            _process_star_alias(base_mod, stmt.lineno, ctx)
            continue
        target = f"{base_mod}.{alias.name}" if base_mod else alias.name
        local = alias.asname or alias.name
        ctx.aliases[local] = target
        if ctx.is_init and ctx.reexports is not None:
            ctx.reexports[local] = target
        ctx.edges.append(
            ExtractedEdge(
                file_path=ctx.file_path,
                source_key=ctx.source_key,
                target_key=f"py:{target}",
                kind_id=_import_edge_kind(ctx, local),
                line=stmt.lineno,
            )
        )
