import pytest

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.ladder import schema_pool
from tests.test_support.onboarding import run_external_sql_tx

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_tsvector_generated_char_cast_bind_zero_ops(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Issue #10: `'A'::\"char\"` in generated tsvector columns round-trips with 0 residual ops."""
    schema = pg_db.schema
    run_external_sql_tx(
        pg_db,
        pg_info,
        [
            f'SET LOCAL search_path TO "{schema}", public',
            """
            CREATE TABLE doc (
                doc_id BIGINT PRIMARY KEY,
                title TEXT NOT NULL,
                search_vec TSVECTOR GENERATED ALWAYS AS (
                    setweight(
                        to_tsvector('english'::regconfig, COALESCE(title, ''::text)),
                        'A'::"char"
                    )
                ) STORED
            )
            """,
        ],
    )
    async with schema_pool(pg_info, schema) as pool:
        res = await pgm.scaffold_from_db(pool, schema=schema, mode="bind")
        ns: dict[str, object] = {}
        exec(compile(res.code, "<bind_tsvector>", "exec"), ns)
        app = ns["APP"]
        assert isinstance(app, pgm.MigrationApp)

        plan = await pgm.plan_migration(
            pool, app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        assert plan.ops == ()


@pytest.mark.asyncio
async def test_mlflow_style_check_and_composite_pk_bind_zero_ops(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Issue #40: `VARCHAR CHECK (col IN (...))` + composite PK bind with 0 residual ops."""
    schema = pg_db.schema
    run_external_sql_tx(
        pg_db,
        pg_info,
        [
            f'SET LOCAL search_path TO "{schema}", public',
            """
            CREATE TABLE experiments (
                experiment_id SERIAL PRIMARY KEY,
                name VARCHAR(256) NOT NULL UNIQUE,
                lifecycle_stage VARCHAR(32) CHECK (lifecycle_stage IN ('active', 'deleted'))
            );
            CREATE TABLE params (
                key VARCHAR(250) NOT NULL,
                value VARCHAR(8000) NOT NULL,
                experiment_id INTEGER NOT NULL REFERENCES experiments(experiment_id),
                PRIMARY KEY (key, experiment_id)
            );
            CREATE INDEX ix_params_experiment_id ON params (experiment_id);
            """,
        ],
    )
    async with schema_pool(pg_info, schema) as pool:
        res = await pgm.scaffold_from_db(pool, schema=schema, mode="bind")
        ns: dict[str, object] = {}
        exec(compile(res.code, "<bind_mlflow>", "exec"), ns)
        app = ns["APP"]
        assert isinstance(app, pgm.MigrationApp)

        plan = await pgm.plan_migration(
            pool, app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        assert plan.ops == ()
