"""Unified frozen slotted table metadata (`TableInfo` / `__pg_meta__`) and sync helpers."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from operator import attrgetter
from typing import Protocol, runtime_checkable

from pgdorm._compat import frozendict
from pgdorm.model._expr import (
    BoolCombineNode,
    Expr,
    ExprBase,
    ExprNode,
    Extension,
    SchemaLintError,
    SlotBinder,
    TableMetaBase,
    _FieldSpec,
    try_table_meta,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._ir import (
    DiscriminatedRootInfo,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
)
from pgdorm.model._rules._partitions import ExternalPartition, Generated, PartitionBy
from pgdorm.model._rules._rbac import ResolvedPolicy


@dataclass(frozen=True, kw_only=True, slots=True)
class TableInfo(TableMetaBase):
    """Unified immutable metadata attached at `__pg_meta__` on Table, TypeTable, and aliases."""

    unlogged: bool = False
    append_only: bool = False
    storage_params: tuple[tuple[str, str], ...] = ()
    optimistic_lock: bool = False
    comment: str | None = None
    frozen: bool = False
    source_location: tuple[str, int] | None = None
    columns: Mapping[str, ColBase] = field(default_factory=frozendict)
    column_order: tuple[str, ...] = ()
    col_bits: Mapping[str, int] = field(default_factory=frozendict)
    base_col_names: frozenset[str] = frozenset()
    codes: Mapping[int, str] = field(default_factory=frozendict)
    code_fn: Callable[..., object] | None = None
    inheritance: DiscriminatedRootInfo | None = None
    sti_root: type[object] | None = None
    variant: object = None
    variants: Mapping[object, type[object]] = field(default_factory=frozendict)
    variant_own_cols: Mapping[object, tuple[str, ...]] = field(default_factory=frozendict)
    variant_required_cols: Mapping[object, tuple[str, ...]] = field(default_factory=frozendict)
    resolved_fks: tuple[ResolvedForeignKey, ...] = ()
    logical_fks: tuple[ResolvedForeignKey, ...] = ()
    resolved_uniques: tuple[ResolvedUnique, ...] = ()
    resolved_indexes: tuple[ResolvedIndex, ...] = ()
    resolved_temporal: tuple[ResolvedTemporal, ...] = ()
    resolved_excludes: tuple[ResolvedExclude, ...] = ()
    resolved_checks: tuple[ResolvedCheck, ...] = ()
    partition_by: PartitionBy | None = None
    external_partition: ExternalPartition | None = None
    extensions: tuple[Extension, ...] = ()
    generated: tuple[Generated, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    filters: tuple[Callable[[type[object]], ExprBase | None], ...] = ()
    rls_enabled: bool = False
    rls_forced: bool = False
    resolved_policies: tuple[ResolvedPolicy, ...] = ()
    field_specs: Mapping[str, _FieldSpec] = field(default_factory=frozendict)
    col_origins: Mapping[str, type] = field(default_factory=frozendict)

    @staticmethod
    def try_of(obj: object) -> TableInfo | None:
        """Return the `TableInfo` attached to a Table, TypeTable, or alias, or None."""
        meta = try_table_meta(obj)
        return meta if isinstance(meta, TableInfo) else None

    @staticmethod
    def of(obj: object) -> TableInfo:
        """Return the `TableInfo` for a Table, TypeTable, or alias, raising TypeError if absent."""
        meta = TableInfo.try_of(obj)
        if meta is None:
            raise TypeError(f"Expected a pgdorm Table, TypeTable, or alias, got {obj!r}")
        return meta


RESOLVED_CONSTRAINT_SYNC_FIELDS: tuple[str, ...] = (
    "resolved_fks",
    "logical_fks",
    "resolved_uniques",
    "resolved_indexes",
    "resolved_temporal",
    "resolved_excludes",
    "resolved_checks",
    "partition_by",
    "external_partition",
    "extensions",
)

TYPE_TABLE_BASE_SYNC_FIELDS: tuple[str, ...] = (
    "is_type_table",
    "abstract",
    "schema",
    "code_fn",
    "comment",
    "read_only",
    "temp_mode",
    "unlogged",
    "rls_enabled",
    "rls_forced",
    "resolved_policies",
    "resolved_fks",
    "logical_fks",
    "resolved_uniques",
    "resolved_indexes",
    "resolved_temporal",
    "resolved_excludes",
    "resolved_checks",
    "extensions",
    "frozen",
)


_FIELD_TO_DUNDER: dict[str, str] = {
    "is_table": "__pg_is_table__",
    "is_type_table": "__pg_is_type_table__",
    "abstract": "__pg_abstract__",
    "schema": "__pg_schema__",
    "table": "__pg_table__",
    "alias": "__pg_alias__",
    "table_cls": "__pg_table_cls__",
    "read_only": "__pg_read_only__",
    "temp_mode": "__pg_temp_mode__",
    "unlogged": "__pg_unlogged__",
    "storage_params": "__pg_storage_params__",
    "optimistic_lock": "__pg_optimistic_lock__",
    "comment": "__pg_comment__",
    "frozen": "__pg_frozen__",
    "source_location": "__pg_source_location__",
    "columns": "__pg_columns__",
    "column_order": "__pg_column_order__",
    "col_bits": "__pg_col_bits__",
    "pk_order": "__pg_pk_order__",
    "base_col_names": "__pg_base_col_names__",
    "codes": "__pg_codes__",
    "code_fn": "__pg_code_fn__",
    "inheritance": "__pg_inheritance__",
    "sti_root": "__pg_sti_root__",
    "variant": "__pg_variant__",
    "variants": "__pg_variants__",
    "variant_own_cols": "__pg_variant_own_cols__",
    "variant_required_cols": "__pg_variant_required_cols__",
    "resolved_fks": "__pg_resolved_fks__",
    "logical_fks": "__pg_logical_fks__",
    "resolved_uniques": "__pg_resolved_uniques__",
    "resolved_indexes": "__pg_resolved_indexes__",
    "resolved_temporal": "__pg_resolved_temporal__",
    "resolved_excludes": "__pg_resolved_excludes__",
    "resolved_checks": "__pg_resolved_checks__",
    "partition_by": "__pg_partition_by__",
    "external_partition": "__pg_external_partition__",
    "extensions": "__pg_extensions__",
    "generated": "__pg_generated__",
    "preserved_constraints": "__pg_preserved_constraints__",
    "filters": "__pg_filters__",
    "rls_enabled": "__pg_rls_enabled__",
    "rls_forced": "__pg_rls_forced__",
    "resolved_policies": "__pg_resolved_policies__",
    "field_specs": "__pg_field_specs__",
}

_FIELD_MIRRORS: dict[str, tuple[str, Callable[[TableInfo], object]]] = {
    fname: (dunder, attrgetter(fname)) for fname, dunder in _FIELD_TO_DUNDER.items()
}
_DUNDER_TO_FIELD: dict[str, str] = {dunder: fname for fname, dunder in _FIELD_TO_DUNDER.items()}


try_table_info = TableInfo.try_of
table_info = TableInfo.of


def set_table_meta(
    cls: type[object],
    info: TableInfo,
    sync_fields: tuple[str, ...] = (),
) -> TableInfo:
    """Attach `info` at `cls.__pg_meta__` and mirror `sync_fields` to legacy `__pg_*__` dunders."""
    type.__setattr__(cls, "__pg_meta__", info)
    for fname in sync_fields:
        dunder, getter = _FIELD_MIRRORS[fname]
        val = (
            staticmethod(info.code_fn)
            if fname == "code_fn" and info.code_fn is not None
            else getter(info)
        )
        type.__setattr__(cls, dunder, val)
    return info


def sync_dunder_write(cls: type[object], name: str, value: object) -> None:
    """Mirror external writes to legacy `__pg_*__` dunders into `cls.__pg_meta__`."""
    fname = _DUNDER_TO_FIELD.get(name)
    if fname is not None and (meta := try_table_info(cls)) is not None:
        type.__setattr__(cls, "__pg_meta__", replace(meta, **{fname: value}))


def freeze_table_meta(cls: type[object]) -> None:
    """Mark a concrete Table/TypeTable class frozen in both `__pg_meta__` and `__pg_frozen__`."""
    set_table_meta(cls, replace(table_info(cls), frozen=True), ("frozen",))


@runtime_checkable
class HasTables(Protocol):
    """Structural protocol satisfied by `Registry` and `FrozenRegistry`."""

    @property
    def tables(self) -> Iterable[object]: ...


def _bad_hook_classmethod_error(
    base_name: str, hook_name: str, *, allow_none_reset: bool
) -> SchemaLintError:
    req = "a `@classmethod` (or None)" if allow_none_reset else "declared as a `@classmethod`"
    return SchemaLintError(f"{base_name}.{hook_name} must be {req}.")


def _clear_ancestor_hooks[R](
    batches: list[tuple[type[object], Callable[[type[object]], R]]],
    reset_base: type[object],
) -> list[tuple[type[object], Callable[[type[object]], R]]]:
    ancestors = frozenset(reset_base.__mro__)
    return [(b, fn) for b, fn in batches if b not in ancestors]


def collect_inherited_hook_batches[R = object](
    cls: type[object],
    hook_name: str,
    *,
    allow_none_reset: bool = False,
    stop_mro: frozenset[type[object]] = frozenset(),
) -> tuple[tuple[type[object], Callable[[type[object]], R]], ...]:
    """Collect `(defining_base, raw_func)` across `cls.__mro__` from base to subclass."""
    batches: list[tuple[type[object], Callable[[type[object]], R]]] = []
    seen_funcs: set[object] = set()
    for base in reversed(cls.__mro__):
        if base in stop_mro or base.__name__ in ("Table", "TypeTable"):
            continue
        if hook_name not in base.__dict__:
            continue
        raw = base.__dict__[hook_name]
        if raw is None and allow_none_reset:
            batches = _clear_ancestor_hooks(batches, base)
            continue
        if not isinstance(raw, classmethod):
            raise _bad_hook_classmethod_error(
                base.__name__, hook_name, allow_none_reset=allow_none_reset
            )
        fn = raw.__func__
        if fn in seen_funcs:
            continue
        seen_funcs.add(fn)
        batches.append((base, fn))
    return tuple(batches)


def _iter_hook_batch(
    base_name: str, hook_name: str, raw_items: object, msg: str | None
) -> Iterable[object]:
    if isinstance(raw_items, (str, bytes)) or not isinstance(raw_items, Iterable):
        err = (
            msg.format(base_name=base_name)
            if msg
            else f"{base_name}.{hook_name}() must return an iterable."
        )
        raise TypeError(err)
    return raw_items


def collect_inherited_items(
    cls: type[object],
    hook_name: str,
    key_fn: Callable[[object], object | None],
    *,
    stop_mro: frozenset[type[object]] = frozenset(),
    non_iterable_msg: str | None = None,
) -> tuple[object, ...]:
    """Collect items from all inherited `@classmethod` hooks, deduplicating `super()` repeats."""
    out: list[object] = []
    inherited_keys: set[object] = set()
    for base, fn in collect_inherited_hook_batches(cls, hook_name, stop_mro=stop_mro):
        items = _iter_hook_batch(base.__name__, hook_name, fn(cls), non_iterable_msg)
        batch_keys: set[object] = set()
        for item in items:
            key = key_fn(item)
            if key is not None and key in inherited_keys:
                continue
            out.append(item)
            if key is not None:
                batch_keys.add(key)
        inherited_keys.update(batch_keys)
    return tuple(out)


def _iter_and_conjuncts(expr: ExprBase) -> tuple[ExprBase, ...]:
    node = expr._as_expr_node()
    if isinstance(node, BoolCombineNode) and node.op == "AND":
        out: list[ExprBase] = []
        for child in node.items:
            out.extend(
                _iter_and_conjuncts(Expr(child, pg_type="bool", slot_binders=expr._slot_binders))
            )
        return tuple(out)
    return (expr,)


def _combined_default_filter(cls: type[object]) -> ExprBase | None:
    leaves: list[ExprBase] = []
    seen_nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for fn in table_info(cls).filters:
        pred = fn(cls)
        if pred is None:
            continue
        for leaf in _iter_and_conjuncts(pred):
            leaf_node = leaf._as_expr_node()
            if leaf_node in seen_nodes:
                continue
            seen_nodes.append(leaf_node)
            leaves.append(leaf)
            binders.extend(leaf._slot_binders)
    if not leaves:
        return None
    if len(leaves) == 1:
        return leaves[0]
    return Expr(
        BoolCombineNode(op="AND", items=tuple(seen_nodes)),
        pg_type="bool",
        slot_binders=tuple(binders),
    )


def _append_probed_filter(
    base_name: str,
    cls: type[object],
    fn: Callable[[type[object]], ExprBase | None],
    seen_funcs: set[object],
    filters: list[Callable[[type[object]], ExprBase | None]],
) -> None:
    if fn in seen_funcs:
        return
    seen_funcs.add(fn)
    probe = fn(cls)
    if probe is not None and not isinstance(probe, ExprBase):
        raise SchemaLintError(
            f"{base_name}.__default_filter__ must return pg.Expr[bool] or None, "
            f"got {type(probe).__name__}"
        )
    filters.append(fn)


def resolve_default_filters(
    cls: type[object],
) -> tuple[Callable[[type[object]], ExprBase | None], ...]:
    """Collect and validate inherited `__default_filter__` classmethods across `cls.__mro__`."""
    filters: list[Callable[[type[object]], ExprBase | None]] = []
    seen_funcs: set[object] = set()
    batches: tuple[tuple[type[object], Callable[[type[object]], ExprBase | None]], ...] = (
        collect_inherited_hook_batches(cls, "__default_filter__", allow_none_reset=True)
    )
    for base, fn in batches:
        sub_fns = table_info(base).filters if fn is _combined_default_filter else (fn,)
        for sub_fn in sub_fns:
            _append_probed_filter(base.__name__, cls, sub_fn, seen_funcs, filters)
    return tuple(filters)


def bind_default_filter_hook(
    cls: type[object],
    filters: tuple[Callable[[type[object]], ExprBase | None], ...],
) -> None:
    """Bind a combined `AND` `__default_filter__` classmethod when multiple filters apply."""
    has_shadowed_single = len(filters) == 1 and any(
        b.__dict__.get("__default_filter__", False) is None for b in cls.__mro__
    )
    if len(filters) > 1 or has_shadowed_single:
        type.__setattr__(cls, "__default_filter__", classmethod(_combined_default_filter))


def _col_gen_signature(col: ColBase, spec: _FieldSpec | None) -> tuple[object, ...] | None:
    if spec is not None and spec.generated_mode is not None:
        return ("spec", spec.generated_mode, spec.generated_expr)
    if col.generated is not None:
        return ("resolved", col.generated.mode, col.generated.expr_sql)
    return None


_COL_SIG_GETTER = attrgetter(
    "pg_type",
    "py_type",
    "pydantic_type",
    "nullable",
    "allows_infinity",
    "max_length",
    "enum_type",
    "type_decorator",
    "collation",
    "extension",
    "is_pg_interval",
    "primary_key",
    "identity",
    "unique",
    "nulls",
    "index",
    "default",
    "default_factory",
    "default_sql",
    "server_managed",
    "immutable",
    "secret",
    "comment",
    "partition_key",
    "partition_strategy",
    "is_created_at",
    "is_updated_at",
    "updated_at_ignore",
    "is_public_id",
    "is_jsonb",
    "is_logical_fk",
    "discriminator",
    "fk",
)


def col_definition_signature(col: ColBase, spec: _FieldSpec | None) -> tuple[object, ...]:
    """Return a hashable/comparable tuple capturing a column's full resolved type and spec."""
    sfk = col.self_fk
    self_fk_sig = (
        None
        if sfk is None
        else (
            sfk.self_fk_target_col,
            sfk.fk_on_delete,
            sfk.fk_defer,
            sfk.fk_auto_index,
            sfk.fk_enforced,
        )
    )
    return (*_COL_SIG_GETTER(col), type(col.default), self_fk_sig, _col_gen_signature(col, spec))
