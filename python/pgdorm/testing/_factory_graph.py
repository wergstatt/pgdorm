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


def _all_live_tables() -> list[type[Table]]:
    found: list[type[Table]] = []
    stack: list[type[Table]] = list(pgd.Table.__subclasses__())
    seen: set[type[Table]] = set()
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        if not issubclass(cls, pgd.TypeTable):
            found.append(cls)
        stack.extend(cls.__subclasses__())
    return found


def _table_key(tbl: type[Table]) -> tuple[str | None, str]:
    return (getattr(tbl, "__pg_schema__", None), str(tbl.__pg_table__))


def resolve_parent_table(child: type[Table], ref_schema: str | None, ref_table: str) -> type[Table]:
    child_schema = getattr(child, "__pg_schema__", None)
    eff_schema = ref_schema if ref_schema is not None else child_schema
    candidates: list[type[Table]] = []
    for cls in _all_live_tables():
        if getattr(cls, "__pg_abstract__", False):
            continue
        if getattr(cls, "__pg_sti_root__", None) not in (None, cls):
            continue
        c_schema, c_table = _table_key(cls)
        if c_table == ref_table and (c_schema == eff_schema or ref_schema is None):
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
    if getattr(cls, "__pg_sti_root__", None) is not None:
        return False
    if getattr(cls, "__pg_variants__", None):
        return True
    if getattr(cls, "__pg_discriminator_col__", None) is not None:
        return True
    cols: dict[str, object] = getattr(cls, "__pg_columns__", {})
    return any(
        getattr(c, "is_discriminator", False) or getattr(c, "discriminator", False)
        for c in cols.values()
    )


def concrete_sti_target(parent: type[Table]) -> type[Table]:
    if not is_sti_root_table(parent):
        return parent
    variants: dict[object, type[Table]] = getattr(parent, "__pg_variants__", None) or {}
    if not variants:
        raise ValueError(
            f"STI root table {parent.__name__!r} has no concrete STI variants registered; "
            "no concrete STI variants are registered."
        )
    return next(iter(variants.values()))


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
    cols: dict[str, object] = getattr(tbl, "__pg_columns__", {})
    pk_cols = frozenset(name for name, c in cols.items() if getattr(c, "primary_key", False))
    if pk_cols:
        sets.append(pk_cols)
    for name, c in cols.items():
        if getattr(c, "unique", False):
            sets.append(frozenset((name,)))
    for uq in getattr(tbl, "__pg_resolved_uniques__", ()):
        ucols = getattr(uq, "columns", ())
        if ucols:
            sets.append(frozenset(ucols))
    return sets


def _is_fk_unique(fk_cols: tuple[str, ...], uq_sets: list[frozenset[str]]) -> bool:
    fk_set = frozenset(fk_cols)
    return any(uq <= fk_set for uq in uq_sets)


def _all_live_type_tables() -> set[tuple[str | None, str]]:
    found: set[tuple[str | None, str]] = set()
    stack: list[type[object]] = list(pgd.TypeTable.__subclasses__())
    seen: set[type[object]] = set()
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        tbl_name = getattr(cls, "__pg_table__", None)
        if isinstance(tbl_name, str) and tbl_name:
            found.add((getattr(cls, "__pg_schema__", None), tbl_name))
        stack.extend(cls.__subclasses__())
    return found


def _col_fk_target(col: object) -> object:
    target = getattr(col, "fk_target", None)
    if target is not None:
        return target
    fk_spec = getattr(col, "fk", None)
    return getattr(fk_spec, "target", None) if fk_spec is not None else None


def _is_type_table_fk(child: type[Table], fk: object) -> bool:
    cols: dict[str, object] = getattr(child, "__pg_columns__", {})
    for col_name in getattr(fk, "columns", ()):
        target = _col_fk_target(cols.get(col_name))
        if isinstance(target, type) and issubclass(target, pgd.TypeTable):
            return True
    ref_table = getattr(fk, "ref_table", None)
    if not isinstance(ref_table, str):
        return False
    ref_schema = getattr(fk, "ref_schema", None)
    eff_schema = ref_schema if ref_schema is not None else getattr(child, "__pg_schema__", None)
    live_tt = _all_live_type_tables()
    return (eff_schema, ref_table) in live_tt or (
        ref_schema is None and any(t == ref_table for _, t in live_tt)
    )


def _raw_fk_entries(
    tbl: type[Table],
) -> list[tuple[tuple[str, ...], str | None, str, tuple[str, ...]]]:
    entries: list[tuple[tuple[str, ...], str | None, str, tuple[str, ...]]] = []
    for fk in getattr(tbl, "__pg_resolved_fks__", ()):
        if _is_type_table_fk(tbl, fk):
            continue
        entries.append(
            (
                tuple(fk.columns),
                getattr(fk, "ref_schema", None),
                str(fk.ref_table),
                tuple(fk.ref_columns),
            )
        )
    for tfk in getattr(tbl, "__pg_resolved_temporal__", ()):
        if getattr(tfk, "kind", None) == "fk" or hasattr(tfk, "ref_table"):
            entries.append(
                (
                    tuple(tfk.columns),
                    getattr(tfk, "ref_schema", None),
                    str(tfk.ref_table),
                    tuple(tfk.ref_columns),
                )
            )
    return entries


def extract_fk_slots(tbl: type[Table]) -> tuple[FkSlot, ...]:
    cols: dict[str, object] = getattr(tbl, "__pg_columns__", {})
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
        required = all(not getattr(cols[c], "nullable", True) for c in fk_cols if c in cols)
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
