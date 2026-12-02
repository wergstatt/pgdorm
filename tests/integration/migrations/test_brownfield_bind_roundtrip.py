import pytest

from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.ladder import bind_models, residual, schema_pool
from tests.test_support.onboarding import run_external_sql_tx

pytestmark = pytest.mark.integration


async def test_tsvector_generated_char_cast_bind_zero_ops(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Generated `tsvector` columns casting to PG internal `"char"` round-trip with 0 residual ops.

    PostgreSQL stores the single-byte catalog type `"char"` quoted to distinguish it from SQL
    `character(1)`, so identifier unquoting during bind must preserve `"char"` casts.
    """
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
        _code, app = await bind_models(pool, schema)
        assert await residual(pool, schema, app) == 0


async def test_varchar_in_check_and_composite_pk_bind_zero_ops(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """`VARCHAR CHECK (col IN (...))` + composite PK bind with 0 residual ops.

    PostgreSQL's catalog deparses `IN (...)` on `varchar` differently on initial creation versus
    a subsequent reparse; diffing checks against both raw and reparsed desired expressions keeps
    brownfield bind idempotent.
    """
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
        _code, app = await bind_models(pool, schema)
        assert await residual(pool, schema, app) == 0
