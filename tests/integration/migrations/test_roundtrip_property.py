"""Live-PG 18 Hypothesis property tests for bind-mode scaffold & sync_schema round-trips."""

import tempfile
import uuid
from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import run_external_sql_tx
from tests.test_support.sql import clean_sql

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, kw_only=True, slots=True)
class MessySchemaSpec:
    has_underscore_col: bool
    has_tsvector_char: bool
    has_varchar_check: bool
    has_composite_pk_fk: bool
    has_partial_index: bool
    has_view: bool
    has_sql_function: bool
    has_trigger: bool
    check_values: tuple[str, ...]


_SCHEMA_SPEC_ST = st.builds(
    MessySchemaSpec,
    has_underscore_col=st.booleans(),
    has_tsvector_char=st.booleans(),
    has_varchar_check=st.booleans(),
    has_composite_pk_fk=st.booleans(),
    has_partial_index=st.booleans(),
    has_view=st.booleans(),
    has_sql_function=st.booleans(),
    has_trigger=st.booleans(),
    check_values=st.lists(
        st.sampled_from(["active", "paused", "deleted", "archived"]),
        min_size=2,
        max_size=3,
        unique=True,
    ).map(tuple),
)


def _build_ddl(spec: MessySchemaSpec) -> str:
    stmts: list[str] = []
    parent_cols = [
        "tenant_id INTEGER NOT NULL",
        "account_id INTEGER NOT NULL",
        "title TEXT NOT NULL",
    ]
    if spec.has_underscore_col:
        parent_cols.append("_user VARCHAR(64) NOT NULL DEFAULT 'anon'")
    if spec.has_varchar_check:
        vals = ", ".join(f"'{v}'" for v in spec.check_values)
        parent_cols.append(
            f"status VARCHAR(32) CONSTRAINT chk_account_status CHECK (status IN ({vals}))"
        )
    if spec.has_tsvector_char:
        parent_cols.append(
            "search_vec TSVECTOR GENERATED ALWAYS AS ("
            "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
            ") STORED"
        )
    parent_cols.append("PRIMARY KEY (tenant_id, account_id)")
    stmts.append("CREATE TABLE account (\n  " + ",\n  ".join(parent_cols) + "\n);")

    if spec.has_partial_index:
        stmts.append(
            "CREATE INDEX ix_account_nonempty_title ON account (title) WHERE (title <> '');"
        )

    if spec.has_composite_pk_fk:
        stmts.append(
            clean_sql(
                """
                CREATE TABLE account_note (
                    tenant_id INTEGER NOT NULL,
                    account_id INTEGER NOT NULL,
                    note_seq INTEGER NOT NULL,
                    body TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, account_id, note_seq),
                    CONSTRAINT fk_note_account FOREIGN KEY (tenant_id, account_id)
                        REFERENCES account (tenant_id, account_id) ON DELETE CASCADE
                );
                CREATE INDEX ix_note_account ON account_note (tenant_id, account_id);
                """
            )
        )

    if spec.has_view:
        stmts.append(
            "CREATE VIEW account_summary AS SELECT tenant_id, account_id, title FROM account;"
        )

    if spec.has_sql_function:
        stmts.append(
            clean_sql(
                """
                CREATE FUNCTION account_label(t TEXT) RETURNS TEXT
                LANGUAGE sql IMMUTABLE
                AS $$ SELECT upper(t) $$;
                """
            )
        )

    if spec.has_trigger:
        stmts.append(
            clean_sql(
                """
                CREATE FUNCTION touch_account_title() RETURNS TRIGGER
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    NEW.title := btrim(NEW.title);
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER trg_account_trim
                    BEFORE INSERT ON account
                    FOR EACH ROW
                    EXECUTE FUNCTION touch_account_title();
                """
            )
        )
    return "\n".join(stmts)


def _exec_migration_app(code: str, tag: str) -> pgm.MigrationApp:
    ns: dict[str, object] = {}
    exec(compile(code, tag, "exec"), ns)
    app = ns["APP"]
    assert isinstance(app, pgm.MigrationApp)
    return app


@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(spec=_SCHEMA_SPEC_ST)
async def test_messy_pg18_schema_bind_and_sync_roundtrip(
    pg_db: TestDB, pg_info: PgContainerInfo, spec: MessySchemaSpec
) -> None:
    suffix = uuid.uuid4().hex[:10]
    src_schema = f"t_src_{suffix}"
    fresh_schema = f"t_fresh_{suffix}"
    ddl = _build_ddl(spec)

    run_external_sql_tx(
        pg_db,
        pg_info,
        [
            f'CREATE SCHEMA "{src_schema}"',
            f'CREATE SCHEMA "{fresh_schema}"',
            f'SET LOCAL search_path TO "{src_schema}", public',
            ddl,
        ],
    )
    try:
        async with await pg.Pool.connect(
            pg_db.dsn, search_path=src_schema, max_size=2, pool_mode=pg_info.pool_mode
        ) as src_pool:
            with tempfile.TemporaryDirectory() as tmp_dir:
                res = await pgm.scaffold_from_db(
                    src_pool, schema=src_schema, options=pgm.ScaffoldOptions(migrations_dir=tmp_dir)
                )
            app = _exec_migration_app(res.code, f"<assimilate_{suffix}>")
            if spec.has_view:
                assert any("views" in p.parts for p in res.recovered_objects)
            if spec.has_sql_function or spec.has_trigger:
                assert any("functions" in p.parts for p in res.recovered_objects)

            # Invariant A: scaffold() + plan_adoption compiles cleanly against the messy schema.
            adopted = await pgm.plan_adoption(
                src_pool, app.tables, adoption=res.adoption_map, schema=src_schema
            )
            assert adopted.adoption == res.adoption_map
            assert adopted.plan.steps
            assert all(step.sql and step.sql.strip() for step in adopted.plan.steps)
            expected_unmanaged = (
                int(spec.has_view) + int(spec.has_sql_function) + 2 * int(spec.has_trigger)
            )
            assert adopted.preserved_unmanaged_count >= expected_unmanaged

        # Invariant B: sync_schema onto a fresh schema succeeds and is idempotent.
        fresh_code = (
            res.code.replace(f"schema={src_schema!r}", f"schema={fresh_schema!r}")
            .replace(f"schemas=({src_schema!r},)", f"schemas=({fresh_schema!r},)")
            .replace("schema='public'", f"schema={fresh_schema!r}")
            .replace('schema="public"', f"schema={fresh_schema!r}")
            .replace("schemas=('public',)", f"schemas=({fresh_schema!r},)")
        )
        fresh_app = _exec_migration_app(fresh_code, f"<fresh_{suffix}>")
        async with await pg.Pool.connect(
            pg_db.dsn, search_path=fresh_schema, max_size=2, pool_mode=pg_info.pool_mode
        ) as fresh_pool:
            first = await pgm.sync_schema(
                fresh_pool, fresh_app.tables, title="init_roundtrip", schema=fresh_schema
            )
            assert first is not None
            second = await pgm.sync_schema(
                fresh_pool, fresh_app.tables, title="noop_roundtrip", schema=fresh_schema
            )
            assert second is None
    finally:
        run_external_sql_tx(
            pg_db,
            pg_info,
            [
                f'DROP SCHEMA IF EXISTS "{src_schema}" CASCADE',
                f'DROP SCHEMA IF EXISTS "{fresh_schema}" CASCADE',
            ],
        )
