"""Internal SQL AST branch coverage subpackage (`pgdorm.runtime._sql_cov`)."""

from pgdorm.runtime._sql_cov._probe_runner import (
    _active_recorders,
    _match_schema_targets,
    finish_probe,
    finish_probe_if_completed,
    prepare_query_probe,
)
from pgdorm.runtime._sql_cov._recorder import (
    CoverageSchemaSpec,
    SqlCoverageRecorder,
    inspect_coverage,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlBranchDelta,
    SqlCallsite,
    SqlCoverageDiff,
    SqlQueryCoverage,
    SqlReportTargets,
)
from pgdorm.runtime._sql_cov._sql_cov import (
    _PAUSED,
    _SCOPED_RECORDERS,
    _STATE,
    SqlCoverageConfig,
    _PendingProbe,
)
from pgdorm.runtime._sql_cov._sql_cov_catalog import (
    clear_safe_function_cache,
    ensure_safe_functions,
)
from pgdorm.runtime._sql_cov._sql_cov_report import SqlCoverageReport
from pgdorm.runtime._sql_cov._sql_cov_schema import (
    _probe_exclude_predicates,
    _probe_generated_columns,
    _record_check_outcomes,
    _record_exclude_violation,
    _record_policy_with_check,
)

__all__ = [
    "_PAUSED",
    "_SCOPED_RECORDERS",
    "_STATE",
    "CoverageSchemaSpec",
    "SqlBranch",
    "SqlBranchDelta",
    "SqlCallsite",
    "SqlCoverageConfig",
    "SqlCoverageDiff",
    "SqlCoverageRecorder",
    "SqlCoverageReport",
    "SqlQueryCoverage",
    "SqlReportTargets",
    "_PendingProbe",
    "_active_recorders",
    "_match_schema_targets",
    "_probe_exclude_predicates",
    "_probe_generated_columns",
    "_record_check_outcomes",
    "_record_exclude_violation",
    "_record_policy_with_check",
    "clear_safe_function_cache",
    "ensure_safe_functions",
    "finish_probe",
    "finish_probe_if_completed",
    "inspect_coverage",
    "prepare_query_probe",
]
