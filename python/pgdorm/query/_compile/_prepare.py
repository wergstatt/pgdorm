import dataclasses
import inspect
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, is_dataclass
from typing import overload
from weakref import WeakSet

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import (
    ColBase,
    ExprBase,
    OrderSpec,
    ParamRefBase,
    PgValue,
    SlotBinder,
    Table,
    UntypedParamRef,
)
from pgdorm.query._clauses import Executable, ReadQuery
from pgdorm.query._compile._compile import compile_statement
from pgdorm.query._compile._compile_hydrate import HydrationTarget, hydration_target


def _binder_for_col(col: ColBase, ref: ParamRefBase) -> SlotBinder | None:
    return ref._slot_binder() or SlotBinder.from_col(col)


def _collect_set_pair_binders(
    tbl: type[Table], pairs: tuple[tuple[str, object], ...], out: dict[str, SlotBinder]
) -> None:
    cols = tbl.__pg_columns__
    for col_name, val in pairs:
        if isinstance(val, ParamRefBase) and (b := _binder_for_col(cols[col_name], val)):
            out.setdefault(val.name, b)


def _collect_table_inst_binders(inst: Table, out: dict[str, SlotBinder]) -> None:
    for col in type(inst).__pg_columns__.values():
        val = getattr(inst, col.slot_name, None)
        if isinstance(val, ParamRefBase) and (b := _binder_for_col(col, val)):
            out.setdefault(val.name, b)


def _collect_table_scoped_binders(node: object, out: dict[str, SlotBinder]) -> None:
    tbl = getattr(node, "_table", None)
    if not (isinstance(tbl, type) and issubclass(tbl, Table)):
        return
    if sets := getattr(node, "_sets", ()):
        _collect_set_pair_binders(tbl, sets, out)
    if (oc := getattr(node, "_on_conflict", None)) is not None and oc.sets:
        _collect_set_pair_binders(tbl, oc.sets, out)


def _push_ast_children(node: object, stack: list[object]) -> None:
    if isinstance(node, (tuple, list)):
        stack.extend(node)
    elif is_dataclass(node):
        stack.extend(getattr(node, f.name) for f in dataclasses.fields(node))
    elif isinstance(node, Table):
        stack.extend(getattr(node, c.slot_name, None) for c in type(node).__pg_columns__.values())


def _visit_ast_node(node: object, out: dict[str, SlotBinder], stack: list[object]) -> None:
    if isinstance(node, ExprBase):
        for name, binder in node._slot_binders:
            out.setdefault(name, binder)
        stack.extend(getattr(node, "_subqueries", ()))
        return
    if isinstance(node, OrderSpec):
        for name, binder in node._get_slot_binders():
            out.setdefault(name, binder)
        return
    if isinstance(node, ParamRefBase):
        if (binder := node._slot_binder()) is not None:
            out.setdefault(node.name, binder)
        return
    if isinstance(node, Table):
        _collect_table_inst_binders(node, out)
    else:
        _collect_table_scoped_binders(node, out)
    _push_ast_children(node, stack)


def _collect_slot_binders(stmt: object) -> frozendict[str, SlotBinder]:
    out: dict[str, SlotBinder] = {}
    seen: set[int] = set()
    stack: list[object] = [stmt]
    while stack:
        node = stack.pop()
        if node is None or isinstance(node, (str, bytes, int, float, type)):
            continue
        nid = id(node)
        if nid in seen:
            continue
        seen.add(nid)
        _visit_ast_node(node, out, stack)
    return frozendict(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery[RetT](Executable[RetT]):
    """Precompiled query bound to concrete runtime arguments (zero AST/SQL rebuild, E7)."""

    _prepared: PreparedQuery[RetT]
    _bindings: Mapping[str, PgValue]

    def _compile_bound(self, *, search_path: str | None) -> RustCompiledQuery:
        return self._prepared._template(search_path=search_path).bind_slots(self._bindings)

    @property
    def _bound_hydrate_cls(self) -> HydrationTarget:
        return self._prepared._hydrate_cls

    @property
    def _cov_stmt(self) -> Executable[object] | None:
        return self._prepared._stmt

    @property
    def _cov_def_callsite(self) -> tuple[str, int, str] | None:
        return self._prepared._def_callsite


@dataclass(frozen=True, kw_only=True, slots=True)
class ReadBoundQuery[RetT](BoundQuery[RetT], ReadQuery[RetT]):
    """Read-only bound query accepted by `ReadPool` and `ReadTransaction`."""


class PreparedQuery[RetT]:
    """Compile-once, bind-many query handle skipping Python AST and Rust SQL compilation (E7)."""

    __slots__ = (
        "__weakref__",
        "_cache",
        "_compile_fn",
        "_def_callsite",
        "_hydrate_cls",
        "_param_names",
        "_slot_binders",
        "_stmt",
    )

    def __init__(
        self,
        compile_fn: Callable[[str | None], RustCompiledQuery],
        *,
        param_names: tuple[str, ...],
        hydrate_cls: HydrationTarget,
        stmt: Executable[object] | None = None,
        def_callsite: tuple[str, int, str] | None = None,
        slot_binders: frozendict[str, SlotBinder] = frozendict(),
    ) -> None:
        self._compile_fn = compile_fn
        self._param_names = param_names
        self._hydrate_cls = hydrate_cls
        self._stmt = stmt
        self._def_callsite = def_callsite
        self._slot_binders = slot_binders
        self._cache: dict[str | None, RustCompiledQuery] = {}
        _PREPARED_REGISTRY.add(self)

    def _template(self, *, search_path: str | None) -> RustCompiledQuery:
        cached = self._cache.get(search_path)
        if cached is not None:
            return cached
        compiled = self._compile_fn(search_path)
        if len(self._cache) >= _MAX_SEARCH_PATH_CACHE:
            self._cache.pop(next(iter(self._cache)))
        self._cache[search_path] = compiled
        return compiled

    @property
    def param_names(self) -> tuple[str, ...]:
        return self._param_names

    @property
    def sql(self) -> str:
        return self._template(search_path=None).sql

    def _apply_slot_binders(self, bindings: dict[str, PgValue]) -> dict[str, PgValue]:
        if not self._slot_binders:
            return bindings
        for name, binder in self._slot_binders.items():
            if name in bindings:
                bindings[name] = binder.bind(bindings[name])
        return bindings

    def _resolve_bindings(
        self, args: tuple[PgValue, ...], kwargs: dict[str, PgValue]
    ) -> dict[str, PgValue]:
        if not kwargs and len(args) == len(self._param_names):
            return self._apply_slot_binders(dict(zip(self._param_names, args, strict=False)))
        if len(args) > len(self._param_names):
            raise TypeError(
                f"PreparedQuery.bind() takes at most {len(self._param_names)} positional "
                f"argument(s), got {len(args)}"
            )
        merged: dict[str, PgValue] = dict(zip(self._param_names, args, strict=False))
        for name, val in kwargs.items():
            if name in merged:
                raise TypeError(f"PreparedQuery.bind() got multiple values for parameter {name!r}")
            merged[name] = val
        return self._apply_slot_binders(merged)

    def bind(self, *args: PgValue, **kwargs: PgValue) -> BoundQuery[RetT]:
        return BoundQuery(_prepared=self, _bindings=self._resolve_bindings(args, kwargs))


class ReadPreparedQuery[RetT](PreparedQuery[RetT]):
    """Read-only prepared query whose `.bind(...)` returns a `ReadBoundQuery`."""

    __slots__ = ()

    def bind(self, *args: PgValue, **kwargs: PgValue) -> ReadBoundQuery[RetT]:
        return ReadBoundQuery(_prepared=self, _bindings=self._resolve_bindings(args, kwargs))


_MAX_SEARCH_PATH_CACHE = 64
_PREPARED_REGISTRY: WeakSet[PreparedQuery[object]] = WeakSet()


def registered_prepared_queries() -> tuple[PreparedQuery[object], ...]:
    """Return all currently live `PreparedQuery` instances registered in this process."""
    return tuple(_PREPARED_REGISTRY)


@overload
def prepare[RetT](
    stmt_or_fn: ReadQuery[RetT] | Callable[..., ReadQuery[RetT]],
) -> ReadPreparedQuery[RetT]: ...


@overload
def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]: ...


def _frame_callsite(depth: int) -> tuple[str, int, str]:
    frame = sys._getframe(depth)
    return (frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name)


def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]:
    """Compile a statement or factory callable once for repeated `.bind(...)` execution (E7)."""
    if isinstance(stmt_or_fn, Executable):
        stmt = stmt_or_fn
        declared: list[str] = []
        def_callsite: tuple[str, int, str] | None = _frame_callsite(2)
    else:
        unwrapped = inspect.unwrap(stmt_or_fn)
        code = getattr(unwrapped, "__code__", None)
        def_callsite = (
            (code.co_filename, code.co_firstlineno, code.co_name)
            if code is not None
            else _frame_callsite(2)
        )
        sig = inspect.signature(stmt_or_fn)
        declared = []
        refs: list[UntypedParamRef] = []
        for p in sig.parameters.values():
            if p.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                raise TypeError("pg.prepare(fn) does not support *args or **kwargs parameters")
            declared.append(p.name)
            refs.append(UntypedParamRef(name=p.name))
        stmt = stmt_or_fn(*refs)

    base = compile_statement(stmt, search_path=None)
    slot_names = tuple(base.param_slot_names)
    param_names = tuple(declared) if declared else slot_names
    pq_cls: type[PreparedQuery[RetT]] = (
        ReadPreparedQuery if isinstance(stmt, ReadQuery) else PreparedQuery
    )
    pq = pq_cls(
        lambda sp: compile_statement(stmt, search_path=sp),
        param_names=param_names,
        hydrate_cls=hydration_target(stmt),
        stmt=stmt,
        def_callsite=def_callsite,
        slot_binders=_collect_slot_binders(stmt),
    )
    pq._cache[None] = base
    return pq
