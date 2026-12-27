"""Build a normalized `SchemaSnapshot` from `pgdorm.Table` / `TypeTable` / `Registry` models."""

import re
from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog._from_tables_rbac import extract_roles_and_grants
from pgdorm.migrate._catalog._norm_types import PG_KEYWORDS, normalize_on_delete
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
from pgdorm.migrate._catalog._snap_schema import (
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate.enums import IndexOrder, PartitionStrategy, PolicyCmd
from pgdorm.model import SchemaLintError, Table, TableIrSpec, required_extension_specs

_SIMPLE_QUOTED_IDENT_RE = re.compile(r'"([a-z_][a-z0-9_]*)"')
_PG_KEEP_QUOTED = PG_KEYWORDS | frozenset({"between", "is", "join", "like"})
_ORDER_STR_MAP: dict[str, IndexOrder] = {
    "": IndexOrder.ASC,
    "ASC": IndexOrder.ASC,
    "DESC": IndexOrder.DESC,
    "ASC NULLS FIRST": IndexOrder.ASC_NULLS_FIRST,
    "DESC NULLS LAST": IndexOrder.DESC_NULLS_LAST,
}


@runtime_checkable
class _HasIrSpec(Protocol):
    def _to_ir_spec(self) -> TableIrSpec: ...


def _strip_redundant_quotes(expr_sql: str) -> str:
    return _SIMPLE_QUOTED_IDENT_RE.sub(
        lambda m: m.group(0) if m.group(1) in _PG_KEEP_QUOTED else m.group(1),
        expr_sql,
    )


def _should_skip_table(cls: type) -> bool:
    return bool(
        getattr(cls, "__pg_abstract__", False)
        or getattr(cls, "__pg_temp__", None) is not None
        or getattr(cls, "__pg_temp_mode__", None) is not None
        or getattr(cls, "__pg_partition_of__", None) is not None
        or getattr(cls, "__pg_read_only__", False)
        or getattr(cls, "__pg_sti_parent__", None) is not None
    )


def _format_fk_on_delete(fk: object) -> str | None:
    on_del = normalize_on_delete(getattr(fk, "on_delete", None))
    raw_cols = getattr(fk, "on_delete_columns", ())
    on_del_cols = tuple(str(c) for c in raw_cols) if isinstance(raw_cols, Sequence) else ()
    if on_del == "SET NULL" and on_del_cols:
        return f"SET NULL ({', '.join(on_del_cols)})"
    return on_del


def _extract_type_seeds(cls: type) -> tuple[tuple[str, str], ...]:
    if not getattr(cls, "__pg_is_type_table__", False):
        return ()
    codes = getattr(cls, "__pg_codes__", None)
    if isinstance(codes, Mapping) and codes:
        return tuple((str(k), str(v)) for k, v in sorted(codes.items()))
    seeds = getattr(cls, "__pg_type_seeds__", None)
    if isinstance(seeds, Sequence) and seeds:
        return tuple((str(k), str(v)) for k, v in seeds)
    members = getattr(cls, "__pg_type_members__", None)
    if isinstance(members, Mapping) and members:
        return tuple((str(v), str(k).lower()) for k, v in members.items())
    return ()


def _coerce_orders(raw_orders: Sequence[object]) -> tuple[IndexOrder, ...]:
    out = [
        o
        if isinstance(o, IndexOrder)
        else _ORDER_STR_MAP.get(str(o).strip().upper(), IndexOrder.ASC)
        for o in raw_orders
    ]
    return tuple(out) if any(x is not IndexOrder.ASC for x in out) else ()


def _build_columns(ir: TableIrSpec, col_defs: Mapping[str, object]) -> tuple[ColumnSnapshot, ...]:
    cols: list[ColumnSnapshot] = []
    for c in ir.columns:
        c_obj = col_defs.get(c.name)
        gen = c.generated
        gen_expr = getattr(gen, "expr_sql", None) if gen is not None else None
        gen_stored = (
            str(getattr(gen, "mode", "virtual")).lower() == "stored" if gen is not None else False
        )
        nn_name = None if c.nullable else getattr(c_obj, "not_null_name", None)
        cols.append(
            ColumnSnapshot(
                name=c.name,
                pg_type=c.pg_type.removeprefix("custom:"),
                nullable=c.nullable,
                primary_key=c.primary_key,
                identity=c.identity,
                default_sql=c.default_sql,
                generated_expr=str(gen_expr) if gen_expr is not None else None,
                generated_stored=gen_stored,
                not_null_constraint=str(nn_name) if nn_name is not None else None,
                server_managed=bool(getattr(c_obj, "server_managed", False)),
                collation=c.collation,
                comment=c.comment,
            )
        )
    return tuple(cols)


def _build_uniques(ir: TableIrSpec, col_defs: Mapping[str, object]) -> tuple[UniqueSnapshot, ...]:
    uq_list: list[UniqueSnapshot] = [
        UniqueSnapshot(name=u.name, columns=u.columns, nulls_not_distinct=u.nulls_not_distinct)
        for u in ir.unique_constraints
    ]
    covered = {u.columns for u in uq_list}
    for c in ir.columns:
        if getattr(c, "unique", False) and (c.name,) not in covered:
            c_obj = col_defs.get(c.name)
            uq_name = (
                getattr(c, "unique_name", None)
                or getattr(c_obj, "unique_name", None)
                or f"uq__{ir.name}__{c.name}"
            )
            uq_list.append(
                UniqueSnapshot(
                    name=str(uq_name),
                    columns=(c.name,),
                    nulls_not_distinct=bool(getattr(c, "nulls_not_distinct", False)),
                )
            )
            covered.add((c.name,))
    return tuple(uq_list)


def _build_partition(ir: TableIrSpec) -> PartitionSnapshot | None:
    part_spec = ir.partition_by
    if part_spec is None:
        return None
    raw_strat = getattr(part_spec, "strategy", None)
    strat = (
        raw_strat
        if isinstance(raw_strat, PartitionStrategy)
        else PartitionStrategy(str(raw_strat).lower())
    )
    raw_cols = getattr(part_spec, "columns", ())
    cols = tuple(str(c) for c in raw_cols) if isinstance(raw_cols, Sequence) else ()
    return PartitionSnapshot(strategy=strat, columns=cols)


def _policy_from_ir(p: object) -> PolicySnapshot:
    raw_cmd = getattr(p, "cmd", PolicyCmd.ALL)
    cmd = raw_cmd if isinstance(raw_cmd, PolicyCmd) else PolicyCmd(str(raw_cmd).upper())
    raw_roles = getattr(p, "roles", ())
    roles = (
        tuple(str(r) for r in raw_roles)
        if isinstance(raw_roles, Sequence) and not isinstance(raw_roles, (str, bytes))
        else ()
    )
    using_raw = getattr(p, "using_sql", None)
    check_raw = getattr(p, "with_check_sql", None)
    return PolicySnapshot(
        name=str(getattr(p, "name", "")),
        permissive=bool(getattr(p, "permissive", True)),
        cmd=cmd,
        roles=roles or ("PUBLIC",),
        using_sql=str(using_raw) if using_raw is not None else None,
        with_check_sql=str(check_raw) if check_raw is not None else None,
    )


def _build_policies(ir: TableIrSpec) -> tuple[PolicySnapshot, ...]:
    return tuple(sorted((_policy_from_ir(p) for p in ir.policies), key=lambda p: p.name))


def _table_cls_to_snapshot(cls: type, default_schema: str) -> TableSnapshot:
    if issubclass(cls, Table) or isinstance(cls, _HasIrSpec):
        ir = cls._to_ir_spec()
    else:
        raise TypeError(f"Expected a Table class with _to_ir_spec(), got {cls!r}")
    sch = ir.schema or str(getattr(cls, "__pg_schema__", None) or default_schema)
    raw_col_defs = getattr(cls, "__pg_columns__", {})
    col_defs: Mapping[str, object] = raw_col_defs if isinstance(raw_col_defs, Mapping) else {}
    fks = tuple(
        FkSnapshot(
            name=fk.name or f"fk__{ir.name}__{'_'.join(fk.columns)}",
            columns=fk.columns,
            ref_schema=fk.ref_schema or default_schema,
            ref_table=fk.ref_table,
            ref_columns=fk.ref_columns,
            on_delete=_format_fk_on_delete(fk),
            validated=True,
            enforced=fk.enforced,
            deferrable=fk.deferrable,
            initially_deferred=fk.initially_deferred,
            period=fk.period,
        )
        for fk in ir.foreign_keys
    )
    chks = tuple(
        CheckSnapshot(
            name=ck.name,
            expr_sql=_strip_redundant_quotes(ck.expr_sql),
            validated=True,
            enforced=ck.enforced,
        )
        for ck in ir.checks
    )
    temps = tuple(
        TemporalSnapshot(
            name=tc.name,
            columns=tc.columns,
            range_column=tc.range_column,
            is_primary_key=tc.is_primary_key,
        )
        for tc in ir.temporal_constraints
    )
    exs = tuple(
        ExcludeSnapshot(name=ex.name, using=ex.using, elements=ex.elements, where_sql=ex.where_sql)
        for ex in ir.excludes
    )
    idxs = tuple(
        IndexSnapshot(
            name=ix.name,
            columns=ix.columns,
            unique=ix.unique,
            using=ix.using,
            where_sql=ix.where_sql,
            valid=True,
            nulls_not_distinct=ix.nulls_not_distinct,
            column_orders=_coerce_orders(ix.column_orders),
            opclasses=ix.opclasses if any(o is not None for o in ix.opclasses) else (),
            exprs=ix.exprs if any(e is not None for e in ix.exprs) else (),
            include=ix.include,
            storage_params=ix.storage_params,
        )
        for ix in ir.indexes
    )
    raw_pk_name = getattr(cls, "__pg_pk_name__", None)
    pk_name = str(raw_pk_name) if raw_pk_name else (f"pk__{ir.name}" if ir.pk_order else None)
    return TableSnapshot(
        name=ir.name,
        schema=sch,
        columns=_build_columns(ir, col_defs),
        primary_key_columns=tuple(ir.pk_order),
        primary_key_name=pk_name,
        foreign_keys=fks,
        unique_constraints=_build_uniques(ir, col_defs),
        checks=chks,
        temporal_constraints=temps,
        excludes=exs,
        indexes=idxs,
        partition_by=_build_partition(ir),
        unlogged=ir.unlogged,
        type_seeds=_extract_type_seeds(cls),
        comment=ir.comment,
        rls_enabled=ir.rls_enabled,
        rls_forced=ir.rls_forced,
        policies=_build_policies(ir),
        preserved_constraints=tuple(ir.preserved_constraints),
    )


def _extend_from_registry(
    item: object,
    tables: list[type],
    roles: list[object],
    grants: list[object],
    exts: list[object],
) -> None:
    raw_tables = getattr(item, "tables", ())
    if isinstance(raw_tables, Sequence):
        tables.extend(t for t in raw_tables if isinstance(t, type))
    raw_roles = getattr(item, "roles", ())
    if isinstance(raw_roles, Sequence):
        roles.extend(raw_roles)
    raw_grants = getattr(item, "grants", ())
    if isinstance(raw_grants, Sequence):
        grants.extend(raw_grants)
    raw_exts = getattr(item, "extensions", ())
    if isinstance(raw_exts, Sequence):
        exts.extend(raw_exts)


def _flatten_tables(
    items: Sequence[object],
) -> tuple[list[type], list[object], list[object], list[object]]:
    tables: list[type] = []
    roles: list[object] = []
    grants: list[object] = []
    exts: list[object] = []
    has_registry = False
    for item in items:
        if hasattr(item, "tables") and not isinstance(item, type):
            if has_registry or tables:
                raise TypeError(
                    "snapshot_from_tables accepts either a single pg.Registry / FrozenRegistry "
                    "or Table classes, not mixed arguments"
                )
            has_registry = True
            _extend_from_registry(item, tables, roles, grants, exts)
        elif isinstance(item, (list, tuple, set, frozenset)):
            raise TypeError(
                "snapshot_from_tables expects unpacked Table classes (*tables) or a pg.Registry, "
                f"not a bare {type(item).__name__}"
            )
        elif isinstance(item, type):
            if has_registry:
                raise TypeError(
                    "snapshot_from_tables accepts either a single pg.Registry / FrozenRegistry "
                    "or Table classes, not mixed arguments"
                )
            tables.append(item)
    return tables, roles, grants, exts


def _record_ext_spec(ext_specs: dict[str, tuple[str, str | None]], raw_ext: object) -> None:
    name_attr = getattr(raw_ext, "name", None)
    ename = str(name_attr) if name_attr is not None else str(raw_ext)
    esch = str(getattr(raw_ext, "schema", "public") or "public")
    ever = getattr(raw_ext, "version", None)
    sig = (esch, None if ever is None else str(ever))
    prev = ext_specs.get(ename)
    if prev is not None and prev != sig:
        raise SchemaLintError(
            f"Conflicting pg.Extension('{ename}') definitions: {prev!r} vs {sig!r}"
        )
    ext_specs[ename] = sig


def _collect_extensions(
    reg_exts: Sequence[object],
    explicit_exts: Sequence[object],
    managed: Sequence[type],
) -> tuple[str, ...]:
    ext_specs: dict[str, tuple[str, str | None]] = {}
    for raw_ext in (*reg_exts, *explicit_exts):
        _record_ext_spec(ext_specs, raw_ext)
    if managed:
        for spec in required_extension_specs(managed):
            _record_ext_spec(ext_specs, spec)
    return tuple(sorted(ext_specs))


def _resolve_schemas(
    snaps: Sequence[TableSnapshot],
    schema: str,
    schemas: Sequence[str] | None,
) -> tuple[tuple[str, ...], bool]:
    discovered = {s.schema or schema for s in snaps}
    if schemas is not None:
        all_schemas = tuple(dict.fromkeys(schemas))
        return all_schemas, len(set(all_schemas) | discovered) > 1
    multi = len(discovered) > 1
    return (tuple(sorted(discovered)) if multi else (schema,)), multi


def snapshot_from_tables(
    *tables: object,
    schema: str = "public",
    schemas: Sequence[str] | None = None,
    roles: Sequence[object] = (),
    grants: Sequence[object] = (),
    extensions: Sequence[object] = (),
) -> SchemaSnapshot:
    """Build a normalized `SchemaSnapshot` from `Table`/`TypeTable` or `Registry` objects."""
    raw_tables, reg_roles, reg_grants, reg_exts = _flatten_tables(tables)
    managed = [cls for cls in raw_tables if not _should_skip_table(cls)]
    snaps = [_table_cls_to_snapshot(cls, schema) for cls in managed]
    all_schemas, multi = _resolve_schemas(snaps, schema, schemas)

    table_map = {(f"{ts.schema or schema}.{ts.name}" if multi else ts.name): ts for ts in snaps}
    ext_names = _collect_extensions(reg_exts, extensions, managed)
    role_snaps, grant_snaps = extract_roles_and_grants(
        [*reg_roles, *roles], [*reg_grants, *grants], managed, schema
    )
    return SchemaSnapshot(
        schema=schema,
        schemas=all_schemas,
        tables=table_map,
        extensions=ext_names,
        roles=role_snaps,
        grants=grant_snaps,
    )
