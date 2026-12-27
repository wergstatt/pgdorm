"""File-line span parser, merger, and innermost hunk-to-symbol seed selector."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._models import (
    SymbolMatch,
    docs_test_target_for_path,
    is_doc_path,
    is_docs_test_path,
    is_integration_test_path,
    is_test_path,
    is_unit_test_path,
    normalize_rel_path,
)

_DEAD_ELIGIBLE_KINDS: frozenset[str] = frozenset({"FUNCTION", "METHOD"})


@dataclass(frozen=True, kw_only=True, slots=True)
class FileSpan:
    file_path: str
    ranges: tuple[tuple[int, int], ...] = ()
    pure_deletions: tuple[int, ...] = ()

    @property
    def is_whole_file(self) -> bool:
        return not self.ranges and not self.pure_deletions


def _parse_single_token(token: str) -> tuple[tuple[int, int] | None, int | None]:
    tok = token.strip()
    if not tok:
        raise ValueError("Invalid line span: empty token")
    if tok.startswith("~"):
        num_str = tok[1:]
        if not num_str.isdigit():
            raise ValueError(f"Invalid line span: {token!r}")
        return None, int(num_str)
    if "-" in tok:
        left, right = tok.split("-", maxsplit=1)
        if not left.isdigit() or not right.isdigit():
            raise ValueError(f"Invalid line span: {token!r}")
        a, b = int(left), int(right)
        return (min(a, b), max(a, b)), None
    if not tok.isdigit():
        raise ValueError(f"Invalid line span: {token!r}")
    val = int(tok)
    return (val, val), None


def parse_file_spec(spec: str) -> FileSpan | None:
    raw = spec.strip()
    if not raw:
        return None
    if ":" in raw:
        path_part, span_part = raw.split(":", maxsplit=1)
        norm_path = normalize_rel_path(path_part)
        if not norm_path:
            raise ValueError(f"Missing file path in span spec: {spec!r}")
        ranges: list[tuple[int, int]] = []
        deletions: list[int] = []
        for token in span_part.split(","):
            rng, dele = _parse_single_token(token)
            if rng is not None:
                ranges.append(rng)
            if dele is not None:
                deletions.append(dele)
        return FileSpan(
            file_path=norm_path,
            ranges=tuple(ranges),
            pure_deletions=tuple(deletions),
        )
    norm_path = normalize_rel_path(raw)
    if not norm_path:
        return None
    return FileSpan(file_path=norm_path)


def merge_file_specs(specs: Sequence[str]) -> tuple[FileSpan, ...]:
    merged: dict[str, FileSpan] = {}
    order: list[str] = []
    for raw in specs:
        parsed = parse_file_spec(raw)
        if parsed is None:
            continue
        fp = parsed.file_path
        prev = merged.get(fp)
        if prev is None:
            merged[fp] = parsed
            order.append(fp)
        elif prev.is_whole_file or parsed.is_whole_file:
            merged[fp] = FileSpan(file_path=fp)
        else:
            merged[fp] = FileSpan(
                file_path=fp,
                ranges=(*prev.ranges, *parsed.ranges),
                pure_deletions=(*prev.pure_deletions, *parsed.pure_deletions),
            )
    return tuple(merged[fp] for fp in order)


def _overlaps_range(start: int, end: int, r_start: int, r_end: int) -> bool:
    return start <= r_end and r_start <= end


def _strictly_encloses_deletion(start: int, end: int, del_line: int) -> bool:
    return start <= del_line < end


def _pick_innermost_for_range(
    non_file: Sequence[tuple[str, str, int, int]],
    r_start: int,
    r_end: int,
) -> list[str]:
    hits = [
        (key, start, end)
        for key, _, start, end in non_file
        if _overlaps_range(start, end, r_start, r_end)
    ]
    if not hits:
        return []
    innermost: list[str] = []
    for key, s1, e1 in hits:
        has_strict_child = any(
            k2 != key and s1 <= s2 and e2 <= e1 and (s1 < s2 or e2 < e1) for k2, s2, e2 in hits
        )
        if not has_strict_child:
            innermost.append(key)
    return innermost


def _pick_innermost_for_deletion(
    non_file: Sequence[tuple[str, str, int, int]],
    del_line: int,
) -> list[str]:
    hits = [
        (key, start, end)
        for key, _, start, end in non_file
        if _strictly_encloses_deletion(start, end, del_line)
    ]
    if not hits:
        return []
    innermost: list[str] = []
    for key, s1, e1 in hits:
        has_strict_child = any(
            k2 != key and s1 <= s2 and e2 <= e1 and (s1 < s2 or e2 < e1) for k2, s2, e2 in hits
        )
        if not has_strict_child:
            innermost.append(key)
    return innermost


def select_span_seeds(
    symbols: Sequence[tuple[str, str, int, int]],
    span: FileSpan,
) -> list[str]:
    if span.is_whole_file:
        return [key for key, _, _, _ in symbols]
    non_file = [s for s in symbols if s[1] != "FILE"]
    selected: list[str] = []
    seen: set[str] = set()
    for r_start, r_end in span.ranges:
        for key in _pick_innermost_for_range(non_file, r_start, r_end):
            if key not in seen:
                seen.add(key)
                selected.append(key)
    for del_line in span.pure_deletions:
        for key in _pick_innermost_for_deletion(non_file, del_line):
            if key not in seen:
                seen.add(key)
                selected.append(key)
    if selected:
        return selected
    return [key for key, kind, _, _ in symbols if kind == "FILE"]


def _record_path_depth(depths: dict[str, int], path: str, depth: int) -> None:
    prev = depths.get(path)
    if prev is None or depth < prev:
        depths[path] = depth


def is_dead_candidate(sym: SymbolMatch) -> bool:
    if sym.is_exported or sym.kind not in _DEAD_ELIGIBLE_KINDS:
        return False
    if is_test_path(sym.file_path) or is_doc_path(sym.file_path):
        return False
    return not (sym.name.startswith("__") and sym.name.endswith("__"))


def build_suggested_commands(
    *,
    changed_files: Sequence[str],
    unit_tests: Sequence[str],
    integration_tests: Sequence[str],
    docs_tests: Sequence[str],
) -> tuple[str, ...]:
    cmds: list[str] = []
    if unit_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(unit_tests[:8])}")
    if integration_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(integration_tests[:5])}")
    if docs_tests:
        cmds.append(f"uv run --no-sync pytest -q {docs_tests[0]}")
    py_changed = [p for p in changed_files if p.endswith((".py", ".pyi"))]
    if py_changed:
        cmds.append(f"uv run --no-sync ruff check {' '.join(py_changed[:8])}")
    return tuple(cmds)


def _test_node_id_for_symbol(sym: SymbolMatch) -> str | None:
    if not is_test_path(sym.file_path) or sym.kind == "FILE":
        return None
    if sym.name.startswith("test_") and sym.kind in ("ENTRYPOINT", "FUNCTION", "METHOD"):
        parts = sym.qualified_name.split(".")
        if len(parts) >= 2 and parts[-2][:1].isupper():
            return f"{sym.file_path}::{parts[-2]}::{sym.name}"
        return f"{sym.file_path}::{sym.name}"
    return None


def _classify_symbol_bucket(
    sym: SymbolMatch,
    *,
    py_files: set[str],
    unit_depths: dict[str, int],
    int_depths: dict[str, int],
    docs_tests: set[str],
    docs: list[SymbolMatch],
    seen_docs: set[str],
    node_ids: set[str],
) -> None:
    fp = sym.file_path
    if (nid := _test_node_id_for_symbol(sym)) is not None:
        node_ids.add(nid)
    if (dt := docs_test_target_for_path(fp)) is not None:
        docs_tests.add(dt)
    if is_doc_path(fp) or sym.kind == "DOC_SECTION":
        if sym.symbol_key not in seen_docs:
            seen_docs.add(sym.symbol_key)
            docs.append(sym)
    elif is_integration_test_path(fp):
        _record_path_depth(int_depths, fp, sym.depth)
    elif is_docs_test_path(fp):
        pass
    elif is_unit_test_path(fp):
        _record_path_depth(unit_depths, fp, sym.depth)
    elif fp.endswith((".py", ".pyi")):
        py_files.add(fp)


def partition_impact_symbols(
    impacted: Sequence[SymbolMatch],
    seed_files: Sequence[str] = (),
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[SymbolMatch, ...],
    tuple[str, ...],
]:
    py_files: set[str] = set()
    unit_depths: dict[str, int] = {}
    int_depths: dict[str, int] = {}
    docs_tests: set[str] = set()
    docs: list[SymbolMatch] = []
    seen_docs: set[str] = set()
    node_ids: set[str] = set()

    for fp in seed_files:
        if (dt := docs_test_target_for_path(fp)) is not None:
            docs_tests.add(dt)
        elif is_integration_test_path(fp):
            _record_path_depth(int_depths, fp, 0)
        elif is_unit_test_path(fp):
            _record_path_depth(unit_depths, fp, 0)
        elif fp.endswith((".py", ".pyi")):
            py_files.add(fp)

    for sym in impacted:
        _classify_symbol_bucket(
            sym,
            py_files=py_files,
            unit_depths=unit_depths,
            int_depths=int_depths,
            docs_tests=docs_tests,
            docs=docs,
            seen_docs=seen_docs,
            node_ids=node_ids,
        )

    ordered_unit = tuple(p for p, _ in sorted(unit_depths.items(), key=lambda kv: (kv[1], kv[0])))
    direct_unit = tuple(sorted(p for p, d in unit_depths.items() if d == 1))
    ordered_int = tuple(p for p, _ in sorted(int_depths.items(), key=lambda kv: (kv[1], kv[0])))
    direct_int = tuple(sorted(p for p, d in int_depths.items() if d == 1))
    return (
        tuple(sorted(py_files)),
        ordered_unit,
        ordered_int,
        direct_unit,
        direct_int,
        tuple(sorted(docs_tests)),
        tuple(sorted(docs, key=lambda d: (d.file_path, d.start_line))),
        tuple(sorted(node_ids)),
    )
