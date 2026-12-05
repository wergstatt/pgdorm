import builtins
import keyword
from collections import defaultdict

from pgdorm.migrate._assimilate._audit_models import (
    SERIAL_NEXTVAL_RE,
    SNAKE_RE,
    CatalogExtras,
    OnboardingFinding,
    TypeTableCandidate,
    _is_fk_covered_in_snapshot,
    is_builtin_pg_type,
    is_likely_plural,
)
from pgdorm.migrate._assimilate._rules import RULE_BY_CODE
from pgdorm.migrate._catalog import ColumnSnapshot, SchemaSnapshot, TableSnapshot
from pgdorm.migrate.enums import Confidence

_LOOKUP_PK_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint", "uuid"})
_LOOKUP_CODE_NAMES: frozenset[str] = frozenset({"code", "slug", "name", "key", "label"})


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
    pascal = "".join(p.capitalize() for p in tname.split("_") if p)
    if not SNAKE_RE.match(tname):
        code = "TABLE_NAME_NON_SNAKE"
        msg = f"Table {tname!r} is not snake_case; assimilate via AdoptionMap."
    elif keyword.iskeyword(tname) or tname == "type":
        code = "TABLE_NAME_RESERVED"
        msg = f"Table {tname!r} collides with a Python keyword or reserved name."
    elif pascal in _BUILTIN_NAMES:
        code = "TABLE_NAME_BUILTIN_COLLISION"
        msg = f"Table {tname!r} shadows builtin {pascal!r}; assimilate via AdoptionMap."
    elif tname.endswith("_type"):
        code = "NON_TYPE_TABLE_ENDS_WITH_TYPE"
        msg = f"Table {tname!r} ends with `_type` (reserved for pg.TypeTable)."
    elif is_likely_plural(tname):
        code = "TABLE_NAME_PLURAL"
        msg = f"Table {tname!r} appears plural; assimilate to singular snake_case."
    else:
        return
    findings.append(
        make_finding(code, object_kind="table", object_name=tname, table=tname, message=msg)
    )


def check_table_primary_key(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return
    pk_cols = [c for c in tbl.columns if c.primary_key]
    expected_pk = f"{tname}_id"
    if not pk_cols:
        findings.append(
            make_finding(
                "PK_MISSING",
                object_kind="primary_key",
                object_name=tname,
                table=tname,
                message=f"Table {tname!r} has no primary key.",
            )
        )
        return
    if len(pk_cols) > 1:
        part_matches = tbl.partition_by is not None and {c.name for c in pk_cols} == {
            expected_pk,
            *tbl.partition_by.columns,
        }
        if not part_matches:
            findings.append(
                make_finding(
                    "PK_COMPOSITE",
                    object_kind="primary_key",
                    object_name=",".join(c.name for c in pk_cols),
                    table=tname,
                    message=(
                        f"Table {tname!r} uses composite PK ({', '.join(c.name for c in pk_cols)})."
                    ),
                )
            )
        return
    if pk_cols[0].name != expected_pk:
        findings.append(
            make_finding(
                "PK_NAME_MISMATCH",
                object_kind="primary_key",
                object_name=pk_cols[0].name,
                table=tname,
                message=f"Table {tname!r} PK is {pk_cols[0].name!r} instead of {expected_pk!r}.",
            )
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
            findings.append(
                make_finding(
                    "TABLE_NAME_RESERVED",
                    object_kind="column",
                    object_name=col.name,
                    table=tname,
                    message=(
                        f"Column {tname}.{col.name} is not a clean snake_case Python identifier."
                    ),
                )
            )
        if (tname, col.name) in ext.multidim_array_columns:
            findings.append(
                make_finding(
                    "MULTIDIM_ARRAY_TYPE",
                    object_kind="column",
                    object_name=col.name,
                    table=tname,
                    message=(
                        f"Column {tname}.{col.name} is a multi-dimensional array ({col.pg_type})."
                    ),
                )
            )
        _check_column_type(tname, col, ext, findings)
        if (
            not col.identity
            and col.default_sql is not None
            and SERIAL_NEXTVAL_RE.search(col.default_sql) is not None
        ):
            owned = (tname, col.name) in ext.serial_owned_columns
            kind_lbl = "owned SERIAL sequence" if owned else "sequence nextval()"
            findings.append(
                make_finding(
                    "SERIAL_COLUMN",
                    object_kind="column",
                    object_name=col.name,
                    table=tname,
                    message=(
                        f"Column {tname}.{col.name} uses {kind_lbl} default ({col.default_sql})."
                    ),
                )
            )
        if not col.not_null_validated and col.not_null_constraint:
            findings.append(
                make_finding(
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


def check_table_constraints(
    tname: str, tbl: TableSnapshot, findings: list[OnboardingFinding]
) -> None:
    uncovered_fks = [
        fk for fk in tbl.foreign_keys if not _is_fk_covered_in_snapshot(tbl, fk.columns)
    ]
    if uncovered_fks:
        fk_names = ", ".join(fk.name for fk in uncovered_fks)
        fk_cols = ", ".join(f"({', '.join(fk.columns)})" for fk in uncovered_fks)
        findings.append(
            make_finding(
                "UNINDEXED_FK",
                object_kind="foreign_key",
                object_name=fk_names,
                table=tname,
                message=(
                    f"{len(uncovered_fks)} FK(s) on {tname} ({fk_cols}) lack a covering "
                    "B-tree index; adoption adds FK indexes automatically."
                ),
            )
        )
    for fk in tbl.foreign_keys:
        if not fk.validated:
            findings.append(
                make_finding(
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
                make_finding(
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
                make_finding(
                    "INVALID_INDEX",
                    object_kind="index",
                    object_name=idx.name,
                    table=tname,
                    message=f"Index {idx.name!r} on {tname!r} is INVALID (`indisvalid = false`).",
                )
            )
    for uidx in tbl.unmanaged_indexes:
        findings.append(
            make_finding(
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


def _incoming_fk_tables(snapshot: SchemaSnapshot, ignored: set[str]) -> dict[str, set[str]]:
    incoming: dict[str, set[str]] = defaultdict(set)
    for tname, tbl in snapshot.tables.items():
        if tname in ignored:
            continue
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) == snapshot.schema and fk.ref_table != tname:
                incoming[fk.ref_table].add(tname)
    return incoming


def _candidate_for_table(
    tname: str, tbl: TableSnapshot, refs: tuple[str, ...]
) -> TypeTableCandidate | None:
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
            if c.name != pk_col.name
            and c.name in unique_single
            and (c.pg_type == "text" or c.pg_type.startswith("character varying("))
        ),
        None,
    )
    if code_col is None or (not refs and not tname.endswith(("_type", "_types"))):
        return None
    is_small_shape = len(tbl.columns) <= 4 and code_col.name.lower() in _LOOKUP_CODE_NAMES
    confidence = Confidence.HIGH if (refs and is_small_shape) else Confidence.MEDIUM
    ref_desc = f"referenced by {', '.join(refs)}" if refs else "named with `_type` suffix"
    return TypeTableCandidate(
        table=tname,
        pk_column=pk_col.name,
        pk_pg_type=pk_col.pg_type,
        code_column=code_col.name,
        code_pg_type=code_col.pg_type,
        referencing_tables=refs,
        confidence=confidence,
        reason=(
            f"Single {pk_col.pg_type} PK + unique {code_col.pg_type} `{code_col.name}`, {ref_desc}."
        ),
    )


def detect_type_table_candidates(
    snapshot: SchemaSnapshot,
    ignored: set[str],
) -> tuple[TypeTableCandidate, ...]:
    incoming = _incoming_fk_tables(snapshot, ignored)
    candidates: list[TypeTableCandidate] = []
    for tname in sorted(snapshot.tables):
        if tname in ignored:
            continue
        cand = _candidate_for_table(
            tname, snapshot.tables[tname], tuple(sorted(incoming.get(tname, set())))
        )
        if cand is not None:
            candidates.append(cand)
    return tuple(candidates)
