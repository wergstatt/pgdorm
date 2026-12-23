"""Partial subtree matcher for slotted `pg.Table` rows, Pydantic DTOs, dataclasses, and mappings."""

from collections.abc import Mapping, Sequence
from typing import TypeIs

_SCALAR_SEQ_TYPES = (str, bytes, bytearray, memoryview)
_NON_RECORD_TYPES = (type(None), bool, int, float, complex, str, bytes, bytearray, memoryview)


def _is_seq(value: object) -> TypeIs[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(value, _SCALAR_SEQ_TYPES)


def _join_attr(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _join_index(path: str, idx: int) -> str:
    return f"{path}[{idx}]"


def _fmt_path(path: str) -> str:
    return path or "<root>"


def _lookup_field(actual: object, key: str) -> tuple[bool, object]:
    if isinstance(actual, Mapping):
        if key in actual:
            return True, actual[key]
        return False, None
    try:
        return True, getattr(actual, key)
    except AttributeError:
        return False, None


def _match_mapping(
    actual: object, expected: Mapping[object, object], path: str, diffs: list[str]
) -> None:
    if isinstance(actual, _NON_RECORD_TYPES) or _is_seq(actual):
        diffs.append(
            f"{_fmt_path(path)}: expected mapping or record object, "
            f"got {type(actual).__name__} ({actual!r})"
        )
        return
    for raw_key, exp_val in expected.items():
        if not isinstance(raw_key, str):
            raise TypeError(
                f"assert_matches() mapping keys must be str, got {type(raw_key).__name__}"
            )
        child_path = _join_attr(path, raw_key)
        found, got_val = _lookup_field(actual, raw_key)
        if not found:
            diffs.append(f"{child_path}: missing attribute or key (expected {exp_val!r})")
            continue
        _collect_mismatches(got_val, exp_val, child_path, diffs)


def _match_sequence(
    actual: object, expected: Sequence[object], path: str, diffs: list[str]
) -> None:
    if not _is_seq(actual):
        diffs.append(
            f"{_fmt_path(path)}: expected sequence, got {type(actual).__name__} ({actual!r})"
        )
        return
    if len(actual) != len(expected):
        diffs.append(f"{_fmt_path(path)}: expected length {len(expected)}, got {len(actual)}")
        return
    for idx, (got_item, exp_item) in enumerate(zip(actual, expected, strict=True)):
        _collect_mismatches(got_item, exp_item, _join_index(path, idx), diffs)


def _collect_mismatches(actual: object, expected: object, path: str, diffs: list[str]) -> None:
    if isinstance(expected, Mapping):
        _match_mapping(actual, expected, path, diffs)
        return
    if _is_seq(expected):
        _match_sequence(actual, expected, path, diffs)
        return
    if isinstance(actual, bool) != isinstance(expected, bool) or actual != expected:
        diffs.append(f"{_fmt_path(path)}: expected {expected!r}, got {actual!r}")


def assert_matches(actual: object, expected: object) -> None:
    """Assert that `actual` partially matches the nested `expected` structure.

    Supports `__slots__` `pg.Table` instances, Pydantic DTOs, `@dataclass` records,
    mappings, and sequences, reporting all path-annotated mismatches at once.
    """
    diffs: list[str] = []
    _collect_mismatches(actual, expected, "", diffs)
    if diffs:
        bullet_list = "\n  - ".join(diffs)
        raise AssertionError(f"assert_matches() failed:\n  - {bullet_list}")
