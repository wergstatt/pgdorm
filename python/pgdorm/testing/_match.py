"""Partial subtree assertion and composable matcher helpers for `pgdorm.testing`."""

import operator
from collections.abc import Callable, Container, Sequence, Sized
from collections.abc import Set as AbstractSet
from contextlib import suppress
from types import UnionType
from typing import overload

from pgdorm.testing._match_core import (
    _MISSING,
    Matcher,
    _as_items,
    _bad_type,
    _collect_mismatches,
    _describe,
    _describe_target,
    _fmt_path,
    _is_equal,
    _is_seq,
    _make_any_of,
    _match_predicate,
    _matches,
    _predicate_label,
    _resolve_target,
)

__all__ = [
    "Matcher",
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

type _TypeSpec = type[object] | UnionType | tuple[type[object] | UnionType, ...]


def _augment_match(
    left: int, adj: list[list[int]], seen: list[bool], match_right: list[int]
) -> bool:
    for right in adj[left]:
        if seen[right]:
            continue
        seen[right] = True
        if match_right[right] == -1 or _augment_match(match_right[right], adj, seen, match_right):
            match_right[right] = left
            return True
    return False


def _check_unordered(
    actual: object, expected_items: tuple[object, ...], path: str, diffs: list[str]
) -> None:
    actual_items = _as_items(actual, path, diffs)
    if actual_items is None:
        return
    n = len(expected_items)
    if len(actual_items) != n:
        diffs.append(
            f"{_fmt_path(path)}: expected {n} item(s) (unordered), got {len(actual_items)}"
        )
        return
    adj = [
        [j for j, act in enumerate(actual_items) if _matches(act, exp)] for exp in expected_items
    ]
    match_right = [-1] * n
    for left in range(n):
        _augment_match(left, adj, [False] * n, match_right)
    matched_left = {left for left in match_right if left != -1}
    if len(matched_left) == n:
        return
    unmatched_exp = [i for i in range(n) if i not in matched_left]
    unmatched_act = [j for j, left in enumerate(match_right) if left == -1]
    if len(unmatched_exp) == 1:
        idx = unmatched_act[0]
        _collect_mismatches(
            actual_items[idx], expected_items[unmatched_exp[0]], f"{path}[{idx}]", diffs
        )
        return
    exp_s = ", ".join(_describe(expected_items[i]) for i in unmatched_exp)
    act_s = ", ".join(repr(actual_items[j]) for j in unmatched_act)
    diffs.append(
        f"{_fmt_path(path)}: unordered mismatch — "
        f"unmatched expected [{exp_s}]; unmatched actual [{act_s}]"
    )


def _single_type_entry(item: object) -> tuple[type[object] | UnionType, str] | None:
    if isinstance(item, type):
        return item, item.__name__
    if isinstance(item, UnionType) and all(isinstance(arg, type) for arg in item.__args__):
        return item, " | ".join(arg.__name__ for arg in item.__args__)
    return None


def _validate_type_spec(expected_type: object) -> tuple[_TypeSpec, str]:
    if (entry := _single_type_entry(expected_type)) is not None:
        return entry
    if isinstance(expected_type, tuple) and expected_type:
        specs: list[type[object] | UnionType] = []
        labels: list[str] = []
        for item in expected_type:
            if (item_entry := _single_type_entry(item)) is None:
                break
            specs.append(item_entry[0])
            labels.append(item_entry[1])
        else:
            return tuple(specs), " | ".join(labels)
    raise TypeError("instance_of() requires a type, union of types, or non-empty tuple of types")


def _compare_matcher(symbol: str, op: Callable[..., object], bound: object) -> Matcher:
    label = f"{symbol} {bound!r}"

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        ok = False
        if isinstance(actual, bool) == isinstance(bound, bool):
            with suppress(TypeError):
                ok = bool(op(actual, bound))
        if not ok:
            diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def _check_contains(actual: object, item: object, label: str, path: str, diffs: list[str]) -> None:
    if isinstance(item, Matcher):
        if (_is_seq(actual) or isinstance(actual, AbstractSet)) and any(
            _matches(elem, item) for elem in actual
        ):
            return
        diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")
        return
    if isinstance(actual, Container):
        with suppress(TypeError):
            if item in actual:
                return
    diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")


def _check_not_none(actual: object, path: str, diffs: list[str]) -> None:
    if actual is None:
        diffs.append(f"{_fmt_path(path)}: expected not None, got None")


_ANYTHING = Matcher(label="anything()", _check=lambda _a, _p, _d: None)
_NOT_NONE = Matcher(label="not_none()", _check=_check_not_none)


def anything() -> Matcher:
    return _ANYTHING


def not_none() -> Matcher:
    return _NOT_NONE


def any_of(*options: object) -> Matcher:
    if not options:
        raise ValueError("any_of() requires at least one option")
    return _make_any_of(options)


def contains(item: object, /) -> Matcher:
    """Match a container holding `item` (or sequence/set with an item matching a `Matcher`)."""
    label = f"contains({_describe(item)})"
    return Matcher(label=label, _check=lambda a, p, d: _check_contains(a, item, label, p, d))


def is_(target: object, /) -> Matcher:
    """Match a value identical (`is`) to `target` (e.g. a `TypeTable` singleton)."""
    label = f"is {target!r}"

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if actual is not target:
            diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


def ne(value: object, /) -> Matcher:
    """Match any value not equal (`!=`, bool-strict) to `value`."""
    label = f"!= {value!r}"

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if _is_equal(actual, value):
            diffs.append(f"{_fmt_path(path)}: expected {label}, got {actual!r}")

    return Matcher(label=label, _check=_check)


@overload
def instance_of(expected_type: _TypeSpec, /) -> Matcher: ...
@overload
def instance_of(expected_type: _TypeSpec, expected: object, /) -> Matcher: ...
@overload
def instance_of(expected_type: _TypeSpec, /, **fields: object) -> Matcher: ...


def instance_of(
    expected_type: _TypeSpec, expected: object = _MISSING, /, **fields: object
) -> Matcher:
    """Match an instance of `expected_type`, optionally asserting `expected` or `**fields`."""
    spec, type_label = _validate_type_spec(expected_type)
    if expected is not _MISSING and fields:
        raise TypeError("instance_of() accepts either positional `expected` or kwargs, not both")
    has_sub = expected is not _MISSING or bool(fields)
    sub_target: object = fields or expected
    suffix = f", {_describe_target(expected, fields)}" if has_sub else ""

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if not isinstance(actual, spec):
            diffs.append(_bad_type(path, f"instance of {type_label}", actual))
        elif has_sub:
            _collect_mismatches(actual, sub_target, path, diffs)

    return Matcher(label=f"instance_of({type_label}{suffix})", _check=_check)


def unordered(items: Sequence[object], /) -> Matcher:
    """Match a sequence or set containing `items` in any order (exact 1-to-1 bijection)."""
    if not _is_seq(items):
        raise TypeError("unordered() expects a sequence of expected items (not str/bytes)")
    expected_items = tuple(items)
    label = f"unordered([{', '.join(_describe(item) for item in expected_items)}])"
    return Matcher(label=label, _check=lambda a, p, d: _check_unordered(a, expected_items, p, d))


@overload
def each(expected: object, /) -> Matcher: ...
@overload
def each(**fields: object) -> Matcher: ...


def each(expected: object = _MISSING, /, **fields: object) -> Matcher:
    """Match a sequence or set where every element matches `expected` or `**fields`."""
    target = _resolve_target("each", expected, fields)

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if (items := _as_items(actual, path, diffs)) is None:
            return
        for idx, item in enumerate(items):
            _collect_mismatches(item, target, f"{path}[{idx}]", diffs)

    return Matcher(label=f"each({_describe_target(expected, fields)})", _check=_check)


def has_length(expected: int | Matcher, /) -> Matcher:
    if isinstance(expected, bool) or not isinstance(expected, (int, Matcher)):
        raise TypeError("has_length() expects a non-negative int or a Matcher")
    if isinstance(expected, int) and expected < 0:
        raise ValueError("has_length() length must be >= 0")
    label = f"has_length({expected!r})"

    def _check(actual: object, path: str, diffs: list[str]) -> None:
        if not isinstance(actual, Sized):
            diffs.append(_bad_type(path, f"sized object ({label})", actual))
            return
        actual_len = len(actual)
        if isinstance(expected, int):
            if actual_len != expected:
                diffs.append(f"{_fmt_path(path)}: expected length {expected}, got {actual_len}")
            return
        _collect_mismatches(actual_len, expected, f"len({_fmt_path(path)})", diffs)

    return Matcher(label=label, _check=_check)


def matching(predicate: Callable[..., object], /, *, label: str | None = None) -> Matcher:
    if not callable(predicate) or isinstance(predicate, type):
        raise TypeError("matching() requires a callable predicate (not a type)")
    lbl = label or _predicate_label(predicate)
    return Matcher(label=lbl, _check=lambda a, p, d: _match_predicate(a, predicate, lbl, p, d))


def gt(bound: object, /) -> Matcher:
    return _compare_matcher(">", operator.gt, bound)


def ge(bound: object, /) -> Matcher:
    return _compare_matcher(">=", operator.ge, bound)


def lt(bound: object, /) -> Matcher:
    return _compare_matcher("<", operator.lt, bound)


def le(bound: object, /) -> Matcher:
    return _compare_matcher("<=", operator.le, bound)


@overload
def assert_matches[T](actual: T, expected: object, /) -> T: ...
@overload
def assert_matches[T](actual: T, /, **fields: object) -> T: ...


def assert_matches[T](actual: T, expected: object = _MISSING, /, **fields: object) -> T:
    """Assert `actual` partially matches `expected` or keyword fields, returning `actual`."""
    target = _resolve_target("assert_matches", expected, fields)
    diffs: list[str] = []
    _collect_mismatches(actual, target, "", diffs)
    if diffs:
        bullet_list = "\n  - ".join(diffs)
        raise AssertionError(f"assert_matches() failed:\n  - {bullet_list}")
    return actual
