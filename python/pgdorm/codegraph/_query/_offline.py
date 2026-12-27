"""Fast `< 80 ms` per-file `(mtime_ns, size)` cached offline test selector."""

import contextlib
import hashlib
import json
import os
import tempfile
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path

from pgdorm.codegraph._extract import (
    EdgeKind,
    ExistingFileMeta,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    NodeKind,
    SeedSymbol,
    discover_source_stats,
    extract_incremental,
)
from pgdorm.codegraph._query._models import (
    TestSelectionResult,
    docs_test_target_for_path,
    is_doc_path,
    is_integration_test_path,
    is_test_path,
    is_unit_test_path,
)
from pgdorm.codegraph._query._spans import FileSpan, merge_file_specs, select_span_seeds

_CACHE_VERSION = 5
_HUB_IN_DEGREE = 30
_KIND_NAMES: dict[int, str] = {int(k): k.name for k in NodeKind}
_TEST_NODE_KINDS: frozenset[int] = frozenset(
    {int(NodeKind.ENTRYPOINT), int(NodeKind.FUNCTION), int(NodeKind.METHOD)}
)
_SKIP_OFFLINE_EDGES: frozenset[int] = frozenset(
    {
        int(EdgeKind.CONTAINS),
        int(EdgeKind.IMPORTS),
        int(EdgeKind.TYPE_ONLY_IMPORT),
        int(EdgeKind.WITHIN_CONTEXT),
        int(EdgeKind.USES_ESCAPE_HATCH),
    }
)


def default_cache_path(root: Path) -> Path:
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "pgdorm-codegraph" / f"index-{digest}.json"


def _load_cache(cache_path: Path) -> tuple[list[str], dict[str, dict[str, object]]]:
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return [], {}
    if not isinstance(raw, dict) or raw.get("v") != _CACHE_VERSION:
        return [], {}
    keys = raw.get("k")
    files = raw.get("files")
    if not isinstance(keys, list) or not isinstance(files, dict):
        return [], {}
    return keys, files


def _intern_and_save_cache(
    cache_path: Path,
    files: Mapping[str, dict[str, object]],
) -> tuple[list[str], dict[str, dict[str, object]]]:
    key_to_id: dict[str, int] = {}
    keys: list[str] = []

    def _intern(s: str) -> int:
        idx = key_to_id.get(s)
        if idx is None:
            idx = len(keys)
            key_to_id[s] = idx
            keys.append(s)
        return idx

    compact_files: dict[str, dict[str, object]] = {}
    for fp, entry in files.items():
        raw_edges = entry.get("edges")
        enc_edges: list[int] = []
        if isinstance(raw_edges, list):
            for pair in raw_edges:
                enc_edges.extend((_intern(str(pair[0])), _intern(str(pair[1]))))
        compact_files[fp] = {**entry, "edges": enc_edges}
    tmp = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"v": _CACHE_VERSION, "k": keys, "files": compact_files}
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(cache_path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return keys, compact_files
    return keys, compact_files


def _decode_cached_edges(
    keys: Sequence[str],
    files: Mapping[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    decoded: dict[str, dict[str, object]] = {}
    for fp, entry in files.items():
        if not isinstance(entry, dict):
            continue
        raw_edges = entry.get("edges")
        dec_edges = (
            [
                [keys[int(s)], keys[int(t)]]
                for s, t in zip(raw_edges[::2], raw_edges[1::2], strict=False)
            ]
            if isinstance(raw_edges, list)
            else []
        )
        decoded[fp] = {**entry, "edges": dec_edges}
    return decoded


def _is_cache_stat_clean(
    cached: Mapping[str, dict[str, object]],
    disk_stats: Mapping[str, tuple[int, int]],
) -> bool:
    if len(cached) != len(disk_stats):
        return False
    for fp, (sz, mt) in disk_stats.items():
        entry = cached.get(fp)
        if not isinstance(entry, dict) or entry.get("sz") != sz or entry.get("mt") != mt:
            return False
    return True


def _append_file_seeds(
    fp: str,
    lang_id: int,
    raw_syms: object,
    seeds: list[SeedSymbol],
) -> None:
    if not isinstance(raw_syms, list):
        return
    for s in raw_syms:
        if isinstance(s, list) and len(s) >= 6:
            seeds.append(
                SeedSymbol(
                    file_path=fp,
                    symbol_key=str(s[0]),
                    kind_id=int(s[1]),
                    language_id=lang_id,
                    name=str(s[2]),
                    qualified_name=str(s[3]),
                    schema_name=str(s[6]) if len(s) > 6 else "",
                    is_abstract_table=bool(s[7]) if len(s) > 7 else False,
                    is_fixture=bool(s[8]) if len(s) > 8 else False,
                )
            )


def _existing_meta_and_seeds(
    cached: Mapping[str, dict[str, object]],
) -> tuple[dict[str, ExistingFileMeta], list[SeedSymbol]]:
    existing: dict[str, ExistingFileMeta] = {}
    seeds: list[SeedSymbol] = []
    for fp, entry in cached.items():
        if not isinstance(entry, dict):
            continue
        raw_lang = entry.get("lang", 1)
        raw_sz = entry.get("sz", 0)
        raw_mt = entry.get("mt", 0)
        assert isinstance(raw_lang, int) and isinstance(raw_sz, int) and isinstance(raw_mt, int)
        lang_id = int(raw_lang)
        existing[fp] = ExistingFileMeta(
            file_path=fp,
            content_hash=str(entry.get("h", "")),
            size_bytes=int(raw_sz),
            mtime_ns=int(raw_mt),
            language_id=lang_id,
        )
        _append_file_seeds(fp, lang_id, entry.get("syms"), seeds)
    return existing, seeds


def _serialize_delta_entries(
    inc_files: Sequence[ExtractedFile],
    inc_syms: Sequence[ExtractedSymbol],
    inc_edges: Sequence[ExtractedEdge],
) -> dict[str, dict[str, object]]:
    syms_by_fp: dict[str, list[list[object]]] = {}
    col_keys: set[str] = set()
    pg_col_kind = int(NodeKind.PG_COLUMN)
    for sym in inc_syms:
        meta = dict(sym.metadata)
        fp = sym.file_path
        skey = sym.symbol_key
        kind_id = sym.kind_id
        if kind_id == pg_col_kind:
            col_keys.add(skey)
        row: list[object] = [
            skey,
            kind_id,
            sym.name,
            sym.qualified_name,
            sym.start_line,
            sym.end_line,
        ]
        schema_name = str(meta.get("schema_name", ""))
        is_abs = bool(meta.get("is_abstract_table", False))
        is_fix = meta.get("entrypoint_kind") == "fixture"
        if schema_name or is_abs or is_fix:
            row.extend((schema_name, is_abs, is_fix))
        syms_by_fp.setdefault(fp, []).append(row)
    edges_by_fp: dict[str, list[list[str]]] = {}
    seen_edges: set[tuple[str, str, str]] = set()
    contains_kind = int(EdgeKind.CONTAINS)
    for edge in inc_edges:
        kind_id = edge.kind_id
        tgt = edge.target_key
        if kind_id in _SKIP_OFFLINE_EDGES and not (kind_id == contains_kind and tgt in col_keys):
            continue
        fp = edge.file_path
        src = edge.source_key
        ek = (fp, src, tgt)
        if ek not in seen_edges:
            seen_edges.add(ek)
            edges_by_fp.setdefault(fp, []).append([src, tgt])
    out: dict[str, dict[str, object]] = {}
    for f in inc_files:
        fp = f.file_path
        out[fp] = {
            "h": f.content_hash,
            "sz": f.size_bytes,
            "mt": f.mtime_ns,
            "lang": f.language_id,
            "syms": syms_by_fp.get(fp, []),
            "edges": edges_by_fp.get(fp, []),
        }
    return out


def _refresh_cached_index(
    root: Path, cache_path: Path | None
) -> tuple[list[str], dict[str, dict[str, object]]]:
    target_cache = cache_path or default_cache_path(root)
    keys, cached = _load_cache(target_cache)
    disk_stats = discover_source_stats(root)
    if cached and _is_cache_stat_clean(cached, disk_stats):
        return keys, cached
    decoded = _decode_cached_edges(keys, cached)
    existing, seeds = _existing_meta_and_seeds(decoded)
    inc = extract_incremental(
        root, existing_files=existing, seed_symbols=seeds, disk_stats=disk_stats
    )
    for gone in set(decoded) - set(inc.present_paths):
        decoded.pop(gone, None)
    for fp, (sz, mt) in disk_stats.items():
        if (entry := decoded.get(fp)) is not None:
            decoded[fp] = {**entry, "sz": sz, "mt": mt}
    if inc.changed_files:
        decoded.update(_serialize_delta_entries(inc.changed_files, inc.symbols, inc.edges))
    return _intern_and_save_cache(target_cache, decoded)


def _index_file_syms(
    fp: str,
    syms: object,
    *,
    collect_span: bool,
    sym_info: dict[str, tuple[str, int, str, str]],
    by_file: dict[str, list[tuple[str, str, int, int]]],
) -> None:
    if not isinstance(syms, list):
        return
    file_list = by_file.setdefault(fp, []) if collect_span else None
    for s in syms:
        skey = s[0]
        kind_id = s[1]
        sym_info[skey] = (fp, kind_id, s[2], s[3])
        if file_list is not None:
            file_list.append((skey, _KIND_NAMES[kind_id], s[4], s[5]))


def _index_file_edges(keys: Sequence[str], edges: object, rev_adj: dict[str, list[str]]) -> None:
    if not isinstance(edges, list) or not edges:
        return
    for s_idx, t_idx in zip(edges[::2], edges[1::2], strict=False):
        rev_adj.setdefault(keys[t_idx], []).append(keys[s_idx])


def _build_offline_graph(
    keys: Sequence[str],
    index: Mapping[str, dict[str, object]],
    span_files: frozenset[str],
) -> tuple[
    dict[str, tuple[str, int, str, str]],
    dict[str, list[tuple[str, str, int, int]]],
    dict[str, list[str]],
]:
    sym_info: dict[str, tuple[str, int, str, str]] = {}
    by_file: dict[str, list[tuple[str, str, int, int]]] = {}
    rev_adj: dict[str, list[str]] = {}
    for fp, entry in index.items():
        _index_file_syms(
            fp, entry.get("syms"), collect_span=fp in span_files, sym_info=sym_info, by_file=by_file
        )
        _index_file_edges(keys, entry.get("edges"), rev_adj)
    return sym_info, by_file, rev_adj


def _add_symbol_seeds(
    symbols: Sequence[str],
    sym_info: Mapping[str, tuple[str, int, str, str]],
    seen: set[str],
    seed_keys: list[str],
) -> None:
    sym_set = {s.strip() for s in symbols if s.strip()}
    if not sym_set:
        return
    file_kind = int(NodeKind.FILE)
    suffixes = tuple(f".{s}" for s in sym_set if "." in s)
    for skey, (_, kind_id, name, qname) in sym_info.items():
        if kind_id == file_kind or skey in seen:
            continue
        if (
            name in sym_set
            or qname in sym_set
            or skey in sym_set
            or (suffixes and qname.endswith(suffixes))
        ):
            seen.add(skey)
            seed_keys.append(skey)


def _collect_offline_seeds(
    spans: Sequence[FileSpan],
    symbols: Sequence[str],
    sym_info: Mapping[str, tuple[str, int, str, str]],
    by_file: Mapping[str, list[tuple[str, str, int, int]]],
) -> list[str]:
    seed_keys: list[str] = []
    seen: set[str] = set()
    for span in spans:
        for key in select_span_seeds(by_file.get(span.file_path, ()), span):
            seen.add(key)
            seed_keys.append(key)
    _add_symbol_seeds(symbols, sym_info, seen, seed_keys)
    return seed_keys


def _bfs_offline_reverse(
    seed_keys: Sequence[str],
    rev_adj: Mapping[str, list[str]],
    *,
    max_depth: int,
) -> set[str]:
    visited: set[str] = set(seed_keys)
    damp_focal = len(seed_keys) > 1
    queue: deque[tuple[str, int]] = deque((k, 0) for k in seed_keys)
    while queue:
        cur, depth = queue.popleft()
        if depth >= max_depth:
            continue
        callers = rev_adj.get(cur, ())
        if (depth > 0 or damp_focal) and len(callers) >= _HUB_IN_DEGREE:
            continue
        for nxt in callers:
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, depth + 1))
    return visited


def _node_id_from_tuple(info: tuple[str, int, str, str]) -> str | None:
    fp, kind_id, name, qname = info
    if not is_test_path(fp) or not name.startswith("test_"):
        return None
    if kind_id in _TEST_NODE_KINDS:
        parts = qname.split(".")
        if len(parts) >= 2 and parts[-2][:1].isupper():
            return f"{fp}::{parts[-2]}::{name}"
        return f"{fp}::{name}"
    return None


def _classify_offline_hits(
    changed_files: Sequence[str],
    reached_keys: set[str],
    sym_info: Mapping[str, tuple[str, int, str, str]],
    *,
    present_files: Mapping[str, object],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    py_files, unit_t, int_t, docs_t, node_ids = (set[str]() for _ in range(5))
    all_paths = {fp for fp in changed_files if fp in present_files or is_doc_path(fp)}
    for k in reached_keys:
        if (info := sym_info.get(k)) is not None:
            all_paths.add(info[0])
            if (nid := _node_id_from_tuple(info)) is not None:
                node_ids.add(nid)
    for fp in all_paths:
        if (dt := docs_test_target_for_path(fp)) is not None:
            docs_t.add(dt)
        elif is_integration_test_path(fp):
            int_t.add(fp)
        elif is_unit_test_path(fp):
            unit_t.add(fp)
        elif fp.endswith((".py", ".pyi")):
            py_files.add(fp)
    return (
        tuple(sorted(py_files)),
        tuple(sorted(unit_t)),
        tuple(sorted(int_t)),
        tuple(sorted(docs_t)),
        tuple(sorted(node_ids)),
    )


def select_tests_offline(
    root: Path,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = 4,
    diff_range: str = "",
    cache_path: Path | None = None,
) -> TestSelectionResult:
    resolved = Path(root).resolve()
    spans = merge_file_specs(files)
    changed_files = tuple(s.file_path for s in spans)
    keys, index = _refresh_cached_index(resolved, cache_path)
    sym_info, by_file, rev_adj = _build_offline_graph(keys, index, frozenset(changed_files))
    seed_keys = _collect_offline_seeds(spans, symbols, sym_info, by_file)
    reached = _bfs_offline_reverse(seed_keys, rev_adj, max_depth=max_depth)
    py_files, unit_t, int_t, docs_t, node_ids = _classify_offline_hits(
        changed_files, reached, sym_info, present_files=index
    )
    file_kind = int(NodeKind.FILE)
    seed_names = tuple(
        sorted({sym_info[k][2] for k in seed_keys if k in sym_info and sym_info[k][1] != file_kind})
    )
    return TestSelectionResult(
        changed_files=changed_files,
        seed_symbols=seed_names,
        python_files=py_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        docs_tests=docs_t,
        test_node_ids=node_ids,
        diff_range=diff_range,
        source="offline",
    )
