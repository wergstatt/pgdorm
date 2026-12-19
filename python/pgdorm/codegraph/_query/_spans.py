"""Line-span parsing and innermost-enclosing symbol seeding for hunk-scoped impact."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._types import normalize_rel_path
from pgdorm.codegraph._schema import NodeKindType

_RANGE_PART_RE = re.compile(r"^(?:~(?P<del_line>\d+)|(?P<lo>\d+)(?:-(?P<hi>\d+))?)$")


@dataclass(frozen=True, kw_only=True, slots=True)
class FileSpan:
    """Normalized file path with optional inclusive line ranges and pure-deletion anchors."""

    file_path: str
    ranges: tuple[tuple[int, int], ...] = ()
    pure_deletions: tuple[int, ...] = ()

    @property
    def is_whole_file(self) -> bool:
        return not self.ranges and not self.pure_deletions


def _parse_line_parts(raw_spec: str, raw_input: str) -> tuple[list[tuple[int, int]], list[int]]:
    ranges: list[tuple[int, int]] = []
    deletions: list[int] = []
    for token in raw_spec.split(","):
        match = _RANGE_PART_RE.match(token.strip())
        if match is None:
            raise ValueError(f"Invalid line span {token!r} in {raw_input!r}")
        del_line = match.group("del_line")
        if del_line is not None:
            deletions.append(max(1, int(del_line)))
            continue
        lo = max(1, int(match.group("lo")))
        hi_raw = match.group("hi")
        hi = max(1, int(hi_raw)) if hi_raw is not None else lo
        if hi < lo:
            lo, hi = hi, lo
        ranges.append((lo, hi))
    return ranges, deletions


def parse_file_spec(raw: str) -> FileSpan | None:
    """Parse `file.py`, `file.py:42`, `file.py:10-20,55-60`, or `file.py:~42`."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    if ":" not in cleaned:
        path = normalize_rel_path(cleaned)
        return FileSpan(file_path=path) if path else None
    raw_path, raw_spec = cleaned.rsplit(":", maxsplit=1)
    path = normalize_rel_path(raw_path)
    if not path:
        raise ValueError(f"Missing file path in span spec {raw!r}")
    ranges, deletions = _parse_line_parts(raw_spec, raw)
    return FileSpan(
        file_path=path,
        ranges=tuple(sorted(set(ranges))),
        pure_deletions=tuple(sorted(set(deletions))),
    )


def merge_file_specs(specs: Sequence[str]) -> tuple[FileSpan, ...]:
    """Parse and merge duplicate file specs; any whole-file spec wins for that file."""
    whole_files: set[str] = set()
    ranges_by_file: dict[str, set[tuple[int, int]]] = {}
    dels_by_file: dict[str, set[int]] = {}
    for raw in specs:
        span = parse_file_spec(raw)
        if span is None:
            continue
        fp = span.file_path
        if span.is_whole_file:
            whole_files.add(fp)
            ranges_by_file.pop(fp, None)
            dels_by_file.pop(fp, None)
            continue
        if fp in whole_files:
            continue
        ranges_by_file.setdefault(fp, set()).update(span.ranges)
        dels_by_file.setdefault(fp, set()).update(span.pure_deletions)
    all_paths = sorted(whole_files | set(ranges_by_file) | set(dels_by_file))
    return tuple(
        FileSpan(file_path=fp)
        if fp in whole_files
        else FileSpan(
            file_path=fp,
            ranges=tuple(sorted(ranges_by_file.get(fp, ()))),
            pure_deletions=tuple(sorted(dels_by_file.get(fp, ()))),
        )
        for fp in all_paths
    )


def _keep_innermost(
    candidates: Sequence[tuple[str, str, int, int]],
) -> list[str]:
    if len(candidates) <= 1:
        return [c[0] for c in candidates]
    kept: list[str] = []
    for sym_key, _, start, end in candidates:
        span_len = end - start
        has_inner = any(
            o_key != sym_key and start <= o_start and o_end <= end and (o_end - o_start) < span_len
            for o_key, _, o_start, o_end in candidates
        )
        if not has_inner:
            kept.append(sym_key)
    return kept


def select_span_seeds(
    file_symbols: Sequence[tuple[str, str, int, int]],
    span: FileSpan,
) -> list[str]:
    """Return innermost non-FILE symbols intersecting `span`, falling back to FILE."""
    if span.is_whole_file:
        return [s[0] for s in file_symbols]
    non_file = [s for s in file_symbols if s[1] != NodeKindType.FILE.name]
    file_only = [s[0] for s in file_symbols if s[1] == NodeKindType.FILE.name]
    matched: set[str] = set()
    for lo, hi in span.ranges:
        hits = [s for s in non_file if s[2] <= hi and s[3] >= lo]
        matched.update(_keep_innermost(hits))
    for anchor in span.pure_deletions:
        hits = [s for s in non_file if s[2] <= anchor < s[3]]
        matched.update(_keep_innermost(hits))
    if matched:
        return sorted(matched)
    return sorted(file_only)
