"""Deterministic cross-process 64-bit SQL shape hashing."""

import hashlib
from collections.abc import Sequence


def compute_shape_hash(
    sql: str,
    param_types: Sequence[str],
    *,
    custom_tags: Sequence[str] = (),
) -> int:
    """Compute a deterministic 64-bit unsigned integer shape hash.

    Includes canonical SQL, parameter PostgreSQL type names, and any explicit
    custom-type tags so distinct custom types (e.g., ``citext`` vs ``ltree``)
    never collide in prepared statement caches or coverage reports.
    """
    h = hashlib.sha256()
    h.update(b"pgdorm-shape-v1\x00")
    h.update(sql.encode("utf-8"))
    h.update(b"\x00types:")
    for ptype in param_types:
        h.update(ptype.encode("utf-8"))
        h.update(b"\x1f")
    if custom_tags:
        h.update(b"\x00custom:")
        for tag in custom_tags:
            h.update(tag.encode("utf-8"))
            h.update(b"\x1f")
    return int.from_bytes(h.digest()[:8], "big")
