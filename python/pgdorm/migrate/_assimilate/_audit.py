import keyword
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pgdorm.migrate._assimilate._rules import (
    LEGACY_MIGRATION_TABLES,
    RULE_BY_CODE,
    AuditSeverity,
    RuleCategory,
)
from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    SchemaSnapshot,
    TableSnapshot,
    dataclass_to_json_dict,
)
from pgdorm.model import JsonObject, JsonValue

_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SERIAL_NEXTVAL_RE = re.compile(r"nextval\s*\(", re.IGNORECASE)
_BUILTIN_PG_TYPES: frozenset[str] = frozenset(
    {
        "boolean",
        "smallint",
        "integer",
        "bigint",
        "real",
        "double precision",
        "text",
        "bytea",
        "uuid",
        "date",
        "time without time zone",
        "time with time zone",
        "time",
        "timetz",
        "timestamp with time zone",
        "timestamp without time zone",
        "character",
        "character varying",
        "interval",
        "numeric",
        "json",
        "jsonb",
        "inet",
        "cidr",
        "int4range",
        "int8range",
        "daterange",
        "tstzrange",
    }
)
_LOOKUP_PK_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint", "uuid"})
_LOOKUP_CODE_NAMES: frozenset[str] = frozenset({"code", "slug", "name", "key", "label"})
_PLURAL_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "status",
        "address",
        "business",
        "class",
        "process",
        "access",
        "series",
        "species",
        "news",
        "analysis",
        "basis",
        "alias",
        "canvas",
        "campus",
        "bonus",
        "focus",
        "radius",
        "census",
        "atlas",
        "physics",
        "mathematics",
        "statistics",
        "economics",
        "optics",
        "ethics",
        "bias",
    }
)


def is_likely_plural(word: str) -> bool:
    """Return True when the final snake_case token looks like an English plural."""
    token = word.rsplit("_", 1)[-1].lower()
    if len(token) <= 3 or token in _PLURAL_EXCEPTIONS:
        return False
    if token.endswith(("ss", "us", "is", "ous")):
        return False
    return token.endswith("s")


def _is_builtin_pg_type(pg_type: str) -> bool:
    base = pg_type.removesuffix("[]")
    if base in _BUILTIN_PG_TYPES:
        return True
    return base.startswith(("character varying(", "character(", "numeric(", "timestamp(", "time("))


def _is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


def _is_fk_covered_in_snapshot(tbl: TableSnapshot, fk_cols: tuple[str, ...]) -> bool:
    pk_cols = tbl.pk_columns()
    if pk_cols and _is_leftmost_prefix(fk_cols, pk_cols):
        return True
    for uq in tbl.unique_constraints:
        if _is_leftmost_prefix(fk_cols, uq.columns):
            return True
    for idx in tbl.indexes:
        if idx.where_sql is None and _is_leftmost_prefix(fk_cols, idx.columns):
            return True
    return False


@dataclass(frozen=True, kw_only=True, slots=True)
class RoutineInfo:
    name: str
    kind: Literal["function", "procedure", "aggregate", "window"]
    source: str = ""
    definition: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerInfo:
    name: str
    table: str
    function_name: str
    definition: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ViewInfo:
    name: str
    materialized: bool = False
    depends_on_tables: tuple[str, ...] = ()
    definition: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExclusionConstraintInfo:
    table: str
    name: str
    definition: str


@dataclass(frozen=True, kw_only=True, slots=True)
class FkMetaInfo:
    table: str
    name: str
    on_update: str | None = None
    deferrable: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CatalogExtras:
    """Read-only inventory of PG objects outside `SchemaSnapshot` tables."""

    views: tuple[ViewInfo, ...] = ()
    routines: tuple[RoutineInfo, ...] = ()
    triggers: tuple[TriggerInfo, ...] = ()
    pg_enums: Mapping[str, tuple[str, ...]] = frozendict()
    pg_domains: frozenset[str] = frozenset()
    pg_composites: frozenset[str] = frozenset()
    inherited_tables: tuple[tuple[str, str], ...] = ()
    foreign_tables: tuple[str, ...] = ()
    exclusion_constraints: tuple[ExclusionConstraintInfo, ...] = ()
    rls_policies: tuple[tuple[str, str], ...] = ()
    extensions: tuple[str, ...] = ()
    fk_metas: tuple[FkMetaInfo, ...] = ()
    serial_owned_columns: frozenset[tuple[str, str]] = frozenset()
    multidim_array_columns: frozenset[tuple[str, str]] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.pg_enums, frozendict):
            object.__setattr__(self, "pg_enums", frozendict(self.pg_enums))


@dataclass(frozen=True, kw_only=True, slots=True)
class TypeTableCandidate:
    table: str
    pk_column: str
    pk_pg_type: str
    code_column: str
    code_pg_type: str
    referencing_tables: tuple[str, ...]
    confidence: Literal["high", "medium"]
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingFinding:
    code: str
    severity: AuditSeverity
    category: RuleCategory
    object_kind: str
    object_name: str
    table: str | None
    message: str
    suggestion: str
    auto_fixable: bool
    doc_anchor: str


@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingWorkflowStep:
    phase: Literal["pre_ddl", "ddl", "post_ddl", "post_commit"]
    order: int
    summary: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingReport:
    """Structured readiness checklist and agentic gap report for an existing PG schema."""

    schema: str
    snapshot: SchemaSnapshot
    extras: CatalogExtras
    findings: tuple[OnboardingFinding, ...]
    type_table_candidates: tuple[TypeTableCandidate, ...]
    workflow_steps: tuple[OnboardingWorkflowStep, ...]
    ignored_tables: frozenset[str] = frozenset()

    @property
    def migratable(self) -> bool:
        return not any(f.severity is AuditSeverity.BLOCKER for f in self.findings)

    @property
    def blockers(self) -> tuple[OnboardingFinding, ...]:
        return tuple(f for f in self.findings if f.severity is AuditSeverity.BLOCKER)

    @property
    def migration_required(self) -> tuple[OnboardingFinding, ...]:
        return tuple(f for f in self.findings if f.severity is AuditSeverity.MIGRATION_REQUIRED)

    @property
    def unmanaged(self) -> tuple[OnboardingFinding, ...]:
        return tuple(f for f in self.findings if f.severity is AuditSeverity.UNMANAGED)

    @property
    def infos(self) -> tuple[OnboardingFinding, ...]:
        return tuple(f for f in self.findings if f.severity is AuditSeverity.INFO)

    def to_dict(self, *, include_definitions: bool = True) -> JsonObject:
        def _maybe_def(d: str | None) -> str | None:
            return d if include_definitions else None

        views_json: list[JsonValue] = [
            {
                "name": v.name,
                "materialized": v.materialized,
                "depends_on_tables": list(v.depends_on_tables),
                "definition": _maybe_def(v.definition),
            }
            for v in self.extras.views
        ]
        routines_json: list[JsonValue] = [
            {"name": r.name, "kind": r.kind, "definition": _maybe_def(r.definition)}
            for r in self.extras.routines
        ]
        triggers_json: list[JsonValue] = [
            {
                "name": t.name,
                "table": t.table,
                "function_name": t.function_name,
                "definition": _maybe_def(t.definition),
            }
            for t in self.extras.triggers
        ]
        unmanaged_idx_json: list[JsonValue] = [
            {
                "table": tname,
                "name": idx.name,
                "access_method": idx.access_method,
                "reason": idx.reason,
                "indexdef": _maybe_def(idx.indexdef),
            }
            for tname, tbl in sorted(self.snapshot.tables.items())
            for idx in tbl.unmanaged_indexes
        ]
        return {
            "schema": self.schema,
            "migratable": self.migratable,
            "table_count": len(self.snapshot.tables),
            "ignored_tables": sorted(self.ignored_tables),
            "counts": {
                "blocker": len(self.blockers),
                "migration_required": len(self.migration_required),
                "unmanaged": len(self.unmanaged),
                "info": len(self.infos),
            },
            "findings": [
                {
                    "code": f.code,
                    "severity": f.severity.label,
                    "category": f.category,
                    "object_kind": f.object_kind,
                    "object_name": f.object_name,
                    "table": f.table,
                    "message": f.message,
                    "suggestion": f.suggestion,
                    "auto_fixable": f.auto_fixable,
                    "doc_anchor": f.doc_anchor,
                }
                for f in self.findings
            ],
            "type_table_candidates": [
                dataclass_to_json_dict(c) for c in self.type_table_candidates
            ],
            "unmanaged_objects": {
                "views": views_json,
                "routines": routines_json,
                "triggers": triggers_json,
                "indexes": unmanaged_idx_json,
                "extensions": list(self.extras.extensions),
                "rls_policies": [{"table": t, "name": p} for t, p in self.extras.rls_policies],
            },
            "workflow_steps": [dataclass_to_json_dict(s) for s in self.workflow_steps],
        }

    def format_text(self) -> str:
        verdict = "MIGRATABLE" if self.migratable else "BLOCKED"
        lines = [
            f"Onboarding Audit for schema {self.schema!r}: {verdict} "
            f"({len(self.snapshot.tables)} table(s))",
            f"  blockers={len(self.blockers)}  migration_required={len(self.migration_required)}  "
            f"unmanaged={len(self.unmanaged)}  info={len(self.infos)}",
        ]
        if self.findings:
            lines.append("")
            for f in self.findings:
                tag = f.severity.name
                loc = (
                    f"{f.table}.{f.object_name}"
                    if f.table and f.object_name != f.table
                    else (f.table or f.object_name)
                )
                lines.append(f"  [{tag}] {f.code} ({loc}): {f.message}")
                lines.append(f"    -> {f.suggestion}")
        if self.type_table_candidates:
            lines.append("")
            lines.append("TypeTable Candidates (opt in via --type-table <table>):")
            for c in self.type_table_candidates:
                lines.append(
                    f"  - {c.table} (pk={c.pk_column}:{c.pk_pg_type}, "
                    f"code={c.code_column}:{c.code_pg_type}, confidence={c.confidence}): {c.reason}"
                )
        lines.append("")
        lines.append("Recommended Assimilation Workflow:")
        for s in self.workflow_steps:
            lines.append(f"  {s.order}. [{s.phase}] {s.summary} — {s.detail}")
        return "\n".join(lines)


def _make_finding(
    code: str,
    *,
    object_kind: str,
    object_name: str,
    table: str | None,
    message: str,
    suggestion: str | None = None,
) -> OnboardingFinding:
    rule = RULE_BY_CODE[code]
    return OnboardingFinding(
        code=rule.code,
        severity=rule.severity,
        category=rule.category,
        object_kind=object_kind,
        object_name=object_name,
        table=table,
        message=message,
        suggestion=suggestion or rule.action,
        auto_fixable=rule.auto_fixable,
        doc_anchor=rule.doc_anchor,
    )


def _detect_type_table_candidates(
    snapshot: SchemaSnapshot,
    ignored: set[str],
) -> tuple[TypeTableCandidate, ...]:
    incoming: dict[str, set[str]] = defaultdict(set)
    for tname, tbl in snapshot.tables.items():
        if tname in ignored:
            continue
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) == snapshot.schema and fk.ref_table != tname:
                incoming[fk.ref_table].add(tname)

    candidates: list[TypeTableCandidate] = []
    for tname in sorted(snapshot.tables):
        if tname in ignored:
            continue
        tbl = snapshot.tables[tname]
        pk_cols = [c for c in tbl.columns if c.primary_key]
        if len(pk_cols) != 1 or pk_cols[0].pg_type not in _LOOKUP_PK_TYPES:
            continue
        pk_col = pk_cols[0]
        unique_single_cols = {
            uq.columns[0] for uq in tbl.unique_constraints if len(uq.columns) == 1
        }
        unique_single_cols.update(
            idx.columns[0]
            for idx in tbl.indexes
            if idx.unique and idx.where_sql is None and len(idx.columns) == 1
        )
        code_col = next(
            (
                c
                for c in tbl.columns
                if c.name != pk_col.name
                and c.name in unique_single_cols
                and (c.pg_type == "text" or c.pg_type.startswith("character varying("))
            ),
            None,
        )
        if code_col is None:
            continue
        refs = tuple(sorted(incoming.get(tname, set())))
        if not refs and not tname.endswith("_type"):
            continue
        is_small_shape = len(tbl.columns) <= 4 and code_col.name.lower() in _LOOKUP_CODE_NAMES
        confidence: Literal["high", "medium"] = "high" if (refs and is_small_shape) else "medium"
        ref_desc = f"referenced by {', '.join(refs)}" if refs else "named with `_type` suffix"
        candidates.append(
            TypeTableCandidate(
                table=tname,
                pk_column=pk_col.name,
                pk_pg_type=pk_col.pg_type,
                code_column=code_col.name,
                code_pg_type=code_col.pg_type,
                referencing_tables=refs,
                confidence=confidence,
                reason=(
                    f"Single {pk_col.pg_type} PK + unique {code_col.pg_type} "
                    f"`{code_col.name}`, {ref_desc}."
                ),
            )
        )
    return tuple(candidates)


def _build_workflow_steps(
    findings: list[OnboardingFinding],
    extras: CatalogExtras,
) -> tuple[OnboardingWorkflowStep, ...]:
    steps: list[OnboardingWorkflowStep] = []
    order = 1
    has_blockers = any(f.severity is AuditSeverity.BLOCKER for f in findings)
    if has_blockers:
        steps.append(
            OnboardingWorkflowStep(
                phase="pre_ddl",
                order=order,
                summary="Resolve unsupported schema blockers",
                detail=(
                    "Address every [BLOCKER] finding (or exclude foreign/unsupported "
                    "tables via --ignore-table)."
                ),
            )
        )
        order += 1
    if extras.views or extras.triggers or extras.routines:
        steps.append(
            OnboardingWorkflowStep(
                phase="pre_ddl",
                order=order,
                summary="Inspect unmanaged views, triggers, and routines",
                detail=(
                    f"Review {len(extras.views)} view(s), {len(extras.triggers)} trigger(s), "
                    f"and {len(extras.routines)} routine(s); drop blocking views inside an "
                    "external TX if altering columns."
                ),
            )
        )
        order += 1
    steps.append(
        OnboardingWorkflowStep(
            phase="ddl",
            order=order,
            summary="Scaffold models, review AdoptionMap, and execute transactional DDL",
            detail=(
                "Run `pgdorm scaffold` and `pgdorm adopt-plan` (use `execute_plan_tx` inside a "
                "psycopg3 transaction when recreating views/functions atomically)."
            ),
        )
    )
    order += 1
    if extras.views or extras.routines:
        steps.append(
            OnboardingWorkflowStep(
                phase="post_ddl",
                order=order,
                summary="Recreate adjusted views, materialized views, and routines",
                detail=(
                    "Update SQL bodies to target assimilated table/column names before "
                    "committing the external TX."
                ),
            )
        )
        order += 1
    steps.append(
        OnboardingWorkflowStep(
            phase="post_commit",
            order=order,
            summary="Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger",
            detail=("Run `finalize_external()` or `pgdorm upgrade`, then verify `pgdorm drift`."),
        )
    )
    return tuple(steps)


def analyze_onboarding(
    snapshot: SchemaSnapshot,
    extras: CatalogExtras | None = None,
    *,
    ignore_tables: frozenset[str] = frozenset(),
) -> OnboardingReport:
    """Pure analyzer producing a deterministic readiness checklist & agentic gap report."""
    ext = extras or CatalogExtras()
    findings: list[OnboardingFinding] = []
    auto_ignored = set(ignore_tables)

    for tname in sorted(snapshot.tables):
        if tname not in auto_ignored and tname in LEGACY_MIGRATION_TABLES:
            auto_ignored.add(tname)
            findings.append(
                _make_finding(
                    "LEGACY_MIGRATION_TABLE",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=(
                        f"Detected legacy migration/tool table {tname!r}; "
                        "auto-added to ignore_tables."
                    ),
                )
            )

    if snapshot.schema == PGDORM_SCHEMA:
        findings.append(
            _make_finding(
                "RESERVED_SCHEMA_PGDORM",
                object_kind="schema",
                object_name=snapshot.schema,
                table=None,
                message="Target schema '_pgdorm' is reserved for pgdorm's internal ledger.",
            )
        )

    for ft in ext.foreign_tables:
        if ft not in auto_ignored:
            findings.append(
                _make_finding(
                    "FOREIGN_TABLE_PRESENT",
                    object_kind="foreign_table",
                    object_name=ft,
                    table=ft,
                    message=f"Foreign table {ft!r} cannot be managed by pgdorm.migrate.",
                )
            )

    for child_t, parent_t in ext.inherited_tables:
        if child_t not in auto_ignored:
            findings.append(
                _make_finding(
                    "PG_TABLE_INHERITANCE",
                    object_kind="table",
                    object_name=child_t,
                    table=child_t,
                    message=f"Table {child_t!r} uses classical PostgreSQL INHERITS ({parent_t!r}).",
                )
            )

    for excl in ext.exclusion_constraints:
        if excl.table not in auto_ignored:
            findings.append(
                _make_finding(
                    "EXCLUSION_CONSTRAINT",
                    object_kind="constraint",
                    object_name=excl.name,
                    table=excl.table,
                    message=(
                        f"Exclusion constraint {excl.name!r} on {excl.table!r}: {excl.definition}"
                    ),
                )
            )

    for tname in sorted(snapshot.tables):
        if tname in auto_ignored:
            continue

        tbl = snapshot.tables[tname]
        if not _SNAKE_RE.match(tname):
            findings.append(
                _make_finding(
                    "TABLE_NAME_NON_SNAKE",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=f"Table {tname!r} is not lowercase snake_case.",
                )
            )
        elif keyword.iskeyword(tname) or tname == "type":
            findings.append(
                _make_finding(
                    "TABLE_NAME_RESERVED",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=f"Table {tname!r} collides with a Python keyword or reserved name.",
                )
            )
        elif tname.endswith("_type"):
            findings.append(
                _make_finding(
                    "NON_TYPE_TABLE_ENDS_WITH_TYPE",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=f"Table {tname!r} ends with `_type` (reserved for pg.TypeTable).",
                )
            )
        elif is_likely_plural(tname):
            findings.append(
                _make_finding(
                    "TABLE_NAME_PLURAL",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=f"Table {tname!r} appears plural; assimilate to singular snake_case.",
                )
            )

        # Primary key hygiene
        has_temporal_pk = any(tc.is_primary_key for tc in tbl.temporal_constraints)
        pk_cols = [c for c in tbl.columns if c.primary_key]
        expected_pk = f"{tname}_id"
        if not has_temporal_pk:
            if not pk_cols:
                findings.append(
                    _make_finding(
                        "PK_MISSING",
                        object_kind="primary_key",
                        object_name=tname,
                        table=tname,
                        message=f"Table {tname!r} has no primary key.",
                    )
                )
            elif len(pk_cols) > 1:
                if tbl.partition_by is None or set(c.name for c in pk_cols) != {
                    expected_pk,
                    *tbl.partition_by.columns,
                }:
                    findings.append(
                        _make_finding(
                            "PK_COMPOSITE",
                            object_kind="primary_key",
                            object_name=",".join(c.name for c in pk_cols),
                            table=tname,
                            message=(
                                f"Table {tname!r} uses composite PK "
                                f"({', '.join(c.name for c in pk_cols)})."
                            ),
                        )
                    )
            elif pk_cols[0].name != expected_pk:
                findings.append(
                    _make_finding(
                        "PK_NAME_MISMATCH",
                        object_kind="primary_key",
                        object_name=pk_cols[0].name,
                        table=tname,
                        message=(
                            f"Table {tname!r} PK is {pk_cols[0].name!r} instead of {expected_pk!r}."
                        ),
                    )
                )

        # Column checks
        for col in tbl.columns:
            if keyword.iskeyword(col.name) or not _SNAKE_RE.match(col.name):
                findings.append(
                    _make_finding(
                        "TABLE_NAME_RESERVED",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=(
                            f"Column {tname}.{col.name} is not a clean snake_case "
                            "Python identifier."
                        ),
                    )
                )
            if (tname, col.name) in ext.multidim_array_columns:
                findings.append(
                    _make_finding(
                        "MULTIDIM_ARRAY_TYPE",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=(
                            f"Column {tname}.{col.name} is a multi-dimensional array "
                            f"({col.pg_type})."
                        ),
                    )
                )
            base_ty = col.pg_type.removesuffix("[]")
            if base_ty in ext.pg_composites:
                findings.append(
                    _make_finding(
                        "COMPOSITE_COLUMN_TYPE",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=f"Column {tname}.{col.name} uses composite row type {base_ty!r}.",
                    )
                )
            elif base_ty in ext.pg_enums:
                findings.append(
                    _make_finding(
                        "PG_NATIVE_ENUM",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=(
                            f"Column {tname}.{col.name} uses native PG enum {base_ty!r} "
                            f"({', '.join(ext.pg_enums[base_ty])})."
                        ),
                    )
                )
            elif base_ty == "timestamp without time zone":
                findings.append(
                    _make_finding(
                        "TIMESTAMP_WITHOUT_TZ",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=f"Column {tname}.{col.name} uses TIMESTAMP WITHOUT TIME ZONE.",
                    )
                )
            elif not _is_builtin_pg_type(col.pg_type):
                findings.append(
                    _make_finding(
                        "CUSTOM_OR_EXTENSION_TYPE",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=(
                            f"Column {tname}.{col.name} uses non-builtin type {col.pg_type!r}."
                        ),
                    )
                )
            if (
                not col.identity
                and col.default_sql is not None
                and _SERIAL_NEXTVAL_RE.search(col.default_sql) is not None
            ):
                owned = (tname, col.name) in ext.serial_owned_columns
                kind_lbl = "owned SERIAL sequence" if owned else "sequence nextval()"
                findings.append(
                    _make_finding(
                        "SERIAL_COLUMN",
                        object_kind="column",
                        object_name=col.name,
                        table=tname,
                        message=(
                            f"Column {tname}.{col.name} uses {kind_lbl} default "
                            f"({col.default_sql})."
                        ),
                    )
                )
            if not col.not_null_validated and col.not_null_constraint:
                findings.append(
                    _make_finding(
                        "UNVALIDATED_CONSTRAINT",
                        object_kind="constraint",
                        object_name=col.not_null_constraint,
                        table=tname,
                        message=(
                            f"NOT NULL constraint {col.not_null_constraint!r} on "
                            f"{tname}.{col.name} is NOT VALID."
                        ),
                    )
                )

        for fk in tbl.foreign_keys:
            if not _is_fk_covered_in_snapshot(tbl, fk.columns):
                findings.append(
                    _make_finding(
                        "UNINDEXED_FK",
                        object_kind="foreign_key",
                        object_name=fk.name,
                        table=tname,
                        message=(
                            f"FK {fk.name!r} on {tname}({', '.join(fk.columns)}) "
                            "has no covering B-tree index."
                        ),
                    )
                )
            if not fk.validated:
                findings.append(
                    _make_finding(
                        "UNVALIDATED_CONSTRAINT",
                        object_kind="constraint",
                        object_name=fk.name,
                        table=tname,
                        message=f"FK {fk.name!r} on {tname!r} is NOT VALID.",
                    )
                )

        for chk in tbl.checks:
            if not chk.validated:
                findings.append(
                    _make_finding(
                        "UNVALIDATED_CONSTRAINT",
                        object_kind="constraint",
                        object_name=chk.name,
                        table=tname,
                        message=f"CHECK {chk.name!r} on {tname!r} is NOT VALID.",
                    )
                )

        for idx in tbl.indexes:
            if not idx.valid:
                findings.append(
                    _make_finding(
                        "INVALID_INDEX",
                        object_kind="index",
                        object_name=idx.name,
                        table=tname,
                        message=(
                            f"Index {idx.name!r} on {tname!r} is INVALID (`indisvalid = false`)."
                        ),
                    )
                )

        for uidx in tbl.unmanaged_indexes:
            findings.append(
                _make_finding(
                    "UNMANAGED_INDEX_PRESENT",
                    object_kind="index",
                    object_name=uidx.name,
                    table=tname,
                    message=(
                        f"Index {uidx.name!r} on {tname!r} ({uidx.access_method}, {uidx.reason}) "
                        "will be preserved untouched."
                    ),
                )
            )

    for fkm in ext.fk_metas:
        if fkm.table in auto_ignored:
            continue
        if fkm.on_update:
            findings.append(
                _make_finding(
                    "FK_ON_UPDATE_ACTION",
                    object_kind="foreign_key",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"FK {fkm.name!r} on {fkm.table!r} defines ON UPDATE {fkm.on_update}.",
                )
            )
        if fkm.deferrable:
            findings.append(
                _make_finding(
                    "DEFERRABLE_CONSTRAINT",
                    object_kind="constraint",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"Constraint {fkm.name!r} on {fkm.table!r} is DEFERRABLE.",
                )
            )

    for view in ext.views:
        kind_s = "Materialized view" if view.materialized else "View"
        dep_note = (
            f" (depends on: {', '.join(view.depends_on_tables)})" if view.depends_on_tables else ""
        )
        findings.append(
            _make_finding(
                "VIEW_PRESENT",
                object_kind="materialized_view" if view.materialized else "view",
                object_name=view.name,
                table=None,
                message=f"{kind_s} {view.name!r}{dep_note} is unmanaged by pgdorm.migrate.",
            )
        )

    for rt in ext.routines:
        findings.append(
            _make_finding(
                "FUNCTION_OR_PROC_PRESENT",
                object_kind=rt.kind,
                object_name=rt.name,
                table=None,
                message=f"{rt.kind.title()} {rt.name!r} is unmanaged by pgdorm.migrate.",
            )
        )

    for trg in ext.triggers:
        if trg.table not in auto_ignored:
            findings.append(
                _make_finding(
                    "TRIGGER_PRESENT",
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    message=(
                        f"Trigger {trg.name!r} on {trg.table!r} -> {trg.function_name}() "
                        "is unmanaged by pgdorm.migrate."
                    ),
                )
            )

    for pol_table, pol_name in ext.rls_policies:
        if pol_table not in auto_ignored:
            findings.append(
                _make_finding(
                    "RLS_POLICY_PRESENT",
                    object_kind="policy",
                    object_name=pol_name,
                    table=pol_table,
                    message=(
                        f"RLS policy {pol_name!r} on {pol_table!r} is unmanaged by pgdorm.migrate."
                    ),
                )
            )

    for ext_name in ext.extensions:
        findings.append(
            _make_finding(
                "EXTENSION_PRESENT",
                object_kind="extension",
                object_name=ext_name,
                table=None,
                message=f"Extension {ext_name!r} is installed in schema {snapshot.schema!r}.",
            )
        )

    candidates = _detect_type_table_candidates(snapshot, auto_ignored)
    for cand in candidates:
        findings.append(
            _make_finding(
                "TYPE_TABLE_CANDIDATE",
                object_kind="table",
                object_name=cand.table,
                table=cand.table,
                message=f"Table {cand.table!r} looks like a lookup table ({cand.reason})",
            )
        )

    findings.sort(
        key=lambda f: (-int(f.severity), f.category, f.table or "", f.object_name, f.code)
    )
    workflow = _build_workflow_steps(findings, ext)
    return OnboardingReport(
        schema=snapshot.schema,
        snapshot=snapshot,
        extras=ext,
        findings=tuple(findings),
        type_table_candidates=candidates,
        workflow_steps=workflow,
        ignored_tables=frozenset(auto_ignored),
    )
