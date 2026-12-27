"""Compiled query/DDL result types (`CompiledQuery`, `CopyInPayload`, `KeyedFixpointPlan`)."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from pgdorm.model import QueryBuildError, SlotBinder, Table
from pgdorm.query._ast import Executable
from pgdorm.query._compile._ddl import CompiledDdl
from pgdorm.query._compile._shape_hash import compute_shape_hash

_INSPECT_HOOK: Callable[..., object] | None = None
_ATTACH_HOOK: Callable[..., object] | None = None


def register_coverage_hooks(
    inspect_fn: Callable[..., object],
    attach_fn: Callable[..., object],
) -> None:
    """Register `@sql-cov` coverage inspection and probe hooks without import cycles."""
    global _INSPECT_HOOK, _ATTACH_HOOK  # noqa: PLW0603
    _INSPECT_HOOK = inspect_fn
    _ATTACH_HOOK = attach_fn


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
    stmt_ast: object | None = None
    unprobeable_ack_reason: str | None = None
    param_names: tuple[str, ...] = ()
    param_binders: tuple[SlotBinder | None, ...] = ()
    custom_tags: tuple[str, ...] = ()
    result_formats: list[int] = field(default_factory=list)

    def wrap_server_json(self, single: bool) -> CompiledQuery:
        """Wrap a SELECT query in PostgreSQL server-side `row_to_json` / `json_agg`."""
        if (
            getattr(self.stmt_ast, "includes", ())
            or getattr(self.stmt_ast, "include_slots", ())
            or hasattr(getattr(self.stmt_ast, "into_target", None), "__pg_nested_plan__")
        ):
            raise QueryBuildError(
                "JsonMode.SERVER does not support nested .into(...) or .include(...) queries; "
                "use JsonMode.CLIENT"
            )
        body_sql = self.sql
        tag_suffix = ""
        if self.op_tag is not None:
            marker = f"\n/* op:{self.op_tag} */"
            if body_sql.endswith(marker):
                body_sql = body_sql[: -len(marker)]
                tag_suffix = marker
        upper_head = body_sql.lstrip().upper()
        if (
            not upper_head.startswith(("SELECT", "WITH", "TABLE", "VALUES"))
            and "RETURNING " not in upper_head
        ):
            raise QueryBuildError(
                "wrap_server_json() requires a SELECT query or DML with returning(...)"
            )
        indented = "\n".join(f"  {line}" for line in body_sql.splitlines())
        is_dml_ret = upper_head.startswith(("INSERT", "UPDATE", "DELETE", "MERGE"))
        if is_dml_ret:
            proj = (
                "SELECT row_to_json(_pgdorm_j)"
                if single
                else "SELECT coalesce(json_agg(row_to_json(_pgdorm_j)), '[]'::json)"
            )
            wrapped = f"WITH _pgdorm_j AS (\n{indented}\n)\n{proj}\nFROM _pgdorm_j{tag_suffix}"
        elif single:
            wrapped = (
                f"SELECT row_to_json(_pgdorm_j)\nFROM (\n{indented}\n) AS _pgdorm_j{tag_suffix}"
            )
        else:
            wrapped = (
                "SELECT coalesce(json_agg(row_to_json(_pgdorm_j)), '[]'::json)\n"
                f"FROM (\n{indented}\n) AS _pgdorm_j{tag_suffix}"
            )
        new_hash = compute_shape_hash(wrapped, self.param_types, custom_tags=self.custom_tags)
        return replace(self, sql=wrapped, shape_hash=new_hash, result_formats=[])

    def inspect_coverage(self, spec: object) -> object:
        """Delegate static SQL AST branch coverage inspection to `@sql-cov`'s analyzer."""
        if _INSPECT_HOOK is None:
            raise RuntimeError("SQL coverage inspect hook is not registered")
        return _INSPECT_HOOK(self, spec)

    def attach_coverage_probe(self, spec: object) -> tuple[CompiledQuery, object]:
        """Delegate shadow-probe SQL compilation to `@sql-cov`'s probe emitter."""
        if _ATTACH_HOOK is None:
            raise RuntimeError("SQL coverage probe hook is not registered")
        return _ATTACH_HOOK(self, spec)  # ty: ignore[invalid-explicit-return]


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
