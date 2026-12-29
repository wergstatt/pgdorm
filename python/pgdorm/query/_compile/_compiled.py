"""Compiled query/DDL result types (`CompiledQuery`, `CopyInPayload`, `KeyedFixpointPlan`)."""

from collections.abc import Callable
from dataclasses import dataclass, field

from pgdorm.model import SlotBinder, Table
from pgdorm.query._ast import Executable
from pgdorm.query._compile._coverage_types import PreparedProbe
from pgdorm.query._compile._ddl import CompiledDdl

_INSPECT_HOOK: Callable[..., PreparedProbe] | None = None
_ATTACH_HOOK: Callable[..., tuple[CompiledQuery, PreparedProbe]] | None = None
_SERVER_JSON_HOOK: Callable[..., CompiledQuery] | None = None


def register_coverage_hooks(
    inspect_fn: Callable[..., PreparedProbe],
    attach_fn: Callable[..., tuple[CompiledQuery, PreparedProbe]],
) -> None:
    """Register `@sql-cov` coverage inspection and probe hooks without import cycles."""
    global _INSPECT_HOOK, _ATTACH_HOOK  # noqa: PLW0603
    _INSPECT_HOOK = inspect_fn
    _ATTACH_HOOK = attach_fn


def register_server_json_compiler(fn: Callable[..., CompiledQuery]) -> None:
    """Register the server-side JSON compiler hook without import cycles."""
    global _SERVER_JSON_HOOK  # noqa: PLW0603
    _SERVER_JSON_HOOK = fn


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    """Deterministic compiled PostgreSQL query with bind parameters, types, and AST metadata."""

    sql: str
    params: tuple[object, ...] = ()
    param_types: tuple[str, ...] = ()
    param_oids: tuple[int, ...] = ()
    shape_hash: int = 0
    op_tag: str | None = None
    cacheable: bool = True
    requires_pg19: bool = False
    timeout_ms: int | None = None
    search_path: str | None = None
    stmt_ast: Executable[object] | None = None
    unprobeable_ack_reason: str | None = None
    param_names: tuple[str, ...] = ()
    param_raw_types: tuple[str | None, ...] = ()
    param_binders: tuple[SlotBinder | None, ...] = ()
    custom_tags: tuple[str, ...] = ()
    is_template: bool = False
    is_server_json: bool = False
    result_formats: list[int] = field(default_factory=list)
    custom_types: tuple[str, ...] = ()
    str_result_cols: tuple[int, ...] = ()

    def wrap_server_json(self, single: bool, *, include_secrets: bool = False) -> CompiledQuery:
        """Wrap a SELECT or RETURNING DML in 1-RTT PostgreSQL server-side JSON."""
        if _SERVER_JSON_HOOK is None:
            # coverage-boundary: unreachable; hook registered at package import
            raise RuntimeError("Server JSON compiler hook is not registered")  # pragma: no cover
        return _SERVER_JSON_HOOK(self, single=single, include_secrets=include_secrets)

    def inspect_coverage(self, spec: object) -> PreparedProbe:
        """Delegate static SQL AST branch coverage inspection to `@sql-cov`'s analyzer."""
        if _INSPECT_HOOK is None:
            # coverage-boundary: unreachable; hook registered at package import
            raise RuntimeError("SQL coverage inspect hook is not registered")  # pragma: no cover
        return _INSPECT_HOOK(self, spec)

    def attach_coverage_probe(self, spec: object) -> tuple[CompiledQuery, PreparedProbe]:
        """Delegate shadow-probe SQL compilation to `@sql-cov`'s probe emitter."""
        if _ATTACH_HOOK is None:
            # coverage-boundary: unreachable; hook registered at package import
            raise RuntimeError("SQL coverage probe hook is not registered")  # pragma: no cover
        return _ATTACH_HOOK(self, spec)


@dataclass(frozen=True, kw_only=True, slots=True)
class CopyInPayload:
    """Validated columnar payload prepared for binary `COPY ... FROM STDIN`."""

    schema: str | None
    table: str
    columns: tuple[str, ...]
    column_arrays: tuple[list[object], ...]
    param_types: tuple[str, ...]
    param_oids: tuple[int, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointPlan:
    """Validated execution plan for `USING KEY` / `iterate_keyed` temp-table fixpoint loops."""

    state_table: type[Table]
    ddl: tuple[CompiledDdl, ...]
    reset_stmt: Executable[object] | None
    seed_stmt: Executable[object] | None
    step_stmts: tuple[Executable[object], ...]
    tracked_indices: tuple[int, ...]
