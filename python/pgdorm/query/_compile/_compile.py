"""Top-level query compiler (`compile`, `compile_statement`, `hydration_target`, `target_table`)."""

from pgdorm.query._ast import Executable
from pgdorm.query._compile._compile_core import (
    ast_hydration_target,
    compile_ast_statement,
    target_table_of,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._prepare import BoundQuery, PreparedQuery


def compile_prepared_template[T](
    stmt: Executable[T], *, search_path: str | None = None
) -> CompiledQuery:
    """Compile a `PreparedQuery` template (with placeholder slots)."""
    return compile_ast_statement(stmt, search_path=search_path, is_template=True)


def compile_bound_query[T](
    bound: BoundQuery[T], *, search_path: str | None = None
) -> CompiledQuery:
    """Bind concrete values into a cached `PreparedQuery` template."""
    return bound._compile_bound(search_path=search_path)


def compile_statement(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
) -> CompiledQuery:
    """Compile any executable `pgdorm` query into a `CompiledQuery`."""
    if isinstance(stmt, BoundQuery):
        return stmt._compile_bound(search_path=search_path)
    if isinstance(stmt, PreparedQuery):
        return stmt._template(search_path=search_path)
    return compile_ast_statement(stmt, search_path=search_path)


def compile[T](
    stmt: Executable[T] | PreparedQuery[T],
    *,
    search_path: str | None = None,
) -> CompiledQuery:
    """Public query compilation entry point (`pgd.compile(...)`)."""
    return compile_statement(stmt, search_path=search_path)


def hydration_target(stmt: Executable[object] | PreparedQuery[object]) -> object | None:
    """Resolve runtime hydration target (`Table`, `TypeTable`, `.into()` plan, or tuple post)."""
    if isinstance(stmt, BoundQuery):
        return ast_hydration_target(stmt.prepared._stmt)
    if isinstance(stmt, PreparedQuery):
        return ast_hydration_target(stmt._stmt)
    return ast_hydration_target(stmt)


__all__ = [
    "compile",
    "compile_bound_query",
    "compile_prepared_template",
    "compile_statement",
    "hydration_target",
    "target_table_of",
]
