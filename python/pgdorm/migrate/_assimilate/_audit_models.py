import re
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.migrate._assimilate._rules import AuditSeverity
from pgdorm.migrate._catalog import (
    CrossBoundaryFk,
    SchemaSnapshot,
    TableSnapshot,
    dataclass_to_json_dict,
)
from pgdorm.migrate.enums import Confidence, OnboardingPhase, RoutineKind, RuleCategory
from pgdorm.model import JsonObject, JsonValue

SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SERIAL_NEXTVAL_RE = re.compile(r"nextval\s*\(", re.IGNORECASE)

_BUILTIN_PG_TYPES: frozenset[str] = frozenset(
    (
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
        "tsvector",
    )
)
# fmt: off
_PLURAL_EXCEPTIONS: frozenset[str] = frozenset((
    "status", "address", "business", "class", "process", "access", "series", "species",
    "news", "analysis", "basis", "alias", "canvas", "campus", "bonus", "focus", "radius",
    "census", "atlas", "physics", "mathematics", "statistics", "economics", "optics",
    "ethics", "bias",
))
# fmt: on


_KNOWN_PLURALS: frozenset[str] = frozenset({"apis", "menus", "uris", "urls"})


def is_likely_plural(word: str) -> bool:
    """Return True when the final snake_case token looks like an English plural."""
    token = word.rsplit("_", 1)[-1].lower()
    if token in _KNOWN_PLURALS:
        return True
    if len(token) <= 3 or token in _PLURAL_EXCEPTIONS:
        return False
    if token.endswith(("ss", "us", "is", "ous")):
        return False
    return token.endswith("s")


def is_builtin_pg_type(pg_type: str) -> bool:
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
    kind: RoutineKind
    identity_args: str = ""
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
    required_extensions: tuple[str, ...] = ()
    extension_owned_tables: tuple[tuple[str, str], ...] = ()
    cross_boundary_fks: tuple[CrossBoundaryFk, ...] = ()
    fk_metas: tuple[FkMetaInfo, ...] = ()
    serial_owned_columns: frozenset[tuple[str, str]] = frozenset()
    multidim_array_columns: frozenset[tuple[str, str]] = frozenset()
    table_row_estimates: Mapping[str, int] = frozendict()

    def __post_init__(self) -> None:
        if not isinstance(self.pg_enums, frozendict):
            object.__setattr__(self, "pg_enums", frozendict(self.pg_enums))
        if not isinstance(self.table_row_estimates, frozendict):
            object.__setattr__(self, "table_row_estimates", frozendict(self.table_row_estimates))


@dataclass(frozen=True, kw_only=True, slots=True)
class TypeTableCandidate:
    table: str
    pk_column: str
    pk_pg_type: str
    code_column: str
    code_pg_type: str
    referencing_tables: tuple[str, ...]
    confidence: Confidence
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
    phase: OnboardingPhase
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
            "tables": sorted(t for t in self.snapshot.tables if t not in self.ignored_tables),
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
                loc = (
                    f"{f.table}.{f.object_name}"
                    if f.table and f.object_name != f.table
                    else (f.table or f.object_name)
                )
                lines.append(f"  [{f.severity.name}] {f.code} ({loc}): {f.message}")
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
