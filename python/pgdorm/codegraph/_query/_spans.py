"""File-line span parser, merger, and innermost hunk-to-symbol seed selector."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._types import normalize_rel_path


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
