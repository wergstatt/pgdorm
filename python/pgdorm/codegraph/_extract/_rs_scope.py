"""Rust crate-DAG scoping, `pub use` re-export chasing, and cross-file impl resolution."""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from pgdorm.codegraph._extract._rs_extract import RustFileDetails
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, NodeKind

_MAX_REEXPORT_DEPTH = 6


def crate_name_for_path(file_path: str) -> str:
    parts = file_path.replace("\\", "/").split("/")
    if len(parts) >= 3 and parts[0] == "crates" and parts[1]:
        return parts[1].replace("-", "_")
    return ""


def _parse_cargo_crate(toml_path: Path) -> tuple[str, frozenset[str]] | None:
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return None
    pkg = data.get("package")
    pkg_name = pkg.get("name") if isinstance(pkg, dict) else None
    if not isinstance(pkg_name, str):
        return None
    crate_name = pkg_name.replace("-", "_")
    raw_deps = data.get("dependencies")
    dep_names = (
        frozenset(k.replace("-", "_") for k in raw_deps if isinstance(k, str))
        if isinstance(raw_deps, dict)
        else frozenset()
    )
    return crate_name, dep_names


def load_crate_deps(root: Path) -> dict[str, frozenset[str]]:
    crates_dir = root / "crates"
    if not crates_dir.is_dir():
        return {}
    deps_map: dict[str, frozenset[str]] = {}
    for toml_path in sorted(crates_dir.glob("*/Cargo.toml")):
        parsed = _parse_cargo_crate(toml_path)
        if parsed is not None:
            deps_map[parsed[0]] = parsed[1]
    return deps_map


def _record_short_name(
    shorts: dict[str, str | None],
    name: str,
    symbol_key: str,
    kind_id: int,
) -> None:
    if kind_id in (int(NodeKind.MODULE), int(NodeKind.FILE)):
        return
    if name not in shorts:
        shorts[name] = symbol_key
    elif shorts[name] != symbol_key:
        shorts[name] = None


@dataclass(frozen=True, kw_only=True, slots=True)
class RustScopeIndex:
    crate_deps: dict[str, frozenset[str]] = field(default_factory=dict)
    crate_symbols: dict[str, dict[str, str]] = field(default_factory=dict)
    crate_reexports: dict[str, dict[str, str]] = field(default_factory=dict)
    crate_modules: dict[str, dict[str, str]] = field(default_factory=dict)
    crate_short_names: dict[str, dict[str, str | None]] = field(default_factory=dict)
    crate_methods: dict[str, dict[tuple[str, str], str]] = field(default_factory=dict)
    file_uses: dict[str, dict[str, str]] = field(default_factory=dict)
    file_prefixes: dict[str, str] = field(default_factory=dict)


def _module_prefix_for_mod_file(file_path: str) -> str:
    norm = file_path.replace("\\", "/")
    if "/src/" in norm:
        rel = norm.split("/src/", maxsplit=1)[1]
    elif norm.startswith("src/"):
        rel = norm[4:]
    else:
        return ""
    if rel in ("lib.rs", "main.rs"):
        return ""
    if rel.endswith("/mod.rs"):
        return rel[:-7].replace("/", "::")
    if rel.endswith(".rs"):
        return rel[:-3].replace("/", "::")
    return ""


def record_rust_symbol(
    index: RustScopeIndex,
    *,
    file_path: str,
    symbol_key: str,
    kind_id: int,
    name: str,
    qualified_name: str,
) -> None:
    crate = crate_name_for_path(file_path)
    if kind_id == int(NodeKind.FILE):
        mod_prefix = _module_prefix_for_mod_file(file_path)
        if mod_prefix:
            index.crate_modules.setdefault(crate, {})[mod_prefix] = symbol_key
        return
    if kind_id == int(NodeKind.MODULE):
        index.crate_modules.setdefault(crate, {}).setdefault(qualified_name, symbol_key)
        return
    index.crate_symbols.setdefault(crate, {})[qualified_name] = symbol_key
    _record_short_name(index.crate_short_names.setdefault(crate, {}), name, symbol_key, kind_id)
    if kind_id in (int(NodeKind.METHOD), int(NodeKind.VARIABLE)) and "::" in qualified_name:
        parts = qualified_name.split("::")
        if len(parts) >= 2:
            index.crate_methods.setdefault(crate, {})[(parts[-2], parts[-1])] = symbol_key


def ingest_rust_details(details: RustFileDetails, index: RustScopeIndex) -> None:
    file_path = details.result.files[0].file_path
    crate = crate_name_for_path(file_path)
    index.file_prefixes[file_path] = details.module_prefix
    uses_map = index.file_uses.setdefault(file_path, {})
    for local_name, target_path, _ in details.uses:
        uses_map[local_name] = target_path
    reexp = index.crate_reexports.setdefault(crate, {})
    for alias, target in details.pub_reexports:
        reexp[alias] = target
    for sym in details.result.symbols:
        record_rust_symbol(
            index,
            file_path=sym.file_path,
            symbol_key=sym.symbol_key,
            kind_id=sym.kind_id,
            name=sym.name,
            qualified_name=sym.qualified_name,
        )


def _lookup_in_crate(
    path: str,
    crate: str,
    index: RustScopeIndex,
    *,
    include_modules: bool = True,
) -> str | None:
    syms = index.crate_symbols.get(crate, {})
    mods = index.crate_modules.get(crate, {})
    reexports = index.crate_reexports.get(crate, {})
    cur = path.removeprefix("crate::")
    visited: set[str] = set()
    for _ in range(_MAX_REEXPORT_DEPTH + 1):
        if cur in syms:
            return syms[cur]
        if include_modules and cur in mods:
            return mods[cur]
        if cur in visited:
            return None
        visited.add(cur)
        head, sep, tail = cur.partition("::")
        if head not in reexports:
            return None
        nxt = reexports[head].removeprefix("crate::")
        cur = f"{nxt}::{tail}" if sep else nxt
    return None


def _resolve_relative_path(raw: str, prefix: str) -> tuple[str, str]:
    if raw.startswith("crate::"):
        return "", raw[7:]
    if raw.startswith("self::"):
        rest = raw[6:]
        return "", (f"{prefix}::{rest}" if prefix else rest)
    if raw.startswith("super::"):
        rest = raw[7:]
        parent = prefix.rsplit("::", maxsplit=1)[0] if "::" in prefix else ""
        return "", (f"{parent}::{rest}" if parent else rest)
    head, sep, tail = raw.partition("::")
    return (head, tail) if sep else ("", raw)


def _visible_crates(crate: str, index: RustScopeIndex) -> tuple[str, ...]:
    return (crate, *sorted(index.crate_deps.get(crate, frozenset())))


def _lookup_method_pair(raw: str, crate: str, index: RustScopeIndex) -> str | None:
    parts = raw.split("::")
    if len(parts) != 2:
        return None
    pair = (parts[0], parts[1])
    for c in _visible_crates(crate, index):
        if (mkey := index.crate_methods.get(c, {}).get(pair)) is not None:
            return mkey
    return None


def _lookup_method_or_short(
    raw: str,
    *,
    prefix: str,
    crate: str,
    index: RustScopeIndex,
    allow_short: bool,
    include_modules: bool,
) -> str | None:
    if "::" in raw:
        return _lookup_method_pair(raw, crate, index)
    if not allow_short:
        return None
    if prefix:
        local = _lookup_in_crate(f"{prefix}::{raw}", crate, index, include_modules=include_modules)
        if local is not None:
            return local
    for c in _visible_crates(crate, index):
        if (short_hit := index.crate_short_names.get(c, {}).get(raw)) is not None:
            return short_hit
    return None


def _resolve_rust_path(
    raw: str,
    *,
    file_path: str,
    crate: str,
    index: RustScopeIndex,
    allow_short: bool,
    include_modules: bool = True,
) -> str | None:
    prefix = index.file_prefixes.get(file_path, "")
    uses = index.file_uses.get(file_path, {})

    head, sep, tail = raw.partition("::")
    if head in uses and not raw.startswith(("crate::", "self::", "super::")):
        expanded = f"{uses[head]}::{tail}" if sep else uses[head]
        res = _resolve_rust_path(
            expanded,
            file_path=file_path,
            crate=crate,
            index=index,
            allow_short=False,
            include_modules=include_modules,
        )
        if res is not None:
            return res

    ext_crate, rel_path = _resolve_relative_path(raw, prefix)
    if ext_crate:
        if ext_crate == crate or ext_crate in index.crate_deps.get(crate, frozenset()):
            hit = _lookup_in_crate(rel_path, ext_crate, index, include_modules=include_modules)
            if hit is not None:
                return hit
    elif (
        found := _lookup_in_crate(rel_path, crate, index, include_modules=include_modules)
    ) is not None:
        return found

    return _lookup_method_or_short(
        raw,
        prefix=prefix,
        crate=crate,
        index=index,
        allow_short=allow_short,
        include_modules=include_modules,
    )


def _resolve_edge_target(edge: ExtractedEdge, crate: str, index: RustScopeIndex) -> str:
    if not edge.target_key.startswith("rs:"):
        return edge.target_key
    raw_tgt = edge.target_key[3:]
    if edge.kind_id == int(EdgeKind.IMPORTS):
        resolved = _resolve_rust_path(
            raw_tgt, file_path=edge.file_path, crate=crate, index=index, allow_short=False
        )
        if resolved is not None:
            return resolved
        if raw_tgt.startswith("super::") and not index.file_prefixes.get(edge.file_path, ""):
            return f"rs:{raw_tgt[7:]}"
        return edge.target_key
    if edge.kind_id in (
        int(EdgeKind.CALLS),
        int(EdgeKind.IMPLEMENTS),
    ) and raw_tgt not in index.crate_symbols.get(crate, {}):
        resolved = _resolve_rust_path(
            raw_tgt,
            file_path=edge.file_path,
            crate=crate,
            index=index,
            allow_short=True,
            include_modules=False,
        )
        if resolved is not None:
            return resolved
    return edge.target_key


def resolve_rust_edge(edge: ExtractedEdge, index: RustScopeIndex) -> ExtractedEdge:
    crate = crate_name_for_path(edge.file_path)
    src = edge.source_key
    if edge.kind_id in (int(EdgeKind.CONTAINS), int(EdgeKind.IMPLEMENTS)) and src.startswith("rs:"):
        raw_src = src[3:]
        if raw_src not in index.crate_symbols.get(crate, {}):
            resolved_src = _resolve_rust_path(
                raw_src, file_path=edge.file_path, crate=crate, index=index, allow_short=True
            )
            if resolved_src is not None:
                src = resolved_src
    tgt = _resolve_edge_target(edge, crate, index)
    if src == edge.source_key and tgt == edge.target_key:
        return edge
    return replace(edge, source_key=src, target_key=tgt)
