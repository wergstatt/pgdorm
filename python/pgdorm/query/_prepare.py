import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import overload

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import PgValue, UntypedParamRef
from pgdorm.query._compile import HydrationTarget, compile_statement, hydration_target
from pgdorm.query._select import ReadQuery
from pgdorm.query._select_cols import Executable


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


@dataclass(frozen=True, kw_only=True, slots=True)
class ReadBoundQuery[RetT](BoundQuery[RetT], ReadQuery[RetT]):
    """Read-only bound query accepted by `ReadPool` and `ReadTransaction`."""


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

    def _resolve_bindings(
        self, args: tuple[PgValue, ...], kwargs: dict[str, PgValue]
    ) -> dict[str, PgValue]:
        if not kwargs and len(args) == len(self._param_names):
            return dict(zip(self._param_names, args, strict=False))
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
        return merged

    def bind(self, *args: PgValue, **kwargs: PgValue) -> BoundQuery[RetT]:
        return BoundQuery(_prepared=self, _bindings=self._resolve_bindings(args, kwargs))


class ReadPreparedQuery[RetT](PreparedQuery[RetT]):
    """Read-only prepared query whose `.bind(...)` returns a `ReadBoundQuery`."""

    __slots__ = ()

    def bind(self, *args: PgValue, **kwargs: PgValue) -> ReadBoundQuery[RetT]:
        return ReadBoundQuery(_prepared=self, _bindings=self._resolve_bindings(args, kwargs))


@overload
def prepare[RetT](
    stmt_or_fn: ReadQuery[RetT] | Callable[..., ReadQuery[RetT]],
) -> ReadPreparedQuery[RetT]: ...


@overload
def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]: ...


def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]:
    """Compile a statement or factory callable once for repeated `.bind(...)` execution (E7)."""
    if isinstance(stmt_or_fn, Executable):
        stmt = stmt_or_fn
        declared: list[str] = []
    else:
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
    )
    pq._cache[None] = base
    return pq
