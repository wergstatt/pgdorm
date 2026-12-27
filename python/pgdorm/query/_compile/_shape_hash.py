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
    types_part = f"{'\x1f'.join(param_types)}\x1f" if param_types else ""
    if custom_tags:
        payload = (
            f"pgdorm-shape-v1\x00{sql}\x00types:{types_part}"
            f"\x00custom:{'\x1f'.join(custom_tags)}\x1f"
        )
    else:
        payload = f"pgdorm-shape-v1\x00{sql}\x00types:{types_part}"
    return int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big")
