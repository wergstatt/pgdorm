"""Core structural partial matcher `assert_matches()` and base `Matcher` combinators."""

import operator
import re
from collections.abc import Callable, Mapping, Sequence, Sized
from dataclasses import dataclass
from types import UnionType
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


type _TypeSpec = type[object] | UnionType | tuple[type[object] | UnionType, ...]


def _validate_type_spec(spec: object) -> tuple[type[object], ...]:
    if isinstance(spec, type):
        return (spec,)
    if isinstance(spec, UnionType):
        out: list[type[object]] = []
        for arg in spec.__args__:
            if not isinstance(arg, type):
                raise TypeError(
                    "instance_of() requires a type, union of types, or non-empty tuple of types."
                )
            out.append(arg)
        return tuple(out)
    if isinstance(spec, tuple) and spec:
        flattened: list[type[object]] = []
        for item in spec:
            if not isinstance(item, (type, UnionType)):
                raise TypeError(
                    "instance_of() requires a type, union of types, or non-empty tuple of types."
                )
            flattened.extend(_validate_type_spec(item))
        return tuple(flattened)
    raise TypeError("instance_of() requires a type, union of types, or non-empty tuple of types.")


def _format_type_spec(types_tuple: tuple[type[object], ...]) -> str:
    return " | ".join(t.__name__ for t in types_tuple)


@overload
def instance_of(expected_type: _TypeSpec, expected: object, /) -> Matcher: ...


@overload
def instance_of(expected_type: _TypeSpec, /, **fields: object) -> Matcher: ...


def instance_of(
    expected_type: _TypeSpec, expected: object = _UNSET, /, **fields: object
) -> Matcher:
    if expected is not _UNSET and fields:
        raise TypeError("instance_of() accepts either positional `expected` or kwargs, not both.")
    flat_types = _validate_type_spec(expected_type)
    type_name = _format_type_spec(flat_types)
    if expected is _UNSET and not fields:
        label = f"instance_of({type_name})"
    elif fields:
        kw_str = ", ".join(f"{k}={_format_expected(v)}" for k, v in fields.items())
        label = f"instance_of({type_name}, {kw_str})"
    else:
        label = f"instance_of({type_name}, {_format_expected(expected)})"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if not isinstance(actual, flat_types):
            errors.append(
                f"{_display_path(path)}: expected instance of {type_name}, "
                f"got {type(actual).__name__} ({actual!r})"
            )
            return
        if fields:
            _match_value(actual, fields, path, errors)
        elif expected is not _UNSET:
            _match_value(actual, expected, path, errors)

    return Matcher(label=label, _check=_check)


def _contains_matches(actual: object, item: object) -> bool:
    if isinstance(item, Matcher):
        is_collection = isinstance(actual, (Sequence, set, frozenset)) and not isinstance(
            actual, (str, bytes, bytearray)
        )
        return is_collection and any(_matches_clean(elem, item) for elem in actual)
    if isinstance(actual, str):
        return isinstance(item, str) and item in actual
    if isinstance(actual, (bytes, bytearray)):
        return isinstance(item, (int, bytes, bytearray)) and item in actual
    if not isinstance(actual, (Sequence, set, frozenset, Mapping)):
        return False
    try:
        return bool(item in actual)
    except TypeError:
        return False


def contains(item: object, /) -> Matcher:
    label = f"contains({_format_expected(item)})"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if not _contains_matches(actual, item):
            errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def _max_bipartite_matching(adj: list[list[int]], n: int) -> list[int]:
    match_right = [-1] * n

    def _augment(u: int, visited: list[bool]) -> bool:
        for v in adj[u]:
            if visited[v]:
                continue
            visited[v] = True
            if match_right[v] == -1 or _augment(match_right[v], visited):
                match_right[v] = u
                return True
        return False

    for u in range(n):
        _augment(u, [False] * n)
    return match_right


def unordered(items: Sequence[object], /) -> Matcher:
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
        raise TypeError("unordered() expects a sequence of expected items.")
    expected_list = list(items)
    label = f"unordered([{', '.join(_format_expected(x) for x in expected_list)}])"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if not isinstance(actual, (Sequence, set, frozenset)) or isinstance(
            actual, (str, bytes, bytearray)
        ):
            errors.append(
                f"{_display_path(path)}: expected sequence or set, "
                f"got {type(actual).__name__} ({actual!r})"
            )
            return
        actual_list = list(actual)
        n = len(expected_list)
        if len(actual_list) != n:
            errors.append(
                f"{_display_path(path)}: expected {n} item(s) (unordered), got {len(actual_list)}"
            )
            return
        adj = [
            [j for j, act_item in enumerate(actual_list) if _matches_clean(act_item, exp_item)]
            for exp_item in expected_list
        ]
        match_right = _max_bipartite_matching(adj, n)
        matched_left = {u for u in match_right if u != -1}
        if len(matched_left) == n:
            return
        unmatched_exp = [i for i in range(n) if i not in matched_left]
        unmatched_act = [j for j in range(n) if match_right[j] == -1]
        if len(unmatched_exp) == 1 and len(unmatched_act) == 1:
            e_idx = unmatched_exp[0]
            a_idx = unmatched_act[0]
            _match_value(
                actual_list[a_idx],
                expected_list[e_idx],
                _join_path(path, f"[{a_idx}]"),
                errors,
            )
            return
        exp_desc = ", ".join(_format_expected(expected_list[i]) for i in unmatched_exp)
        act_desc = ", ".join(repr(actual_list[j]) for j in unmatched_act)
        errors.append(
            f"{_display_path(path)}: unordered mismatch — unmatched expected "
            f"[{exp_desc}] vs actual [{act_desc}]"
        )

    return Matcher(label=label, _check=_check)


@overload
def each(expected: object, /) -> Matcher: ...


@overload
def each(**fields: object) -> Matcher: ...


def each(expected: object = _UNSET, /, **fields: object) -> Matcher:
    if expected is _UNSET and not fields:
        raise TypeError("each() requires an `expected` argument or keyword fields.")
    if expected is not _UNSET and fields:
        raise TypeError("each() accepts either positional `expected` or kwargs, not both.")
    target = fields if expected is _UNSET else expected
    if fields:
        kw_str = ", ".join(f"{k}={_format_expected(v)}" for k, v in fields.items())
        label = f"each({kw_str})"
    else:
        label = f"each({_format_expected(expected)})"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if not isinstance(actual, (Sequence, set, frozenset)) or isinstance(
            actual, (str, bytes, bytearray)
        ):
            errors.append(
                f"{_display_path(path)}: expected sequence or set, "
                f"got {type(actual).__name__} ({actual!r})"
            )
            return
        for idx, elem in enumerate(actual):
            _match_value(elem, target, _join_path(path, f"[{idx}]"), errors)

    return Matcher(label=label, _check=_check)


def has_length(expected: int | Matcher, /) -> Matcher:
    if isinstance(expected, bool) or not isinstance(expected, (int, Matcher)):
        raise TypeError("has_length() requires a non-negative int or a Matcher.")
    if isinstance(expected, int) and expected < 0:
        raise ValueError(f"has_length() length must be >= 0, got {expected}.")
    label = f"has_length({_format_expected(expected)})"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if not isinstance(actual, Sized):
            errors.append(
                f"{_display_path(path)}: expected sized object ({label}), "
                f"got {type(actual).__name__} ({actual!r})"
            )
            return
        actual_len = len(actual)
        if isinstance(expected, int):
            if actual_len != expected:
                errors.append(
                    f"{_display_path(path)}: expected length {expected}, got {actual_len}"
                )
            return
        len_path = f"len({path})" if path else "len(<root>)"
        expected._check(actual_len, len_path, errors)

    return Matcher(label=label, _check=_check)


def _make_cmp(op: Callable[..., object], symbol: str, bound: object) -> Matcher:
    label = f"{symbol} {bound!r}"

    def _check(actual: object, path: str, errors: list[str]) -> None:
        if isinstance(actual, bool) != isinstance(bound, bool):
            errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")
            return
        try:
            ok = bool(op(actual, bound))
        except TypeError:
            ok = False
        if not ok:
            errors.append(f"{_display_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def gt(bound: object, /) -> Matcher:
    return _make_cmp(operator.gt, ">", bound)


def ge(bound: object, /) -> Matcher:
    return _make_cmp(operator.ge, ">=", bound)


def lt(bound: object, /) -> Matcher:
    return _make_cmp(operator.lt, "<", bound)


def le(bound: object, /) -> Matcher:
    return _make_cmp(operator.le, "<=", bound)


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
    "contains",
    "each",
    "ge",
    "gt",
    "has_length",
    "instance_of",
    "is_",
    "le",
    "lt",
    "matching",
    "ne",
    "not_none",
    "unordered",
]
