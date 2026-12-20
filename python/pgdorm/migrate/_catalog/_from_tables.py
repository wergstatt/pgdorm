from collections import defaultdict
from collections.abc import Sequence

from pgdorm._pgdorm import auto_fk_indexes, clamp_pg_ident, quote_ident
from pgdorm.enums import IndexMethod, PartitionStrategy, Privilege
from pgdorm.migrate._catalog._models import normalize_pg_type, normalize_sql_expr
from pgdorm.migrate._catalog._models_objects import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    GrantSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
    RoleSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.migrate.enums import GrantTargetKind
from pgdorm.model import (
    AnyTable,
    Extension,
    FrozenRegistry,
    Grant,
    Registry,
    Role,
    SchemaLintError,
    StiVariantInfo,
    TableIrSpec,
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
    auto_nn_ident,
    auto_pk_ident,
    auto_temporal_ident,
    auto_uq_ident,
    required_extension_specs,
    validate_schema_set,
)

_SIMPLE_ON_DELETE: frozendict[str, str] = frozendict(
    {"cascade": "CASCADE", "restrict": "RESTRICT", "set_default": "SET DEFAULT"}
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
_ALL_SEQUENCE_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)
_DEFAULT_SEQUENCE_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.USAGE)


def _canonical_on_delete(action: str | None, cols: tuple[str, ...]) -> str | None:
    norm = (action or "").strip().lower().replace(" ", "_")
    if norm in ("", "no_action"):
        return None
    if simple := _SIMPLE_ON_DELETE.get(norm):
        return simple
    if norm == "set_null":
        return f"SET NULL ({', '.join(quote_ident(c) for c in cols)})" if cols else "SET NULL"
    return norm.upper()  # pragma: no cover - defensive fallback for non-standard action


def _build_columns_and_uniques(
    tbl: TableIrSpec, pk_cols: tuple[str, ...], raw_tbl: AnyTable
) -> tuple[tuple[ColumnSnapshot, ...], tuple[UniqueSnapshot, ...]]:
    col_descs = raw_tbl.__pg_columns__
    cols = tuple(
        ColumnSnapshot(
            name=c.name,
            pg_type=normalize_pg_type(c.pg_type),
            nullable=c.nullable,
            not_null_constraint=None if c.nullable else auto_nn_ident(tbl.name, c.name),
            not_null_validated=True,
            primary_key=c.primary_key,
            identity=c.identity,
            default_sql=normalize_sql_expr(c.default_sql),
            generated_expr=normalize_sql_expr(c.generated.expr_sql) if c.generated else None,
            generated_stored=bool(c.generated.stored) if c.generated else False,
            server_managed=bool(col_descs[c.name].server_managed) if c.name in col_descs else False,
            comment=col_descs[c.name].comment if c.name in col_descs else None,
            collation=c.collation,
        )
        for c in tbl.columns
    )
    uniques = [
        UniqueSnapshot(
            name=auto_uq_ident(tbl.name, (c.name,)),
            columns=(c.name,),
            nulls_not_distinct=c.nulls_not_distinct,
        )
        for c in tbl.columns
        if c.unique and pk_cols != (c.name,)
    ]
    uniques.extend(
        UniqueSnapshot(
            name=uq.name or auto_uq_ident(tbl.name, uq.columns),
            columns=uq.columns,
            nulls_not_distinct=uq.nulls_not_distinct,
        )
        for uq in tbl.unique_constraints
    )
    return cols, tuple(sorted(uniques, key=lambda u: u.name))


def _build_fks_and_indexes(
    tbl: TableIrSpec, schema: str
) -> tuple[tuple[FkSnapshot, ...], tuple[IndexSnapshot, ...]]:
    indexes = [
        IndexSnapshot(
            name=clamp_pg_ident(s.name),
            columns=s.columns,
            column_orders=s.column_orders,
            unique=s.unique,
            nulls_not_distinct=s.nulls_not_distinct,
            where_sql=normalize_sql_expr(s.where_sql),
            valid=True,
            using=str(s.using),
            opclasses=s.opclasses if any(s.opclasses) else (),
            include=s.include,
            exprs=tuple(normalize_sql_expr(e) if e is not None else None for e in s.exprs),
            storage_params=s.storage_params,
        )
        for s in tbl.indexes
    ]
    period_fk_cols = {fk.columns for fk in tbl.foreign_keys if fk.period}
    indexes.extend(
        IndexSnapshot(
            name=name,
            columns=tuple(cols),
            unique=False,
            where_sql=normalize_sql_expr(where_sql),
            valid=True,
            using=(
                IndexMethod.GIST
                if tuple(cols) in period_fk_cols
                and name == auto_ix_ident(tbl.name, cols, where_sql=where_sql, using="gist")
                else IndexMethod.BTREE
            ),
        )
        for name, cols, where_sql in auto_fk_indexes(tbl)
    )
    fks = [
        FkSnapshot(
            name=s.name or auto_fk_ident(tbl.name, s.columns, s.ref_table, s.ref_columns),
            columns=s.columns,
            ref_schema=s.ref_schema or schema,
            ref_table=s.ref_table,
            ref_columns=s.ref_columns,
            on_delete=_canonical_on_delete(s.on_delete, s.on_delete_columns),
            validated=s.enforced,
            deferrable=s.deferrable,
            initially_deferred=s.initially_deferred,
            enforced=s.enforced,
            period=s.period,
        )
        for s in tbl.foreign_keys
    ]
    return tuple(sorted(fks, key=lambda f: f.name)), tuple(sorted(indexes, key=lambda i: i.name))


def _canon_policy_roles(roles: Sequence[str]) -> tuple[str, ...]:
    norm = {"PUBLIC" if r.upper() == "PUBLIC" else r for r in roles if r}
    return ("PUBLIC",) if (not norm or "PUBLIC" in norm) else tuple(sorted(norm))


def _build_table_policies(tbl: AnyTable) -> tuple[PolicySnapshot, ...]:
    return tuple(
        sorted(
            (
                PolicySnapshot(
                    name=p.name,
                    permissive=p.permissive,
                    cmd=p.cmd,
                    roles=_canon_policy_roles(p.roles),
                    using_sql=normalize_sql_expr(p.using_sql),
                    with_check_sql=normalize_sql_expr(p.with_check_sql),
                )
                for p in tbl.__pg_resolved_policies__
            ),
            key=lambda p: p.name,
        )
    )


def _snapshot_one_table(tbl: AnyTable, schema: str) -> TableSnapshot:
    spec = tbl._to_ir_spec()
    pk_cols = spec.pk_order or tuple(c.name for c in spec.columns if c.primary_key)
    cols, uniques = _build_columns_and_uniques(spec, pk_cols, tbl)
    fks, indexes = _build_fks_and_indexes(spec, schema)
    temporals = tuple(
        sorted(
            (
                TemporalSnapshot(
                    name=tc.name
                    or auto_temporal_ident(
                        spec.name, tc.columns, tc.range_column, is_pk=tc.is_primary_key
                    ),
                    columns=tc.columns,
                    range_column=tc.range_column,
                    is_primary_key=tc.is_primary_key,
                )
                for tc in spec.temporal_constraints
            ),
            key=lambda t: t.name,
        )
    )
    excludes = tuple(
        sorted(
            (
                ExcludeSnapshot(
                    name=ex.name,
                    using=str(ex.using).lower(),
                    elements=ex.elements,
                    where_sql=normalize_sql_expr(ex.where_sql),
                )
                for ex in spec.excludes
            ),
            key=lambda e: e.name,
        )
    )
    checks = tuple(
        sorted(
            (
                CheckSnapshot(
                    name=chk.name or auto_ck_ident(spec.name, chk.expr_sql),
                    expr_sql=normalize_sql_expr(chk.expr_sql) or chk.expr_sql,
                    validated=chk.enforced,
                    enforced=chk.enforced,
                )
                for chk in spec.checks
            ),
            key=lambda c: c.name,
        )
    )
    part = (
        PartitionSnapshot(
            strategy=PartitionStrategy(spec.partition_by.strategy.lower()),
            columns=spec.partition_by.columns,
        )
        if spec.partition_by is not None
        else None
    )
    seeds = tuple(
        sorted((str(member.value), code) for member, code in tbl.__pg_type_seeds__)
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__
        else ()
    )
    return TableSnapshot(
        name=spec.name,
        schema=spec.schema,
        columns=cols,
        primary_key_columns=pk_cols,
        primary_key_name=auto_pk_ident(spec.name, pk_cols) if pk_cols else None,
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        excludes=excludes,
        indexes=indexes,
        preserved_constraints=spec.preserved_constraints,
        partition_by=part,
        type_seeds=seeds,
        unlogged=spec.unlogged,
        comment=getattr(tbl, "__pg_comment__", None),
        rls_enabled=tbl.__pg_rls_enabled__,
        rls_forced=tbl.__pg_rls_forced__,
        policies=_build_table_policies(tbl),
    )


def _expand_privs(privs: tuple[Privilege, ...], *, target_kind: GrantTargetKind) -> set[Privilege]:
    out: set[Privilege] = set()
    for p in privs:
        if p is Privilege.ALL:
            out.update(_ALL_TABLE_PRIVS if "table" in target_kind else _ALL_SEQUENCE_PRIVS)
        else:
            out.add(p)
    return out


def _expand_tables_grant(
    grant: Grant,
    *,
    role_name: str,
    tables_by_schema: dict[str, list[str]],
    schemas_with_identity: set[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    sch = grant.schema_name
    tprivs = _expand_privs(grant.privileges, target_kind=GrantTargetKind.TABLE)
    for tbl_name in tables_by_schema.get(sch, ()):
        merged[(role_name, GrantTargetKind.TABLE, sch, tbl_name)].update(tprivs)
    if grant.include_schema:
        merged[(role_name, GrantTargetKind.SCHEMA, sch, None)].add(Privilege.USAGE)
    if grant.include_sequences and sch in schemas_with_identity:
        merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(_DEFAULT_SEQUENCE_PRIVS)
    if grant.default_privileges:
        merged[(role_name, GrantTargetKind.DEFAULT_TABLES, sch, None)].update(tprivs)
        if grant.include_sequences:
            merged[(role_name, GrantTargetKind.DEFAULT_SEQUENCES, sch, None)].update(
                _DEFAULT_SEQUENCE_PRIVS
            )


def _expand_grant_into(
    grant: Grant,
    *,
    role_name: str,
    tables_by_schema: dict[str, list[str]],
    schemas_with_identity: set[str],
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]],
) -> None:
    sch = grant.schema_name
    if grant.kind == "schema":
        merged[(role_name, GrantTargetKind.SCHEMA, sch, None)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.SCHEMA)
        )
        if grant.include_sequences and sch in schemas_with_identity:
            merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(
                _DEFAULT_SEQUENCE_PRIVS
            )
    elif grant.kind == "table":
        merged[(role_name, GrantTargetKind.TABLE, sch, grant.table_name)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.TABLE)
        )
    elif grant.kind == "tables":
        _expand_tables_grant(
            grant,
            role_name=role_name,
            tables_by_schema=tables_by_schema,
            schemas_with_identity=schemas_with_identity,
            merged=merged,
        )
    elif grant.kind == "sequences":  # pragma: no branch - closed GrantKind union
        merged[(role_name, GrantTargetKind.SEQUENCES, sch, None)].update(
            _expand_privs(grant.privileges, target_kind=GrantTargetKind.SEQUENCES)
        )


def _expand_roles_and_grants(
    roles: Sequence[Role],
    table_snaps: dict[str, TableSnapshot],
    *,
    default_schema: str,
) -> tuple[tuple[RoleSnapshot, ...], tuple[GrantSnapshot, ...]]:
    if not roles:
        return (), ()
    tables_by_schema: dict[str, list[str]] = defaultdict(list)
    schemas_with_identity: set[str] = set()
    for tbl in table_snaps.values():
        eff_sch = tbl.schema or default_schema
        tables_by_schema[eff_sch].append(tbl.name)
        if any(c.identity for c in tbl.columns):
            schemas_with_identity.add(eff_sch)
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = defaultdict(set)
    role_snaps = tuple(RoleSnapshot(name=r.name) for r in sorted(roles, key=lambda r: r.name))
    for role in roles:
        for grant in role.grants:
            _expand_grant_into(
                grant,
                role_name=role.name,
                tables_by_schema=tables_by_schema,
                schemas_with_identity=schemas_with_identity,
                merged=merged,
            )
    grant_snaps = tuple(
        GrantSnapshot(
            role=r,
            target_kind=kind,
            schema=sch,
            table=tbl_name,
            privileges=tuple(sorted(privs)),
        )
        for (r, kind, sch, tbl_name), privs in sorted(
            merged.items(), key=lambda item: (item[0][0], item[0][1], item[0][2], item[0][3] or "")
        )
        if privs  # pragma: no branch
    )
    return role_snaps, grant_snaps


def _merge_roles(base: Sequence[Role], extra: Sequence[Role]) -> tuple[Role, ...]:
    by_name: dict[str, Role] = {}
    out: list[Role] = []
    for role in (*base, *extra):
        prev = by_name.get(role.name)
        if prev is None:
            by_name[role.name] = role
            out.append(role)
        elif prev != role:
            raise SchemaLintError(
                f"Conflicting pg.Role definitions for {role.name!r} in snapshot_from_tables()."
            )
    return tuple(out)


def merge_extension_specs(*sources: Sequence[Extension | str]) -> tuple[Extension, ...]:
    """Merge declared and auto-detected extensions into sorted unique `Extension` specs."""
    by_name: dict[str, Extension] = {}
    for source in sources:
        for raw in source:
            ext = raw if isinstance(raw, Extension) else Extension(raw)
            prev = by_name.get(ext.name)
            if prev is None:
                by_name[ext.name] = ext
            elif prev != ext:
                raise SchemaLintError(
                    f"Conflicting pg.Extension definitions for {ext.name!r} in migration schema."
                )
    return tuple(by_name[name] for name in sorted(by_name))


def _unpack_snapshot_inputs(
    tables: tuple[AnyTable | Registry | FrozenRegistry, ...],
) -> tuple[tuple[AnyTable, ...], tuple[Role, ...], tuple[Extension, ...]]:
    for item in tables:
        if isinstance(item, (tuple, list, set, frozenset)):
            raise TypeError(
                f"snapshot_from_tables() does not accept a bare {type(item).__name__}; "
                "pass `snapshot_from_tables(*TABLES, schema=...)` or a `pg.Registry`."
            )
    if len(tables) == 1 and isinstance(tables[0], (Registry, FrozenRegistry)):
        return tables[0].tables, tables[0].roles, tables[0].extensions
    if any(isinstance(item, (Registry, FrozenRegistry)) for item in tables):
        raise TypeError(
            "snapshot_from_tables() accepts either a single pg.Registry/FrozenRegistry "
            "or individual tables, not both."
        )
    return tuple(t for t in tables if not isinstance(t, (Registry, FrozenRegistry))), (), ()


def snapshot_from_tables(
    *tables: AnyTable | Registry | FrozenRegistry,
    schema: str,
    roles: Sequence[Role] = (),
    extensions: Sequence[Extension | str] = (),
) -> SchemaSnapshot:
    """Convert `pg.Table` classes or a `pg.Registry` into a canonical `SchemaSnapshot`."""
    phys_tables, reg_roles, reg_extensions = _unpack_snapshot_inputs(tables)
    all_roles = _merge_roles(reg_roles, roles)
    validate_schema_set(phys_tables, roles=all_roles)
    active = [
        tbl
        for tbl in phys_tables
        if not tbl.__pg_abstract__
        and not tbl.__pg_read_only__
        and tbl.__pg_temp_mode__ is None
        and not isinstance(tbl.__pg_inheritance__, StiVariantInfo)
    ]
    app_schemas = tuple(sorted({tbl.__pg_schema__ or schema for tbl in active}))
    multi = len(app_schemas) > 1
    emit_schemas = (
        app_schemas if multi or (bool(app_schemas) and app_schemas[0] != "public") else ()
    )
    table_snaps = {
        (f"{eff_schema}.{snap.name}" if multi else snap.name): snap
        for tbl in active
        for eff_schema in (tbl.__pg_schema__ or schema,)
        for snap in (_snapshot_one_table(tbl, eff_schema),)
    }
    role_snaps, grant_snaps = _expand_roles_and_grants(
        all_roles, table_snaps, default_schema=schema
    )
    all_exts = merge_extension_specs(
        required_extension_specs(phys_tables), reg_extensions, extensions
    )
    return SchemaSnapshot(
        schema=schema,
        schemas=emit_schemas,
        tables=table_snaps,
        extensions=tuple(ext.name for ext in all_exts),
        roles=role_snaps,
        grants=grant_snaps,
    )
