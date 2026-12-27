"""Foreign-key metadata, alias resolution, and parent-table lookup for `Factory`."""

from dataclasses import dataclass

from pgdorm.testing._root import pgd
from pgdorm.typing import Table


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSlot:
    alias: str
    columns: tuple[str, ...]
    ref_schema: str | None
    ref_table: str
    ref_columns: tuple[str, ...]
    required: bool
    is_self: bool
    is_unique_fk: bool


def _walk_subclasses[T](root: type[T]) -> list[type[T]]:
    found: list[type[T]] = []
    stack: list[type[T]] = list(root.__subclasses__())
    while stack:
        cls = stack.pop()
        found.append(cls)
        stack.extend(cls.__subclasses__())
    return list(dict.fromkeys(found))


def _all_live_tables() -> list[type[Table]]:
    return _walk_subclasses(pgd.Table)


def _table_key(tbl: type[Table]) -> tuple[str | None, str]:
    meta = tbl.__pg_meta__
    return (meta.schema, meta.table)


def resolve_parent_table(child: type[Table], ref_schema: str | None, ref_table: str) -> type[Table]:
    child_schema = child.__pg_meta__.schema
    eff_schema = ref_schema if ref_schema is not None else child_schema
    candidates: list[type[Table]] = []
    for cls in _all_live_tables():
        meta = cls.__pg_meta__
        if meta.abstract:
            continue
        if meta.sti_root not in (None, cls):
            continue
        if meta.table == ref_table and (meta.schema == eff_schema or ref_schema is None):
            candidates.append(cls)
    if not candidates:
        raise ValueError(
            f"Cannot resolve FK parent '{eff_schema}.{ref_table}' referenced by "
            f"{child.__name__} (class may have been garbage-collected)."
        )
    if len(candidates) == 1:
        return candidates[0]
    same_mod = [c for c in candidates if c.__module__ == child.__module__]
    if same_mod:
        return same_mod[-1]
    return candidates[-1]


def is_sti_root_table(cls: type[Table]) -> bool:
    meta = cls.__pg_meta__
    if meta.sti_root is not None:
        return False
    if meta.variants:
        return True
    return any(c.is_discriminator for c in meta.columns.values())


def concrete_sti_target(parent: type[Table]) -> type[Table]:
    if not is_sti_root_table(parent):
        return parent
    variants = parent.__pg_meta__.variants
    if not variants:
        raise ValueError(
            f"STI root table {parent.__name__!r} has no concrete STI variants registered; "
            "no concrete STI variants are registered."
        )
    first = next(iter(variants.values()))
    assert issubclass(first, Table)
    return first


def _pick_fk_alias(
    col_names: tuple[str, ...],
    ref_table: str,
    existing_cols: set[str],
    used_aliases: set[str],
) -> str:
    base = col_names[0][:-3] if len(col_names) == 1 and col_names[0].endswith("_id") else ref_table
    if base not in existing_cols and base not in used_aliases:
        return base
    idx = 2
    candidate = f"{base}_rel"
    while candidate in existing_cols or candidate in used_aliases:
        candidate = f"{base}_rel_{idx}"
        idx += 1
    return candidate


def _unique_col_sets(tbl: type[Table]) -> list[frozenset[str]]:
    sets: list[frozenset[str]] = []
    meta = tbl.__pg_meta__
    cols = meta.columns
    pk_cols = frozenset(name for name, c in cols.items() if c.primary_key)
    if pk_cols:
        sets.append(pk_cols)
    for name, c in cols.items():
        if c.unique:
            sets.append(frozenset((name,)))
    for uq in meta.resolved_uniques:
        if uq.columns:
            sets.append(frozenset(uq.columns))
    return sets


def _is_fk_unique(fk_cols: tuple[str, ...], uq_sets: list[frozenset[str]]) -> bool:
    fk_set = frozenset(fk_cols)
    return any(uq <= fk_set for uq in uq_sets)


def _all_live_type_tables() -> set[tuple[str | None, str]]:
    found: set[tuple[str | None, str]] = set()
    for cls in _walk_subclasses(pgd.TypeTable):
        meta = cls.__pg_meta__
        if meta.table:
            found.add((meta.schema, meta.table))
    return found


def _is_type_table_fk(child: type[Table], ref_schema: str | None, ref_table: str) -> bool:
    eff_schema = ref_schema if ref_schema is not None else child.__pg_meta__.schema
    live_tt = _all_live_type_tables()
    return (eff_schema, ref_table) in live_tt or (
        ref_schema is None and any(t == ref_table for _, t in live_tt)
    )


def _raw_fk_entries(
    tbl: type[Table],
) -> list[tuple[tuple[str, ...], str | None, str, tuple[str, ...]]]:
    entries: list[tuple[tuple[str, ...], str | None, str, tuple[str, ...]]] = []
    meta = tbl.__pg_meta__
    for fk in meta.resolved_fks:
        if _is_type_table_fk(tbl, fk.ref_schema, fk.ref_table):
            continue
        entries.append((tuple(fk.columns), fk.ref_schema, fk.ref_table, tuple(fk.ref_columns)))
    for tfk in meta.resolved_temporal:
        if tfk.kind == "fk" and tfk.ref_table is not None:
            entries.append(
                (tuple(tfk.columns), tfk.ref_schema, tfk.ref_table, tuple(tfk.ref_columns))
            )
    return entries


def extract_fk_slots(tbl: type[Table]) -> tuple[FkSlot, ...]:
    cols = tbl.__pg_meta__.columns
    col_names_set = set(cols)
    uq_sets = _unique_col_sets(tbl)
    self_key = _table_key(tbl)
    used_aliases: set[str] = set()
    slots: list[FkSlot] = []
    seen_sigs: set[tuple[tuple[str, ...], str]] = set()

    for fk_cols, ref_schema, ref_table, ref_cols in _raw_fk_entries(tbl):
        sig = (fk_cols, ref_table)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        eff_ref_schema = ref_schema if ref_schema is not None else self_key[0]
        is_self = (eff_ref_schema, ref_table) == self_key
        required = all(not cols[c].nullable for c in fk_cols if c in cols)
        alias = _pick_fk_alias(fk_cols, ref_table, col_names_set, used_aliases)
        used_aliases.add(alias)
        slots.append(
            FkSlot(
                alias=alias,
                columns=fk_cols,
                ref_schema=ref_schema,
                ref_table=ref_table,
                ref_columns=ref_cols,
                required=required,
                is_self=is_self,
                is_unique_fk=_is_fk_unique(fk_cols, uq_sets),
            )
        )
    return tuple(slots)


def is_all_fk_unique_combo(tbl: type[Table], slots: tuple[FkSlot, ...]) -> tuple[FkSlot, ...]:
    fk_col_to_slot: dict[str, FkSlot] = {}
    for s in slots:
        for c in s.columns:
            fk_col_to_slot[c] = s
    uq_sets = _unique_col_sets(tbl)
    distinct_slots: list[FkSlot] = []
    for uq in uq_sets:
        if len(uq) > 1 and all(c in fk_col_to_slot for c in uq):
            for c in sorted(uq):
                sl = fk_col_to_slot[c]
                if sl not in distinct_slots:
                    distinct_slots.append(sl)
    return tuple(distinct_slots)


__all__ = [
    "FkSlot",
    "concrete_sti_target",
    "extract_fk_slots",
    "is_all_fk_unique_combo",
    "resolve_parent_table",
]
