"""`PreparedQuery[T]` and `BoundQuery[T]` named-slot query preparation."""

import inspect
import weakref
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import CodeType, FrameType
from typing import Generic, Protocol, TypeVar, overload, runtime_checkable

from pgdorm._compat import disjoint_base
from pgdorm.model import ExprBase, ParamNode, ParamRef, QueryBuildError, UntypedParamRef
from pgdorm.query._ast import Executable, ReadQuery
from pgdorm.query._compile._bind import coerce_bind_fast
from pgdorm.query._compile._compile_core import ast_hydration_target, compile_ast_statement
from pgdorm.query._compile._compiled import CompiledQuery

_T_co = TypeVar("_T_co", covariant=True)


@runtime_checkable
class _HasCode(Protocol):
    @property
    def __code__(self) -> CodeType: ...


_PREPARED_REGISTRY: weakref.WeakSet[PreparedQuery[object]] = weakref.WeakSet()
_CACHE_MAX = 64


def registered_prepared_queries() -> tuple[PreparedQuery[object], ...]:
    """Return all live `PreparedQuery` instances registered for coverage discovery."""
    return tuple(_PREPARED_REGISTRY)


def _find_external_frame(frame: FrameType | None) -> tuple[str, int, str] | None:
    cur = frame
    while cur is not None:
        fname = cur.f_code.co_filename
        if "pgdorm/query/" not in fname and "pgdorm\\query\\" not in fname:
            return (fname, cur.f_lineno, cur.f_code.co_name)
        cur = cur.f_back
    return None


def _capture_callsite() -> tuple[str, int, str] | None:
    frame = inspect.currentframe()
    try:
        return _find_external_frame(frame.f_back if frame is not None else None)
    finally:
        del frame


type _SlotPair = tuple[Callable[[CompiledQuery], object], Callable[[CompiledQuery, object], None]]

_COMPILED_COPY_DESCS: tuple[_SlotPair, ...] = tuple(
    (CompiledQuery.__dict__[s].__get__, CompiledQuery.__dict__[s].__set__)
    for s in CompiledQuery.__slots__
    if s not in ("params", "is_template")
)


def _clone_bound_query(tpl: CompiledQuery, params: tuple[object, ...]) -> CompiledQuery:
    cloned = object.__new__(CompiledQuery)
    for getter, setter in _COMPILED_COPY_DESCS:
        setter(cloned, getter(tpl))
    object.__setattr__(cloned, "params", params)
    object.__setattr__(cloned, "is_template", False)
    return cloned


def _bind_template_values(tpl: CompiledQuery, bound_values: Mapping[str, object]) -> CompiledQuery:
    params = tuple(
        tpl_val
        if not name
        else coerce_bind_fast(
            binder.bind(bound_values[name]) if binder else bound_values[name], raw_t
        )
        for name, raw_t, binder, tpl_val in zip(
            tpl.param_names, tpl.param_raw_types, tpl.param_binders, tpl.params, strict=True
        )
    )
    return _clone_bound_query(tpl, params)


@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery(Executable[_T_co], Generic[_T_co]):  # noqa: UP046
    """Prepared query bound to concrete runtime parameter values."""

    prepared: PreparedQuery[_T_co]
    bound_values: Mapping[str, object]
    _cov_stmt: Executable[object] | None = None
    _cov_def_callsite: tuple[str, int, str] | None = None

    @property
    def op_tag(self) -> str | None:
        return self.prepared._stmt.op_tag

    @property
    def timeout_ms(self) -> int | None:
        return self.prepared._stmt.timeout_ms

    @property
    def unprobeable_ack_reason(self) -> str | None:
        return self.prepared._stmt.unprobeable_ack_reason

    @property
    def _bound_hydrate_cls(self) -> object | None:
        return ast_hydration_target(self.prepared._stmt)

    def _compile_bound(self, *, search_path: str | None = None) -> CompiledQuery:
        expected = self.prepared._param_name_set
        provided = self.bound_values.keys()
        if provided != expected:
            missing = sorted(expected - provided)
            if missing:
                raise QueryBuildError(f"missing bind parameter(s): {', '.join(missing)}")
            unexpected = sorted(provided - expected)
            raise QueryBuildError(f"unexpected bind parameter(s): {', '.join(unexpected)}")
        tpl = self.prepared._template(search_path=search_path)
        if not expected:
            return _clone_bound_query(tpl, tpl.params)
        return _bind_template_values(tpl, self.bound_values)


class ReadBoundQuery(BoundQuery[_T_co], ReadQuery[_T_co], Generic[_T_co]):  # noqa: UP046
    """Read-only subclass of `BoundQuery` accepted by `ReadPool` and `ReadTransaction`."""

    __slots__ = ()


@disjoint_base
class PreparedQuery(Generic[_T_co]):  # noqa: UP046
    """Precompiled SQL template with named parameter slots and bounded search-path cache."""

    __slots__ = (
        "__weakref__",
        "_cache",
        "_cov_def_callsite",
        "_is_read",
        "_param_name_set",
        "_param_names",
        "_stmt",
    )

    def __init__(
        self,
        stmt: Executable[_T_co],
        param_names: tuple[str, ...],
        *,
        callsite: tuple[str, int, str] | None = None,
    ) -> None:
        self._stmt = stmt
        self._param_names = param_names
        self._param_name_set = frozenset(param_names)
        self._is_read = isinstance(stmt, ReadQuery)
        self._cache: OrderedDict[str | None, CompiledQuery] = OrderedDict()
        self._cov_def_callsite = callsite
        _PREPARED_REGISTRY.add(self)

    @property
    def param_names(self) -> tuple[str, ...]:
        return self._param_names

    @property
    def sql(self) -> str:
        return self._template(search_path=None).sql

    @property
    def statement(self) -> Executable[_T_co]:
        return self._stmt

    def _template(self, *, search_path: str | None = None) -> CompiledQuery:
        cached = self._cache.get(search_path)
        if cached is not None:
            if len(self._cache) > 1:
                self._cache.move_to_end(search_path)
            return cached
        compiled = compile_ast_statement(self._stmt, search_path=search_path, is_template=True)
        self._cache[search_path] = compiled
        while len(self._cache) > _CACHE_MAX:
            self._cache.popitem(last=False)
        return compiled

    def bind(self, *args: object, **kwargs: object) -> BoundQuery[_T_co]:
        if not args:
            bound: dict[str, object] = kwargs
        else:
            if len(args) > len(self._param_names):
                msg = (
                    f"PreparedQuery.bind() takes at most {len(self._param_names)} positional "
                    f"arguments ({len(args)} given)"
                )
                raise TypeError(msg)
            bound = dict(zip(self._param_names, args, strict=False))
            for name, val in kwargs.items():
                if name in bound:
                    raise TypeError(
                        f"PreparedQuery.bind() got multiple values for parameter {name!r}"
                    )
                bound[name] = val
        cls = ReadBoundQuery if self._is_read else BoundQuery
        return cls(
            prepared=self,
            bound_values=bound,
            _cov_stmt=self._stmt,
            _cov_def_callsite=self._cov_def_callsite,
        )


class ReadPreparedQuery(PreparedQuery[_T_co], Generic[_T_co]):  # noqa: UP046
    """Read-only `PreparedQuery` whose `.bind(...)` returns a `ReadBoundQuery[T]`."""

    __slots__ = ()

    def bind(self, *args: object, **kwargs: object) -> ReadBoundQuery[_T_co]:
        res = super().bind(*args, **kwargs)
        assert isinstance(res, ReadBoundQuery)
        return res


def _collect_param_names(obj: object, seen: dict[str, None]) -> None:
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    if isinstance(obj, (ParamNode, ParamRef, UntypedParamRef)):
        seen.setdefault(obj.name, None)
    elif isinstance(obj, ExprBase):
        _collect_param_names(obj.node, seen)
    elif isinstance(obj, (tuple, list)):
        for item in obj:
            _collect_param_names(item, seen)
    elif isinstance(obj, Mapping):
        for v in obj.values():
            _collect_param_names(v, seen)
    else:
        _collect_slot_attrs(obj, seen)


def _collect_slot_attrs(obj: object, seen: dict[str, None]) -> None:
    skip = {"__weakref__", "__dict__", "table", "into_target", "include_slots"}
    seen_attrs: set[str] = set()
    for cls in type(obj).__mro__:
        slots = getattr(cls, "__slots__", ())
        for attr in (slots,) if isinstance(slots, str) else slots:
            if attr in skip or attr in seen_attrs:
                continue
            seen_attrs.add(attr)
            if (val := getattr(obj, attr, None)) is not None and val is not obj:
                _collect_param_names(val, seen)


@overload
def prepare[T](
    query_or_fn: ReadQuery[T] | Callable[..., ReadQuery[T]],
) -> ReadPreparedQuery[T]: ...


@overload
def prepare[T](
    query_or_fn: Executable[T] | Callable[..., Executable[T]],
) -> PreparedQuery[T]: ...


def prepare[T](query_or_fn: Executable[T] | Callable[..., Executable[T]]) -> PreparedQuery[T]:
    """Prepare a query or lambda builder for cached O(1)-shape repeated execution."""
    callsite = _capture_callsite()
    if callable(query_or_fn) and not isinstance(query_or_fn, Executable):
        unwrapped = inspect.unwrap(query_or_fn)
        if isinstance(unwrapped, _HasCode):
            code = unwrapped.__code__
            callsite = (code.co_filename, code.co_firstlineno, code.co_name)
        sig = inspect.signature(query_or_fn)
        names: list[str] = []
        param_refs: list[UntypedParamRef] = []
        for pname, p in sig.parameters.items():
            if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                raise TypeError("prepare() does not support *args or **kwargs parameters")
            names.append(pname)
            param_refs.append(UntypedParamRef(name=pname))
        stmt = query_or_fn(*param_refs)
        if not isinstance(stmt, Executable):
            raise TypeError(f"prepare() callable must return a query, got {type(stmt).__name__}")
        pq_cls = ReadPreparedQuery if isinstance(stmt, ReadQuery) else PreparedQuery
        return pq_cls(stmt, tuple(names), callsite=callsite)
    if not isinstance(query_or_fn, Executable):
        raise TypeError(f"prepare() expects a query or callable, got {type(query_or_fn).__name__}")
    seen: dict[str, None] = {}
    _collect_param_names(query_or_fn, seen)
    pq_cls = ReadPreparedQuery if isinstance(query_or_fn, ReadQuery) else PreparedQuery
    return pq_cls(query_or_fn, tuple(seen.keys()), callsite=callsite)
