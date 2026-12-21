"""Rust crate-DAG dependency graph and crate-scoped symbol/re-export resolution."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.codegraph._extract._rs_extract import RustFileDetails
from pgdorm.codegraph._extract._types import NodeKind, SeedSymbol

__all__ = [
    "RustScopeIndex",
    "crate_name_for_path",
    "ingest_rust_details",
    "load_crate_deps",
    "register_rust_reexports",
    "resolve_rust_owner",
    "resolve_rust_target",
    "rust_dir_prefix",
    "seed_rust_symbol",
]

_MAX_REEXPORT_DEPTH = 6


@dataclass(frozen=True, kw_only=True, slots=True)
class RustScopeIndex:
    crate_deps: dict[str, frozenset[str]] = field(default_factory=dict)
    crate_symbols: dict[str, dict[str, str]] = field(default_factory=dict)
    crate_short_names: dict[str, dict[str, str | None]] = field(default_factory=dict)
    crate_modules: dict[str, dict[str, str]] = field(default_factory=dict)
    crate_reexports: dict[str, dict[str, str]] = field(default_factory=dict)
    file_symbols: dict[str, dict[str, str]] = field(default_factory=dict)
    file_use_imports: dict[str, dict[str, str]] = field(default_factory=dict)
    all_sym_keys: set[str] = field(default_factory=set)
    module_sym_keys: set[str] = field(default_factory=set)


def _norm_crate(name: str) -> str:
    return name.strip().replace("-", "_")


def crate_name_for_path(file_path: str) -> str:
    parts = [p for p in file_path.replace("\\", "/").split("/") if p]
    if "crates" in parts:
        idx = parts.index("crates")
        if idx + 1 < len(parts):
            return _norm_crate(parts[idx + 1])
    return ""


def rust_dir_prefix(file_path: str) -> str:
    parts = [p for p in file_path.replace("\\", "/").removesuffix(".rs").split("/") if p]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts = parts[:-1]
    return "::".join(parts)


def _read_cargo_manifest(manifest: Path) -> tuple[str, set[str]] | None:
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return None
    pkg = data.get("package")
    pkg_name = pkg.get("name") if isinstance(pkg, dict) else None
    if not isinstance(pkg_name, str) or not pkg_name:
        return None
    raw_deps: set[str] = set()
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        tbl = data.get(section)
        if isinstance(tbl, dict):
            raw_deps.update(_norm_crate(k) for k in tbl if isinstance(k, str))
    return _norm_crate(pkg_name), raw_deps


def load_crate_deps(root: Path) -> dict[str, frozenset[str]]:
    crates_dir = root / "crates"
    if not crates_dir.is_dir():
        return {}
    manifests: dict[str, set[str]] = {}
    for manifest in sorted(crates_dir.glob("*/Cargo.toml")):
        parsed = _read_cargo_manifest(manifest)
        if parsed is not None:
            pkg_name, raw_deps = parsed
            manifests[pkg_name] = raw_deps
    known = set(manifests)
    return {name: frozenset(deps & known) for name, deps in manifests.items()}


def _record_short_name(
    short_map: dict[str, str | None], name: str, sym_key: str, kind_id: int
) -> None:
    if kind_id in (NodeKind.METHOD, NodeKind.MODULE):
        return
    if name not in short_map:
        short_map[name] = sym_key
    elif short_map[name] != sym_key:
        short_map[name] = None


def _index_symbol(
    scope: RustScopeIndex,
    file_path: str,
    sym_key: str,
    kind_id: int,
    name: str,
    qname: str,
) -> None:
    crate = crate_name_for_path(file_path)
    if kind_id == NodeKind.FILE:
        mod_prefix = rust_dir_prefix(file_path)
        if mod_prefix:
            scope.crate_modules.setdefault(crate, {})[mod_prefix] = sym_key
        return
    scope.all_sym_keys.add(sym_key)
    if kind_id == NodeKind.MODULE:
        scope.module_sym_keys.add(sym_key)
    scope.crate_symbols.setdefault(crate, {})[qname] = sym_key
    file_map = scope.file_symbols.setdefault(file_path, {})
    file_map[name] = sym_key
    if kind_id == NodeKind.METHOD and "::" in qname:
        parts = qname.split("::")
        file_map[f"{parts[-2]}::{parts[-1]}"] = sym_key
    _record_short_name(scope.crate_short_names.setdefault(crate, {}), name, sym_key, kind_id)


def register_rust_reexports(rel: str, det: RustFileDetails, scope: RustScopeIndex) -> None:
    crate = crate_name_for_path(rel)
    if det.pub_reexports:
        reexp = scope.crate_reexports.setdefault(crate, {})
        for exported, full_path in det.pub_reexports:
            reexp[exported] = full_path


def ingest_rust_details(rel: str, det: RustFileDetails, scope: RustScopeIndex) -> None:
    for sym in det.result.symbols:
        _index_symbol(scope, rel, sym.symbol_key, sym.kind_id, sym.name, sym.qualified_name)
    if det.use_imports:
        use_map = scope.file_use_imports.setdefault(rel, {})
        for local, full_path in det.use_imports:
            use_map[local] = full_path
    register_rust_reexports(rel, det, scope)


def seed_rust_symbol(sym: SeedSymbol, scope: RustScopeIndex) -> None:
    _index_symbol(scope, sym.file_path, sym.symbol_key, sym.kind_id, sym.name, sym.qualified_name)


def _lookup_in_crate(cand: str, crate: str, scope: RustScopeIndex) -> str | None:
    syms = scope.crate_symbols.get(crate, {})
    mods = scope.crate_modules.get(crate, {})
    reexp = scope.crate_reexports.get(crate, {})
    shorts = scope.crate_short_names.get(crate, {})
    cur = cand
    seen: set[str] = set()
    for _ in range(_MAX_REEXPORT_DEPTH):
        if cur in syms:
            return syms[cur]
        if cur in mods:
            return mods[cur]
        if cur in seen:
            break
        seen.add(cur)
        head, sep, tail = cur.partition("::")
        mapped = reexp.get(head)
        if mapped is None:
            break
        norm = mapped.removeprefix("crate::").removeprefix("self::")
        cur = f"{norm}{sep}{tail}" if sep else norm
    if "::" not in cur:
        return shorts.get(cur)
    suffix = f"::{cur}"
    for qname, key in syms.items():
        if qname.endswith(suffix):
            return key
    return None


def _resolve_dep_path(path: str, crate: str, scope: RustScopeIndex) -> str | None:
    head, sep, tail = path.partition("::")
    deps = scope.crate_deps.get(crate, frozenset())
    if head in deps:
        return _lookup_in_crate(tail if sep else head, head, scope)
    for dep in sorted(deps):
        if (found := _lookup_in_crate(path, dep, scope)) is not None:
            return found
    return None


def _normalize_relative(raw_target: str, file_path: str) -> tuple[bool, str]:
    if raw_target.startswith("crate::"):
        return True, raw_target.removeprefix("crate::")
    if raw_target.startswith("super::"):
        parent_parts = [p for p in rust_dir_prefix(file_path).split("::") if p][:-1]
        tail = raw_target.removeprefix("super::")
        return True, "::".join([*parent_parts, tail]) if parent_parts else tail
    if raw_target.startswith("self::"):
        prefix = rust_dir_prefix(file_path)
        tail = raw_target.removeprefix("self::")
        return True, f"{prefix}::{tail}" if prefix else tail
    return False, raw_target


def resolve_rust_owner(source_key: str, file_path: str, scope: RustScopeIndex) -> str:
    if not source_key.startswith("rs:") or source_key in scope.all_sym_keys:
        return source_key
    raw = source_key.removeprefix("rs:")
    leaf = raw.rsplit("::", maxsplit=1)[-1]
    crate = crate_name_for_path(file_path)
    found = _lookup_in_crate(raw, crate, scope) or _lookup_in_crate(leaf, crate, scope)
    return found if found is not None else source_key


def _resolve_via_use(
    raw_target: str, file_path: str, crate: str, scope: RustScopeIndex
) -> str | None:
    head, sep, tail = raw_target.partition("::")
    imported = scope.file_use_imports.get(file_path, {}).get(head)
    if imported is None:
        return None
    expanded = f"{imported}{sep}{tail}" if sep else imported
    imp_rel, imp_cand = _normalize_relative(expanded, file_path)
    found = (
        _lookup_in_crate(imp_cand, crate, scope)
        if imp_rel
        else (_lookup_in_crate(imp_cand, crate, scope) or _resolve_dep_path(imp_cand, crate, scope))
    )
    return found if found is not None else f"rs:{imp_cand}"


def resolve_rust_target(raw_target: str, file_path: str, scope: RustScopeIndex) -> str:
    crate = crate_name_for_path(file_path)
    is_rel, cand = _normalize_relative(raw_target, file_path)
    if is_rel:
        return _lookup_in_crate(cand, crate, scope) or f"rs:{cand}"
    # 1. Same file.
    if (same_file := scope.file_symbols.get(file_path, {}).get(raw_target)) is not None:
        return same_file
    # 2. Explicit `use` imports in this file (scoped to same crate or declared Cargo deps).
    if (via_use := _resolve_via_use(raw_target, file_path, crate, scope)) is not None:
        return via_use
    # 3. Same crate, then 4. declared Cargo workspace deps only (never global fallback).
    return (
        _lookup_in_crate(raw_target, crate, scope)
        or _resolve_dep_path(raw_target, crate, scope)
        or f"rs:{raw_target}"
    )
