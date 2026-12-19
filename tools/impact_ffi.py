"""PyO3 FFI export parser and bidirectional bridge for `tools/impact.py`.

Parses `crates/pgdorm-py/src/**/*.rs` for `#[pyclass(name = "...")]`, `#[pymethods]`,
`#[pyfunction]`, `#[pyo3(name = "...")]`, and `create_exception!(...)` declarations so
renamed Rust<->Python FFI symbols (e.g. `PyPool` <-> `RustPool`) bridge accurately in
both directions, with an AST fallback for `python/pgdorm/_pgdorm.pyi`.
"""

import ast
import json
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

PYI_PATH = "python/pgdorm/_pgdorm.pyi"
PYO3_PREFIX = "crates/pgdorm-py/src/"
MIN_FFI_NAME_LEN = 3

_ATTR_NAME_RE = re.compile(r'\bname\s*=\s*"([^"]+)"')
_STRUCT_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum)\s+([A-Za-z_]\w*)\b")
_FN_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)\b"
)
_IMPL_RE = re.compile(r"^impl(?:<[^>]*>)?\s+(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)(?:<[^>]*>)?\s*\{")
_CREATE_EXC_RE = re.compile(r"\bcreate_exception!\s*\(\s*[^,]+,\s*([A-Za-z_]\w*)\s*,")
_PY_CALLER_PREFIXES = ("python/", "tests/", "tools/", "examples/", "bench/")
_SYMBOL_KINDS_JSON = json.dumps(
    ["class", "enum", "function", "method", "struct", "trait", "type_alias", "variable"]
)

_SQL_BY_ID = (
    "SELECT id, name, qualified_name, file_path FROM nodes "
    "WHERE id IN (SELECT value FROM json_each(?)) AND kind NOT IN ('file', 'import')",
    "SELECT id, name, name, file_path FROM nodes "
    "WHERE id IN (SELECT value FROM json_each(?)) AND kind NOT IN ('file', 'import')",
)
_SQL_BY_PREFIX = (
    "SELECT id, name, qualified_name, file_path FROM nodes "
    "WHERE instr(file_path, ?) = 1 AND (qualified_name IN (SELECT value FROM json_each(?)) "
    "OR name IN (SELECT value FROM json_each(?))) AND kind != 'import'",
    "SELECT id, name, name, file_path FROM nodes "
    "WHERE instr(file_path, ?) = 1 AND name IN (SELECT value FROM json_each(?)) "
    "AND kind != 'import'",
)
_SQL_BY_FILE = (
    "SELECT id, name, qualified_name, file_path FROM nodes "
    "WHERE file_path IN (SELECT value FROM json_each(?)) "
    "AND kind IN (SELECT value FROM json_each(?))",
    "SELECT id, name, name, file_path FROM nodes "
    "WHERE file_path IN (SELECT value FROM json_each(?)) "
    "AND kind IN (SELECT value FROM json_each(?))",
)
_SQL_FWD_PYI = (
    "SELECT DISTINCT t.qualified_name, s.file_path "
    "FROM edges e JOIN nodes s ON s.id = e.source JOIN nodes t ON t.id = e.target "
    "WHERE e.source IN (SELECT value FROM json_each(?)) "
    "AND t.file_path = ? AND e.kind != 'imports' AND t.kind != 'import'",
    "SELECT DISTINCT t.name, s.file_path "
    "FROM edges e JOIN nodes s ON s.id = e.source JOIN nodes t ON t.id = e.target "
    "WHERE e.source IN (SELECT value FROM json_each(?)) "
    "AND t.file_path = ? AND e.kind != 'imports' AND t.kind != 'import'",
)
_SQL_UNRES_REF = (
    "SELECT DISTINCT from_node_id, reference_name, file_path FROM unresolved_refs "
    "WHERE reference_kind != 'imports' AND reference_name IN (SELECT value FROM json_each(?))"
)
_SQL_UNRES_FILE = (
    "SELECT DISTINCT reference_name, file_path FROM unresolved_refs "
    "WHERE file_path IN (SELECT value FROM json_each(?)) AND reference_kind != 'imports'"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class FfiHop:
    symbol: str
    from_path: str
    to_path: str


@dataclass(frozen=True, kw_only=True, slots=True)
class NodeRec:
    node_id: str
    name: str
    qname: str
    file_path: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DbSchema:
    has_qualified_name: bool
    has_unresolved_refs: bool
    has_pyi_nodes: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class PyO3ExportIndex:
    rs_to_py: dict[str, str]
    py_to_rs: dict[str, str]
    exceptions_by_file: dict[str, tuple[str, ...]]
    exception_file: dict[str, str]


@dataclass(frozen=True, kw_only=True, slots=True)
class FfiBridgeCtx:
    con: sqlite3.Connection
    schema: DbSchema
    ffi: PyO3ExportIndex
    pyi_symbols: frozenset[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ExportAcc:
    classes: dict[str, str] = field(default_factory=dict)
    methods: list[tuple[str, str, str]] = field(default_factory=list)
    fns: dict[str, str] = field(default_factory=dict)
    excs: dict[str, tuple[str, ...]] = field(default_factory=dict)


def inspect_db_schema(con: sqlite3.Connection) -> DbSchema:
    cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    has_pyi = con.execute("SELECT 1 FROM nodes WHERE file_path = ? LIMIT 1", (PYI_PATH,)).fetchone()
    return DbSchema(
        has_qualified_name="qualified_name" in cols,
        has_unresolved_refs="unresolved_refs" in tables,
        has_pyi_nodes=has_pyi is not None,
    )


def _collect_attr(lines: Sequence[str], idx: int) -> tuple[str, int]:
    parts, depth = [lines[idx]], lines[idx].count("[") - lines[idx].count("]")
    while depth > 0 and idx + 1 < len(lines):
        idx += 1
        parts.append(lines[idx])
        depth += lines[idx].count("[") - lines[idx].count("]")
    return " ".join(p.strip() for p in parts), idx


def _parse_pymethods(lines: Sequence[str], start: int, impl_ty: str, acc: _ExportAcc) -> int:
    depth, idx, pending = lines[start].count("{") - lines[start].count("}"), start + 1, None
    while idx < len(lines) and depth > 0:
        s = lines[idx].strip()
        if depth == 1 and s.startswith("#["):
            attr, idx = _collect_attr(lines, idx)
            if attr.startswith("#[pyo3(") and (m := _ATTR_NAME_RE.search(attr)):
                pending = m.group(1)
        elif depth == 1 and s and not s.startswith("//"):
            if m := _FN_RE.match(s):
                acc.methods.append((impl_ty, m.group(1), pending or m.group(1)))
            pending = None
        depth += lines[idx].count("{") - lines[idx].count("}")
        idx += 1
    return idx - 1


def _handle_top_attr(
    attr: str, kind: str | None, name: str | None
) -> tuple[str | None, str | None]:
    found = m.group(1) if (m := _ATTR_NAME_RE.search(attr)) else None
    if attr.startswith("#[pyclass"):
        return "pyclass", found
    if attr.startswith("#[pyfunction"):
        return "pyfunction", found or name
    if attr.startswith("#[pymethods"):
        return "pymethods", None
    if attr.startswith("#[pyo3("):
        return kind, found or name
    return kind, name


def _record_item(
    kind: str | None, name: str | None, lines: Sequence[str], idx: int, acc: _ExportAcc
) -> int:
    stripped = lines[idx].strip()
    if kind == "pyclass" and (m := _STRUCT_RE.match(stripped)):
        acc.classes[m.group(1)] = name or m.group(1)
    elif kind == "pyfunction" and (m := _FN_RE.match(stripped)):
        acc.fns[m.group(1)] = name or m.group(1)
    elif kind == "pymethods" and (m := _IMPL_RE.match(stripped)):
        return _parse_pymethods(lines, idx, m.group(1), acc)
    return idx


def _scan_rust_file(text: str, rel_path: str, acc: _ExportAcc) -> None:
    if excs := tuple(dict.fromkeys(_CREATE_EXC_RE.findall(text))):
        acc.excs[rel_path] = excs
    lines, kind, name, idx = text.splitlines(), None, None, 0
    while idx < len(lines):
        s = lines[idx].strip()
        if not s or s.startswith("//"):
            idx += 1
            continue
        if s.startswith("#["):
            attr, idx = _collect_attr(lines, idx)
            kind, name = _handle_top_attr(attr, kind, name)
        else:
            idx = _record_item(kind, name, lines, idx, acc)
            kind, name = None, None
        idx += 1


def parse_pyo3_exports(root: Path) -> PyO3ExportIndex:
    """Parse PyO3 class/method/function/exception exports from `crates/pgdorm-py/src/`."""
    src_dir, acc = root / PYO3_PREFIX, _ExportAcc()
    if src_dir.is_dir():
        for rs in sorted(src_dir.rglob("*.rs")):
            _scan_rust_file(rs.read_text(encoding="utf-8"), rs.relative_to(root).as_posix(), acc)
    rs_to_py = {
        **acc.classes,
        **acc.fns,
        **{f"{rc}::{rf}": f"{acc.classes.get(rc, rc)}::{pf}" for rc, rf, pf in acc.methods},
    }
    return PyO3ExportIndex(
        rs_to_py=rs_to_py,
        py_to_rs={py: rs for rs, py in rs_to_py.items()},
        exceptions_by_file=acc.excs,
        exception_file={exc: fp for fp, excs in acc.excs.items() for exc in excs},
    )


def parse_pyi_symbols(root: Path) -> frozenset[str]:
    """AST fallback extracting public classes, methods, and functions from `_pgdorm.pyi`."""
    pyi_file = root / PYI_PATH
    if not pyi_file.is_file():
        return frozenset()
    tree = ast.parse(pyi_file.read_text(encoding="utf-8"), filename=PYI_PATH)
    symbols: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef) and not stmt.name.startswith("_"):
            symbols.add(stmt.name)
            symbols.update(
                f"{stmt.name}::{it.name}"
                for it in stmt.body
                if isinstance(it, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not (it.name.startswith("__") and it.name.endswith("__"))
            )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and not stmt.name.startswith(
            "_"
        ):
            symbols.add(stmt.name)
    return frozenset(symbols)


def _to_nodes(rows: Iterable[tuple[str, str, str, str]]) -> list[NodeRec]:
    return [NodeRec(node_id=i, name=n, qname=q, file_path=p) for i, n, q, p in rows]


def _hop(src_sym: str, dst_sym: str, src_path: str, dst_path: str) -> FfiHop:
    sym = src_sym if src_sym == dst_sym else f"{src_sym} -> {dst_sym}"
    return FfiHop(symbol=sym, from_path=src_path, to_path=dst_path)


def _ref_variants(py_sym: str) -> tuple[str, ...]:
    dot = py_sym.replace("::", ".")
    return (dot, f"pg.{dot}", f"_pgdorm.{dot}", f"pg._pgdorm.{dot}")


def _query_by_prefix(ctx: FfiBridgeCtx, prefix: str, names: Iterable[str]) -> list[NodeRec]:
    nj = json.dumps(sorted(names))
    if ctx.schema.has_qualified_name:
        return _to_nodes(ctx.con.execute(_SQL_BY_PREFIX[0], (prefix, nj, nj)))
    return _to_nodes(ctx.con.execute(_SQL_BY_PREFIX[1], (prefix, nj)))


def _rs_targets(
    visited: dict[str, NodeRec], files: Sequence[str], ffi: PyO3ExportIndex
) -> dict[str, tuple[str, str]]:
    targets: dict[str, tuple[str, str]] = {}
    for n in visited.values():
        if not n.file_path.startswith(PYO3_PREFIX):
            continue
        if py := ffi.rs_to_py.get(n.qname):
            targets.setdefault(py, (n.qname, n.file_path))
        elif py := ffi.rs_to_py.get(n.name):
            targets.setdefault(py, (n.name, n.file_path))
        elif len(n.name) >= MIN_FFI_NAME_LEN and not n.name.startswith("__"):
            targets.setdefault(n.name, (n.name, n.file_path))
    for fp in sorted(set(files) | {n.file_path for n in visited.values()}):
        for exc in ffi.exceptions_by_file.get(fp, ()):
            targets.setdefault(exc, (exc, fp))
    return targets


def _py_unres_callers(
    ctx: FfiBridgeCtx, targets: dict[str, tuple[str, str]], visited: dict[str, NodeRec]
) -> tuple[list[NodeRec], set[FfiHop]]:
    if not ctx.schema.has_unresolved_refs or not targets:
        return [], set()
    vmap = {v: sym for sym in targets for v in _ref_variants(sym)}
    rows = ctx.con.execute(_SQL_UNRES_REF, (json.dumps(sorted(vmap)),)).fetchall()
    cids = sorted(
        {f for f, _r, p in rows if p.startswith(_PY_CALLER_PREFIXES) and f not in visited}
    )
    if not cids:
        return [], set()
    sql = _SQL_BY_ID[0 if ctx.schema.has_qualified_name else 1]
    by_id = {r.node_id: r for r in _to_nodes(ctx.con.execute(sql, (json.dumps(cids),)))}
    nodes, hops = list[NodeRec](), set[FfiHop]()
    for fid, ref, _fp in rows:
        if (rec := by_id.get(fid)) is not None:
            nodes.append(rec)
            py_sym = vmap[ref]
            rs_sym, from_path = targets[py_sym]
            hops.add(_hop(rs_sym, py_sym, from_path, PYI_PATH))
    return nodes, hops


def bridge_rust_to_python(
    ctx: FfiBridgeCtx, files: Sequence[str], visited: dict[str, NodeRec]
) -> tuple[list[NodeRec], list[FfiHop]]:
    """Bridge visited `crates/pgdorm-py/src/` symbols to `_pgdorm.pyi` and Python callers."""
    targets = _rs_targets(visited, files, ctx.ffi)
    if not targets:
        return [], []
    nodes, hops = dict[str, NodeRec](), set[FfiHop]()
    if ctx.schema.has_pyi_nodes:
        for rec in _query_by_prefix(ctx, PYI_PATH, targets):
            py_sym = rec.qname if rec.qname in targets else rec.name
            if py_sym in targets and rec.node_id not in visited:
                nodes[rec.node_id] = rec
                rs_sym, from_path = targets[py_sym]
                hops.add(_hop(rs_sym, py_sym, from_path, PYI_PATH))
    unres_nodes, unres_hops = _py_unres_callers(ctx, targets, visited)
    for rec in unres_nodes:
        nodes.setdefault(rec.node_id, rec)
    return list(nodes.values()), list(hops | unres_hops)


def _direct_pyi_seeds(
    ctx: FfiBridgeCtx, seeds: Sequence[NodeRec], files: Sequence[str]
) -> dict[str, str]:
    targets = {
        (n.qname if ctx.schema.has_qualified_name else n.name): PYI_PATH
        for n in seeds
        if n.file_path == PYI_PATH
        and not n.name.startswith("_")
        and len(n.name) >= MIN_FFI_NAME_LEN
    }
    if PYI_PATH in files and not ctx.schema.has_pyi_nodes:
        targets.update(dict.fromkeys(sorted(ctx.pyi_symbols), PYI_PATH))
    return targets


def _edge_pyi_targets(ctx: FfiBridgeCtx, seeds: Sequence[NodeRec]) -> dict[str, str]:
    if (
        not (py_ids := [n.node_id for n in seeds if n.file_path.endswith(".py")])
        or not ctx.schema.has_pyi_nodes
    ):
        return {}
    sql = _SQL_FWD_PYI[0 if ctx.schema.has_qualified_name else 1]
    return {
        q: p
        for q, p in ctx.con.execute(sql, (json.dumps(py_ids), PYI_PATH))
        if not q.startswith("_")
    }


def _unres_pyi_targets(ctx: FfiBridgeCtx, files: Sequence[str]) -> dict[str, str]:
    if (
        not (py_files := sorted({f for f in files if f.endswith(".py")}))
        or not ctx.schema.has_unresolved_refs
    ):
        return {}
    known = {*ctx.ffi.py_to_rs, *ctx.ffi.exception_file, *ctx.pyi_symbols}
    variants = {v: s for s in known for v in _ref_variants(s)}
    return {
        m: src
        for ref, src in ctx.con.execute(_SQL_UNRES_FILE, (json.dumps(py_files),))
        if (m := variants.get(ref)) is not None
    }


def _translate_py_to_rs(py_sym: str, ffi: PyO3ExportIndex) -> tuple[str | None, str | None]:
    if rs := ffi.py_to_rs.get(py_sym):
        return rs, None
    if exc := ffi.exception_file.get(py_sym):
        return None, exc
    return (
        (py_sym, None)
        if len(py_sym) >= MIN_FFI_NAME_LEN and not py_sym.startswith("_")
        else (None, None)
    )


def _rs_symbol_nodes(
    ctx: FfiBridgeCtx, rs_map: dict[str, tuple[str, str]], seen_ids: set[str], hops: set[FfiHop]
) -> list[NodeRec]:
    if not rs_map:
        return []
    nodes: list[NodeRec] = []
    for rec in _query_by_prefix(ctx, PYO3_PREFIX, rs_map):
        rs_sym = rec.qname if rec.qname in rs_map else rec.name
        if rs_sym in rs_map and rec.node_id not in seen_ids:
            seen_ids.add(rec.node_id)
            nodes.append(rec)
            py_sym, origin = rs_map[rs_sym]
            hops.add(_hop(py_sym, rs_sym, origin, rec.file_path))
    return nodes


def _rs_exc_nodes(
    ctx: FfiBridgeCtx,
    exc_files: dict[str, list[tuple[str, str]]],
    seen_ids: set[str],
    hops: set[FfiHop],
) -> list[NodeRec]:
    if not exc_files:
        return []
    sql = _SQL_BY_FILE[0 if ctx.schema.has_qualified_name else 1]
    rows = _to_nodes(ctx.con.execute(sql, (json.dumps(sorted(exc_files)), _SYMBOL_KINDS_JSON)))
    nodes = [r for r in rows if r.node_id not in seen_ids]
    seen_ids.update(r.node_id for r in nodes)
    for ef, items in sorted(exc_files.items()):
        hops.update(FfiHop(symbol=s, from_path=o, to_path=ef) for s, o in items)
    return nodes


def bridge_python_to_rust(
    ctx: FfiBridgeCtx, seeds: Sequence[NodeRec], files: Sequence[str], visited: dict[str, NodeRec]
) -> tuple[list[NodeRec], list[FfiHop]]:
    """Bridge Python seeds / `_pgdorm.pyi` symbols to `crates/pgdorm-py/src/` Rust nodes."""
    py_targets = _direct_pyi_seeds(ctx, seeds, files)
    for extra in (_edge_pyi_targets(ctx, seeds), _unres_pyi_targets(ctx, files)):
        for sym, origin in extra.items():
            py_targets.setdefault(sym, origin)
    if not py_targets:
        return [], []
    rs_map, exc_files = dict[str, tuple[str, str]](), dict[str, list[tuple[str, str]]]()
    for py_sym, origin in py_targets.items():
        rs_sym, exc_file = _translate_py_to_rs(py_sym, ctx.ffi)
        if rs_sym is not None:
            rs_map.setdefault(rs_sym, (py_sym, origin))
        if exc_file is not None:
            exc_files.setdefault(exc_file, []).append((py_sym, origin))
    seen_ids, hops = set(visited), set[FfiHop]()
    rn = _rs_symbol_nodes(ctx, rs_map, seen_ids, hops)
    en = _rs_exc_nodes(ctx, exc_files, seen_ids, hops)
    return rn + en, list(hops)


def iter_pyi_fallback_callers(ctx: FfiBridgeCtx, visited: dict[str, NodeRec]) -> list[NodeRec]:
    if not ctx.schema.has_unresolved_refs:
        return []
    return _py_unres_callers(ctx, {s: (s, PYI_PATH) for s in ctx.pyi_symbols}, visited)[0]
