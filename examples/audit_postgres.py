# /// script
# requires-python = ">=3.15"
# dependencies = ["pgdorm", "testcontainers[postgres]"]
# ///
"""Read-only PostgreSQL Hygiene Auditor powered by pgdorm's typed catalog introspector.

Connects to DATABASE_URL (or --dsn) in strictly read-only mode and reports common schema hazards:
unindexed foreign keys, tables missing primary keys, nullable UNIQUE constraints without
NULLS NOT DISTINCT, naive TIMESTAMP WITHOUT TIME ZONE columns, unvalidated constraints, and
RLS-enabled tables with zero policies.

With no DATABASE_URL/--dsn, boots a throwaway Docker PostgreSQL 19 demo schema automatically.
"""

import argparse
import asyncio
import os
from dataclasses import dataclass

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from pgdorm.testing import PG19_IMAGE, postgres_container

_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema", "pg_toast"})


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    target: str
    detail: str


def _is_indexed_prefix(cols: tuple[str, ...], table: pgm.TableSnapshot) -> bool:
    n = len(cols)
    pk = table.pk_columns()
    if len(pk) >= n and pk[:n] == cols:
        return True
    if any(len(idx.columns) >= n and idx.columns[:n] == cols for idx in table.indexes):
        return True
    return any(len(uq.columns) >= n and uq.columns[:n] == cols for uq in table.unique_constraints)


def _audit_fks(fqn: str, table: pgm.TableSnapshot) -> list[Finding]:
    out: list[Finding] = []
    for fk in table.foreign_keys:
        if not _is_indexed_prefix(fk.columns, table):
            cols = ", ".join(fk.columns)
            out.append(
                Finding(
                    "UNINDEXED_FK",
                    f"{fqn}({cols})",
                    f"FK {fk.name} -> {fk.ref_table} lacks a leading index",
                )
            )
        if not fk.validated:
            out.append(Finding("UNVALIDATED_FK", fqn, f"FK {fk.name} is NOT VALID"))
    return out


def _audit_constraints(fqn: str, table: pgm.TableSnapshot) -> list[Finding]:
    col_map = table.column_map()
    out: list[Finding] = []
    for uq in table.unique_constraints:
        has_nullable = any(
            (c := col_map.get(name)) is not None and c.nullable for name in uq.columns
        )
        if not uq.nulls_not_distinct and has_nullable:
            cols = ", ".join(uq.columns)
            out.append(
                Finding(
                    "NULLABLE_UNIQUE",
                    f"{fqn}({cols})",
                    f"UNIQUE {uq.name} allows duplicate NULLs (missing NULLS NOT DISTINCT)",
                )
            )
    for chk in table.checks:
        if not chk.validated:
            out.append(Finding("UNVALIDATED_CHECK", fqn, f"CHECK {chk.name} is NOT VALID"))
    return out


def _audit_columns(fqn: str, table: pgm.TableSnapshot) -> list[Finding]:
    out: list[Finding] = []
    for col in table.columns:
        if col.pg_type.lower() == "timestamp without time zone":
            out.append(
                Finding(
                    "NAIVE_TIMESTAMP",
                    f"{fqn}.{col.name}",
                    "uses TIMESTAMP WITHOUT TIME ZONE instead of TIMESTAMPTZ",
                )
            )
        if not col.not_null_validated:
            out.append(
                Finding("UNVALIDATED_NN", f"{fqn}.{col.name}", "NOT NULL constraint is NOT VALID")
            )
    return out


def _audit_table(schema: str, table: pgm.TableSnapshot) -> list[Finding]:
    fqn = f"{schema}.{table.name}"
    out: list[Finding] = []
    if not table.pk_columns():
        out.append(Finding("MISSING_PK", fqn, "table has no primary key"))
    out.extend(_audit_fks(fqn, table))
    out.extend(_audit_constraints(fqn, table))
    out.extend(_audit_columns(fqn, table))
    if table.rls_enabled and not table.policies:
        out.append(
            Finding(
                "RLS_NO_POLICIES",
                fqn,
                "ROW LEVEL SECURITY enabled with 0 policies (denies non-owner access)",
            )
        )
    return out


async def _discover_schemas(pool: pg.Pool) -> list[str]:
    rows = await pool.all(
        pg.select(pgm.PgNamespace)
        .columns(pgm.PgNamespace.nspname)
        .order_by(pgm.PgNamespace.nspname.asc())
    )
    return [
        str(name)
        for (name,) in rows
        if str(name) not in _SYSTEM_SCHEMAS and not str(name).startswith("pg_")
    ]


async def audit_database(dsn: str, schemas: list[str] | None = None) -> list[Finding]:
    async with await pg.Pool.connect(dsn) as pool:
        target_schemas = schemas or await _discover_schemas(pool)
        findings: list[Finding] = []
        total_tables = 0
        for schema in target_schemas:
            snap = await pgm.introspect_schema(pool, schema)
            total_tables += len(snap.tables)
            for table in snap.tables.values():
                findings.extend(_audit_table(schema, table))

    print(
        f"PostgreSQL Hygiene Report — {len(target_schemas)} schema(s), "
        f"{total_tables} table(s), {len(findings)} finding(s)"
    )
    if not findings:
        print("  OK: zero schema hygiene hazards detected.")
        return findings
    for item in findings:
        print(f"  [{item.code:<18}] {item.target} — {item.detail}")
    return findings


async def _seed_demo_hazards(dsn: str) -> None:
    """Create a throwaway schema with intentional hazards for zero-config demonstration."""

    class Account(pg.Table, schema="audit_demo"):
        account_id: Col[int] = pg.pk()
        invite_code: Col[str | None] = pg.col(default=None, unique=pg.enums.UniqueNulls.DISTINCT)

    class Invoice(pg.Table, schema="audit_demo"):
        invoice_id: Col[int] = pg.pk()
        account_id: Col[int] = pg.fk(
            Account,
            on_delete=pg.enums.OnDelete.CASCADE,
            options=pg.FkOptions(auto_index=False),
        )

    reg = pg.Registry(Account, Invoice)
    async with await pg.Pool.connect(dsn) as pool:
        await pool.drop_schema("audit_demo", cascade=True)
        await pool.create_schema("audit_demo")
        await pool.create_all(reg)
        await pgm.apply_ddl(
            pool,
            pgm.AddColumn(
                table="audit_demo.account",
                column=pgm.ColumnSnapshot(
                    name="created_at",
                    pg_type="timestamp without time zone",
                    nullable=True,
                ),
            ),
        )
        await pgm.apply_ddl(pool, pgm.EnableRls(table="audit_demo.invoice"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only PostgreSQL Hygiene Auditor.")
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN.")
    parser.add_argument(
        "--schema",
        action="append",
        dest="schemas",
        help="Schema(s) to audit (repeatable; default: all user schemas).",
    )
    args = parser.parse_args()
    if args.dsn:
        asyncio.run(audit_database(args.dsn, schemas=args.schemas))
        return
    print("No DATABASE_URL/--dsn provided; running against a throwaway Docker PG 19 demo schema...")
    with postgres_container(image=PG19_IMAGE) as pg_ctr:
        host, port = pg_ctr.get_container_host_ip(), pg_ctr.get_exposed_port(5432)
        dsn = f"postgresql://{pg_ctr.username}:{pg_ctr.password}@{host}:{port}/{pg_ctr.dbname}"
        asyncio.run(_seed_demo_hazards(dsn))
        asyncio.run(audit_database(dsn, schemas=["audit_demo"]))


if __name__ == "__main__":
    main()
