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

BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))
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
LEGACY_MIGRATION_TABLES: frozenset[str] = frozenset((
    "alembic_version", "ar_internal_metadata", "django_migrations", "flyway_schema_history",
    "knex_migrations", "knex_migrations_lock", "_prisma_migrations", "schema_migrations",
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


def _add(
    findings: list[OnboardingFinding],
    code: str,
    kind: str,
    name: str,
    table: str | None,
    msg: str,
) -> None:
    findings.append(
        make_finding(code, object_kind=kind, object_name=name, table=table, message=msg)
    )


def check_cross_boundary_fks(ext: CatalogExtras, findings: list[OnboardingFinding]) -> None:
    """Emit zero-waiver BLOCKER findings for outward or inward cross-schema FKs."""
    for fk in ext.cross_boundary_fks:
        is_out = fk.direction == "outward"
        src, tgt = f"{fk.source_schema}.{fk.source_table}", f"{fk.target_schema}.{fk.target_table}"
        unmanaged_schema = fk.target_schema if is_out else fk.source_schema
        msg = (
            f"Outward FK {fk.constraint_name!r} on {src} references unmanaged table {tgt}."
            if is_out
            else (
                f"Inward FK {fk.constraint_name!r} on unmanaged table {src} "
                f"references managed table {tgt}."
            )
        )
        findings.append(
            OnboardingFinding(
                code="CROSS_SCHEMA_FK_OUTWARD" if is_out else "CROSS_SCHEMA_FK_INWARD",
                severity=AuditSeverity.BLOCKER,
                category=RuleCategory.CONSTRAINTS,
                object_kind="foreign_key",
                object_name=fk.constraint_name,
                table=fk.source_table if is_out else fk.target_table,
                message=msg,
                suggestion=(
                    f"Add schema {unmanaged_schema!r} to MigrationApp.schemas or drop/decouple "
                    f"FK {fk.constraint_name!r}; {fk.direction} cross-boundary FKs have "
                    "zero waiver."
                ),
                auto_fixable=False,
                doc_anchor="closed-world-schemas",
            )
        )


def check_table_naming(tname: str, findings: list[OnboardingFinding]) -> None:
    bare = tname.rsplit(".", 1)[-1]
    pascal = "".join(p.capitalize() for p in bare.split("_") if p)
    if not SNAKE_RE.match(bare):
        hit = (
            "TABLE_NAME_NON_SNAKE",
            f"Table {tname!r} is not snake_case; assimilate via AdoptionMap.",
        )
    elif keyword.iskeyword(bare) or bare == "type":
        hit = (
            "TABLE_NAME_RESERVED",
            f"Table {tname!r} collides with a Python keyword or reserved name.",
        )
    elif pascal in BUILTIN_NAMES:
        hit = (
            "TABLE_NAME_BUILTIN_COLLISION",
            f"Table {tname!r} shadows builtin {pascal!r}; assimilate via AdoptionMap.",
        )
    elif bare.endswith("_type"):
        hit = (
            "NON_TYPE_TABLE_ENDS_WITH_TYPE",
            f"Table {tname!r} ends with `_type` (reserved for pg.TypeTable).",
        )
    elif is_likely_plural(bare):
        hit = (
            "TABLE_NAME_PLURAL",
            f"Table {tname!r} appears plural; assimilate to singular snake_case.",
        )
    else:
        return
    _add(findings, hit[0], "table", tname, tname, hit[1])


def check_table_primary_key(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return
    pk_cols = [c for c in tbl.columns if c.primary_key]
    expected_pk = f"{tname.rsplit('.', 1)[-1]}_id"
    if not pk_cols:
        _add(
            findings,
            "PK_MISSING",
            "primary_key",
            tname,
            tname,
            f"Table {tname!r} has no primary key.",
        )
        return
    if len(pk_cols) > 1:
        part_ok = tbl.partition_by is not None and {c.name for c in pk_cols} == {
            expected_pk,
            *tbl.partition_by.columns,
        }
        if not part_ok:
            names = ", ".join(c.name for c in pk_cols)
            _add(
                findings,
                "PK_COMPOSITE",
                "primary_key",
                ",".join(c.name for c in pk_cols),
                tname,
                f"Table {tname!r} uses composite PK ({names}).",
            )
        return
    if pk_cols[0].name != expected_pk:
        _add(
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
        hit = (
            "COMPOSITE_COLUMN_TYPE",
            f"Column {tname}.{col.name} uses composite row type {base_ty!r}.",
        )
    elif enum_key is not None:
        hit = (
            "PG_NATIVE_ENUM",
            f"Column {tname}.{col.name} uses native PG enum {base_ty!r} "
            f"({', '.join(ext.pg_enums[enum_key])}).",
        )
    elif base_ty == "timestamp without time zone":
        hit = (
            "TIMESTAMP_WITHOUT_TZ",
            f"Column {tname}.{col.name} uses TIMESTAMP WITHOUT TIME ZONE.",
        )
    elif not is_builtin_pg_type(col.pg_type):
        hit = (
            "CUSTOM_OR_EXTENSION_TYPE",
            f"Column {tname}.{col.name} uses non-builtin type {col.pg_type!r}.",
        )
    else:
        return
    _add(findings, hit[0], "column", col.name, tname, hit[1])


def check_table_columns(
    tname: str, tbl: TableSnapshot, ext: CatalogExtras, findings: list[OnboardingFinding]
) -> None:
    for col in tbl.columns:
        if keyword.iskeyword(col.name) or not SNAKE_RE.match(col.name):
            _add(
                findings,
                "TABLE_NAME_RESERVED",
                "column",
                col.name,
                tname,
                f"Column {tname}.{col.name} is not a clean snake_case Python identifier.",
            )
        if (tname, col.name) in ext.multidim_array_columns:
            _add(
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
            and SERIAL_NEXTVAL_RE.search(col.default_sql)
        ):
            kind = (
                "owned SERIAL sequence"
                if (tname, col.name) in ext.serial_owned_columns
                else "sequence nextval()"
            )
            _add(
                findings,
                "SERIAL_COLUMN",
                "column",
                col.name,
                tname,
                f"Column {tname}.{col.name} uses {kind} default ({col.default_sql}).",
            )
        if not col.not_null_validated and col.not_null_constraint:
            _add(
                findings,
                "UNVALIDATED_CONSTRAINT",
                "constraint",
                col.not_null_constraint,
                tname,
                f"NOT NULL constraint {col.not_null_constraint!r} on {tname}.{col.name} "
                "is NOT VALID.",
            )


def check_table_constraints(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    if uncovered := [
        fk for fk in tbl.foreign_keys if not _is_fk_covered_in_snapshot(tbl, fk.columns)
    ]:
        fk_names = ", ".join(fk.name for fk in uncovered)
        fk_cols = ", ".join(f"({', '.join(fk.columns)})" for fk in uncovered)
        _add(
            findings,
            "UNINDEXED_FK",
            "foreign_key",
            fk_names,
            tname,
            f"{len(uncovered)} FK(s) on {tname} ({fk_cols}) lack a covering B-tree index; "
            "adoption adds FK indexes automatically.",
        )
    for label, name, validated in (
        *(("FK", fk.name, fk.validated) for fk in tbl.foreign_keys),
        *(("CHECK", chk.name, chk.validated) for chk in tbl.checks),
    ):
        if not validated:
            _add(
                findings,
                "UNVALIDATED_CONSTRAINT",
                "constraint",
                name,
                tname,
                f"{label} {name!r} on {tname!r} is NOT VALID.",
            )
    for idx in tbl.indexes:
        if not idx.valid:
            _add(
                findings,
                "INVALID_INDEX",
                "index",
                idx.name,
                tname,
                f"Index {idx.name!r} on {tname!r} is INVALID (`indisvalid = false`).",
            )
    for uidx in tbl.unmanaged_indexes:
        _add(
            findings,
            "UNMANAGED_INDEX_PRESENT",
            "index",
            uidx.name,
            tname,
            f"Index {uidx.name!r} on {tname!r} ({uidx.access_method}, {uidx.reason}) "
            "will be preserved untouched.",
        )


def _is_lookup_code_type(pg_type: str) -> bool:
    if pg_type == "text":
        return True
    if not pg_type.startswith("character varying(") or not pg_type.endswith(")"):
        return False
    width = pg_type[len("character varying(") : -1]
    return width.isdigit() and int(width) <= _MAX_LOOKUP_CODE_VARCHAR


def _find_lookup_code_col(tbl: TableSnapshot, pk_name: str) -> ColumnSnapshot | None:
    unique_single = {uq.columns[0] for uq in tbl.unique_constraints if len(uq.columns) == 1} | {
        idx.columns[0]
        for idx in tbl.indexes
        if idx.unique and idx.where_sql is None and len(idx.columns) == 1
    }
    return next(
        (
            c
            for c in tbl.columns
            if c.name != pk_name and c.name in unique_single and _is_lookup_code_type(c.pg_type)
        ),
        None,
    )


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
    code_col = _find_lookup_code_col(tbl, pk_col.name)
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


def _collect_incoming_fks(snapshot: SchemaSnapshot, ignored: set[str]) -> dict[str, set[str]]:
    incoming: dict[str, set[str]] = defaultdict(set)
    for tname, tbl in snapshot.tables.items():
        if tname in ignored:
            continue
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) == snapshot.schema and fk.ref_table != tname:
                incoming[fk.ref_table].add(tname)
    return incoming


def detect_type_table_candidates(
    snapshot: SchemaSnapshot, ignored: set[str], *, row_estimates: Mapping[str, int] = frozendict()
) -> tuple[TypeTableCandidate, ...]:
    incoming = _collect_incoming_fks(snapshot, ignored)
    return tuple(
        cand
        for tname in sorted(snapshot.tables)
        if tname not in ignored
        and (
            cand := _candidate_for_table(
                tname,
                snapshot.tables[tname],
                tuple(sorted(incoming.get(tname, ()))),
                row_count=row_estimates.get(tname),
            )
        )
        is not None
    )


def _build_workflow_steps(
    findings: list[OnboardingFinding], extras: CatalogExtras
) -> tuple[OnboardingWorkflowStep, ...]:
    raw: list[tuple[OnboardingPhase, str, str]] = []
    if any(f.severity is AuditSeverity.BLOCKER for f in findings):
        raw.append(
            (
                OnboardingPhase.PRE_DDL,
                "Resolve unsupported schema blockers",
                "Address every [BLOCKER] finding (or exclude unsupported tables via "
                "--ignore-table).",
            )
        )
    if extras.views or extras.triggers or extras.routines:
        raw.append(
            (
                OnboardingPhase.PRE_DDL,
                "Inspect unmanaged views, triggers, and routines",
                f"Review {len(extras.views)} view(s), {len(extras.triggers)} trigger(s), "
                f"and {len(extras.routines)} routine(s); drop blocking views inside an "
                "external TX if altering columns.",
            )
        )
    raw.append(
        (
            OnboardingPhase.DDL,
            "Scaffold models, review AdoptionMap, and execute transactional DDL",
            "Run `pgdorm adopt scaffold` and `pgdorm adopt plan` (use `execute_plan_tx` inside a "
            "psycopg3 transaction when recreating views/functions atomically).",
        )
    )
    if extras.views or extras.routines:
        raw.append(
            (
                OnboardingPhase.POST_DDL,
                "Recreate adjusted views, materialized views, and routines",
                "Update SQL bodies to target assimilated table/column names before "
                "committing the external TX.",
            )
        )
    raw.append(
        (
            OnboardingPhase.POST_COMMIT,
            "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger",
            "Run `finalize_external()` or `pgdorm migration upgrade`, then verify `pgdorm drift`.",
        )
    )
    return tuple(
        OnboardingWorkflowStep(phase=phase, order=i, summary=summary, detail=detail)
        for i, (phase, summary, detail) in enumerate(raw, start=1)
    )


def is_legacy_migration_table(table_name: str) -> bool:
    return table_name in LEGACY_MIGRATION_TABLES or table_name.startswith("alembic_version_")


def _check_schema_blockers(
    snapshot: SchemaSnapshot,
    ext: CatalogExtras,
    auto_ignored: set[str],
    findings: list[OnboardingFinding],
) -> None:
    if snapshot.schema == PGDORM_SCHEMA:
        _add(
            findings,
            "RESERVED_SCHEMA_PGDORM",
            "schema",
            snapshot.schema,
            None,
            "Target schema '_pgdorm' is reserved for pgdorm's internal ledger.",
        )
    for ft in ext.foreign_tables:
        if ft not in auto_ignored:
            _add(
                findings,
                "FOREIGN_TABLE_PRESENT",
                "foreign_table",
                ft,
                ft,
                f"Foreign table {ft!r} cannot be managed by pgdorm.migrate.",
            )
    for child_t, parent_t in ext.inherited_tables:
        if child_t not in auto_ignored:
            _add(
                findings,
                "PG_TABLE_INHERITANCE",
                "table",
                child_t,
                child_t,
                f"Table {child_t!r} uses classical PostgreSQL INHERITS ({parent_t!r}).",
            )
    for excl in ext.exclusion_constraints:
        if excl.table not in auto_ignored:
            _add(
                findings,
                "EXCLUSION_CONSTRAINT",
                "constraint",
                excl.name,
                excl.table,
                f"Exclusion constraint {excl.name!r} on {excl.table!r}: {excl.definition}",
            )


def _check_unmanaged_objects(
    schema: str, ext: CatalogExtras, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for view in ext.views:
        kind_s = "Materialized view" if view.materialized else "View"
        dep_note = (
            f" (depends on: {', '.join(view.depends_on_tables)})" if view.depends_on_tables else ""
        )
        _add(
            findings,
            "VIEW_PRESENT",
            "materialized_view" if view.materialized else "view",
            view.name,
            None,
            f"{kind_s} {view.name!r}{dep_note} is unmanaged by pgdorm.migrate.",
        )
    for rt in ext.routines:
        _add(
            findings,
            "FUNCTION_OR_PROC_PRESENT",
            rt.kind,
            rt.name,
            None,
            f"{rt.kind.title()} {rt.name!r} is unmanaged by pgdorm.migrate.",
        )
    for trg in ext.triggers:
        if trg.table not in auto_ignored:
            _add(
                findings,
                "TRIGGER_PRESENT",
                "trigger",
                trg.name,
                trg.table,
                f"Trigger {trg.name!r} on {trg.table!r} -> {trg.function_name}() "
                "is unmanaged by pgdorm.migrate.",
            )
    for pol_table, pol_name in ext.rls_policies:
        if pol_table not in auto_ignored:
            _add(
                findings,
                "RLS_POLICY_PRESENT",
                "policy",
                pol_name,
                pol_table,
                f"RLS policy {pol_name!r} on {pol_table!r} is unmanaged by pgdorm.migrate.",
            )
    for ext_name in ext.extensions:
        _add(
            findings,
            "EXTENSION_PRESENT",
            "extension",
            ext_name,
            None,
            f"Extension {ext_name!r} is installed in schema {schema!r}.",
        )


def _check_fk_metas(
    ext: CatalogExtras, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for fkm in ext.fk_metas:
        if fkm.table in auto_ignored:
            continue
        if fkm.on_update:
            _add(
                findings,
                "FK_ON_UPDATE_ACTION",
                "foreign_key",
                fkm.name,
                fkm.table,
                f"FK {fkm.name!r} on {fkm.table!r} defines ON UPDATE {fkm.on_update}.",
            )
        if fkm.deferrable:
            _add(
                findings,
                "DEFERRABLE_CONSTRAINT",
                "constraint",
                fkm.name,
                fkm.table,
                f"Constraint {fkm.name!r} on {fkm.table!r} is DEFERRABLE.",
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

    for tname in sorted(snapshot.tables):
        if tname not in auto_ignored and is_legacy_migration_table(tname):
            auto_ignored.add(tname)
            _add(
                findings,
                "LEGACY_MIGRATION_TABLE",
                "table",
                tname,
                tname,
                f"Detected legacy migration/tool table {tname!r}; auto-added to ignore_tables.",
            )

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
    findings.extend(
        OnboardingFinding(
            code="EXTENSION_OWNED_TABLE",
            severity=AuditSeverity.INFO,
            category=RuleCategory.UNMANAGED,
            object_kind="table",
            object_name=t,
            table=t,
            message=f"Table {t!r} is owned by extension {e}.",
            suggestion="Excluded automatically from introspection, diffing, and scaffolding.",
            auto_fixable=False,
            doc_anchor="unmanaged-objects",
        )
        for t, e in ext.extension_owned_tables
    )
    candidates = detect_type_table_candidates(
        snapshot, auto_ignored, row_estimates=ext.table_row_estimates
    )
    for cand in candidates:
        _add(
            findings,
            "TYPE_TABLE_CANDIDATE",
            "table",
            cand.table,
            cand.table,
            f"Table {cand.table!r} looks like a lookup table ({cand.reason})",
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
