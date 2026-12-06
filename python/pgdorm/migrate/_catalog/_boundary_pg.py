"""Live PostgreSQL `pg_constraint` bidirectional FK closure queries & error formatting."""

from collections.abc import Sequence
from typing import Literal

from pgdorm.migrate._catalog._boundary import CrossBoundaryFk
from pgdorm.migrate._catalog._models import MigrationError
from pgdorm.migrate._catalog._pg_catalog import PgClass, PgConstraint, PgNamespace
from pgdorm.migrate._catalog._pooler import as_int, catalog_pipeline
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.query import select
from pgdorm.runtime import Pool, Transaction


def check_desired_fk_closure(
    desired: SchemaSnapshot,
    managed_schemas: frozenset[str],
) -> tuple[CrossBoundaryFk, ...]:
    """Verify every declared FK in `desired` targets a schema inside `managed_schemas`."""
    violations: list[CrossBoundaryFk] = []
    for tbl in desired.tables.values():
        src_schema = tbl.schema or desired.schema
        for fk in tbl.foreign_keys:
            ref_schema = fk.ref_schema or src_schema
            if ref_schema not in managed_schemas:
                violations.append(
                    CrossBoundaryFk(
                        constraint_name=fk.name,
                        source_schema=src_schema,
                        source_table=tbl.name,
                        target_schema=ref_schema,
                        target_table=fk.ref_table,
                        direction="outward",
                    )
                )
    return tuple(
        sorted(
            violations,
            key=lambda v: (v.direction, v.source_schema, v.source_table, v.constraint_name),
        )
    )


def format_fk_closure_error(
    violations: Sequence[CrossBoundaryFk],
    managed_schemas: Sequence[str],
) -> str:
    managed_label = ", ".join(repr(s) for s in sorted(set(managed_schemas)))
    lines = [
        f"Closed-world FK boundary violation for managed schema(s) [{managed_label}] "
        "(cross-boundary FKs are forbidden with zero waiver):"
    ]
    for v in violations:
        if v.direction == "outward":
            lines.append(
                f"  - [OUTWARD] FK {v.constraint_name!r} on {v.source_schema}.{v.source_table} "
                f"references unmanaged table {v.target_schema}.{v.target_table}"
            )
        else:
            lines.append(
                f"  - [INWARD] FK {v.constraint_name!r} on unmanaged table "
                f"{v.source_schema}.{v.source_table} references managed table "
                f"{v.target_schema}.{v.target_table}"
            )
    return "\n".join(lines)


async def find_live_cross_boundary_fks(
    conn: Pool | Transaction,
    managed_schemas: Sequence[str],
) -> tuple[CrossBoundaryFk, ...]:
    """Query `pg_constraint` for any outward or inward FK crossing `managed_schemas`."""
    managed = tuple(dict.fromkeys(managed_schemas))
    if not managed:
        return ()
    rel_rows = await conn.all(
        select(PgClass)
        .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname)
        .join(PgNamespace)
        .where(PgNamespace.nspname.in_any(list(managed)) & PgClass.relkind.in_any(["r", "p"]))
    )
    if not rel_rows:
        return ()

    managed_by_oid = {as_int(r[0]): (str(r[1]), str(r[2])) for r in rel_rows}
    managed_oids = sorted(managed_by_oid)
    con_rows = await conn.all(
        select(PgConstraint)
        .columns(PgConstraint.conname, PgConstraint.conrelid, PgConstraint.confrelid)
        .where(
            (PgConstraint.contype == "f")
            & (PgConstraint.conparentid == 0)
            & (
                PgConstraint.conrelid.in_any(managed_oids)
                | PgConstraint.confrelid.in_any(managed_oids)
            )
        )
        .order_by(PgConstraint.conname.asc())
    )
    cross_raw: list[tuple[str, int, int, Literal["outward", "inward"]]] = []
    ext_oids: set[int] = set()
    for conname_r, src_oid_r, ref_oid_r in con_rows:
        src_oid, ref_oid = as_int(src_oid_r), as_int(ref_oid_r)
        src_in, ref_in = src_oid in managed_by_oid, ref_oid in managed_by_oid
        if src_in and not ref_in:
            cross_raw.append((str(conname_r), src_oid, ref_oid, "outward"))
            ext_oids.add(ref_oid)
        elif ref_in and not src_in:
            cross_raw.append((str(conname_r), src_oid, ref_oid, "inward"))
            ext_oids.add(src_oid)

    if not cross_raw:
        return ()

    async with catalog_pipeline(conn) as pipe:
        h_ext = pipe.add(
            select(PgClass)
            .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname)
            .join(PgNamespace)
            .where(PgClass.oid.in_any(sorted(ext_oids)))
        )
    all_by_oid = {**managed_by_oid, **{as_int(r[0]): (str(r[1]), str(r[2])) for r in h_ext.all()}}
    violations = [
        CrossBoundaryFk(
            constraint_name=cname,
            source_schema=all_by_oid[src_oid][0],
            source_table=all_by_oid[src_oid][1],
            target_schema=all_by_oid[ref_oid][0],
            target_table=all_by_oid[ref_oid][1],
            direction=direction,
        )
        for cname, src_oid, ref_oid, direction in cross_raw
        if src_oid in all_by_oid and ref_oid in all_by_oid
    ]
    return tuple(
        sorted(
            violations,
            key=lambda v: (v.direction, v.source_schema, v.source_table, v.constraint_name),
        )
    )


async def enforce_closed_world_fks(
    conn: Pool | Transaction,
    managed_schemas: Sequence[str],
    *,
    desired: SchemaSnapshot | None = None,
    skip_live_check: bool = False,
) -> None:
    """Enforce strict bidirectional FK closure with zero waiver escape hatch."""
    managed_set = frozenset(managed_schemas)
    violations: list[CrossBoundaryFk] = []
    if desired is not None:
        violations.extend(check_desired_fk_closure(desired, managed_set))
    live_violations = (
        () if skip_live_check else await find_live_cross_boundary_fks(conn, managed_schemas)
    )
    seen = {(v.direction, v.source_schema, v.source_table, v.constraint_name) for v in violations}
    for v in live_violations:
        key = (v.direction, v.source_schema, v.source_table, v.constraint_name)
        if key not in seen:
            seen.add(key)
            violations.append(v)
    if violations:
        raise MigrationError(format_fk_closure_error(violations, managed_schemas))
