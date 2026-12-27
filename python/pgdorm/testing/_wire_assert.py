"""Composable async wire-trace assertion context manager (`assert_wire`)."""

import re
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from pgdorm.testing._matchers import Matcher, _match_value
from pgdorm.typing import Trace

type _SqlExpectation = str | re.Pattern[str] | Matcher


class _Traceable(Protocol):
    def trace(self) -> Trace: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _WireExpectations:
    rtts: int | Matcher | None
    queries: int | Matcher | None
    max_queries: int | None
    shapes: int | Matcher | None
    sql: Sequence[_SqlExpectation] | Matcher | None
    prepared_hits: bool | None
    n_plus_1_threshold: int | None


def _validate_non_neg_int_or_matcher(value: int | Matcher | None, name: str) -> None:
    if value is None or isinstance(value, Matcher):
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative int or Matcher, got {value!r}")


def _validate_non_neg_int(value: int | None, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative int, got {value!r}")


def _validate_sql_spec(sql: Sequence[_SqlExpectation] | Matcher | None) -> None:
    if sql is None or isinstance(sql, Matcher):
        return
    if isinstance(sql, (str, bytes, bytearray)) or not isinstance(sql, Sequence):
        raise TypeError(
            f"sql must be a Matcher or sequence of str/re.Pattern/Matcher, got {type(sql).__name__}"
        )


def _resolve_n_plus_1_threshold(no_n_plus_1: bool | int) -> int | None:
    if no_n_plus_1 is False:
        return None
    if no_n_plus_1 is True:
        return 3
    if not isinstance(no_n_plus_1, int) or no_n_plus_1 < 2:
        raise ValueError(f"no_n_plus_1 must be a bool or int >= 2, got {no_n_plus_1!r}")
    return no_n_plus_1


def _open_trace(target: _Traceable) -> Trace:
    trace_fn = getattr(target, "trace", None)
    if not callable(trace_fn):
        raise TypeError(
            f"assert_wire() expects a traceable pool or TestDB with .trace(), "
            f"got {type(target).__name__}"
        )
    tr = trace_fn()
    if not isinstance(tr, Trace):
        raise TypeError(
            f"assert_wire() expected target.trace() to return Trace, got {type(tr).__name__}"
        )
    return tr


def _verify_trace(tr: Trace, exp: _WireExpectations) -> None:
    errors: list[str] = []
    if exp.rtts is not None:
        _match_value(tr.rtts, exp.rtts, "rtts", errors)
    if exp.queries is not None:
        _match_value(tr.statement_count, exp.queries, "queries", errors)
    if exp.max_queries is not None and tr.statement_count > exp.max_queries:
        errors.append(f"max_queries: expected <= {exp.max_queries}, got {tr.statement_count}")
    if exp.shapes is not None:
        distinct_shapes = len({s.shape_hash for s in tr.statements if s.shape_hash != 0})
        _match_value(distinct_shapes, exp.shapes, "shapes", errors)
    if exp.sql is not None:
        _match_value(tr.sqls, exp.sql, "sql", errors)
    if exp.prepared_hits is not None and tr.all_prepared_cache_hits is not exp.prepared_hits:
        errors.append(
            f"prepared_hits: expected {exp.prepared_hits!r}, got {tr.all_prepared_cache_hits!r}"
        )
    if exp.n_plus_1_threshold is not None:
        for pat in tr.n_plus_1_patterns(threshold=exp.n_plus_1_threshold):
            label = pat.op_tag or f"shape:{pat.shape_hash}"
            errors.append(f"no_n_plus_1: detected {pat.count}x {label} ({pat.sql[:80]})")
    if errors:
        detail = "\n  ".join(errors)
        raise AssertionError(f"assert_wire() failed:\n  {detail}\n\n{tr.format_report()}")


@asynccontextmanager
async def assert_wire(
    target: _Traceable,
    *,
    rtts: int | Matcher | None = None,
    queries: int | Matcher | None = None,
    max_queries: int | None = None,
    shapes: int | Matcher | None = None,
    sql: Sequence[_SqlExpectation] | Matcher | None = None,
    prepared_hits: bool | None = None,
    no_n_plus_1: bool | int = False,
) -> AsyncGenerator[Trace]:
    tr = _open_trace(target)
    _validate_non_neg_int_or_matcher(rtts, "rtts")
    _validate_non_neg_int_or_matcher(queries, "queries")
    _validate_non_neg_int(max_queries, "max_queries")
    _validate_non_neg_int_or_matcher(shapes, "shapes")
    _validate_sql_spec(sql)
    if prepared_hits is not None and not isinstance(prepared_hits, bool):
        raise TypeError(f"prepared_hits must be bool or None, got {type(prepared_hits).__name__}")
    threshold = _resolve_n_plus_1_threshold(no_n_plus_1)
    if (
        rtts is None
        and queries is None
        and max_queries is None
        and shapes is None
        and sql is None
        and prepared_hits is None
        and threshold is None
    ):
        raise ValueError("assert_wire() requires at least one wire assertion constraint.")
    expectations = _WireExpectations(
        rtts=rtts,
        queries=queries,
        max_queries=max_queries,
        shapes=shapes,
        sql=sql,
        prepared_hits=prepared_hits,
        n_plus_1_threshold=threshold,
    )
    async with tr:
        yield tr
    _verify_trace(tr, expectations)


__all__ = ["assert_wire"]
