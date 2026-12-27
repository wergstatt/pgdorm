"""WeakKeyDictionary metadata caches for `Create[T]` and `Patch[T]` DTOs."""

from weakref import WeakKeyDictionary

from pgdorm.model._rules import table_info

_CREATE_FIELDS_CACHE: WeakKeyDictionary[type[object], frozenset[str]] = WeakKeyDictionary()
_PATCH_META_CACHE: WeakKeyDictionary[type[object], tuple[frozenset[str], dict[str, int]]] = (
    WeakKeyDictionary()
)


def invalidate_dto_caches(table_cls: type[object]) -> None:
    if table_cls in _CREATE_FIELDS_CACHE:
        del _CREATE_FIELDS_CACHE[table_cls]
    if table_cls in _PATCH_META_CACHE:
        del _PATCH_META_CACHE[table_cls]


def create_fields_for(table_cls: type[object]) -> frozenset[str]:
    cached = _CREATE_FIELDS_CACHE.get(table_cls)
    if cached is not None:
        return cached
    meta = table_info(table_cls)
    if meta.abstract:
        raise TypeError(f"Cannot build Create DTO for abstract mixin {table_cls.__name__}.")
    fields = frozenset(
        name
        for name, col in meta.columns.items()
        if not col.server_managed and col.generated is None
    )
    _CREATE_FIELDS_CACHE[table_cls] = fields
    return fields


def patch_meta_for(table_cls: type[object]) -> tuple[frozenset[str], dict[str, int]]:
    cached = _PATCH_META_CACHE.get(table_cls)
    if cached is not None:
        return cached
    meta = table_info(table_cls)
    if meta.abstract:
        raise TypeError(f"Cannot build Patch DTO for abstract mixin {table_cls.__name__}.")
    writable = frozenset(
        name
        for name, col in meta.columns.items()
        if not col.immutable and not col.server_managed and col.generated is None
    )
    col_bits = meta.col_bits
    bits = {name: col_bits.get(name, 1 << idx) for idx, name in enumerate(sorted(writable))}
    res = (writable, bits)
    _PATCH_META_CACHE[table_cls] = res
    return res


__all__ = [
    "_CREATE_FIELDS_CACHE",
    "_PATCH_META_CACHE",
    "create_fields_for",
    "invalidate_dto_caches",
    "patch_meta_for",
]
