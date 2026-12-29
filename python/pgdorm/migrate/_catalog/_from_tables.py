"""Build a normalized `SchemaSnapshot` from `pgdorm.Table` / `TypeTable` / `Registry` models."""

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.enums import GeneratedMode
from pgdorm.migrate._catalog._norm_types import PG_KEYWORDS, normalize_on_delete, sort_type_seeds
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
    GrantSnapshot,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._catalog._types import NamedProto
from pgdorm.migrate.enums import (
    GrantTargetKind,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from pgdorm.model import (
    ColBase,
    Extension,
    FrozenRegistry,
    Grant,
    Registry,
    RegistryItem,
    ResolvedForeignKey,
    ResolvedPolicy,
    Role,
    SchemaLintError,
    Table,
    TableInfo,
    TableIrSpec,
    auto_pk_ident,
    auto_uq_ident,
    required_extension_specs,
)

_ALL_TABLE_PRIVS: tuple[Privilege, ...] = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)

_ALL_SEQ_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)

_ALL_SCHEMA_PRIVS: tuple[Privilege, ...] = (Privilege.CREATE, Privilege.USAGE)


@runtime_checkable
class _RoleGrantProto(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def schema_name(self) -> str: ...
    @property
    def privileges(self) -> Sequence[Privilege]: ...


def _obj_name(val: object) -> str:
    return val.name if isinstance(val, NamedProto) else str(val)


def _grant_to_snapshot(g: object, default_schema: str) -> GrantSnapshot | None:
    if not isinstance(g, GrantSnapshot):
        return None
    return GrantSnapshot(
        role=g.role,
        target_kind=g.target_kind,
        schema=g.schema or default_schema,
        table=g.table,
        privileges=g.privileges,
    )


def _expand_privs(kind: str, raw: Sequence[object]) -> tuple[Privilege, ...]:
    out: set[Privilege] = set()
    for p in raw:
        pv = p if isinstance(p, Privilege) else Privilege(str(p).upper())
        if pv is Privilege.ALL:
            if kind in ("table", "tables"):
                out.update(_ALL_TABLE_PRIVS)
            elif kind == "sequences":
                out.update(_ALL_SEQ_PRIVS)
            else:
                out.update(_ALL_SCHEMA_PRIVS)
        else:
            out.add(pv)
    return tuple(sorted(out, key=lambda x: x.value))


def _schema_has_identity(tables: Sequence[type], sch: str, default_schema: str) -> bool:
    for cls in tables:
        meta = TableInfo.try_of(cls)
        if meta is None or (meta.schema or default_schema) != sch:
            continue
        if any(col.identity for col in meta.columns.values()):
            return True
    return False


def _seq_privs_for_grant(raw_privs: Sequence[object]) -> tuple[Privilege, ...]:
    for p in raw_privs:
        pv = p if isinstance(p, Privilege) else Privilege(str(p).upper())
        if pv is Privilege.ALL:
            return _ALL_SEQ_PRIVS
    return (Privilege.SELECT, Privilege.USAGE)


def _expand_schema_grant(
    rname: str,
    g: Grant,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out = [
        GrantSnapshot(role=rname, target_kind=GrantTargetKind.SCHEMA, schema=sch, privileges=privs)
    ]
    if g.include_sequences and has_ident:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    return out


def _expand_single_table_grant(
    rname: str,
    g: Grant,
    *,
    sch: str,
    tname: str,
    privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if g.include_schema:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SCHEMA,
                schema=sch,
                privileges=(Privilege.USAGE,),
            )
        )
    out.append(
        GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.TABLE,
            schema=sch,
            table=tname,
            columns=g.columns,
            privileges=privs,
        )
    )
    return out


def _expand_default_priv_grants(
    rname: str,
    g: Grant,
    *,
    sch: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
) -> list[GrantSnapshot]:
    if not g.default_privileges:
        return []
    out = [
        GrantSnapshot(
            role=rname,
            target_kind=GrantTargetKind.DEFAULT_TABLES,
            schema=sch,
            privileges=privs,
        )
    ]
    if g.include_sequences:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.DEFAULT_SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    return out


def _expand_tables_grant(
    rname: str,
    g: Grant,
    tables: Sequence[type],
    *,
    sch: str,
    default_schema: str,
    privs: tuple[Privilege, ...],
    seq_privs: tuple[Privilege, ...],
    has_ident: bool,
) -> list[GrantSnapshot]:
    out: list[GrantSnapshot] = []
    if g.include_schema:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SCHEMA,
                schema=sch,
                privileges=(Privilege.USAGE,),
            )
        )
    for cls in tables:
        meta = TableInfo.of(cls)
        c_sch = meta.schema or default_schema
        if c_sch == sch and meta.table:
            out.append(
                GrantSnapshot(
                    role=rname,
                    target_kind=GrantTargetKind.TABLE,
                    schema=sch,
                    table=meta.table,
                    privileges=privs,
                )
            )
    if g.include_sequences and has_ident:
        out.append(
            GrantSnapshot(
                role=rname,
                target_kind=GrantTargetKind.SEQUENCES,
                schema=sch,
                privileges=seq_privs,
            )
        )
    out.extend(_expand_default_priv_grants(rname, g, sch=sch, privs=privs, seq_privs=seq_privs))
    return out


def _expand_role_grant(
    rname: str,
    g: Grant | _RoleGrantProto,
    tables: Sequence[type],
    default_schema: str,
) -> list[GrantSnapshot]:
    if not isinstance(g, Grant):
        return []  # pragma: no cover  # defensive: Registry.role_grants holds Grant instances
    kind = g.kind.lower()
    raw_privs = g.privileges
    privs = _expand_privs(kind, raw_privs)
    sch = g.schema_name or default_schema
    seq_privs = _seq_privs_for_grant(raw_privs)
    has_ident = _schema_has_identity(tables, sch, default_schema)
    if kind == "schema":
        return _expand_schema_grant(
            rname, g, sch=sch, privs=privs, seq_privs=seq_privs, has_ident=has_ident
        )
    if kind == "sequences":
        return [
            GrantSnapshot(
                role=rname, target_kind=GrantTargetKind.SEQUENCES, schema=sch, privileges=privs
            )
        ]
    if kind == "table" and g.table_name:
        return _expand_single_table_grant(rname, g, sch=sch, tname=g.table_name, privs=privs)
    return _expand_tables_grant(
        rname,
        g,
        tables,
        sch=sch,
        default_schema=default_schema,
        privs=privs,
        seq_privs=seq_privs,
        has_ident=has_ident,
    )


def _record_role_def(
    r: object,
    role_grants: Sequence[Grant],
    *,
    role_members: dict[str, set[str]],
    seen_role_defs: dict[str, tuple[object, tuple[Grant, ...]]],
    grants: list[GrantSnapshot],
    tables: Sequence[type],
    default_schema: str,
) -> None:
    rname = _obj_name(r)
    norm_grants = tuple(dict.fromkeys(role_grants))
    prev = seen_role_defs.get(rname)
    if prev is not None:
        prev_def, prev_grants = prev
        if prev_def != r:
            raise SchemaLintError(f"Conflicting pg.Role definitions for '{rname}'")
        if norm_grants and prev_grants and frozenset(prev_grants) != frozenset(norm_grants):
            raise SchemaLintError(f"Conflicting grants for pg.Role '{rname}'")
        if not norm_grants:
            norm_grants = prev_grants
    seen_role_defs[rname] = (r, norm_grants)
    role_members.setdefault(rname, set())
    if isinstance(r, RoleSnapshot):
        for m in r.members:
            role_members[rname].add(m)
    elif isinstance(r, Role):
        for rg in norm_grants:
            grants.extend(_expand_role_grant(rname, rg, tables, default_schema))


def _collect_table_rbac(
    tables: Sequence[type],
    role_members: dict[str, set[str]],
) -> None:
    for cls in tables:
        meta = TableInfo.of(cls)
        for p in meta.resolved_policies:
            for rn in p.roles:
                if rn != "PUBLIC":
                    role_members.setdefault(rn, set())


def _iter_role_entries(
    raw_roles: Mapping[Role, Sequence[Grant]] | Sequence[object],
) -> list[tuple[object, tuple[Grant, ...]]]:
    if isinstance(raw_roles, Mapping):
        return [(role, tuple(rgrants)) for role, rgrants in raw_roles.items()]
    out: list[tuple[object, tuple[Grant, ...]]] = []
    for item in raw_roles:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], Role):
            out.append((item[0], tuple(item[1])))
        else:
            out.append((item, ()))
    return out


def extract_roles_and_grants(
    raw_roles: Mapping[Role, Sequence[Grant]] | Sequence[object],
    raw_grants: Sequence[object],
    tables: Sequence[type],
    default_schema: str,
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    """Extract normalized role and grant snapshots from declarative model metadata."""
    role_members: dict[str, set[str]] = {}
    seen_role_defs: dict[str, tuple[object, tuple[Grant, ...]]] = {}
    grants: list[GrantSnapshot] = []
    for r, rgrants in _iter_role_entries(raw_roles):
        _record_role_def(
            r,
            rgrants,
            role_members=role_members,
            seen_role_defs=seen_role_defs,
            grants=grants,
            tables=tables,
            default_schema=default_schema,
        )

    _collect_table_rbac(tables, role_members)

    for g in raw_grants:
        snap = _grant_to_snapshot(g, default_schema)
        if snap is not None:
            if snap.role != "PUBLIC":
                role_members.setdefault(snap.role, set())
            grants.append(snap)

    roles_out = tuple(
        RoleSnapshot(name=n, members=tuple(sorted(m))) for n, m in sorted(role_members.items())
    )
    return roles_out, tuple(grants)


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
    meta = TableInfo.try_of(cls)
    if meta is None:
        return False
    return bool(meta.abstract or meta.temp_mode is not None or meta.read_only)


def _format_fk_on_delete(fk: ResolvedForeignKey) -> str | None:
    on_del = normalize_on_delete(fk.on_delete)
    if on_del == "SET NULL" and fk.on_delete_columns:
        return f"SET NULL ({', '.join(fk.on_delete_columns)})"
    return on_del


def _extract_type_seeds(cls: type) -> tuple[tuple[str, str], ...]:
    meta = TableInfo.try_of(cls)
    if meta is None or not meta.is_type_table or not meta.codes:
        return ()
    return sort_type_seeds((str(k), str(v)) for k, v in meta.codes.items())


def _coerce_orders(raw_orders: Sequence[object]) -> tuple[IndexOrder, ...]:
    out = [
        o
        if isinstance(o, IndexOrder)
        else _ORDER_STR_MAP.get(str(o).strip().upper(), IndexOrder.ASC)
        for o in raw_orders
    ]
    return tuple(out) if any(x is not IndexOrder.ASC for x in out) else ()


def _build_columns(ir: TableIrSpec, col_defs: Mapping[str, ColBase]) -> tuple[ColumnSnapshot, ...]:
    cols: list[ColumnSnapshot] = []
    for c in ir.columns:
        c_obj = col_defs.get(c.name)
        gen_expr = c.generated_expr_sql
        gen_stored = c.generated_expr_sql is not None and c.generated_mode is GeneratedMode.STORED
        nn_name = None if c.nullable else c.not_null_name
        cols.append(
            ColumnSnapshot(
                name=c.name,
                pg_type=c.pg_type.removeprefix("custom:"),
                nullable=c.nullable,
                primary_key=c.primary_key,
                identity=c.identity,
                default_sql=c.default_sql,
                generated_expr=gen_expr,
                generated_stored=gen_stored,
                not_null_constraint=nn_name,
                server_managed=c_obj.server_managed if c_obj is not None else False,
                collation=c.collation,
                comment=c.comment,
            )
        )
    return tuple(cols)


def _build_uniques(ir: TableIrSpec) -> tuple[UniqueSnapshot, ...]:
    uq_list: list[UniqueSnapshot] = [
        UniqueSnapshot(name=u.name, columns=u.columns, nulls_not_distinct=u.nulls_not_distinct)
        for u in ir.unique_constraints
    ]
    covered = {u.columns for u in uq_list}
    for c in ir.columns:
        if c.unique and (c.name,) not in covered:
            nnd = c.nulls_not_distinct
            uq_name = c.unique_name or auto_uq_ident(ir.name, (c.name,), nulls_not_distinct=nnd)
            uq_list.append(
                UniqueSnapshot(
                    name=uq_name,
                    columns=(c.name,),
                    nulls_not_distinct=nnd,
                )
            )
            covered.add((c.name,))
    return tuple(uq_list)


def _build_partition(ir: TableIrSpec) -> PartitionSnapshot | None:
    part_spec = ir.partition_by
    if part_spec is None:
        return None
    strat = PartitionStrategy(part_spec.strategy.value)
    return PartitionSnapshot(strategy=strat, columns=part_spec.columns)


def _policy_from_ir(p: ResolvedPolicy) -> PolicySnapshot:
    cmd = PolicyCmd(p.cmd.value)
    return PolicySnapshot(
        name=p.name,
        permissive=p.permissive,
        cmd=cmd,
        roles=p.roles or ("PUBLIC",),
        using_sql=p.using_sql,
        with_check_sql=p.with_check_sql,
    )


def _build_policies(ir: TableIrSpec) -> tuple[PolicySnapshot, ...]:
    return tuple(sorted((_policy_from_ir(p) for p in ir.policies), key=lambda p: p.name))


def _table_cls_to_snapshot(cls: type, default_schema: str) -> TableSnapshot:
    if issubclass(cls, Table) or isinstance(cls, _HasIrSpec):
        ir = cls._to_ir_spec()
    else:
        raise TypeError(f"Expected a Table class with _to_ir_spec(), got {cls!r}")
    meta = TableInfo.try_of(cls)
    sch = ir.schema or (meta.schema if meta is not None and meta.schema else default_schema)
    col_defs: Mapping[str, ColBase] = meta.columns if meta is not None else {}
    fks = tuple(
        FkSnapshot(
            name=fk.name or f"fk__{ir.name}__{'_'.join(fk.columns)}",
            columns=fk.columns,
            ref_schema=fk.ref_schema or default_schema,
            ref_table=fk.ref_table,
            ref_columns=fk.ref_columns,
            on_delete=_format_fk_on_delete(fk),
            validated=fk.enforced,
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
            validated=ck.enforced,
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
    pk_name = ir.pk_name or (auto_pk_ident(ir.name, ir.pk_order) if ir.pk_order else None)
    return TableSnapshot(
        name=ir.name,
        schema=sch,
        columns=_build_columns(ir, col_defs),
        primary_key_columns=tuple(ir.pk_order),
        primary_key_name=pk_name,
        foreign_keys=fks,
        unique_constraints=_build_uniques(ir),
        checks=chks,
        temporal_constraints=temps,
        excludes=exs,
        indexes=idxs,
        partition_by=_build_partition(ir),
        unlogged=ir.unlogged,
        append_only=ir.append_only,
        storage_params=ir.storage_params,
        type_seeds=_extract_type_seeds(cls),
        comment=ir.comment,
        rls_enabled=ir.rls_enabled,
        rls_forced=ir.rls_forced,
        policies=_build_policies(ir),
        preserved_constraints=tuple(ir.preserved_constraints),
    )


def _extend_from_registry(
    item: Registry | FrozenRegistry,
    tables: list[type],
    roles: list[object],
    exts: list[object],
) -> None:
    tables.extend(t for t in item.tables if isinstance(t, type))
    roles.extend(item.role_grants.items())
    exts.extend(item.extensions)


def _flatten_tables(
    items: Sequence[object],
) -> tuple[list[type], list[object], list[object], list[object]]:
    tables: list[type] = []
    roles: list[object] = []
    grants: list[object] = []
    exts: list[object] = []
    has_registry = False
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            if has_registry or tables:
                raise TypeError(
                    "snapshot_from_tables accepts either a single pg.Registry / FrozenRegistry "
                    "or Table classes, not mixed arguments"
                )
            has_registry = True
            _extend_from_registry(item, tables, roles, exts)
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
    if isinstance(raw_ext, str):
        raw_ext = Extension(raw_ext.strip())
    assert isinstance(raw_ext, Extension)
    ename = raw_ext.name
    esch = raw_ext.schema or "public"
    ever = raw_ext.version
    sig = (esch, ever)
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
    *tables: RegistryItem | Iterable[RegistryItem],
    schema: str = "public",
    schemas: Sequence[str] | None = None,
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role | RoleSnapshot | str] = (),
    grants: Sequence[Grant | GrantSnapshot] = (),
    extensions: Sequence[Extension | str] = (),
) -> SchemaSnapshot:
    """Build a normalized `SchemaSnapshot` from `Table`/`TypeTable` or `Registry` objects."""
    raw_tables, reg_roles, reg_grants, reg_exts = _flatten_tables(tables)
    managed = [cls for cls in raw_tables if not _should_skip_table(cls)]
    snaps = [_table_cls_to_snapshot(cls, schema) for cls in managed]
    all_schemas, multi = _resolve_schemas(snaps, schema, schemas)

    table_map = {(f"{ts.schema or schema}.{ts.name}" if multi else ts.name): ts for ts in snaps}
    ext_names = _collect_extensions(reg_exts, extensions, managed)
    extra_roles: list[object] = list(roles.items()) if isinstance(roles, Mapping) else list(roles)
    role_snaps, grant_snaps = extract_roles_and_grants(
        [*reg_roles, *extra_roles], [*reg_grants, *grants], managed, schema
    )
    return SchemaSnapshot(
        schema=schema,
        schemas=all_schemas,
        tables=table_map,
        extensions=ext_names,
        roles=role_snaps,
        grants=grant_snaps,
    )
