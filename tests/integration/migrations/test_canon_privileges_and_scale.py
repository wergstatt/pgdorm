"""Live PostgreSQL tests for canonicalization privileges, failure safety, and large schemas."""

import importlib
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

canon_mod = importlib.import_module("pgdorm.migrate._catalog._canon")

pytestmark = pytest.mark.integration


def _dsn_as_role(dsn: str, role: str, password: str) -> str:
    parts = urlsplit(dsn)
    host_port = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, f"{role}:{password}@{host_port}", parts.path, parts.query, ""))


def _load_checked_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mod_name: str) -> Any:
    (tmp_path / f"{mod_name}.py").write_text(
        "import pgdorm as pgd\n\n"
        'class Widget(pgd.Table, schema="public"):\n'
        "    widget_id: pgd.Col[int] = pgd.pk()\n"
        "    name: pgd.Col[str]\n"
        "    active: pgd.Col[bool] = pgd.col(default=True)\n\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (\n"
        "            pgd.Check(cls.name != ''),\n"
        "            pgd.Index(cls.name, where=cls.active),\n"
        "        )\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(mod_name)


async def test_missing_temporary_privilege_raises_clear_error_instead_of_false_diff(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = "canon_temp_priv_widget_mod"
    role = f"no_temp_{uuid4().hex[:8]}"
    pw = "test_secret_pw"
    db_name = urlsplit(pg_db.dsn).path.lstrip("/")
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        mod = _load_checked_model(tmp_path, monkeypatch, mod_name)
        tables = (mod.Widget,)

        # Create the schema as admin first so models and DB are identical
        await pgdm.sync_schema(pg_db, tables, title="init_widget")
        canon_mod._TABLE_CANON_CACHE.clear()

        # Create a role that owns the table/schema but lacks TEMPORARY on the database
        load_sql_schema(
            pg_db,
            pg_info,
            dedent(
                f"""\
                CREATE ROLE "{role}" LOGIN PASSWORD '{pw}';
                REVOKE TEMPORARY ON DATABASE "{db_name}" FROM PUBLIC;
                GRANT CONNECT ON DATABASE "{db_name}" TO "{role}";
                GRANT USAGE, CREATE ON SCHEMA public TO "{role}";
                GRANT USAGE ON SCHEMA _pgdm TO "{role}";
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA _pgdm TO "{role}";
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA _pgdm TO "{role}";
                ALTER TABLE public.widget OWNER TO "{role}";
                """
            ),
        )

        role_dsn = _dsn_as_role(pg_db.dsn, role, pw)
        pool = await pgd.Pool.connect(role_dsn, max_size=2)
        try:
            with pytest.raises(
                pgdm.MigrationError, match=r"42501.*TEMPORARY privilege on the database"
            ):
                await pgdm.plan_migration(pool, tables)

            with pytest.raises(
                pgdm.MigrationError, match=r"42501.*TEMPORARY privilege on the database"
            ):
                await pgdm.sync_schema(pool, tables, title="should_fail")

            # Direct canonicalization also fails loudly with 42501 (used by drift/render/squash)
            desired = pgdm.snapshot_from_tables(*tables)
            with pytest.raises(
                pgdm.MigrationError, match=r"42501.*TEMPORARY privilege on the database"
            ):
                await pgdm.canonicalize_snapshot_with_pg(pool, desired)
        finally:
            await pool.close()
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()
        sys.modules.pop(mod_name, None)


async def test_canonicalize_twelve_hundred_tables_batches_and_caches(pg_db: TestDB) -> None:
    canon_mod._TABLE_CANON_CACHE.clear()
    try:
        tables: dict[str, pgdm.TableSnapshot] = {}
        for i in range(1200):
            tname = f"entity_{i:04d}"
            tables[tname] = pgdm.TableSnapshot(
                name=tname,
                schema="public",
                columns=(
                    pgdm.ColumnSnapshot(
                        name=f"{tname}_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=False),
                    pgdm.ColumnSnapshot(
                        name="active", pg_type="boolean", nullable=False, default_sql="true"
                    ),
                ),
                primary_key_columns=(f"{tname}_id",),
                checks=(pgdm.CheckSnapshot(name=f"ck_{tname}_label", expr_sql="label != ''"),),
                indexes=(
                    pgdm.IndexSnapshot(
                        name=f"ix_{tname}_active",
                        columns=("label",),
                        where_sql="active",
                    ),
                ),
            )
        desired = pgdm.SchemaSnapshot(schema="public", tables=tables)

        canon1 = await pgdm.canonicalize_snapshot_with_pg(
            pg_db, desired, existing_tables=frozenset(tables)
        )
        assert len(canon1.tables) == 1200
        assert canon1.tables["entity_0000"].checks[0].expr_sql == "label <> ''"
        assert canon1.tables["entity_1199"].indexes[0].where_sql == "active"
        # All 1,200 tables stay warm in cache instead of thrashing at 256
        assert len(canon_mod._TABLE_CANON_CACHE) == 1200

        # Second call hits cache completely (0 DB round trips)
        canon2 = await pgdm.canonicalize_snapshot_with_pg(
            pg_db, desired, existing_tables=frozenset(tables)
        )
        assert canon2.tables["entity_1199"] == canon1.tables["entity_1199"]
    finally:
        canon_mod._TABLE_CANON_CACHE.clear()
