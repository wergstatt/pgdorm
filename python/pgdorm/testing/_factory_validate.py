"""Input validation and override-resolution helpers for `pgdorm.testing.Factory`."""

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable

from pgdorm.testing._factory_graph import FkSlot, is_sti_root_table, resolve_parent_table
from pgdorm.testing._root import pgd
from pgdorm.typing import ColBase, Table

type _BatchSpec = int | Sequence[Mapping[str, object]]


class _InsertExecutor(Protocol):
    async def insert[R: Table](self, row: R) -> R: ...
    async def insert_many[R: Table](self, rows: Sequence[R]) -> list[R]: ...


@runtime_checkable
class _HasTransaction(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[_InsertExecutor]: ...


def validate_target_table(table: object) -> type[Table]:
    if isinstance(table, type) and issubclass(table, pgd.TypeTable):
        raise TypeError(
            f"make_factory() cannot target TypeTable {table.__name__!r}; "
            "TypeTable rows are fixed lookup seeds."
        )
    if not (isinstance(table, type) and issubclass(table, pgd.Table) and table is not pgd.Table):
        raise TypeError(f"make_factory() expects a concrete pg.Table subclass, got {table!r}")
    if table.__pg_meta__.abstract:
        raise TypeError(f"make_factory() cannot target abstract table {table.__name__!r}.")
    if is_sti_root_table(table):
        variants = table.__pg_meta__.variants
        names = ", ".join(sorted(c.__name__ for c in variants.values()))
        hint = f" (try a concrete variant: {names})" if names else ""
        raise TypeError(f"make_factory() cannot target STI root table {table.__name__!r}{hint}.")
    return table


def validate_use_arg(use: Table | Sequence[Table]) -> dict[type[Table], Table]:
    if isinstance(use, pgd.Table):
        items: Sequence[object] = (use,)
    elif isinstance(use, Sequence) and not isinstance(use, (str, bytes, bytearray)):
        items = use
    else:
        raise TypeError(
            f"use= expects a pg.Table or sequence of pg.Table, got {type(use).__name__}"
        )
    by_table: dict[type[Table], Table] = {}
    for entry in items:
        if not isinstance(entry, pgd.Table):
            raise TypeError(f"use= entries must be pg.Table instances, got {type(entry).__name__}")
        cls = type(entry)
        if cls in by_table:
            raise ValueError(f"Duplicate parent table {cls.__name__!r} in use=.")
        by_table[cls] = entry
        sti_root = cls.__pg_meta__.sti_root
        if isinstance(sti_root, type) and issubclass(sti_root, pgd.Table):
            by_table[sti_root] = entry
    return by_table


def validate_batch_spec(count_or_rows: _BatchSpec) -> list[dict[str, object]]:
    if isinstance(count_or_rows, bool):
        raise TypeError("Expected non-negative int or sequence of mappings, got bool.")
    if isinstance(count_or_rows, int):
        if count_or_rows < 0:
            raise ValueError(f"Expected non-negative int, got {count_or_rows}.")
        return [{} for _ in range(count_or_rows)]
    if isinstance(count_or_rows, Sequence) and not isinstance(
        count_or_rows, (str, bytes, bytearray)
    ):
        rows: list[dict[str, object]] = []
        for item in count_or_rows:
            if not isinstance(item, Mapping):
                raise TypeError(f"Per-row overrides must be Mapping, got {type(item).__name__}.")
            rows.append(dict(item))
        return rows
    raise TypeError(
        f"Expected non-negative int or sequence of mappings, got {type(count_or_rows).__name__}."
    )


def extract_parent_fk_vals(table: type[Table], slot: FkSlot, parent: Table) -> dict[str, object]:
    p_cls = type(parent)
    expected = resolve_parent_table(table, slot.ref_schema, slot.ref_table)
    p_root = p_cls.__pg_meta__.sti_root
    if p_cls is not expected and p_root is not expected:
        raise TypeError(
            f"{slot.alias}= expects a {slot.ref_table!r} Table instance, got {p_cls.__name__}."
        )
    vals: dict[str, object] = {}
    for col_name, ref_col in zip(slot.columns, slot.ref_columns, strict=True):
        val = getattr(parent, ref_col, None)
        if val is None:
            raise ValueError(
                f"Parent {p_cls.__name__}.{ref_col} is None; persist the parent row before "
                f"passing {slot.alias}=."
            )
        vals[col_name] = val
    return vals


def assign_col(
    table: type[Table], assigned: dict[str, object], col: str, val: object, source: str
) -> None:
    if col in assigned and assigned[col] != val:
        raise ValueError(
            f"Conflicting value for {table.__name__}.{col}: "
            f"{assigned[col]!r} vs {val!r} ({source})."
        )
    assigned[col] = val


def _clear_nullable_fk_cols(table: type[Table], slot: FkSlot, assigned: dict[str, object]) -> None:
    if slot.required:
        raise ValueError(f"{table.__name__}.{slot.alias} is non-nullable and cannot be None.")
    cols = table.__pg_meta__.columns
    for col in slot.columns:
        col_obj = cols.get(col)
        if col_obj is None or col_obj.nullable:
            assigned[col] = None


def apply_fk_alias_override(
    table: type[Table],
    slot: FkSlot,
    val: object,
    assigned: dict[str, object],
    nested_dicts: dict[FkSlot, dict[str, object]],
    *,
    allow_nested_dicts: bool,
) -> None:
    if val is None:
        _clear_nullable_fk_cols(table, slot, assigned)
        return
    if isinstance(val, pgd.Table):
        for col, fval in extract_parent_fk_vals(table, slot, val).items():
            assign_col(table, assigned, col, fval, f"{slot.alias}=")
        return
    if isinstance(val, Mapping):
        if not allow_nested_dicts:
            raise TypeError(
                f"build() does not support nested dict override {slot.alias}={val!r}; "
                "use await factory(pool, ...) to create parent rows."
            )
        nested_dicts[slot] = dict(val)
        return
    col_hint = f"; did you mean {slot.columns[0]!r}={val!r}?" if len(slot.columns) == 1 else ""
    raise TypeError(
        f"{slot.alias}= expects a {slot.ref_table!r} Table instance, "
        f"got {type(val).__name__}{col_hint}"
    )


def apply_use_parents(
    table: type[Table],
    slots: tuple[FkSlot, ...],
    combined: Mapping[str, object],
    use_map: dict[type[Table], Table],
    assigned: dict[str, object],
    nested_dicts: dict[FkSlot, dict[str, object]],
) -> None:
    for slot in slots:
        if slot.is_self or slot in nested_dicts or slot.alias in combined:
            continue
        parent_cls = resolve_parent_table(table, slot.ref_schema, slot.ref_table)
        parent_row = use_map.get(parent_cls)
        if parent_row is None or all(c in assigned for c in slot.columns):
            continue
        for col, fval in extract_parent_fk_vals(table, slot, parent_row).items():
            assigned.setdefault(col, fval)


def should_skip_auto_col(col: ColBase) -> bool:
    return (
        col.generated is not None
        or (col.primary_key and col.identity)
        or col.default is not pgd.UNSET
        or col.default_factory is not None
        or col.default_sql is not None
        or bool(col.server_managed)
        or bool(col.is_public_id)
        or bool(col.nullable)
    )


def validate_factories_arg[F](
    factories: Mapping[type[Table], object] | None, factory_cls: type[F]
) -> dict[type[Table], F]:
    out: dict[type[Table], F] = {}
    if factories is None:
        return out
    for k, v in factories.items():
        if not (isinstance(k, type) and issubclass(k, pgd.Table) and k is not pgd.Table):
            raise TypeError(f"factories= keys must be concrete Table classes, got {k!r}")
        if not isinstance(v, factory_cls):
            raise TypeError(f"factories= values must be Factory instances, got {v!r}")
        out[k] = v
    return out


__all__ = [
    "_BatchSpec",
    "_HasTransaction",
    "_InsertExecutor",
    "apply_fk_alias_override",
    "apply_use_parents",
    "assign_col",
    "extract_parent_fk_vals",
    "should_skip_auto_col",
    "validate_batch_spec",
    "validate_factories_arg",
    "validate_target_table",
    "validate_use_arg",
]
