"""Core structural partial matcher `assert_matches()` and base `Matcher` combinators."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import overload

_UNSET = object()
_SCALAR_NON_RECORDS = (str, bytes, bytearray, int, float, bool, complex, type(None), set, frozenset)


def _strict_eq(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return bool(actual == expected)


def _format_expected(expected: object) -> str:
    if isinstance(expected, Matcher):
        return expected.label
    if isinstance(expected, re.Pattern):
        return f"re.compile({expected.pattern!r})"
    if callable(expected) and not isinstance(expected, type):
        name = getattr(expected, "__name__", None)
        if isinstance(name, str) and name and name != "<lambda>":
            return f"predicate {name}"
        return "predicate"
    return repr(expected)


def _join_path(path: str, segment: str) -> str:
    if not path:
        return segment
    if segment.startswith("["):
        return f"{path}{segment}"
    return f"{path}.{segment}"


def _display_path(path: str) -> str:
    return path or "<root>"


@dataclass(frozen=True, kw_only=True, slots=True)
class Matcher:
    label: str
    _check: Callable[[object, str, list[str]], None]

    def __repr__(self) -> str:
        return self.label

    def __and__(self, other: object) -> Matcher:
        rhs = _coerce_matcher(other)

        def _and_check(actual: object, path: str, errors: list[str]) -> None:
            before = len(errors)
            self._check(actual, path, errors)
            if len(errors) == before:
                rhs._check(actual, path, errors)

        return Matcher(label=f"({self.label} & {rhs.label})", _check=_and_check)

    def __or__(self, other: object) -> Matcher:
        return any_of(self, other)

    def __invert__(self) -> Matcher:
        label = f"not ({self.label})"

        def _not_check(actual: object, path: str, errors: list[str]) -> None:
            probe: list[str] = []
            self._check(actual, path, probe)
            if not probe:
                errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

        return Matcher(label=label, _check=_not_check)


def _coerce_matcher(expected: object) -> Matcher:
    if isinstance(expected, Matcher):
        return expected
    return Matcher(
        label=_format_expected(expected),
        _check=lambda actual, path, errors: _match_value(actual, expected, path, errors),
    )


def _match_regex(
    actual: object, pattern: re.Pattern[str] | re.Pattern[bytes], path: str, errors: list[str]
) -> None:
    if isinstance(pattern.pattern, bytes):
        if not isinstance(actual, (bytes, bytearray)):
            errors.append(
                f"{_display_path(path)}: expected bytes matching regex {pattern.pattern!r}, "
                f"got {type(actual).__name__} ({actual!r})"
            )
            return
        if re.search(pattern.pattern, actual, pattern.flags) is None:
            errors.append(
                f"{_display_path(path)}: expected bytes matching regex {pattern.pattern!r}, "
                f"got {actual!r}"
            )
        return
    if not isinstance(actual, str):
        errors.append(
            f"{_display_path(path)}: expected str matching regex {pattern.pattern!r}, "
            f"got {type(actual).__name__} ({actual!r})"
        )
        return
    if re.search(pattern.pattern, actual, pattern.flags) is None:
        errors.append(
            f"{_display_path(path)}: expected str matching regex {pattern.pattern!r}, "
            f"got {actual!r}"
        )


def _match_predicate[T](
    actual: T,
    predicate: Callable[[T], object],
    label: str,
    path: str,
    errors: list[str],
) -> None:
    try:
        ok = bool(predicate(actual))
    except TypeError as exc:
        errors.append(
            f"{_display_path(path)}: expected {label}, got {actual!r} (raised TypeError: {exc})"
        )
        return
    if not ok:
        errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")


def _is_namedtuple(obj: object) -> bool:
    return isinstance(obj, tuple) and hasattr(obj, "_fields")


def _extract_field(actual: object, key: str, *, is_map: bool) -> object:
    if is_map:
        assert isinstance(actual, Mapping)
        return actual.get(key, _UNSET)
    return getattr(actual, key, _UNSET)


def _match_mapping_or_record(
    actual: object,
    expected: Mapping[object, object],
    path: str,
    errors: list[str],
) -> None:
    for key in expected:
        if not isinstance(key, str):
            raise TypeError(f"Expected mapping keys must be str, got {type(key).__name__}")
    is_map = isinstance(actual, Mapping)
    is_non_record_seq = isinstance(actual, (list, tuple)) and not _is_namedtuple(actual)
    if not is_map and (isinstance(actual, _SCALAR_NON_RECORDS) or is_non_record_seq):
        errors.append(
            f"{_display_path(path)}: expected mapping or record object, "
            f"got {type(actual).__name__} ({actual!r})"
        )
        return
    for key, exp_val in expected.items():
        assert isinstance(key, str)
        sub_path = _join_path(path, key)
        val = _extract_field(actual, key, is_map=is_map)
        if val is _UNSET:
            errors.append(
                f"{sub_path}: missing attribute or key (expected {_format_expected(exp_val)})"
            )
            continue
        _match_value(val, exp_val, sub_path, errors)


def _match_sequence(
    actual: object,
    expected: Sequence[object],
    path: str,
    errors: list[str],
) -> None:
    if not isinstance(actual, Sequence) or isinstance(actual, (str, bytes, bytearray)):
        errors.append(
            f"{_display_path(path)}: expected sequence, got {type(actual).__name__} ({actual!r})"
        )
        return
    if len(actual) != len(expected):
        errors.append(f"{_display_path(path)}: expected length {len(expected)}, got {len(actual)}")
        return
    for idx, (act_item, exp_item) in enumerate(zip(actual, expected, strict=True)):
        _match_value(act_item, exp_item, _join_path(path, f"[{idx}]"), errors)


def _match_value(actual: object, expected: object, path: str, errors: list[str]) -> None:
    if isinstance(expected, Matcher):
        expected._check(actual, path, errors)
        return
    if isinstance(expected, re.Pattern):
        _match_regex(actual, expected, path, errors)
        return
    if isinstance(expected, Mapping):
        _match_mapping_or_record(actual, expected, path, errors)
        return
    if isinstance(expected, Sequence) and not isinstance(expected, (str, bytes, bytearray)):
        _match_sequence(actual, expected, path, errors)
        return
    if callable(expected) and not isinstance(expected, type):
        _match_predicate(actual, expected, _format_expected(expected), path, errors)
        return
    if not _strict_eq(actual, expected):
        errors.append(f"{_display_path(path)}: expected {expected!r}, got {actual!r}")


def _matches_clean(actual: object, expected: object) -> bool:
    probe: list[str] = []
    _match_value(actual, expected, "", probe)
    return not probe


@overload
def assert_matches[T](actual: T, expected: object, /) -> T: ...


@overload
def assert_matches[T](actual: T, /, **fields: object) -> T: ...


def assert_matches[T](actual: T, expected: object = _UNSET, /, **fields: object) -> T:
    if expected is _UNSET and not fields:
        raise TypeError("assert_matches() requires an `expected` argument or keyword fields.")
    if expected is not _UNSET and fields:
        raise TypeError(
            "assert_matches() accepts either positional `expected` or kwargs, not both."
        )
    target = fields if expected is _UNSET else expected
    errors: list[str] = []
    _match_value(actual, target, "", errors)
    if errors:
        raise AssertionError("assert_matches() failed:\n  " + "\n  ".join(errors))
    return actual


def anything() -> Matcher:
    return Matcher(label="anything()", _check=lambda _a, _p, _e: None)


def not_none() -> Matcher:
    def _check(actual: object, path: str, errors: list[str]) -> None:
        if actual is None:
            errors.append(f"{_display_path(path)}: expected not None, got None")

    return Matcher(label="not_none()", _check=_check)


def any_of(*options: object) -> Matcher:
    if not options:
        raise ValueError("any_of() requires at least one option.")
    label = f"any_of({', '.join(_format_expected(o) for o in options)})"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        for opt in options:
            if _matches_clean(actual, opt):
                return
        errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def matching(predicate: Callable[..., object], /, *, label: str | None = None) -> Matcher:
    if not callable(predicate) or isinstance(predicate, type):
        raise TypeError("matching() requires a callable predicate (not a type).")
    resolved = label if label is not None else _format_expected(predicate)
    return Matcher(
        label=resolved,
        _check=lambda actual, path, errors: _match_predicate(
            actual, predicate, resolved, path, errors
        ),
    )


def ne(value: object, /) -> Matcher:
    label = f"!= {value!r}"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if _strict_eq(actual, value):
            errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def is_(target: object, /) -> Matcher:
    label = f"is {target!r}"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if actual is not target:
            errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


__all__ = [
    "_UNSET",
    "Matcher",
    "_display_path",
    "_format_expected",
    "_join_path",
    "_match_value",
    "_matches_clean",
    "any_of",
    "anything",
    "assert_matches",
    "is_",
    "matching",
    "ne",
    "not_none",
]
