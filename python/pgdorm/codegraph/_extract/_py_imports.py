"""Python static and `importlib.import_module` resolution helpers."""

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._py_semantics import (
    _attr_dotted,
    _resolve_dotted,
    collect_annotation_names,
)
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, ProvenanceKind, RepoState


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


def _extract_import_module_call(
    stmt: ast.stmt,
) -> tuple[str | None, ast.Call | None]:
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and isinstance(stmt.value, ast.Call)
    ):
        return stmt.targets[0].id, stmt.value
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and isinstance(stmt.value, ast.Call)
    ):
        return stmt.target.id, stmt.value
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        return None, stmt.value
    return None, None


def _extract_pkg_arg(call: ast.Call) -> ast.expr | None:
    if len(call.args) >= 2:
        return call.args[1]
    for kw in call.keywords:
        if kw.arg == "package":
            return kw.value
    return None


def _resolve_dynamic_target(call: ast.Call, ctx: ImportCtx) -> str | None:
    dotted = _attr_dotted(call.func)
    if dotted is None or _resolve_dotted(dotted, ctx.aliases) != "importlib.import_module":
        return None
    if not call.args or not isinstance(call.args[0], ast.Constant):
        return None
    raw_val = call.args[0].value
    if not isinstance(raw_val, str) or not raw_val.strip():
        return None
    raw_mod = raw_val.strip()
    if not raw_mod.startswith("."):
        return raw_mod
    pkg_expr = _extract_pkg_arg(call)
    pkg_is_lit = isinstance(pkg_expr, ast.Constant) and isinstance(pkg_expr.value, str)
    pkg_name = str(pkg_expr.value) if pkg_is_lit else ctx.module_name
    level = len(raw_mod) - len(raw_mod.lstrip("."))
    tail = raw_mod.lstrip(".") or None
    return resolve_relative_module(pkg_name, pkg_is_lit or ctx.is_init, level, tail) or None


def process_dynamic_import_stmt(stmt: ast.stmt, ctx: ImportCtx) -> bool:
    local, call = _extract_import_module_call(stmt)
    if call is None:
        return False
    target = _resolve_dynamic_target(call, ctx)
    if not target:
        return False
    if local is not None:
        ctx.aliases[local] = target
        if ctx.is_init and ctx.reexports is not None:
            ctx.reexports[local] = target
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=ctx.source_key,
            target_key=f"py:{target}",
            kind_id=int(EdgeKind.IMPORTS),
            line=stmt.lineno,
        )
    )
    return True


def collect_type_ref_edges(
    ann_nodes: Sequence[ast.expr | None],
    *,
    file_path: str,
    source_key: str,
    aliases: Mapping[str, str],
    local_symbols: Mapping[str, str],
) -> list[ExtractedEdge]:
    seen: set[str] = set()
    out: list[ExtractedEdge] = []
    for node in ann_nodes:
        for dotted, lineno in collect_annotation_names(node):
            head = dotted.split(".", maxsplit=1)[0]
            if head in aliases:
                tkey = f"py:{_resolve_dotted(dotted, aliases)}"
            elif dotted in local_symbols:
                tkey = local_symbols[dotted]
            else:
                continue
            if tkey not in seen:
                seen.add(tkey)
                out.append(
                    ExtractedEdge(
                        file_path=file_path,
                        source_key=source_key,
                        target_key=tkey,
                        kind_id=int(EdgeKind.REFERENCES),
                        provenance_id=int(ProvenanceKind.TYPE_RESOLVED),
                        line=lineno,
                    )
                )
    return out


def child_statement_blocks(stmt: ast.stmt) -> list[ast.stmt]:
    if isinstance(stmt, ast.If):
        return [*stmt.body, *stmt.orelse]
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        return [
            *stmt.body,
            *stmt.orelse,
            *stmt.finalbody,
            *(s for h in stmt.handlers for s in h.body),
        ]
    if isinstance(stmt, ast.Match):
        return [s for case in stmt.cases for s in case.body]
    return []


def collect_fixture_param_edges(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    file_path: str,
    sym_key: str,
) -> list[ExtractedEdge]:
    return [
        ExtractedEdge(
            file_path=file_path,
            source_key=sym_key,
            target_key=f"py_fixture:{arg.arg}",
            kind_id=int(EdgeKind.CALLS),
            provenance_id=int(ProvenanceKind.AST),
            line=fn.lineno,
            detail="pytest_fixture",
        )
        for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
        if arg.arg not in ("self", "cls")
    ]


def resolve_fixture_target(file_path: str, fixture_name: str, st: RepoState) -> str | None:
    if (hit := st.py_fixtures.get((file_path, fixture_name))) is not None:
        return hit
    parts = Path(file_path).parent.parts
    for depth in range(len(parts), -1, -1):
        prefix = "/".join(parts[:depth])
        conftest = f"{prefix}/conftest.py" if prefix else "conftest.py"
        if (hit := st.py_fixtures.get((conftest, fixture_name))) is not None:
            return hit
    return None


def resolve_pg_target(raw_target: str, st: RepoState) -> str | None:
    if raw_target.startswith("pg_table:"):
        sch, _, tbl = raw_target[len("pg_table:") :].rpartition(".")
        return st.pg_table_by_sql_name.get((sch, tbl)) or st.pg_table_by_sql_name.get(("", tbl))
    tbl_part, _, col = raw_target[len("pg_col:") :].rpartition(".")
    sch, _, tbl = tbl_part.rpartition(".")
    tkey = st.pg_table_by_sql_name.get((sch, tbl)) or st.pg_table_by_sql_name.get(("", tbl))
    ckey = f"{tkey}.{col}" if tkey is not None else ""
    return ckey if ckey in st.py_sym_keys else None
