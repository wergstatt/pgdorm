"""Low-level subtree matching engine and `Matcher` combinator for `pgdorm.testing`."""

import re
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import TypeIs

_SCALAR_SEQ_TYPES = (str, bytes, bytearray, memoryview)
_NON_RECORD_TYPES = (
    type(None), bool, int, float, complex, str, bytes, bytearray, memoryview, set, frozenset,
)  # fmt: skip
_MISSING = object()


@dataclass(frozen=True, kw_only=True, slots=True)
class Matcher:
    """Composable value matcher for `assert_matches()` (supports `&`, `|`, and `~`)."""

    label: str
    _check: Callable[[object, str, list[str]], None]

    def __repr__(self) -> str:
        return self.label

    def __and__(self, other: object) -> Matcher:
        label = f"({self.label} & {_describe(other)})"

        def _check(actual: object, path: str, diffs: list[str]) -> None:
            before = len(diffs)
            self._check(actual, path, diffs)
            if len(diffs) == before:
                _collect_mismatches(actual, other, path, diffs)

        return Matcher(label=label, _check=_check)

    def __or__(self, other: object) -> Matcher:
        return _make_any_of((self, other))

    def __invert__(self) -> Matcher:
        label = f"not ({self.label})"

        def _check(actual: object, path: str, diffs: list[str]) -> None:
            if _matches(actual, self):
                diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")

        return Matcher(label=label, _check=_check)


def _is_seq(value: object) -> TypeIs[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(value, _SCALAR_SEQ_TYPES)


def _is_non_record(value: object) -> bool:
    return isinstance(value, _NON_RECORD_TYPES) or (
        _is_seq(value) and not (isinstance(value, tuple) and hasattr(type(value), "_fields"))
    )


def _fmt_path(path: str) -> str:
    return path or "<root>"


def _bad_type(path: str, expected: str, actual: object) -> str:
    return f"{_fmt_path(path)}: expected {expected}, got {type(actual).__name__} ({actual!r})"


def _as_items(actual: object, path: str, diffs: list[str]) -> Sequence[object] | None:
    if _is_seq(actual):
        return actual
    if isinstance(actual, AbstractSet):
        return tuple(actual)
    diffs.append(_bad_type(path, "sequence or set", actual))
    return None


def _predicate_label(fn: Callable[..., object]) -> str:
    name = getattr(fn, "__name__", None)
    if isinstance(name, str) and name and name != "<lambda>":
        return f"predicate {name}"
    return "predicate"


def _describe(value: object) -> str:
    if isinstance(value, Matcher):
        return value.label
    if isinstance(value, re.Pattern):
        return f"re.compile({value.pattern!r})"
    if callable(value) and not isinstance(value, type):
        return _predicate_label(value)
    return repr(value)


def _describe_target(expected: object, fields: dict[str, object]) -> str:
    if fields:
        return ", ".join(f"{k}={_describe(v)}" for k, v in fields.items())
    return _describe(expected)


def _resolve_target(fn_name: str, expected: object, fields: dict[str, object]) -> object:
    if expected is _MISSING:
        if not fields:
            raise TypeError(f"{fn_name}() requires an `expected` argument or keyword fields")
        return fields
    if fields:
        raise TypeError(f"{fn_name}() accepts either positional `expected` or kwargs, not both")
    return expected


def _is_equal(actual: object, expected: object) -> bool:
    if expected is None:
        return actual is None
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def _lookup_field(actual: object, key: str) -> tuple[bool, object]:
    if isinstance(actual, Mapping):
        return (True, actual[key]) if key in actual else (False, None)
    try:
        return True, getattr(actual, key)
    except AttributeError:
        return False, None


def _match_mapping(
    actual: object, expected: Mapping[object, object], path: str, diffs: list[str]
) -> None:
    if _is_non_record(actual):
        diffs.append(_bad_type(path, "mapping or record object", actual))
        return
    for raw_key, exp_val in expected.items():
        if not isinstance(raw_key, str):
            raise TypeError(
                f"assert_matches() mapping keys must be str, got {type(raw_key).__name__}"
            )
        child_path = f"{path}.{raw_key}" if path else raw_key
        found, got_val = _lookup_field(actual, raw_key)
        if not found:
            diffs.append(f"{child_path}: missing attribute or key (expected {_describe(exp_val)})")
            continue
        _collect_mismatches(got_val, exp_val, child_path, diffs)


def _match_sequence(
    actual: object, expected: Sequence[object], path: str, diffs: list[str]
) -> None:
    if not _is_seq(actual):
        diffs.append(_bad_type(path, "sequence", actual))
        return
    if len(actual) != len(expected):
        diffs.append(f"{_fmt_path(path)}: expected length {len(expected)}, got {len(actual)}")
        return
    for idx, (got_item, exp_item) in enumerate(zip(actual, expected, strict=True)):
        _collect_mismatches(got_item, exp_item, f"{path}[{idx}]", diffs)


def _match_regex(
    actual: object, pattern: re.Pattern[str] | re.Pattern[bytes], path: str, diffs: list[str]
) -> None:
    raw = pattern.pattern
    if isinstance(raw, str):
        kind = "str"
        matched: re.Match[str] | re.Match[bytes] | bool | None = (
            re.search(raw, actual, pattern.flags) if isinstance(actual, str) else False
        )
    else:
        kind = "bytes"
        matched = re.search(raw, actual, pattern.flags) if isinstance(actual, bytes) else False
    if matched is False:
        diffs.append(_bad_type(path, f"{kind} matching regex {raw!r}", actual))
    elif matched is None:
        diffs.append(f"{_fmt_path(path)}: expected {kind} matching regex {raw!r}, got {actual!r}")


def _match_predicate(
    actual: object, predicate: Callable[..., object], label: str, path: str, diffs: list[str]
) -> None:
    try:
        if bool(predicate(actual)):
            return
        detail = ""
    except TypeError as exc:
        detail = f" (raised TypeError: {exc})"
    diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}{detail}")


def _collect_mismatches(actual: object, expected: object, path: str, diffs: list[str]) -> None:
    if isinstance(expected, Matcher):
        expected._check(actual, path, diffs)
    elif isinstance(expected, re.Pattern):
        _match_regex(actual, expected, path, diffs)
    elif isinstance(expected, Mapping):
        _match_mapping(actual, expected, path, diffs)
    elif _is_seq(expected):
        _match_sequence(actual, expected, path, diffs)
    elif callable(expected) and not isinstance(expected, type):
        _match_predicate(actual, expected, _predicate_label(expected), path, diffs)
    elif not _is_equal(actual, expected):
        diffs.append(f"{_fmt_path(path)}: expected {expected!r}, got {actual!r}")


def _matches(actual: object, expected: object) -> bool:
    probe: list[str] = []
    _collect_mismatches(actual, expected, "", probe)
    return not probe


def _make_any_of(options: tuple[object, ...]) -> Matcher:
    label = f"any_of({', '.join(_describe(opt) for opt in options)})"

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if not any(_matches(actual, opt) for opt in options):
            diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)
