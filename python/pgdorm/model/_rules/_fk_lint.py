"""Foreign-key lint helpers, VIRTUAL generated guards, nullable UNIQUE, and auto-FK indexing."""

from collections.abc import Iterable, Sequence

from pgdorm.enums import DeferMode, GeneratedMode, IndexMethod, OnDelete, UniqueNulls
from pgdorm.model._expr import (
    BoolCombineNode,
    ColNode,
    ExprNode,
    Extension,
    IsNullNode,
    SchemaLintError,
    auto_fk_ident,
    auto_ix_ident,
    is_range_pg_type,
    referenced_col_names,
)
from pgdorm.model._fields import ColBase, FkRef, SetNull
from pgdorm.model._rules._constraints import ForeignKey
from pgdorm.model._rules._ir import ResolvedForeignKey, ResolvedIndex, ResolvedUnique
from pgdorm.model._rules._table_info import table_info, try_table_info


def is_virtual_gen(col: ColBase) -> bool:
    return col.generated is not None and col.generated.mode is GeneratedMode.VIRTUAL


def reject_virtual_col(col: ColBase, *, context: str) -> None:
    if is_virtual_gen(col):
        raise SchemaLintError(
            f"VIRTUAL generated column '{col.name}' cannot be used in {context}; "
            "switch it to `pg.generated(mode=pg.enums.GeneratedMode.STORED)`."
        )


def reject_virtual_in_expr(
    expr: ExprNode | None, cols: dict[str, ColBase], *, context: str
) -> None:
    if expr is None:
        return
    for name in referenced_col_names(expr):
        col = cols.get(name)
        if col is not None:
            reject_virtual_col(col, context=context)


def check_col_owner(cls: type[object], col: ColBase, *, context: str) -> None:
    if col.owner is cls:
        return
    if not issubclass(cls, col.owner):
        raise SchemaLintError(
            f"{context}: column '{col.name}' does not belong to table {cls.__name__}."
        )


def _expected_fk_col_name(ref_table: str, ref_col: str, *, is_pk_or_logical: bool) -> str:
    if not is_pk_or_logical:
        return ref_col
    return ref_col if ref_col.startswith(f"{ref_table}_") else f"{ref_table}_{ref_col}"


def validate_fk_col_name(
    cls: type[object],
    col_name: str,
    ref_table: str,
    ref_col: str,
    *,
    is_pk_or_logical: bool,
) -> None:
    meta = try_table_info(cls)
    if meta is not None and (meta.read_only or meta.temp_mode is not None):
        return
    expected = _expected_fk_col_name(ref_table, ref_col, is_pk_or_logical=is_pk_or_logical)
    if col_name != expected and not col_name.endswith(f"_{expected}"):
        raise SchemaLintError(
            f"{cls.__name__}.{col_name}: foreign key column referencing "
            f"{ref_table}.{ref_col} must be named '{expected}' or '<role>_{expected}'."
        )


def validate_fk_col_type(
    cls: type[object],
    local_col: ColBase,
    ref_owner: type[object],
    ref_col: ColBase,
    *,
    is_logical: bool = False,
) -> None:
    cls_meta = table_info(cls)
    ref_meta = table_info(ref_owner)
    is_ro = cls_meta.read_only
    if not is_logical and not is_ro and ref_meta.read_only:
        ref_name = ref_meta.table or ref_owner.__name__
        raise SchemaLintError(
            f"{cls.__name__}.{local_col.name}: managed table cannot declare physical FK "
            f"to read_only=True table '{ref_name}'; use pg.logical_fk(...) instead."
        )
    if ref_meta.is_type_table and not is_ro and local_col.enum_type is not ref_owner:
        raise SchemaLintError(
            f"{cls.__name__}.{local_col.name}: TypeTable foreign key must be annotated "
            f"with Col[{ref_owner.__name__}]."
        )
    if local_col.pg_type != ref_col.pg_type:
        raise SchemaLintError(
            f"{cls.__name__}.{local_col.name}: pg_type {local_col.pg_type!r} does not match "
            f"referenced column {ref_meta.table}.{ref_col.name} ({ref_col.pg_type!r})."
        )


def resolve_target_owner_and_col(target: object) -> tuple[type[object], ColBase, bool]:
    if isinstance(target, ColBase):
        return target.owner, target, target.primary_key
    if not isinstance(target, type):
        raise TypeError(f"Expected Table or Col, got {target!r}")
    meta = table_info(target)
    return target, meta.columns[meta.pk_order[0]], True


def _not_null_guarded_cols(node: ExprNode | None) -> frozenset[str]:
    if node is None:
        return frozenset()
    if isinstance(node, BoolCombineNode) and node.op == "AND":
        out: set[str] = set()
        for item in node.items:
            out.update(_not_null_guarded_cols(item))
        return frozenset(out)
    if isinstance(node, IsNullNode) and node.negated and isinstance(node.expr, ColNode):
        return frozenset({node.expr.name})
    return frozenset()


def check_nullable_unique(
    cls: type[object],
    col_objs: Sequence[ColBase],
    nulls: UniqueNulls | None,
    *,
    where_expr: ExprNode | None = None,
) -> bool:
    if table_info(cls).read_only:
        return nulls is UniqueNulls.NOT_DISTINCT
    if not any(c.nullable for c in col_objs):
        if nulls is not None:
            raise SchemaLintError(
                f"{cls.__name__}: UniqueNulls.{nulls.name} is redundant when all UNIQUE columns "
                "are NOT NULL."
            )
        return False
    if nulls is not None:
        return nulls is UniqueNulls.NOT_DISTINCT
    guarded = _not_null_guarded_cols(where_expr)
    if guarded and all((not c.nullable) or (c.name in guarded) for c in col_objs):
        return False
    names = ", ".join(c.name for c in col_objs if c.nullable)
    raise SchemaLintError(
        f"{cls.__name__}: UNIQUE on nullable column(s) ({names}) requires explicit "
        "UniqueNulls.DISTINCT, UniqueNulls.NOT_DISTINCT, or a partial `where=col.is_not_null()`."
    )


def _resolve_self_fk_ref(
    cls: type[object],
    col: ColBase,
    cols: dict[str, ColBase],
    pk_cols: list[ColBase],
) -> tuple[ColBase, bool]:
    spec = col.self_fk
    if spec is None or spec.self_fk_target_col is None:
        if len(pk_cols) != 1:
            raise SchemaLintError(
                f"{cls.__name__}.{col.name}: pg.self_fk() without target_col= requires "
                "a single-column primary key."
            )
        return pk_cols[0], True
    target_name = spec.self_fk_target_col
    if target_name not in cols:
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: self_fk references unknown column {target_name!r}."
        )
    ref_col = cols[target_name]
    return ref_col, ref_col.primary_key


def resolve_col_fk(
    cls: type[object],
    col: ColBase,
    cols: dict[str, ColBase],
    pk_cols: list[ColBase],
    tbl_name: str,
) -> tuple[ResolvedForeignKey | None, ResolvedForeignKey | None]:
    if col.self_fk is not None:
        spec = col.self_fk
        ref_col, is_pk_target = _resolve_self_fk_ref(cls, col, cols, pk_cols)
        validate_fk_col_name(cls, col.name, tbl_name, ref_col.name, is_pk_or_logical=is_pk_target)
        validate_fk_col_type(cls, col, cls, ref_col)
        defer = spec.fk_defer if isinstance(spec.fk_defer, DeferMode) else DeferMode.NOT_DEFERRABLE
        on_del = spec.fk_on_delete or OnDelete.NO_ACTION
        ref_schema = table_info(cls).schema
        col.fk = FkRef(
            ref_schema=ref_schema,
            ref_table=tbl_name,
            ref_column=ref_col.name,
            on_delete=on_del,
            deferrable=defer.is_deferrable,
            initially_deferred=defer.is_initially_deferred,
            auto_index=spec.fk_auto_index,
            enforced=spec.fk_enforced,
            ref_owner=cls,
        )
        rfk = ResolvedForeignKey(
            name=auto_fk_ident(
                tbl_name, (col.name,), tbl_name, (ref_col.name,), ref_schema=ref_schema
            ),
            columns=(col.name,),
            ref_schema=ref_schema,
            ref_table=tbl_name,
            ref_columns=(ref_col.name,),
            on_delete=on_del,
            deferrable=defer.is_deferrable,
            initially_deferred=defer.is_initially_deferred,
            auto_index=spec.fk_auto_index,
            enforced=spec.fk_enforced,
        )
        return rfk, None
    if col.fk is None:
        return None, None
    ref = col.fk
    if col.is_logical_fk:
        lfk = ResolvedForeignKey(
            name=None,
            columns=(col.name,),
            ref_schema=ref.ref_schema,
            ref_table=ref.ref_table,
            ref_columns=(ref.ref_column,),
            on_delete=OnDelete.NO_ACTION,
            auto_index=ref.auto_index,
        )
        return None, lfk
    reject_virtual_col(col, context="foreign key")
    rfk = ResolvedForeignKey(
        name=auto_fk_ident(
            tbl_name, (col.name,), ref.ref_table, (ref.ref_column,), ref_schema=ref.ref_schema
        ),
        columns=(col.name,),
        ref_schema=ref.ref_schema,
        ref_table=ref.ref_table,
        ref_columns=(ref.ref_column,),
        on_delete=ref.on_delete,
        deferrable=ref.deferrable,
        initially_deferred=ref.initially_deferred,
        auto_index=ref.auto_index,
        enforced=ref.enforced,
    )
    return rfk, None


def resolve_table_fk(
    cls: type[object],
    item: ForeignKey,
    cols: dict[str, ColBase],
    tbl_name: str,
) -> ResolvedForeignKey:
    for c in item.local_refs:
        check_col_owner(cls, c, context="pg.ForeignKey")
        reject_virtual_col(cols[c.name], context="foreign key")
    ref_owners = {rc.owner for rc in item.ref_cols}
    if len(ref_owners) != 1:
        raise SchemaLintError(
            f"{cls.__name__}: pg.ForeignKey referenced columns must belong to a single table."
        )
    ref_owner = next(iter(ref_owners))
    if item.period:
        if not is_range_pg_type(cols[item.local_refs[-1].name].pg_type):
            raise SchemaLintError(
                f"{cls.__name__}: TemporalForeignKey trailing local column "
                f"'{item.local_refs[-1].name}' must be a PostgreSQL range type."
            )
        if not is_range_pg_type(item.ref_cols[-1].pg_type):
            raise SchemaLintError(
                f"{cls.__name__}: TemporalForeignKey trailing referenced column "
                f"'{item.ref_cols[-1].name}' must be a PostgreSQL range type."
            )
    ref_meta = table_info(ref_owner)
    ref_table = ref_meta.table
    for lc, rc in zip(item.local_refs, item.ref_cols, strict=True):
        reject_virtual_col(rc, context="referenced foreign key column")
        if ref_meta.is_type_table:
            validate_fk_col_name(cls, lc.name, ref_table, rc.name, is_pk_or_logical=True)
        validate_fk_col_type(cls, cols[lc.name], ref_owner, rc)
    on_del = OnDelete.SET_NULL if isinstance(item.on_delete, SetNull) else item.on_delete
    on_del_cols = (
        tuple(c.name for c in item.on_delete.columns) if isinstance(item.on_delete, SetNull) else ()
    )
    ref_schema = ref_meta.schema
    lcols = tuple(c.name for c in item.local_refs)
    rcols = tuple(c.name for c in item.ref_cols)
    return ResolvedForeignKey(
        name=item.name or auto_fk_ident(tbl_name, lcols, ref_table, rcols, ref_schema=ref_schema),
        columns=lcols,
        ref_schema=ref_schema,
        ref_table=ref_table,
        ref_columns=rcols,
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        deferrable=item.defer.is_deferrable,
        initially_deferred=item.defer.is_initially_deferred,
        auto_index=item.auto_index,
        enforced=item.enforced,
        period=item.period,
    )


def _has_btree_prefix(indexes: Sequence[ResolvedIndex], fk_cols: tuple[str, ...]) -> bool:
    n = len(fk_cols)
    return any(
        ix.where_sql is None
        and not ix.exprs
        and str(ix.using).lower() == "btree"
        and ix.columns[:n] == fk_cols
        for ix in indexes
    )


def is_fk_covered_by_index(
    fk_cols: tuple[str, ...],
    pk_order: tuple[str, ...],
    uniques: Sequence[ResolvedUnique],
    inline_uniques: set[str],
    indexes: Sequence[ResolvedIndex],
) -> bool:
    n = len(fk_cols)
    if pk_order[:n] == fk_cols or (n == 1 and fk_cols[0] in inline_uniques):
        return True
    if any(uq.columns[:n] == fk_cols for uq in uniques):
        return True
    return _has_btree_prefix(indexes, fk_cols)


def _ensure_period_gist_index(
    tbl_name: str,
    fk: ResolvedForeignKey,
    indexes: list[ResolvedIndex],
    existing_names: set[str],
) -> None:
    has_gist = any(
        ix.where_sql is None and str(ix.using).lower() == "gist" and ix.columns == fk.columns
        for ix in indexes
    )
    if has_gist:
        return
    ix_name = auto_ix_ident(tbl_name, fk.columns, using="gist")
    if ix_name not in existing_names:
        existing_names.add(ix_name)
        indexes.append(ResolvedIndex(name=ix_name, columns=fk.columns, using=IndexMethod.GIST))


def _append_btree_auto_fk_index(
    tbl_name: str,
    fk: ResolvedForeignKey,
    cols: dict[str, ColBase],
    existing_names: set[str],
    existing_partial: set[tuple[tuple[str, ...], str]],
    indexes: list[ResolvedIndex],
) -> None:
    where_sql = (
        f"{fk.columns[0]} IS NOT NULL"
        if (len(fk.columns) == 1 and cols[fk.columns[0]].nullable)
        else None
    )
    if where_sql is not None and (fk.columns, where_sql) in existing_partial:
        return
    ix_name = auto_ix_ident(tbl_name, fk.columns, where_sql=where_sql)
    if ix_name not in existing_names:
        existing_names.add(ix_name)
        indexes.append(
            ResolvedIndex(
                name=ix_name, columns=fk.columns, using=IndexMethod.BTREE, where_sql=where_sql
            )
        )


def derive_auto_fk_indexes(
    tbl_name: str,
    cols: dict[str, ColBase],
    pk_order: tuple[str, ...],
    all_fks: Sequence[ResolvedForeignKey],
    uniques: Sequence[ResolvedUnique],
    indexes: list[ResolvedIndex],
) -> None:
    inline_uniques = {name for name, c in cols.items() if c.unique}
    existing_names = {ix.name for ix in indexes}
    existing_partial = {
        (ix.columns, ix.where_sql)
        for ix in indexes
        if ix.where_sql is not None and str(ix.using).lower() == "btree"
    }
    for fk in all_fks:
        if not fk.auto_index:
            continue
        if fk.period:
            _ensure_period_gist_index(tbl_name, fk, indexes, existing_names)
            continue
        if is_fk_covered_by_index(fk.columns, pk_order, uniques, inline_uniques, indexes):
            continue
        _append_btree_auto_fk_index(tbl_name, fk, cols, existing_names, existing_partial, indexes)


def merge_extensions(raw: Iterable[Extension]) -> tuple[Extension, ...]:
    by_name: dict[str, Extension] = {}
    for ext in raw:
        prev = by_name.get(ext.name)
        if prev is not None and prev != ext:
            raise SchemaLintError(
                f"Conflicting pg.Extension declarations for '{ext.name}': {prev!r} vs {ext!r}"
            )
        by_name[ext.name] = ext
    return tuple(by_name.values())


__all__ = [
    "check_col_owner",
    "check_nullable_unique",
    "derive_auto_fk_indexes",
    "is_fk_covered_by_index",
    "is_virtual_gen",
    "merge_extensions",
    "reject_virtual_col",
    "reject_virtual_in_expr",
    "resolve_col_fk",
    "resolve_table_fk",
    "resolve_target_owner_and_col",
    "validate_fk_col_name",
    "validate_fk_col_type",
]
