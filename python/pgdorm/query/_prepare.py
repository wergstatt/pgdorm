import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast, overload

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.query._compile import HydrationTarget, compile_statement, hydration_target
from pgdorm.query._compose import LateralJsonb, SetOp, WithQuery
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Statement,
    Update,
)
from pgdorm.query._merge import Merge
from pgdorm.query._select import QueryRow, ResultRow, Select
from pgdorm.schema import ParamRef, PgValue, Table

_PREPARABLE_TYPES = (
    Select,
    Insert,
    InsertMany,
    InsertSubtype,
    Update,
    Delete,
    Merge,
    SetOp,
    WithQuery,
    LateralJsonb,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery[RetT]:
    """Precompiled query bound to concrete runtime arguments (zero AST/SQL rebuild, E7)."""

    _prepared: PreparedQuery[RetT]
    _bindings: tuple[tuple[str, PgValue], ...]

    def _compile_bound(self, *, search_path: str | None) -> RustCompiledQuery:
        template = self._prepared._template(search_path=search_path)
        return template.bind_slots(dict(self._bindings))

    @property
    def _bound_hydrate_cls(self) -> HydrationTarget:
        return self._prepared._hydrate_cls


class PreparedQuery[RetT]:
    """Compile-once, bind-many query handle skipping Python AST and Rust SQL compilation (E7)."""

    __slots__ = ("_cache", "_compile_fn", "_hydrate_cls", "_param_names")

    def __init__(
        self,
        compile_fn: Callable[[str | None], RustCompiledQuery],
        *,
        param_names: tuple[str, ...],
        hydrate_cls: HydrationTarget,
    ) -> None:
        self._compile_fn = compile_fn
        self._param_names = param_names
        self._hydrate_cls = hydrate_cls
        self._cache: dict[str | None, RustCompiledQuery] = {}

    def _template(self, *, search_path: str | None) -> RustCompiledQuery:
        cached = self._cache.get(search_path)
        if cached is not None:
            return cached
        compiled = self._compile_fn(search_path)
        self._cache[search_path] = compiled
        return compiled

    @property
    def param_names(self) -> tuple[str, ...]:
        return self._param_names

    @property
    def sql(self) -> str:
        return self._template(search_path=None).sql

    def bind(self, *args: PgValue, **kwargs: PgValue) -> BoundQuery[RetT]:
        if len(args) > len(self._param_names):
            raise TypeError(
                f"PreparedQuery.bind() takes at most {len(self._param_names)} positional "
                f"argument(s), got {len(args)}"
            )
        merged: dict[str, PgValue] = {}
        for name, val in zip(self._param_names, args, strict=False):
            merged[name] = val
        for name, val in kwargs.items():
            if name in merged:
                raise TypeError(f"PreparedQuery.bind() got multiple values for parameter {name!r}")
            merged[name] = val
        return BoundQuery(_prepared=self, _bindings=tuple(merged.items()))


type _Preparable[T: Table, S: Table, RetT] = (
    Statement[T, S, RetT] | SetOp | WithQuery | LateralJsonb
)


@overload
def prepare[T: Table, S: Table, RetT](stmt_or_fn: Statement[T, S, RetT]) -> PreparedQuery[RetT]: ...


@overload
def prepare[T: Table, S: Table, RetT](
    stmt_or_fn: Callable[..., Statement[T, S, RetT]],
) -> PreparedQuery[RetT]: ...


@overload
def prepare(
    stmt_or_fn: SetOp | WithQuery | LateralJsonb | Callable[..., SetOp | WithQuery | LateralJsonb],
) -> PreparedQuery[ResultRow]: ...


def prepare[T: Table, S: Table, RetT](
    stmt_or_fn: _Preparable[T, S, RetT] | Callable[..., _Preparable[T, S, RetT]],
) -> PreparedQuery[RetT] | PreparedQuery[ResultRow]:
    """Compile a statement or factory callable once for repeated `.bind(...)` execution (E7)."""
    if isinstance(stmt_or_fn, _PREPARABLE_TYPES):
        stmt: _Preparable[T, S, RetT] = stmt_or_fn
        declared: list[str] = []
    else:
        sig = inspect.signature(stmt_or_fn)
        declared = []
        refs: list[ParamRef] = []
        for p in sig.parameters.values():
            if p.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                raise TypeError("pg.prepare(fn) does not support *args or **kwargs parameters")
            declared.append(p.name)
            refs.append(ParamRef(name=p.name))
        stmt = stmt_or_fn(*refs)

    base = compile_statement(stmt, search_path=None)
    slot_names = tuple(base.param_slot_names)
    param_names = tuple(declared) if declared else slot_names
    pq: PreparedQuery[QueryRow] = PreparedQuery(
        lambda sp: compile_statement(stmt, search_path=sp),
        param_names=param_names,
        hydrate_cls=hydration_target(stmt),
    )
    pq._cache[None] = base
    return cast(PreparedQuery[RetT] | PreparedQuery[ResultRow], pq)
