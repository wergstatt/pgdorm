"""Collection, type, and ordering composable matchers for `assert_matches()`."""

import operator
from collections.abc import Callable, Mapping, Sequence, Sized
from types import UnionType
from typing import overload

from pgdorm.testing._matchers import (
    _UNSET,
    Matcher,
    _display_path,
    _format_expected,
    _join_path,
    _match_value,
    _matches_clean,
)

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
    if not isinstance(actual, (str, bytes, bytearray, Sequence, set, frozenset, Mapping)):
        return False
    try:
        return bool(item in actual)  # ty: ignore[unsupported-operator]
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
    "contains",
    "each",
    "ge",
    "gt",
    "has_length",
    "instance_of",
    "le",
    "lt",
    "unordered",
]
