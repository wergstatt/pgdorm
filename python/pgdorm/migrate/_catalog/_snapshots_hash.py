"""Canonical JSON normalization and SHA-256 hashing for `SchemaSnapshot`."""

import hashlib
import json
from collections.abc import Mapping
from typing import Protocol

from pgdorm.migrate._catalog._norm_types import (
    canonicalize_sql_expr_for_hash,
    canonicalize_type_for_compare,
    normalize_collation,
    normalize_on_delete,
    normalize_opclass,
    normalize_storage_param_value,
)
from pgdorm.migrate._catalog._snap_index import (
    IndexSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
)
from pgdorm.migrate._catalog._snap_parts import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate.enums import GrantTargetKind, IndexMethod, IndexOrder, Privilege

_TABLE_ALL_PRIVILEGES: tuple[Privilege, ...] = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)
_SEQUENCE_ALL_PRIVILEGES: tuple[Privilege, ...] = (
    Privilege.SELECT,
    Privilege.UPDATE,
    Privilege.USAGE,
)
_SCHEMA_ALL_PRIVILEGES: tuple[Privilege, ...] = (
    Privilege.CREATE,
    Privilege.USAGE,
)


class _RoleLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def members(self) -> tuple[str, ...]: ...


class _GrantLike(Protocol):
    @property
    def role(self) -> str: ...
    @property
    def target_kind(self) -> GrantTargetKind: ...
    @property
    def schema(self) -> str: ...
    @property
    def table(self) -> str | None: ...
    @property
    def columns(self) -> tuple[str, ...]: ...
    @property
    def privileges(self) -> tuple[Privilege, ...]: ...


class _TableLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def schema(self) -> str | None: ...
    @property
    def columns(self) -> tuple[ColumnSnapshot, ...]: ...
    @property
    def primary_key_columns(self) -> tuple[str, ...]: ...
    @property
    def foreign_keys(self) -> tuple[FkSnapshot, ...]: ...
    @property
    def unique_constraints(self) -> tuple[UniqueSnapshot, ...]: ...
    @property
    def checks(self) -> tuple[CheckSnapshot, ...]: ...
    @property
    def temporal_constraints(self) -> tuple[TemporalSnapshot, ...]: ...
    @property
    def excludes(self) -> tuple[ExcludeSnapshot, ...]: ...
    @property
    def indexes(self) -> tuple[IndexSnapshot, ...]: ...
    @property
    def partition_by(self) -> PartitionSnapshot | None: ...
    @property
    def unlogged(self) -> bool: ...
    @property
    def storage_params(self) -> tuple[tuple[str, str], ...]: ...
    @property
    def comment(self) -> str | None: ...
    @property
    def rls_enabled(self) -> bool: ...
    @property
    def rls_forced(self) -> bool: ...
    @property
    def policies(self) -> tuple[PolicySnapshot, ...]: ...


class _SchemaLike(Protocol):
    @property
    def schema(self) -> str: ...
    @property
    def schemas(self) -> tuple[str, ...]: ...
    @property
    def tables(self) -> Mapping[str, _TableLike]: ...
    @property
    def extensions(self) -> tuple[str, ...]: ...
    @property
    def roles(self) -> tuple[_RoleLike, ...]: ...
    @property
    def grants(self) -> tuple[_GrantLike, ...]: ...


def _expand_privileges(
    target_kind: GrantTargetKind, privileges: tuple[Privilege, ...]
) -> tuple[str, ...]:
    expanded: set[str] = set()
    for priv in privileges:
        if priv is Privilege.ALL:
            if target_kind in (GrantTargetKind.TABLE, GrantTargetKind.DEFAULT_TABLES):
                expanded.update(p.value for p in _TABLE_ALL_PRIVILEGES)
            elif target_kind in (GrantTargetKind.SEQUENCES, GrantTargetKind.DEFAULT_SEQUENCES):
                expanded.update(p.value for p in _SEQUENCE_ALL_PRIVILEGES)
            else:
                expanded.update(p.value for p in _SCHEMA_ALL_PRIVILEGES)
        else:
            expanded.add(priv.value)
    return tuple(sorted(expanded))


def _canon_column(
    col: ColumnSnapshot, *, table_schema: str, extensions: tuple[str, ...]
) -> dict[str, object]:
    entries: list[tuple[str, object]] = [
        ("name", col.name),
        (
            "pg_type",
            canonicalize_type_for_compare(
                col.pg_type, table_schema=table_schema, extensions=extensions
            ),
        ),
        ("nullable", col.nullable),
        ("primary_key", col.primary_key),
        ("identity", col.identity),
        ("default_sql", canonicalize_sql_expr_for_hash(col.default_sql)),
        ("generated_expr", canonicalize_sql_expr_for_hash(col.generated_expr)),
        ("generated_stored", col.generated_stored),
    ]
    if not col.not_null_validated:
        entries.append(("not_null_validated", False))
    coll = normalize_collation(col.collation, table_schema=table_schema)
    if coll is not None:
        entries.append(("collation", coll))
    if col.comment is not None:
        entries.append(("comment", col.comment))
    return dict(entries)


def _canon_fk(fk: FkSnapshot, *, default_schema: str) -> dict[str, object]:
    entries: list[tuple[str, object]] = [
        ("name", fk.name),
        ("columns", list(fk.columns)),
        ("ref_schema", fk.ref_schema or default_schema),
        ("ref_table", fk.ref_table),
        ("ref_columns", list(fk.ref_columns)),
        ("on_delete", normalize_on_delete(fk.on_delete)),
        ("validated", fk.validated and fk.enforced),
    ]
    if not fk.enforced:
        entries.append(("enforced", False))
    if fk.deferrable:
        entries.append(("deferrable", True))
    if fk.initially_deferred:
        entries.append(("initially_deferred", True))
    if fk.period:
        entries.append(("period", True))
    return dict(entries)


def _canon_index(ix: IndexSnapshot, *, table_schema: str) -> dict[str, object]:
    raw_exprs = tuple(ix.exprs) if ix.exprs else (None,) * len(ix.columns)
    norm_exprs = [canonicalize_sql_expr_for_hash(e) for e in raw_exprs]
    # Expression positions use a deterministic placeholder instead of `expr_<hash>` slugs
    norm_cols = [
        f"__expr_{i}__" if norm_exprs[i] is not None else col_name
        for i, col_name in enumerate(ix.columns)
    ]
    using_val = str(ix.using.value) if isinstance(ix.using, IndexMethod) else str(ix.using).lower()
    entries: list[tuple[str, object]] = [
        ("name", ix.name),
        ("columns", norm_cols),
        ("unique", ix.unique),
        ("using", using_val),
        ("where_sql", canonicalize_sql_expr_for_hash(ix.where_sql)),
        ("valid", ix.valid),
    ]
    if ix.nulls_not_distinct:
        entries.append(("nulls_not_distinct", True))
    orders = [o.value for o in ix.column_orders]
    if any(o != IndexOrder.ASC.value for o in orders):
        entries.append(("column_orders", orders))
    opclasses = [normalize_opclass(o, table_schema=table_schema) for o in ix.opclasses]
    if any(o is not None for o in opclasses):
        entries.append(("opclasses", opclasses))
    if any(e is not None for e in norm_exprs):
        entries.append(("exprs", norm_exprs))
    if ix.include:
        entries.append(("include", list(ix.include)))
    if ix.storage_params:
        entries.append(
            (
                "storage_params",
                [
                    [k.lower(), normalize_storage_param_value(v)]
                    for k, v in sorted(ix.storage_params)
                ],
            )
        )
    return dict(entries)


def _canon_table(
    tbl: _TableLike, *, default_schema: str, extensions: tuple[str, ...]
) -> dict[str, object]:
    schema = tbl.schema or default_schema
    entries: list[tuple[str, object]] = [
        ("schema", schema),
        ("name", tbl.name),
        (
            "columns",
            [
                _canon_column(c, table_schema=schema, extensions=extensions)
                for c in sorted(tbl.columns, key=lambda c: c.name)
            ],
        ),
        ("primary_key_columns", list(tbl.primary_key_columns)),
        (
            "foreign_keys",
            [
                _canon_fk(fk, default_schema=default_schema)
                for fk in sorted(tbl.foreign_keys, key=lambda f: f.name)
            ],
        ),
        (
            "unique_constraints",
            [uq.to_dict() for uq in sorted(tbl.unique_constraints, key=lambda u: u.name)],
        ),
        (
            "checks",
            [
                {
                    "name": ck.name,
                    "expr_sql": canonicalize_sql_expr_for_hash(ck.expr_sql),
                    "validated": ck.validated and ck.enforced,
                    **({"enforced": False} if not ck.enforced else {}),
                }
                for ck in sorted(tbl.checks, key=lambda c: c.name)
            ],
        ),
        (
            "temporal_constraints",
            [tc.to_dict() for tc in sorted(tbl.temporal_constraints, key=lambda t: t.name)],
        ),
        (
            "indexes",
            [
                _canon_index(ix, table_schema=schema)
                for ix in sorted(tbl.indexes, key=lambda i: i.name)
            ],
        ),
        ("partition_by", tbl.partition_by.to_dict() if tbl.partition_by else None),
        ("unlogged", tbl.unlogged),
    ]
    if tbl.excludes:
        entries.append(
            (
                "excludes",
                [
                    {
                        "name": ex.name,
                        "using": (
                            str(ex.using.value)
                            if isinstance(ex.using, IndexMethod)
                            else str(ex.using)
                        ),
                        "elements": [[c, op] for c, op in ex.elements],
                        **(
                            {"where_sql": canonicalize_sql_expr_for_hash(ex.where_sql)}
                            if ex.where_sql is not None
                            else {}
                        ),
                    }
                    for ex in sorted(tbl.excludes, key=lambda e: e.name)
                ],
            )
        )
    if tbl.storage_params:
        entries.append(
            (
                "storage_params",
                [
                    [k.lower(), normalize_storage_param_value(v)]
                    for k, v in sorted(tbl.storage_params)
                ],
            )
        )
    if tbl.comment is not None:
        entries.append(("comment", tbl.comment))
    if tbl.rls_enabled:
        entries.append(("rls_enabled", True))
    if tbl.rls_forced:
        entries.append(("rls_forced", True))
    if tbl.policies:
        entries.append(
            (
                "policies",
                [
                    {
                        "name": p.name,
                        "permissive": p.permissive,
                        "cmd": str(p.cmd.value),
                        "roles": ["PUBLIC"] if "PUBLIC" in p.roles else sorted(p.roles),
                        "using_sql": canonicalize_sql_expr_for_hash(p.using_sql),
                        "with_check_sql": canonicalize_sql_expr_for_hash(p.with_check_sql),
                    }
                    for p in sorted(tbl.policies, key=lambda pol: pol.name)
                ],
            )
        )
    return dict(entries)


def _canon_grants(grants: tuple[_GrantLike, ...]) -> list[dict[str, object]]:
    merged: dict[tuple[str, str, str, str | None, tuple[str, ...]], set[str]] = {}
    for g in grants:
        key = (g.role, g.target_kind.value, g.schema, g.table, g.columns)
        merged.setdefault(key, set()).update(_expand_privileges(g.target_kind, g.privileges))
    out: list[dict[str, object]] = []
    for (role, kind, schema, table, cols), privs in sorted(merged.items()):
        entries: list[tuple[str, object]] = [
            ("role", role),
            ("target_kind", kind),
            ("schema", schema),
            ("privileges", sorted(privs)),
        ]
        if table is not None:
            entries.append(("table", table))
        if cols:
            entries.append(("columns", list(cols)))
        out.append(dict(entries))
    return out


def compute_schema_canonical_hash(snap: _SchemaLike) -> str:
    """Compute a deterministic SHA-256 hash over catalog-normalized schema state."""
    filtered_exts = sorted(e for e in snap.extensions if e != "plpgsql")
    tables_payload = [
        _canon_table(tbl, default_schema=snap.schema, extensions=snap.extensions)
        for tbl in sorted(snap.tables.values(), key=lambda t: (t.schema or snap.schema, t.name))
    ]
    entries: list[tuple[str, object]] = [
        ("schemas", sorted(snap.schemas)),
        ("tables", tables_payload),
        ("extensions", filtered_exts),
    ]
    if snap.roles:
        entries.append(
            (
                "roles",
                [
                    {"name": r.name, **({"members": list(r.members)} if r.members else {})}
                    for r in sorted(snap.roles, key=lambda r: r.name)
                ],
            )
        )
    if snap.grants:
        entries.append(("grants", _canon_grants(snap.grants)))
    raw = json.dumps(dict(entries), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
