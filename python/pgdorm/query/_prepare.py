import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, overload

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.query._compile import compile_statement, hydration_target
from pgdorm.query._compose import LateralJsonb, SetOp, WithQuery
from pgdorm.query._statements import Statement
from pgdorm.schema import ParamRef, Table


@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery[RetT]:
    """Precompiled query bound to concrete runtime arguments (zero AST/SQL rebuild, E7)."""

    _prepared: PreparedQuery[RetT]
    _bindings: tuple[tuple[str, Any], ...]

    def _compile_bound(self, *, search_path: str | None) -> RustCompiledQuery:
        template = self._prepared._template(search_path=search_path)
        return template.bind_slots(dict(self._bindings))

    @property
    def _bound_hydrate_cls(self) -> type[Table] | None:
        return self._prepared._hydrate_cls


class PreparedQuery[RetT]:
    """Compile-once, bind-many query handle skipping Python AST and Rust SQL compilation (E7)."""

    __slots__ = ("_cache", "_hydrate_cls", "_param_names", "_stmt")

    def __init__(
        self,
        stmt: Any,
        *,
        param_names: tuple[str, ...],
        hydrate_cls: type[Table] | None,
    ) -> None:
        self._stmt = stmt
        self._param_names = param_names
        self._hydrate_cls = hydrate_cls
        self._cache: dict[str | None, RustCompiledQuery] = {}

    def _template(self, *, search_path: str | None) -> RustCompiledQuery:
        cached = self._cache.get(search_path)
        if cached is not None:
            return cached
        compiled = compile_statement(self._stmt, search_path=search_path)
        self._cache[search_path] = compiled
        return compiled

    @property
    def param_names(self) -> tuple[str, ...]:
        return self._param_names

    @property
    def sql(self) -> str:
        return self._template(search_path=None).sql

    def bind(self, *args: Any, **kwargs: Any) -> BoundQuery[RetT]:
        if len(args) > len(self._param_names):
            raise TypeError(
                f"PreparedQuery.bind() takes at most {len(self._param_names)} positional "
                f"argument(s), got {len(args)}"
            )
        merged: dict[str, Any] = {}
        for name, val in zip(self._param_names, args, strict=False):
            merged[name] = val
        for name, val in kwargs.items():
            if name in merged:
                raise TypeError(f"PreparedQuery.bind() got multiple values for parameter {name!r}")
            merged[name] = val
        return BoundQuery(_prepared=self, _bindings=tuple(merged.items()))


@overload
def prepare[RetT](stmt_or_fn: Statement[RetT]) -> PreparedQuery[RetT]: ...


@overload
def prepare[RetT](stmt_or_fn: Callable[..., Statement[RetT]]) -> PreparedQuery[RetT]: ...


@overload
def prepare(
    stmt_or_fn: SetOp | WithQuery | LateralJsonb | Callable[..., SetOp | WithQuery | LateralJsonb],
) -> PreparedQuery[tuple[Any, ...]]: ...


def prepare(stmt_or_fn: Any) -> PreparedQuery[Any]:
    """Compile a statement or factory callable once for repeated `.bind(...)` execution (E7)."""
    if callable(stmt_or_fn):
        sig = inspect.signature(stmt_or_fn)
        declared: list[str] = []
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
    else:
        stmt = stmt_or_fn
        declared = []

    base = compile_statement(stmt, search_path=None)
    slot_names = tuple(base.param_slot_names)
    param_names = tuple(declared) if declared else slot_names
    pq: PreparedQuery[Any] = PreparedQuery(
        stmt,
        param_names=param_names,
        hydrate_cls=hydration_target(stmt),
    )
    pq._cache[None] = base
    return pq
