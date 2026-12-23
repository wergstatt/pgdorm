"""Foreign key, UNIQUE, and RLS policy resolution helpers."""

from collections.abc import Callable, Sequence

from pgdorm.enums import OnDelete
from pgdorm.model._expr import (
    RANGE_PG_TYPE_NAMES,
    ForeignKeySpec,
    LogicalForeignKeySpec,
    SchemaLintError,
    TableRef,
    auto_fk_ident,
    auto_uq_ident,
)
from pgdorm.model._fields import (
    ColBase,
    ColRefArg,
    ForeignKey,
    Policy,
    ResolvedForeignKey,
    ResolvedPolicy,
    ResolvedUnique,
    SetNull,
    TemporalForeignKey,
    Unique,
)
from pgdorm.model._rules._policy_delegate import resolve_policy_delegate
from pgdorm.model._rules._rules_columns import (
    SchemaTableCls,
    enforces_fk_names,
    invoke_table_hook,
    pg_ident_key,
    register_constraint_name,
    reject_virtual_generated_cols,
    validate_closed_world_fk,
    validate_fk_column_name,
    validate_fk_pg_type,
    validate_table_fk_type_table,
    validate_unique_nulls,
)


def _fk_from_spec(table_name: str, col_name: str, fk: ForeignKeySpec) -> ResolvedForeignKey:
    return ResolvedForeignKey(
        name=auto_fk_ident(table_name, (col_name,), fk.ref_table, (fk.ref_column,)),
        columns=(col_name,),
        ref_schema=fk.ref_schema,
        ref_table=fk.ref_table,
        ref_columns=(fk.ref_column,),
        on_delete=fk.on_delete,
        auto_index=fk.auto_index,
        deferrable=fk.defer.is_deferrable,
        initially_deferred=fk.defer.is_initially_deferred,
        enforced=fk.enforced,
    )


def _logical_fk_from_spec(col_name: str, lfk: LogicalForeignKeySpec) -> ResolvedForeignKey:
    return ResolvedForeignKey(
        name=None,
        columns=(col_name,),
        ref_schema=lfk.ref_schema,
        ref_table=lfk.ref_table,
        ref_columns=(lfk.ref_column,),
        on_delete=OnDelete.NO_ACTION,
        auto_index=lfk.auto_index,
    )


def resolve_self_fks(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    order: list[str],
    pk_order: tuple[str, ...],
    seen_constraint_names: set[bytes],
) -> list[ResolvedForeignKey]:
    out: list[ResolvedForeignKey] = []
    cls_name = cls.__name__
    table_name = cls.__pg_table__
    schema_name = cls.__pg_schema__
    for col_name in order:
        c = columns[col_name]
        if (sfk := c.self_fk) is None:
            continue
        if sfk.ref_column is not None:
            if sfk.ref_column not in columns:
                raise SchemaLintError(
                    f"pg.self_fk() on {cls_name}.{c.name} references unknown column "
                    f"{sfk.ref_column!r}"
                )
            ref_col = sfk.ref_column
        else:
            if len(pk_order) != 1:
                raise SchemaLintError(
                    f"pg.self_fk() on {cls_name}.{c.name} requires a single-column primary key "
                    "(or pass target_col=...)."
                )
            ref_col = pk_order[0]
        if enforces_fk_names(cls):
            validate_fk_column_name(cls_name, c.name, table_name, ref_col)
        validate_fk_pg_type(
            cls_name, c.name, c.pg_type, table_name, ref_col, columns[ref_col].pg_type
        )
        c.fk = ForeignKeySpec(
            ref_table=table_name,
            ref_column=ref_col,
            ref_schema=schema_name,
            on_delete=sfk.on_delete,
            auto_index=sfk.auto_index,
            defer=sfk.defer,
            enforced=sfk.enforced,
        )
        rfk = _fk_from_spec(table_name, c.name, c.fk)
        assert rfk.name is not None
        register_constraint_name(cls_name, table_name, rfk.name, seen_constraint_names)
        out.append(rfk)
    return out


def _validate_period_fk_ranges(
    cls_name: str,
    local_cols: tuple[str, ...],
    columns: dict[str, ColBase],
    fk_ref_cols: tuple[ColRefArg, ...],
) -> None:
    local_range = columns[local_cols[-1]].pg_type
    if local_range not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalForeignKey on {cls_name!r} requires a PostgreSQL range type on its "
            f"trailing local column {local_cols[-1]!r}, got {local_range!r}."
        )
    ref_range = fk_ref_cols[-1].pg_type
    if ref_range not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalForeignKey on {cls_name!r} requires a PostgreSQL range type on its "
            f"trailing referenced column {fk_ref_cols[-1].name!r}, got {ref_range!r}."
        )


def _resolve_foreign_key_constraint(
    cls: SchemaTableCls,
    constraint: ForeignKey | TemporalForeignKey,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedForeignKey:
    local_cols = tuple(resolve_ref(r) for r in constraint.local_refs)
    fk_ref_cols = constraint.ref_cols
    if not fk_ref_cols or len(local_cols) != len(fk_ref_cols):
        raise ValueError("ForeignKey requires matching non-empty local and referenced columns")
    for rc in fk_ref_cols:
        if not isinstance(rc, ColBase):
            raise TypeError(
                f"ForeignKey referenced columns must be Col descriptors, got {type(rc).__name__}"
            )
    ref_owner: TableRef = fk_ref_cols[0].owner
    if any(c.owner is not ref_owner for c in fk_ref_cols[1:]):
        raise SchemaLintError(
            f"Composite ForeignKey on {cls.__name__!r} must reference columns from a single table."
        )
    is_period = isinstance(constraint, TemporalForeignKey)
    if is_period:
        _validate_period_fk_ranges(cls.__name__, local_cols, columns, fk_ref_cols)
    ref_cols = tuple(c.name for c in fk_ref_cols)
    reject_virtual_generated_cols(
        cls.__name__, f"ForeignKey({', '.join(local_cols)})", local_cols, columns
    )
    reject_virtual_generated_cols(
        cls.__name__,
        f"ForeignKey({', '.join(local_cols)}) -> {ref_owner.__name__}",
        ref_cols,
        getattr(ref_owner, "__pg_columns__", {}),
    )
    validate_closed_world_fk(
        cls,
        f"ForeignKey({', '.join(local_cols)})",
        ref_owner.__pg_table__,
        ref_read_only=bool(getattr(ref_owner, "__pg_read_only__", False)),
    )
    validate_table_fk_type_table(cls, local_cols, constraint.local_refs[0], ref_owner, ref_cols)
    for local_ref, ref_col_desc in zip(constraint.local_refs, fk_ref_cols, strict=True):
        validate_fk_pg_type(
            cls.__name__,
            local_ref.name,
            local_ref.pg_type,
            ref_owner.__pg_table__,
            ref_col_desc.name,
            ref_col_desc.pg_type,
        )
    match constraint.on_delete:
        case SetNull(col_refs=sn_refs):
            on_del: OnDelete | None = OnDelete.SET_NULL
            on_del_cols: tuple[str, ...] = tuple(resolve_ref(r) for r in sn_refs)
        case _:
            on_del = constraint.on_delete
            on_del_cols = ()
    return ResolvedForeignKey(
        name=auto_fk_ident(cls.__pg_table__, local_cols, ref_owner.__pg_table__, ref_cols),
        columns=local_cols,
        ref_schema=ref_owner.__pg_schema__,
        ref_table=ref_owner.__pg_table__,
        ref_columns=ref_cols,
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        auto_index=constraint.auto_index,
        deferrable=constraint.defer.is_deferrable,
        initially_deferred=constraint.defer.is_initially_deferred,
        enforced=constraint.enforced,
        period=is_period,
    )


def _resolve_unique_constraint(
    cls: SchemaTableCls,
    constraint: Unique,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedUnique:
    ucols = tuple(resolve_ref(r) for r in constraint.col_refs)
    reject_virtual_generated_cols(cls.__name__, f"Unique({', '.join(ucols)})", ucols, columns)
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Unique({', '.join(ucols)})",
        unique=True,
        nullable=any(columns[c].nullable for c in ucols),
        nulls=constraint.nulls,
        param_label="nulls",
    )
    return ResolvedUnique(
        name=auto_uq_ident(cls.__pg_table__, ucols), columns=ucols, nulls_not_distinct=nnd
    )


def _resolve_policy_constraint(
    cls: SchemaTableCls,
    constraint: Policy,
    seen_policy_names: set[bytes],
) -> ResolvedPolicy:
    key = pg_ident_key(constraint.name)
    if key in seen_policy_names:
        raise SchemaLintError(
            f"Duplicate policy name {constraint.name!r} on table "
            f"{cls.__name__!r} ({cls.__pg_table__!r})."
        )
    seen_policy_names.add(key)
    using_sql, using_expr = constraint.using_sql, constraint.using_expr
    with_check_sql, with_check_expr = constraint.with_check_sql, constraint.with_check_expr
    sub_checks = list(constraint.subquery_checks)
    if constraint.using_delegate is not None:
        using_sql, using_expr, u_subs = resolve_policy_delegate(
            cls, constraint.using_delegate, child_roles=constraint.roles
        )
        sub_checks.extend(u_subs)
    if constraint.with_check_delegate is not None:
        with_check_sql, with_check_expr, c_subs = resolve_policy_delegate(
            cls, constraint.with_check_delegate, child_roles=constraint.roles
        )
        sub_checks.extend(c_subs)
    return ResolvedPolicy(
        name=constraint.name,
        cmd=constraint.cmd,
        permissive=constraint.permissive,
        roles=constraint.roles,
        using_sql=using_sql,
        with_check_sql=with_check_sql,
        using_expr=using_expr,
        with_check_expr=with_check_expr,
        subquery_checks=tuple(sub_checks),
    )


def _collect_abstract_policies(
    cls: SchemaTableCls,
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    rls: bool | None,
) -> list[Sequence[Policy]]:
    sources: list[Sequence[Policy]] = []
    for base in reversed(mro[1:]):
        if (
            not issubclass(base, table_base)
            or base is table_base
            or not getattr(base, "__pg_abstract__", False)
        ):
            continue
        raw = base.__dict__.get("__policies__")
        if raw is None:
            continue
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{cls.__name__}: `__policies__` must be declared as a `@classmethod`."
            )
        if rls is not False:
            sources.append(raw.__func__(cls))
    return sources


def resolve_policies(
    cls: SchemaTableCls,
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    rls: bool | None,
) -> None:
    """Resolve declarative `pg.Policy` entries exclusively from `@classmethod def __policies__`."""
    seen_policy_names: set[bytes] = set()
    resolved: list[ResolvedPolicy] = []
    sources = _collect_abstract_policies(cls, mro, table_base, rls=rls)
    sources.append(invoke_table_hook(cls, "__policies__", cls.__policies__))
    for batch in sources:
        for item in batch:
            if not isinstance(item, Policy):
                raise TypeError(
                    f"{cls.__name__}.__policies__() items must be pg.Policy(...), "
                    f"got {type(item).__name__}"
                )
            resolved.append(_resolve_policy_constraint(cls, item, seen_policy_names))
    cls.__pg_resolved_policies__ = tuple(resolved)
