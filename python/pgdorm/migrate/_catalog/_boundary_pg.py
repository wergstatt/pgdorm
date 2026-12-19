"""Live PostgreSQL `pg_constraint` bidirectional FK closure queries & error formatting."""

from collections.abc import Sequence

from pgdorm.migrate._catalog._boundary import CrossBoundaryFk
from pgdorm.migrate._catalog._models import MigrationError
from pgdorm.migrate._catalog._pg_catalog import PgClass, PgConstraint, PgNamespace
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.query import ResultRow, Select, select
from pgdorm.runtime import ReadPool, Transaction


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


def cross_boundary_fk_query(managed_schemas: Sequence[str]) -> Select[ResultRow] | None:
    """Build a 1-RTT self-join query returning only FKs crossing `managed_schemas`."""
    managed = list(dict.fromkeys(managed_schemas))
    if not managed:
        return None
    src_cls = PgClass.alias("src_cls")
    src_ns = PgNamespace.alias("src_ns")
    ref_cls = PgClass.alias("ref_cls")
    ref_ns = PgNamespace.alias("ref_ns")
    return (
        select(PgConstraint)
        .columns(
            PgConstraint.conname,
            src_ns.nspname,
            src_cls.relname,
            ref_ns.nspname,
            ref_cls.relname,
        )
        .join(src_cls, on=PgConstraint.conrelid == src_cls.oid)
        .join(src_ns, on=src_cls.relnamespace == src_ns.oid)
        .join(ref_cls, on=PgConstraint.confrelid == ref_cls.oid)
        .join(ref_ns, on=ref_cls.relnamespace == ref_ns.oid)
        .where(
            (PgConstraint.conparentid == 0)
            & (
                (src_ns.nspname.in_any(managed) & ~ref_ns.nspname.in_any(managed))
                | (ref_ns.nspname.in_any(managed) & ~src_ns.nspname.in_any(managed))
            )
        )
        .order_by(PgConstraint.conname.asc())
    )


def parse_cross_boundary_fk_rows(
    rows: Sequence[ResultRow],
    managed_schemas: Sequence[str],
) -> tuple[CrossBoundaryFk, ...]:
    """Decode rows from `cross_boundary_fk_query` into sorted `CrossBoundaryFk` violations."""
    managed_set = frozenset(managed_schemas)
    violations = [
        CrossBoundaryFk(
            constraint_name=str(cname),
            source_schema=str(src_sch),
            source_table=str(src_tbl),
            target_schema=str(ref_sch),
            target_table=str(ref_tbl),
            direction="outward" if str(src_sch) in managed_set else "inward",
        )
        for cname, src_sch, src_tbl, ref_sch, ref_tbl in rows
    ]
    return tuple(
        sorted(
            violations,
            key=lambda v: (v.direction, v.source_schema, v.source_table, v.constraint_name),
        )
    )


async def find_live_cross_boundary_fks(
    conn: ReadPool | Transaction,
    managed_schemas: Sequence[str],
) -> tuple[CrossBoundaryFk, ...]:
    """Query `pg_constraint` for any outward or inward FK crossing `managed_schemas`."""
    query = cross_boundary_fk_query(managed_schemas)
    if query is None:
        return ()
    rows = await conn.all(query)
    return parse_cross_boundary_fk_rows(rows, managed_schemas)


def raise_if_fk_violations(
    managed_schemas: Sequence[str],
    *,
    desired: SchemaSnapshot | None = None,
    live_violations: Sequence[CrossBoundaryFk] = (),
) -> None:
    """Merge desired + live cross-boundary FK violations and raise `MigrationError` if any."""
    managed_set = frozenset(managed_schemas)
    violations: list[CrossBoundaryFk] = []
    if desired is not None:
        violations.extend(check_desired_fk_closure(desired, managed_set))
    seen = {(v.direction, v.source_schema, v.source_table, v.constraint_name) for v in violations}
    for v in live_violations:
        key = (v.direction, v.source_schema, v.source_table, v.constraint_name)
        if key not in seen:
            seen.add(key)
            violations.append(v)
    if violations:
        raise MigrationError(format_fk_closure_error(violations, managed_schemas))


async def enforce_closed_world_fks(
    conn: ReadPool | Transaction,
    managed_schemas: Sequence[str],
    *,
    desired: SchemaSnapshot | None = None,
    skip_live_check: bool = False,
) -> None:
    """Enforce strict bidirectional FK closure with zero waiver escape hatch."""
    live_violations = (
        () if skip_live_check else await find_live_cross_boundary_fks(conn, managed_schemas)
    )
    raise_if_fk_violations(managed_schemas, desired=desired, live_violations=live_violations)
