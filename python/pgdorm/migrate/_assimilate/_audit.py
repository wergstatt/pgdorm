"""Pure closed-world FK boundary audit checks."""

import builtins
import keyword
from collections import defaultdict
from collections.abc import Mapping

from pgdorm.migrate._assimilate._audit_models import (
    SERIAL_NEXTVAL_RE,
    SNAKE_RE,
    CatalogExtras,
    OnboardingFinding,
    OnboardingReport,
    OnboardingWorkflowStep,
    TypeTableCandidate,
    _is_fk_covered_in_snapshot,
    is_builtin_pg_type,
    is_likely_plural,
)
from pgdorm.migrate._assimilate._rules import RULE_BY_CODE, AuditSeverity
from pgdorm.migrate._catalog import PGDORM_SCHEMA, ColumnSnapshot, SchemaSnapshot, TableSnapshot
from pgdorm.migrate.enums import Confidence, OnboardingPhase, RuleCategory


def check_cross_boundary_fks(ext: CatalogExtras, findings: list[OnboardingFinding]) -> None:
    """Emit zero-waiver BLOCKER findings for outward or inward cross-schema FKs."""
    for fk in ext.cross_boundary_fks:
        if fk.direction == "outward":
            code = "CROSS_SCHEMA_FK_OUTWARD"
            msg = (
                f"Outward FK {fk.constraint_name!r} on {fk.source_schema}.{fk.source_table} "
                f"references unmanaged table {fk.target_schema}.{fk.target_table}."
            )
            sug = (
                f"Add schema {fk.target_schema!r} to MigrationApp.schemas or drop/decouple "
                f"FK {fk.constraint_name!r}; outward cross-boundary FKs have zero waiver."
            )
            tbl = fk.source_table
        else:
            code = "CROSS_SCHEMA_FK_INWARD"
            msg = (
                f"Inward FK {fk.constraint_name!r} on unmanaged table "
                f"{fk.source_schema}.{fk.source_table} references managed table "
                f"{fk.target_schema}.{fk.target_table}."
            )
            sug = (
                f"Add schema {fk.source_schema!r} to MigrationApp.schemas or drop/decouple "
                f"FK {fk.constraint_name!r}; inward cross-boundary FKs have zero waiver."
            )
            tbl = fk.target_table
        findings.append(
            OnboardingFinding(
                code=code,
                severity=AuditSeverity.BLOCKER,
                category=RuleCategory.CONSTRAINTS,
                object_kind="foreign_key",
                object_name=fk.constraint_name,
                table=tbl,
                message=msg,
                suggestion=sug,
                auto_fixable=False,
                doc_anchor="closed-world-schemas",
            )
        )


_LOOKUP_PK_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint"})

_LOOKUP_CODE_NAMES: frozenset[str] = frozenset({"code", "slug", "name", "key", "label"})

# fmt: off
_NON_LOOKUP_NAME_TOKENS: frozenset[str] = frozenset((
    "credential", "credentials", "secret", "secrets", "token", "tokens",
    "log", "logs", "audit", "audits", "event", "events",
    "user", "users", "account", "accounts", "tenant", "tenants", "org", "orgs",
    "document", "documents", "workflow", "workflows", "project", "projects",
    "issue", "issues", "topic", "topics", "post", "posts", "room", "rooms",
))

# fmt: on
_MAX_LOOKUP_ROWS = 50
_MAX_LOOKUP_COLUMNS = 6
_MAX_LOOKUP_CODE_VARCHAR = 128


def make_finding(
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


_BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))


def check_table_naming(tname: str, findings: list[OnboardingFinding]) -> None:
    bare = tname.rsplit(".", 1)[-1]
    pascal = "".join(p.capitalize() for p in bare.split("_") if p)
    if not SNAKE_RE.match(bare):
        code = "TABLE_NAME_NON_SNAKE"
        msg = f"Table {tname!r} is not snake_case; assimilate via AdoptionMap."
    elif keyword.iskeyword(bare) or bare == "type":
        code = "TABLE_NAME_RESERVED"
        msg = f"Table {tname!r} collides with a Python keyword or reserved name."
    elif pascal in _BUILTIN_NAMES:
        code = "TABLE_NAME_BUILTIN_COLLISION"
        msg = f"Table {tname!r} shadows builtin {pascal!r}; assimilate via AdoptionMap."
    elif bare.endswith("_type"):
        code = "NON_TYPE_TABLE_ENDS_WITH_TYPE"
        msg = f"Table {tname!r} ends with `_type` (reserved for pg.TypeTable)."
    elif is_likely_plural(bare):
        code = "TABLE_NAME_PLURAL"
        msg = f"Table {tname!r} appears plural; assimilate to singular snake_case."
    else:
        return
    findings.append(
        make_finding(code, object_kind="table", object_name=tname, table=tname, message=msg)
    )


def _append_finding(
    findings: list[OnboardingFinding],
    code: str,
    kind: str,
    name: str,
    table: str,
    msg: str,
) -> None:
    findings.append(
        make_finding(code, object_kind=kind, object_name=name, table=table, message=msg)
    )


def check_table_primary_key(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return
    pk_cols = [c for c in tbl.columns if c.primary_key]
    expected_pk = f"{tname.rsplit('.', 1)[-1]}_id"
    if not pk_cols:
        _append_finding(
            findings,
            "PK_MISSING",
            "primary_key",
            tname,
            tname,
            f"Table {tname!r} has no primary key.",
        )
        return
    if len(pk_cols) > 1:
        part_matches = tbl.partition_by is not None and {c.name for c in pk_cols} == {
            expected_pk,
            *tbl.partition_by.columns,
        }
        if not part_matches:
            names = ", ".join(c.name for c in pk_cols)
            _append_finding(
                findings,
                "PK_COMPOSITE",
                "primary_key",
                ",".join(c.name for c in pk_cols),
                tname,
                f"Table {tname!r} uses composite PK ({names}).",
            )
        return
    if pk_cols[0].name != expected_pk:
        _append_finding(
            findings,
            "PK_NAME_MISMATCH",
            "primary_key",
            pk_cols[0].name,
            tname,
            f"Table {tname!r} PK is {pk_cols[0].name!r} instead of {expected_pk!r}.",
        )


def _check_column_type(
    tname: str, col: ColumnSnapshot, ext: CatalogExtras, findings: list[OnboardingFinding]
) -> None:
    base_ty = col.pg_type.removesuffix("[]")
    unqual_ty = base_ty.rsplit(".", 1)[-1]
    enum_key = (
        base_ty if base_ty in ext.pg_enums else (unqual_ty if unqual_ty in ext.pg_enums else None)
    )
    if base_ty in ext.pg_composites or unqual_ty in ext.pg_composites:
        code = "COMPOSITE_COLUMN_TYPE"
        msg = f"Column {tname}.{col.name} uses composite row type {base_ty!r}."
    elif enum_key is not None:
        code = "PG_NATIVE_ENUM"
        msg = (
            f"Column {tname}.{col.name} uses native PG enum {base_ty!r} "
            f"({', '.join(ext.pg_enums[enum_key])})."
        )
    elif base_ty == "timestamp without time zone":
        code = "TIMESTAMP_WITHOUT_TZ"
        msg = f"Column {tname}.{col.name} uses TIMESTAMP WITHOUT TIME ZONE."
    elif not is_builtin_pg_type(col.pg_type):
        code = "CUSTOM_OR_EXTENSION_TYPE"
        msg = f"Column {tname}.{col.name} uses non-builtin type {col.pg_type!r}."
    else:
        return
    findings.append(
        make_finding(code, object_kind="column", object_name=col.name, table=tname, message=msg)
    )


def check_table_columns(
    tname: str, tbl: TableSnapshot, ext: CatalogExtras, findings: list[OnboardingFinding]
) -> None:
    for col in tbl.columns:
        if keyword.iskeyword(col.name) or not SNAKE_RE.match(col.name):
            _append_finding(
                findings,
                "TABLE_NAME_RESERVED",
                "column",
                col.name,
                tname,
                f"Column {tname}.{col.name} is not a clean snake_case Python identifier.",
            )
        if (tname, col.name) in ext.multidim_array_columns:
            _append_finding(
                findings,
                "MULTIDIM_ARRAY_TYPE",
                "column",
                col.name,
                tname,
                f"Column {tname}.{col.name} is a multi-dimensional array ({col.pg_type}).",
            )
        _check_column_type(tname, col, ext, findings)
        if (
            not col.identity
            and col.default_sql is not None
            and SERIAL_NEXTVAL_RE.search(col.default_sql) is not None
        ):
            kind = (
                "owned SERIAL sequence"
                if (tname, col.name) in ext.serial_owned_columns
                else "sequence nextval()"
            )
            _append_finding(
                findings,
                "SERIAL_COLUMN",
                "column",
                col.name,
                tname,
                f"Column {tname}.{col.name} uses {kind} default ({col.default_sql}).",
            )
        if not col.not_null_validated and col.not_null_constraint:
            _append_finding(
                findings,
                "UNVALIDATED_CONSTRAINT",
                "constraint",
                col.not_null_constraint,
                tname,
                f"NOT NULL constraint {col.not_null_constraint!r} on "
                f"{tname}.{col.name} is NOT VALID.",
            )


def check_table_constraints(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    uncovered_fks = [
        fk for fk in tbl.foreign_keys if not _is_fk_covered_in_snapshot(tbl, fk.columns)
    ]
    if uncovered_fks:
        fk_names = ", ".join(fk.name for fk in uncovered_fks)
        fk_cols = ", ".join(f"({', '.join(fk.columns)})" for fk in uncovered_fks)
        msg = (
            f"{len(uncovered_fks)} FK(s) on {tname} ({fk_cols}) lack a covering "
            "B-tree index; adoption adds FK indexes automatically."
        )
        _append_finding(findings, "UNINDEXED_FK", "foreign_key", fk_names, tname, msg)
    for fk in tbl.foreign_keys:
        if not fk.validated:
            _append_finding(
                findings,
                "UNVALIDATED_CONSTRAINT",
                "constraint",
                fk.name,
                tname,
                f"FK {fk.name!r} on {tname!r} is NOT VALID.",
            )
    for chk in tbl.checks:
        if not chk.validated:
            _append_finding(
                findings,
                "UNVALIDATED_CONSTRAINT",
                "constraint",
                chk.name,
                tname,
                f"CHECK {chk.name!r} on {tname!r} is NOT VALID.",
            )
    for idx in tbl.indexes:
        if not idx.valid:
            _append_finding(
                findings,
                "INVALID_INDEX",
                "index",
                idx.name,
                tname,
                f"Index {idx.name!r} on {tname!r} is INVALID (`indisvalid = false`).",
            )
    for uidx in tbl.unmanaged_indexes:
        _append_finding(
            findings,
            "UNMANAGED_INDEX_PRESENT",
            "index",
            uidx.name,
            tname,
            f"Index {uidx.name!r} on {tname!r} ({uidx.access_method}, {uidx.reason}) "
            "will be preserved untouched.",
        )


def _incoming_fk_tables(snapshot: SchemaSnapshot, ignored: set[str]) -> dict[str, set[str]]:
    incoming: dict[str, set[str]] = defaultdict(set)
    for tname, tbl in snapshot.tables.items():
        if tname in ignored:
            continue
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) == snapshot.schema and fk.ref_table != tname:
                incoming[fk.ref_table].add(tname)
    return incoming


def _is_lookup_code_type(pg_type: str) -> bool:
    if pg_type == "text":
        return True
    if not pg_type.startswith("character varying(") or not pg_type.endswith(")"):
        return False
    width = pg_type[len("character varying(") : -1]
    return width.isdigit() and int(width) <= _MAX_LOOKUP_CODE_VARCHAR


def _candidate_for_table(
    tname: str, tbl: TableSnapshot, refs: tuple[str, ...], row_count: int | None = None
) -> TypeTableCandidate | None:
    if (
        len(tbl.columns) > _MAX_LOOKUP_COLUMNS
        or (row_count is not None and row_count > _MAX_LOOKUP_ROWS)
        or tname.lower().split("_")[-1] in _NON_LOOKUP_NAME_TOKENS
    ):
        return None
    pk_cols = [c for c in tbl.columns if c.primary_key]
    if len(pk_cols) != 1 or pk_cols[0].pg_type not in _LOOKUP_PK_TYPES:
        return None
    pk_col = pk_cols[0]
    unique_single = {uq.columns[0] for uq in tbl.unique_constraints if len(uq.columns) == 1}
    unique_single.update(
        idx.columns[0]
        for idx in tbl.indexes
        if idx.unique and idx.where_sql is None and len(idx.columns) == 1
    )
    code_col = next(
        (
            c
            for c in tbl.columns
            if c.name != pk_col.name and c.name in unique_single and _is_lookup_code_type(c.pg_type)
        ),
        None,
    )
    if code_col is None or (not refs and not tname.endswith(("_type", "_types"))):
        return None
    is_small = len(tbl.columns) <= 4 and code_col.name.lower() in _LOOKUP_CODE_NAMES
    ref_desc = f"referenced by {', '.join(refs)}" if refs else "named with `_type` suffix"
    return TypeTableCandidate(
        table=tname,
        pk_column=pk_col.name,
        pk_pg_type=pk_col.pg_type,
        code_column=code_col.name,
        code_pg_type=code_col.pg_type,
        referencing_tables=refs,
        confidence=Confidence.HIGH if (refs and is_small) else Confidence.MEDIUM,
        reason=(
            f"Single {pk_col.pg_type} PK + unique {code_col.pg_type} `{code_col.name}`, {ref_desc}."
        ),
    )


def detect_type_table_candidates(
    snapshot: SchemaSnapshot, ignored: set[str], *, row_estimates: Mapping[str, int] = frozendict()
) -> tuple[TypeTableCandidate, ...]:
    incoming = _incoming_fk_tables(snapshot, ignored)
    out: list[TypeTableCandidate] = []
    for tname in sorted(snapshot.tables):
        if tname in ignored:
            continue
        cand = _candidate_for_table(
            tname,
            snapshot.tables[tname],
            tuple(sorted(incoming.get(tname, set()))),
            row_count=row_estimates.get(tname),
        )
        if cand is not None:
            out.append(cand)
    return tuple(out)


def _build_workflow_steps(
    findings: list[OnboardingFinding],
    extras: CatalogExtras,
) -> tuple[OnboardingWorkflowStep, ...]:
    steps: list[OnboardingWorkflowStep] = []

    def _add(phase: OnboardingPhase, summary: str, detail: str) -> None:
        steps.append(
            OnboardingWorkflowStep(
                phase=phase, order=len(steps) + 1, summary=summary, detail=detail
            )
        )

    if any(f.severity is AuditSeverity.BLOCKER for f in findings):
        _add(
            OnboardingPhase.PRE_DDL,
            "Resolve unsupported schema blockers",
            "Address every [BLOCKER] finding (or exclude unsupported tables via --ignore-table).",
        )
    if extras.views or extras.triggers or extras.routines:
        _add(
            OnboardingPhase.PRE_DDL,
            "Inspect unmanaged views, triggers, and routines",
            f"Review {len(extras.views)} view(s), {len(extras.triggers)} trigger(s), "
            f"and {len(extras.routines)} routine(s); drop blocking views inside an "
            "external TX if altering columns.",
        )
    _add(
        OnboardingPhase.DDL,
        "Scaffold models, review AdoptionMap, and execute transactional DDL",
        "Run `pgdorm adopt scaffold` and `pgdorm adopt plan` (use `execute_plan_tx` inside a "
        "psycopg3 transaction when recreating views/functions atomically).",
    )
    if extras.views or extras.routines:
        _add(
            OnboardingPhase.POST_DDL,
            "Recreate adjusted views, materialized views, and routines",
            "Update SQL bodies to target assimilated table/column names before "
            "committing the external TX.",
        )
    _add(
        OnboardingPhase.POST_COMMIT,
        "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger",
        "Run `finalize_external()` or `pgdorm migration upgrade`, then verify `pgdorm drift`.",
    )
    return tuple(steps)


# fmt: off
LEGACY_MIGRATION_TABLES: frozenset[str] = frozenset((
    "alembic_version", "ar_internal_metadata", "django_migrations", "flyway_schema_history",
    "knex_migrations", "knex_migrations_lock", "_prisma_migrations", "schema_migrations",
))

# fmt: on


def is_legacy_migration_table(table_name: str) -> bool:
    return table_name in LEGACY_MIGRATION_TABLES or table_name.startswith("alembic_version_")


def _check_legacy_migration_tables(
    snapshot: SchemaSnapshot, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for tname in sorted(snapshot.tables):
        if tname not in auto_ignored and is_legacy_migration_table(tname):
            auto_ignored.add(tname)
            msg = f"Detected legacy migration/tool table {tname!r}; auto-added to ignore_tables."
            findings.append(
                make_finding(
                    "LEGACY_MIGRATION_TABLE",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=msg,
                )
            )


def _check_schema_blockers(
    snapshot: SchemaSnapshot,
    ext: CatalogExtras,
    auto_ignored: set[str],
    findings: list[OnboardingFinding],
) -> None:
    if snapshot.schema == PGDORM_SCHEMA:
        findings.append(
            make_finding(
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
                make_finding(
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
                make_finding(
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
                make_finding(
                    "EXCLUSION_CONSTRAINT",
                    object_kind="constraint",
                    object_name=excl.name,
                    table=excl.table,
                    message=(
                        f"Exclusion constraint {excl.name!r} on {excl.table!r}: {excl.definition}"
                    ),
                )
            )


def _check_fk_metas(
    ext: CatalogExtras, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for fkm in ext.fk_metas:
        if fkm.table in auto_ignored:
            continue
        if fkm.on_update:
            findings.append(
                make_finding(
                    "FK_ON_UPDATE_ACTION",
                    object_kind="foreign_key",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"FK {fkm.name!r} on {fkm.table!r} defines ON UPDATE {fkm.on_update}.",
                )
            )
        if fkm.deferrable:
            findings.append(
                make_finding(
                    "DEFERRABLE_CONSTRAINT",
                    object_kind="constraint",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"Constraint {fkm.name!r} on {fkm.table!r} is DEFERRABLE.",
                )
            )


def _check_unmanaged_objects(
    schema: str,
    ext: CatalogExtras,
    auto_ignored: set[str],
    findings: list[OnboardingFinding],
) -> None:
    for view in ext.views:
        kind_s = "Materialized view" if view.materialized else "View"
        dep_note = (
            f" (depends on: {', '.join(view.depends_on_tables)})" if view.depends_on_tables else ""
        )
        findings.append(
            make_finding(
                "VIEW_PRESENT",
                object_kind="materialized_view" if view.materialized else "view",
                object_name=view.name,
                table=None,
                message=f"{kind_s} {view.name!r}{dep_note} is unmanaged by pgdorm.migrate.",
            )
        )
    for rt in ext.routines:
        findings.append(
            make_finding(
                "FUNCTION_OR_PROC_PRESENT",
                object_kind=rt.kind,
                object_name=rt.name,
                table=None,
                message=f"{rt.kind.title()} {rt.name!r} is unmanaged by pgdorm.migrate.",
            )
        )
    for trg in ext.triggers:
        if trg.table not in auto_ignored:
            msg = (
                f"Trigger {trg.name!r} on {trg.table!r} -> {trg.function_name}() "
                "is unmanaged by pgdorm.migrate."
            )
            findings.append(
                make_finding(
                    "TRIGGER_PRESENT",
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    message=msg,
                )
            )
    for pol_table, pol_name in ext.rls_policies:
        if pol_table not in auto_ignored:
            findings.append(
                make_finding(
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
            make_finding(
                "EXTENSION_PRESENT",
                object_kind="extension",
                object_name=ext_name,
                table=None,
                message=f"Extension {ext_name!r} is installed in schema {schema!r}.",
            )
        )


def _check_ext_tables(ext: CatalogExtras, findings: list[OnboardingFinding]) -> None:
    act = "Excluded automatically from introspection, diffing, and scaffolding."
    findings.extend(
        OnboardingFinding(
            code="EXTENSION_OWNED_TABLE",
            severity=AuditSeverity.INFO,
            category=RuleCategory.UNMANAGED,
            object_kind="table",
            object_name=t,
            table=t,
            message=f"Table {t!r} is owned by extension {e}.",
            suggestion=act,
            auto_fixable=False,
            doc_anchor="unmanaged-objects",
        )
        for t, e in ext.extension_owned_tables
    )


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

    _check_legacy_migration_tables(snapshot, auto_ignored, findings)
    _check_schema_blockers(snapshot, ext, auto_ignored, findings)

    for tname in sorted(snapshot.tables):
        if tname in auto_ignored:
            continue
        tbl = snapshot.tables[tname]
        check_table_naming(tname, findings)
        check_table_primary_key(tname, tbl, findings)
        check_table_columns(tname, tbl, ext, findings)
        check_table_constraints(tname, tbl, findings)

    _check_fk_metas(ext, auto_ignored, findings)
    check_cross_boundary_fks(ext, findings)
    _check_unmanaged_objects(snapshot.schema, ext, auto_ignored, findings)
    _check_ext_tables(ext, findings)

    candidates = detect_type_table_candidates(
        snapshot, auto_ignored, row_estimates=ext.table_row_estimates
    )
    findings.extend(
        make_finding(
            "TYPE_TABLE_CANDIDATE",
            object_kind="table",
            object_name=cand.table,
            table=cand.table,
            message=f"Table {cand.table!r} looks like a lookup table ({cand.reason})",
        )
        for cand in candidates
    )

    findings.sort(
        key=lambda f: (-int(f.severity), f.category, f.table or "", f.object_name, f.code)
    )
    return OnboardingReport(
        schema=snapshot.schema,
        snapshot=snapshot,
        extras=ext,
        findings=tuple(findings),
        type_table_candidates=candidates,
        workflow_steps=_build_workflow_steps(findings, ext),
        ignored_tables=frozenset(auto_ignored),
    )
