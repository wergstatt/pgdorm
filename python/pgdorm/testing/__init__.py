"""Zero-mock PostgreSQL testing helpers, matchers, factories, and SQL coverage."""

from collections.abc import Generator
from contextlib import contextmanager

import pgdorm as pgd
from pgdorm.testing._assertions import (
    SnapshotValue,
    assert_compiles,
    assert_sql_cov,
    make_syrupy_extension,
    normalize_sql_for_docs,
)
from pgdorm.testing._containers import (
    PG18_IMAGE,
    PG19_IMAGE,
    PgContainerInfo,
    postgres_container,
)
from pgdorm.testing._containers import _shared_postgres_dsn as _shared_postgres_dsn
from pgdorm.testing._containers import _SharedPgState as _SharedPgState
from pgdorm.testing._containers import _start_postgres_container as _start_postgres_container
from pgdorm.testing._discover import DiscoveredQuery as DiscoveredQuery
from pgdorm.testing._discover import discover_queries
from pgdorm.testing._factory import Factory, build, create, make_factory
from pgdorm.testing._fixtures import (
    TemplateDatabase,
    TestDB,
    isolated_db,
    make_db_fixtures,
)
from pgdorm.testing._fixtures import _clone_template_spec as _clone_template_spec
from pgdorm.testing._fixtures import _drop_template_spec as _drop_template_spec
from pgdorm.testing._fixtures import _get_cli_flag as _get_cli_flag
from pgdorm.testing._fixtures import _IsolationConfig as _IsolationConfig
from pgdorm.testing._fixtures import _open_isolated_schema as _open_isolated_schema
from pgdorm.testing._fixtures import _TemplateSpec as _TemplateSpec
from pgdorm.testing._matchers import (
    Matcher,
    any_of,
    anything,
    assert_matches,
    is_,
    matching,
    ne,
    not_none,
)
from pgdorm.testing._matchers_ext import (
    contains,
    each,
    ge,
    gt,
    has_length,
    instance_of,
    le,
    lt,
    unordered,
)
from pgdorm.testing._reset import _flatten_reset_items as _flatten_reset_items
from pgdorm.testing._reset import _order_tables_for_reset as _order_tables_for_reset
from pgdorm.testing._reset import reset_tables
from pgdorm.testing._rls_cov import assert_rls_coverage
from pgdorm.testing._root import bind_root
from pgdorm.testing._vet import VetReport, VetViolation, vet_plans
from pgdorm.typing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)

_DEFAULT_SQL_COV_CONFIG = SqlCoverageConfig()


@contextmanager
def sql_coverage(
    config: SqlCoverageConfig = _DEFAULT_SQL_COV_CONFIG,
) -> Generator[SqlCoverageRecorder]:
    with SqlCoverageRecorder(config) as recorder:
        yield recorder


compile_query = pgd.compile
bind_root(pgd)
inspect_coverage = SqlCoverageRecorder._inspect_coverage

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
