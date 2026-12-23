from collections.abc import Sequence

from pgdorm import (
    InsufficientPrivilegeError,
    bool_or,
    select,
)
from pgdorm import _inspect_coverage as inspect_coverage
from pgdorm import compile as compile_query
from pgdorm.testing._container import (
    PG18_IMAGE,
    PG19_IMAGE,
    PgContainerInfo,
    _acquire_shared_dsn,
    _interprocess_lock,
    _LazyPostgresContainer,
    _release_shared_dsn,
    _shared_postgres_dsn,
    _SharedPgState,
    _start_postgres_container,
    postgres_container,
)
from pgdorm.testing._db import (
    TemplateDatabase,
    TestDB,
    _IsolationConfig,
    _open_isolated_database,
    _open_isolated_schema,
    _set_insufficient_privilege_error,
    isolated_db,
)
from pgdorm.testing._discover import discover_queries
from pgdorm.testing._factory import Factory, build, create, make_factory
from pgdorm.testing._fixtures import (
    _clone_template_spec,
    _create_template_spec,
    _drop_template_spec,
    _get_cli_flag,
    _order_tables_for_reset,
    _TemplateSpec,
    make_db_fixtures,
    reset_tables,
)
from pgdorm.testing._match import (
    Matcher,
    any_of,
    anything,
    assert_matches,
    contains,
    each,
    ge,
    gt,
    has_length,
    instance_of,
    is_,
    le,
    lt,
    matching,
    ne,
    not_none,
    unordered,
)
from pgdorm.testing._rls_cov import run_rls_coverage
from pgdorm.testing._sql_cov import (
    assert_sql_cov,
    sql_coverage,
)
from pgdorm.typing import (
    CompiledQuery,
    Executable,
    LocalSettings,
    ReadPool,
    Role,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    Table,
)
lazy from pgdorm.testing._snapshot import (
    SnapshotValue,
    make_syrupy_extension,
    normalize_sql_for_docs,
)
lazy from pgdorm.testing._vet import VetReport, VetViolation, vet_plans

_set_insufficient_privilege_error(InsufficientPrivilegeError)

__all__ = [
    "PG18_IMAGE",
    "PG19_IMAGE",
    "Factory",
    "Matcher",
    "PgContainerInfo",
    "SnapshotValue",
    "SqlBranch",
    "SqlBranchKind",
    "SqlCallsite",
    "SqlCoverageConfig",
    "SqlCoverageRecorder",
    "SqlCoverageReport",
    "SqlQueryCoverage",
    "TemplateDatabase",
    "TestDB",
    "VetReport",
    "VetViolation",
    "any_of",
    "anything",
    "assert_compiles",
    "assert_matches",
    "assert_rls_coverage",
    "assert_sql_cov",
    "build",
    "compile_query",
    "contains",
    "create",
    "discover_queries",
    "each",
    "ge",
    "gt",
    "has_length",
    "inspect_coverage",
    "instance_of",
    "is_",
    "isolated_db",
    "le",
    "lt",
    "make_db_fixtures",
    "make_factory",
    "make_syrupy_extension",
    "matching",
    "ne",
    "normalize_sql_for_docs",
    "not_none",
    "postgres_container",
    "reset_tables",
    "sql_coverage",
    "unordered",
    "vet_plans",
]

# Retained as private re-exports for internal test coverage of helper plumbing.
_INTERNAL_REEXPORTS = (
    _IsolationConfig,
    _LazyPostgresContainer,
    _SharedPgState,
    _TemplateSpec,
    _acquire_shared_dsn,
    _clone_template_spec,
    _create_template_spec,
    _drop_template_spec,
    _get_cli_flag,
    _interprocess_lock,
    _open_isolated_database,
    _open_isolated_schema,
    _order_tables_for_reset,
    _release_shared_dsn,
    _shared_postgres_dsn,
    _start_postgres_container,
)


def assert_compiles(
    stmt: Executable[object],
    expected_sql: str,
    *,
    param_types: Sequence[str] | None = None,
    search_path: str | None = None,
    cacheable: bool | None = None,
    requires_pg19: bool | None = None,
) -> CompiledQuery:
    """Compile `stmt` and assert canonical SQL plus optional parameter/capability metadata."""
    compiled = compile_query(stmt, search_path=search_path)
    if compiled.sql != expected_sql:
        raise AssertionError(
            "Compiled SQL mismatch:\n"
            f"--- actual ---\n{compiled.sql}\n"
            f"--- expected ---\n{expected_sql}"
        )
    if param_types is not None and tuple(compiled.param_types) != tuple(param_types):
        raise AssertionError(
            f"param_types mismatch: {compiled.param_types!r} != {tuple(param_types)!r}"
        )
    if cacheable is not None and compiled.cacheable is not cacheable:
        raise AssertionError(f"cacheable mismatch: {compiled.cacheable!r} is not {cacheable!r}")
    if requires_pg19 is not None and compiled.requires_pg19 is not requires_pg19:
        raise AssertionError(
            f"requires_pg19 mismatch: {compiled.requires_pg19!r} is not {requires_pg19!r}"
        )
    return compiled


async def assert_rls_coverage(
    admin_pool: ReadPool,
    table: type[Table],
    *,
    role: Role,
    local_settings: LocalSettings | None = None,
    policies: Sequence[str] | None = None,
    fail_on_missing: bool = True,
) -> SqlCoverageReport:
    """Verify `Policy.using_expr` (`allowed` vs `filtered_out`) via `admin_pool`."""
    return await run_rls_coverage(
        admin_pool,
        table,
        role=role,
        local_settings=local_settings,
        policies=policies,
        fail_on_missing=fail_on_missing,
        select_fn=select,
        bool_or_fn=bool_or,
    )
