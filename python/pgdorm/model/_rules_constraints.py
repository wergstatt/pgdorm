import hashlib
from collections.abc import Callable, Sequence
from enum import Enum
from typing import Protocol

from pgdorm._pgdorm import auto_fk_indexes, is_pg_keyword, is_valid_pgdorm_ident
from pgdorm.enums import IndexOrder, OnCommit, OnDelete, UniqueNulls, _require_enum
from pgdorm.model._auto_ident import (
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
    auto_temporal_ident,
    auto_uq_ident,
)
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    ColRefArg,
    ForeignKey,
    Generated,
    Index,
    IndexColArg,
    InheritanceInfo,
    LegacyIndexExpr,
    PartitionBy,
    PrimaryKey,
    SetNull,
    TableConstraint,
    TemporalPrimaryKey,
    TemporalUnique,
    Unique,
    _IndexOrder,
    canonical_index_order,
)
from pgdorm.model._defaults import ForeignKeySpec, GeneratedSpec
from pgdorm.model._expr import ExprBase
from pgdorm.model._expr_ops import OrderSpec
from pgdorm.model._ir_specs import (
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from pgdorm.model._types import SchemaLintError, TableRef


class _HookOwner(Protocol):
    __name__: str


class FkNamingOwner(Protocol):
    __name__: str
    __pg_read_only__: bool
    __pg_temp_mode__: OnCommit | None


def enforces_fk_names(cls: FkNamingOwner) -> bool:
    """Read-only and temp tables mirror external or staging shapes whose names pgdorm can't own."""
    return not cls.__pg_read_only__ and cls.__pg_temp_mode__ is None


def validate_identifier(kind: str, owner: str, name: str) -> None:
    """Enforce lowercase snake_case and forbid PostgreSQL 18 R/T/C keywords."""
    if is_pg_keyword(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) cannot use PostgreSQL keyword {name!r}."
        )
    if not is_valid_pgdorm_ident(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) must be lowercase snake_case (`^[a-z][a-z0-9_]*$`)."
        )


def validate_unique_nulls(
    owner: str,
    target_desc: str,
    *,
    unique: bool,
    nullable: bool,
    nulls: UniqueNulls | None,
    guarded: bool = False,
) -> bool:
    """Enforce explicit `UniqueNulls` on nullable UNIQUE constraints/indexes."""
    if nulls is not None:
        _require_enum(nulls, UniqueNulls, param="nulls")
    if not unique:
        if nulls is not None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: `nulls=` is only valid when `unique=True`."
            )
        return False
    if guarded:
        return nulls is UniqueNulls.NOT_DISTINCT
    if nullable and nulls is None:
        raise SchemaLintError(
            f"{owner}.{target_desc}: UNIQUE on nullable column(s) must specify "
            "`nulls=pg.enums.UniqueNulls.DISTINCT` or `pg.enums.UniqueNulls.NOT_DISTINCT`."
        )
    if not nullable and nulls is not None:
        raise SchemaLintError(
            f"{owner}.{target_desc}: `nulls=` is redundant when all UNIQUE columns are NOT NULL."
        )
    return nulls is UniqueNulls.NOT_DISTINCT


def validate_fk_column_name(
    cls_name: str,
    local_col: str,
    ref_table: str,
    ref_col: str,
) -> None:
    """Enforce `<ref_col>` or `<role>_<ref_col>` naming on every foreign key column."""
    suffix = f"_{ref_col}"
    if local_col == ref_col or (local_col.endswith(suffix) and len(local_col) > len(suffix)):
        return
    raise SchemaLintError(
        f"{cls_name}.{local_col}: foreign key to {ref_table}.{ref_col} must be named "
        f"{ref_col!r} or '<role>_{ref_col}'."
    )


def validate_table_fk_type_table(
    cls: FkNamingOwner,
    local_cols: tuple[str, ...],
    local_ref: ColBase,
    ref_owner: TableRef,
    ref_cols: tuple[str, ...],
) -> None:
    cls_name = cls.__name__
    for local_name, ref_name in zip(local_cols, ref_cols, strict=True):
        if enforces_fk_names(cls):
            validate_fk_column_name(cls_name, local_name, ref_owner.__pg_table__, ref_name)
    if not getattr(ref_owner, "__pg_is_type_table__", False) or len(local_cols) != 1:
        return
    local_name = local_cols[0]
    expected_enum = getattr(ref_owner, "__pg_type_enum__", None)
    if local_ref.enum_type is not expected_enum:
        enum_name = expected_enum.__name__ if expected_enum is not None else "Enum"
        raise SchemaLintError(
            f"{cls_name}.{local_name}: foreign key to TypeTable {ref_owner.__name__!r} "
            f"must be annotated with Col[{enum_name}] (or Col[{enum_name} | None])."
        )


def invoke_table_hook[R](
    cls: _HookOwner, hook_name: str, call: Callable[[], Sequence[R]]
) -> Sequence[R]:
    if hook_name not in cls.__dict__:
        return ()
    if not isinstance(cls.__dict__[hook_name], classmethod):
        raise SchemaLintError(
            f"{cls.__name__}: `{hook_name}` must be declared as a `@classmethod`."
        )
    return call()


def resolve_col_ref(cls_name: str, ref: ColBase, columns: dict[str, ColBase]) -> str:
    if not isinstance(ref, ColBase):
        raise TypeError(
            f"Constraint on {cls_name!r} expects Col descriptors (e.g. cls.col), "
            f"got {type(ref).__name__}: {ref!r}"
        )
    if ref.name not in columns or columns[ref.name] is not ref:
        raise SchemaLintError(
            f"Constraint on {cls_name!r} references column {ref.owner.__name__}.{ref.name} "
            f"which does not belong to {cls_name!r}"
        )
    return ref.name


def resolve_generated_columns(
    cls_name: str,
    raw_items: Sequence[Generated],
    columns: dict[str, ColBase],
) -> None:
    seen_gen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, Generated):
            raise TypeError(
                f"{cls_name}.__generated__() items must be pg.Generated(...), got {item!r}"
            )
        cname = resolve_col_ref(cls_name, item.col, columns)
        col_desc = columns[cname]
        if col_desc.generated is None:
            raise SchemaLintError(
                f"{cls_name}.__generated__() targets {cname!r}, which is not declared with "
                "`= pg.generated(...)`."
            )
        if cname in seen_gen:
            raise SchemaLintError(
                f"{cls_name}.__generated__() defines duplicate expression for column {cname!r}."
            )
        seen_gen.add(cname)
        col_desc.generated = GeneratedSpec(expr_sql=item.expr_sql, stored=col_desc.generated.stored)
    for col_desc in columns.values():
        if col_desc.generated is not None and not col_desc.generated.expr_sql:
            raise SchemaLintError(
                f"{cls_name}.{col_desc.name} is declared with `pg.generated(...)` but has no "
                "entry in `@classmethod def __generated__(cls)`."
            )


def validate_partition_by(
    cls_name: str,
    existing: PartitionBy | None,
    constraint: PartitionBy,
    columns: dict[str, ColBase],
) -> PartitionBy:
    if existing is not None:
        raise SchemaLintError(f"{cls_name}: duplicate PartitionBy in __constraints__.")
    for pcol in constraint.columns:
        if pcol not in columns:
            raise SchemaLintError(f"PartitionBy on {cls_name!r} references unknown column {pcol!r}")
    return constraint


def register_constraint_name(cls_name: str, table_name: str, cname: str, seen: set[str]) -> None:
    if cname in seen:
        raise SchemaLintError(
            f"Duplicate constraint name {cname!r} on table {cls_name!r} ({table_name!r})."
        )
    seen.add(cname)


def collect_inline_fks(
    table_name: str, columns: dict[str, ColBase], order: list[str]
) -> list[ResolvedForeignKey]:
    return [
        ResolvedForeignKey(
            name=auto_fk_ident(table_name, (c.name,), c.fk.ref_table, (c.fk.ref_column,)),
            columns=(c.name,),
            ref_schema=c.fk.ref_schema,
            ref_table=c.fk.ref_table,
            ref_columns=(c.fk.ref_column,),
            on_delete=c.fk.on_delete,
            auto_index=c.fk.auto_index,
            deferrable=c.fk.deferrable,
            initially_deferred=c.fk.initially_deferred,
            enforced=c.fk.enforced,
        )
        for col_name in order
        if (c := columns[col_name]).fk is not None
    ]


def format_index_details(
    columns: Sequence[str],
    *,
    using: str = "btree",
    opclass: str | None = None,
    where_sql: str | None = None,
) -> str:
    parts = [f"columns=({', '.join(columns)})", f"using={using}"]
    if opclass is not None:
        parts.append(f"opclass={opclass!r}")
    if where_sql is not None:
        parts.append(f"where={where_sql!r}")
    return ", ".join(parts)


def collect_inline_col_constraints(
    table_name: str,
    columns: dict[str, ColBase],
    order: list[str],
    seen_index_names: dict[str, str],
) -> list[ResolvedIndex]:
    indexes: list[ResolvedIndex] = []
    for col_name in order:
        c = columns[col_name]
        if c.indexed:
            ix_name = auto_ix_ident(table_name, (c.name,))
            seen_index_names[ix_name] = format_index_details((c.name,))
            indexes.append(ResolvedIndex(name=ix_name, columns=(c.name,)))
    return indexes


def validate_unlogged_table(
    cls_name: str, *, unlogged: bool, temp: bool, partitioned: bool
) -> None:
    if unlogged and temp:
        raise SchemaLintError(f"{cls_name}: `unlogged=True` cannot be combined with `temp=True`.")
    if unlogged and partitioned:
        raise SchemaLintError(
            f"{cls_name}: `unlogged=True` cannot be combined with `pg.PartitionBy(...)` "
            "(PostgreSQL does not support UNLOGGED partitioned tables)."
        )


def resolve_self_fks(
    cls: FkNamingOwner,
    table_name: str,
    schema_name: str | None,
    columns: dict[str, ColBase],
    order: list[str],
    pk_order: tuple[str, ...],
    seen_constraint_names: set[str],
) -> list[ResolvedForeignKey]:
    out: list[ResolvedForeignKey] = []
    cls_name = cls.__name__
    for col_name in order:
        c = columns[col_name]
        sfk = c.self_fk
        if sfk is None:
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
        c.fk = ForeignKeySpec(
            ref_table=table_name,
            ref_column=ref_col,
            ref_schema=schema_name,
            on_delete=sfk.on_delete,
            auto_index=sfk.auto_index,
            deferrable=sfk.deferrable,
            initially_deferred=sfk.initially_deferred,
            enforced=sfk.enforced,
        )
        fk_name = auto_fk_ident(table_name, (c.name,), table_name, (ref_col,))
        register_constraint_name(cls_name, table_name, fk_name, seen_constraint_names)
        out.append(
            ResolvedForeignKey(
                name=fk_name,
                columns=(c.name,),
                ref_schema=schema_name,
                ref_table=table_name,
                ref_columns=(ref_col,),
                on_delete=sfk.on_delete,
                auto_index=sfk.auto_index,
                deferrable=sfk.deferrable,
                initially_deferred=sfk.initially_deferred,
                enforced=sfk.enforced,
            )
        )
    return out


class SchemaTableCls(Protocol):
    __name__: str
    __pg_schema__: str | None
    __pg_table__: str
    __pg_temp_mode__: OnCommit | None
    __pg_abstract__: bool
    __pg_read_only__: bool
    __pg_is_type_table__: bool
    __pg_type_enum__: type[Enum] | None
    __pg_type_seeds__: tuple[tuple[Enum, str], ...]
    __pg_columns__: dict[str, ColBase]
    __pg_column_order__: tuple[str, ...]
    __pg_own_columns__: tuple[str, ...]
    __pg_pk_order__: tuple[str, ...]
    __pg_preserved_constraints__: tuple[str, ...]
    __pg_resolved_fks__: tuple[ResolvedForeignKey, ...]
    __pg_resolved_uniques__: tuple[ResolvedUnique, ...]
    __pg_resolved_indexes__: tuple[ResolvedIndex, ...]
    __pg_resolved_temporal__: tuple[ResolvedTemporal, ...]
    __pg_resolved_checks__: list[ResolvedCheck]
    __pg_partition_by__: PartitionBy | None

    @classmethod
    def __constraints__(cls) -> Sequence[TableConstraint]: ...

    @classmethod
    def __generated__(cls) -> Sequence[Generated]: ...

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec: ...


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]
    __pg_cti_variants__: dict[Enum, TableClsT]


def _register_constraint_name(cls: SchemaTableCls, cname: str, seen: set[str]) -> None:
    register_constraint_name(cls.__name__, cls.__pg_table__, cname, seen)


def _resolve_foreign_key_constraint(
    cls: SchemaTableCls,
    constraint: ForeignKey,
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
    ref_cols = tuple(c.name for c in fk_ref_cols)
    validate_table_fk_type_table(cls, local_cols, constraint.local_refs[0], ref_owner, ref_cols)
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
        deferrable=constraint.deferrable,
        initially_deferred=constraint.initially_deferred,
        enforced=constraint.enforced,
    )


def _resolve_index_col(
    cls: SchemaTableCls,
    item: IndexColArg,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, IndexOrder, str | None]:
    if isinstance(item, _IndexOrder):
        return (
            resolve_ref(item.col_ref),
            canonical_index_order(
                desc=item.desc, nulls_first=item.nulls_first, nulls_last=item.nulls_last
            ),
            None,
        )
    if isinstance(item, OrderSpec):
        if not item.column:
            raise SchemaLintError(
                f"Index on table {cls.__name__!r} only accepts column references in OrderSpec."
            )
        if item.column not in columns:
            raise SchemaLintError(
                f"Index on {cls.__name__!r} references unknown column {item.column!r}"
            )
        return (
            item.column,
            canonical_index_order(
                desc=item.descending, nulls_first=item.nulls_first, nulls_last=item.nulls_last
            ),
            None,
        )
    if isinstance(item, LegacyIndexExpr):
        expr_sql = item.expr_sql
        slug = f"expr_{hashlib.blake2b(expr_sql.encode(), digest_size=4).hexdigest()}"
        return (slug, IndexOrder.ASC, expr_sql)
    if isinstance(item, ExprBase) and not isinstance(item, ColBase):
        expr_sql = item._rust.to_ddl_sql()
        slug = f"expr_{hashlib.blake2b(expr_sql.encode(), digest_size=4).hexdigest()}"
        return (slug, IndexOrder.ASC, expr_sql)
    return (resolve_ref(item), IndexOrder.ASC, None)


def _resolve_index_constraint(
    cls: SchemaTableCls,
    constraint: Index,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    seen_index_names: dict[str, str],
) -> ResolvedIndex:
    resolved = [_resolve_index_col(cls, r, columns, resolve_ref) for r in constraint.col_refs]
    col_names = tuple(c for c, _, _ in resolved)
    orders = tuple(o for _, o, _ in resolved)
    exprs_raw = tuple(e for _, _, e in resolved)
    exprs = exprs_raw if any(e is not None for e in exprs_raw) else ()
    column_orders = orders if any(orders) else ()
    final_idx_name = auto_ix_ident(
        cls.__pg_table__,
        col_names,
        column_orders,
        unique=constraint.unique,
        where_sql=constraint.where_sql,
        using=constraint.using,
        opclass=constraint.opclass,
    )
    details = format_index_details(
        col_names,
        using=str(constraint.using),
        opclass=constraint.opclass,
        where_sql=constraint.where_sql,
    )
    if final_idx_name in seen_index_names:
        raise SchemaLintError(
            f"Duplicate index name {final_idx_name!r} on table {cls.__name__!r} "
            f"({cls.__pg_table__!r}): {details} collides with {seen_index_names[final_idx_name]}."
        )
    seen_index_names[final_idx_name] = details
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Index({', '.join(col_names)})",
        unique=constraint.unique,
        nullable=any(columns[c].nullable for c in col_names if c in columns),
        nulls=constraint.nulls,
        guarded=constraint.where_sql is not None,
    )
    return ResolvedIndex(
        name=final_idx_name,
        columns=col_names,
        column_orders=column_orders,
        unique=constraint.unique,
        nulls_not_distinct=nnd,
        where_sql=constraint.where_sql,
        using=constraint.using,
        opclass=constraint.opclass,
        exprs=exprs,
    )


def resolve_generated(cls: SchemaTableCls, columns: dict[str, ColBase]) -> None:
    raw = invoke_table_hook(cls, "__generated__", cls.__generated__)
    resolve_generated_columns(cls.__name__, raw, columns)


def _apply_primary_key(
    refs: tuple[ColRefArg, ...],
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    explicit_pk_order: list[str],
) -> None:
    for ref in refs:
        cname = resolve_ref(ref)
        columns[cname].primary_key = True
        if cname not in explicit_pk_order:
            explicit_pk_order.append(cname)


def resolve_constraints(cls: SchemaTableCls, columns: dict[str, ColBase], order: list[str]) -> None:
    def _resolve_ref(ref: ColRefArg) -> str:
        return resolve_col_ref(cls.__name__, ref, columns)

    resolved_fks = collect_inline_fks(cls.__pg_table__, columns, order)
    resolved_uniques: list[ResolvedUnique] = []
    resolved_temporal: list[ResolvedTemporal] = []
    seen_constraint_names: set[str] = set()
    seen_index_names: dict[str, str] = {}

    for chk in cls.__pg_resolved_checks__:
        if chk.name is not None:  # pragma: no branch
            _register_constraint_name(cls, chk.name, seen_constraint_names)

    resolved_indexes = collect_inline_col_constraints(
        cls.__pg_table__, columns, order, seen_index_names
    )
    explicit_pk_order: list[str] = []
    raw_constraints = invoke_table_hook(cls, "__constraints__", cls.__constraints__)
    for constraint in raw_constraints:
        match constraint:
            case PrimaryKey(col_refs=refs):
                _apply_primary_key(refs, columns, _resolve_ref, explicit_pk_order)
            case Unique(col_refs=refs, nulls=u_nulls):
                ucols = tuple(_resolve_ref(r) for r in refs)
                nnd = validate_unique_nulls(
                    cls.__name__,
                    f"Unique({', '.join(ucols)})",
                    unique=True,
                    nullable=any(columns[c].nullable for c in ucols),
                    nulls=u_nulls,
                )
                uq_name = auto_uq_ident(cls.__pg_table__, ucols)
                _register_constraint_name(cls, uq_name, seen_constraint_names)
                resolved_uniques.append(
                    ResolvedUnique(name=uq_name, columns=ucols, nulls_not_distinct=nnd)
                )
            case Index():
                resolved_indexes.append(
                    _resolve_index_constraint(
                        cls, constraint, columns, _resolve_ref, seen_index_names
                    )
                )
            case Check(expr_sql=expr_sql, enforced=enforced):
                chk_name = auto_ck_ident(cls.__pg_table__, expr_sql)
                _register_constraint_name(cls, chk_name, seen_constraint_names)
                cls.__pg_resolved_checks__.append(
                    ResolvedCheck(name=chk_name, expr_sql=expr_sql, enforced=enforced)
                )
            case ForeignKey():
                rfk = _resolve_foreign_key_constraint(cls, constraint, _resolve_ref)
                assert rfk.name is not None
                _register_constraint_name(cls, rfk.name, seen_constraint_names)
                resolved_fks.append(rfk)
            case TemporalPrimaryKey(col_refs=refs) | TemporalUnique(col_refs=refs):
                names = tuple(_resolve_ref(ref) for ref in refs)
                is_pk = isinstance(constraint, TemporalPrimaryKey)
                t_name = auto_temporal_ident(cls.__pg_table__, names[:-1], names[-1], is_pk=is_pk)
                _register_constraint_name(cls, t_name, seen_constraint_names)
                resolved_temporal.append(
                    ResolvedTemporal(
                        name=t_name,
                        columns=names[:-1],
                        range_column=names[-1],
                        is_primary_key=is_pk,
                    )
                )
            case PartitionBy():
                cls.__pg_partition_by__ = validate_partition_by(
                    cls.__name__, cls.__pg_partition_by__, constraint, columns
                )
            case _:
                raise TypeError(f"Unsupported constraint: {constraint!r}")

    pk_order = (
        tuple(explicit_pk_order)
        if explicit_pk_order
        else tuple(n for n in order if columns[n].primary_key)
    )
    resolved_fks.extend(
        resolve_self_fks(
            cls,
            cls.__pg_table__,
            cls.__pg_schema__,
            columns,
            order,
            pk_order,
            seen_constraint_names,
        )
    )
    cls.__pg_pk_order__ = pk_order
    cls.__pg_resolved_fks__ = tuple(resolved_fks)
    cls.__pg_resolved_uniques__ = tuple(resolved_uniques)
    cls.__pg_resolved_indexes__ = tuple(resolved_indexes)
    cls.__pg_resolved_temporal__ = tuple(resolved_temporal)


def resolve_table_index_entries(cls: SchemaTableCls) -> tuple[tuple[str, str], ...]:
    """Return `(name, details)` pairs for explicit + auto-FK indexes for collision detection."""
    auto = auto_fk_indexes(cls._to_ir_spec())
    return (
        *(
            (
                idx.name,
                format_index_details(
                    idx.columns,
                    using=str(idx.using),
                    opclass=idx.opclass,
                    where_sql=idx.where_sql,
                ),
            )
            for idx in cls.__pg_resolved_indexes__
        ),
        *(
            (name, format_index_details(cols, where_sql=where_sql))
            for name, cols, where_sql in auto
        ),
    )
