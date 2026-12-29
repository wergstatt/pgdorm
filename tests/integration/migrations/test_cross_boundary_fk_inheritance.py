"""Live PostgreSQL tests for cross-boundary FK detection on partitioned and inherited tables."""

from textwrap import dedent

import pytest

import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

pytestmark = pytest.mark.integration


async def test_cross_boundary_fks_detect_partition_local_and_inherited_fks(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    managed = "managed_fk_sch"
    external = "external_fk_sch"
    load_sql_schema(
        pg_db,
        pg_info,
        dedent(
            f"""\
            CREATE SCHEMA "{managed}";
            CREATE SCHEMA "{external}";

            CREATE TABLE "{managed}"."target" (
                target_id bigint PRIMARY KEY
            );

            -- 1. FK declared on a partitioned parent table (plus PG's auto-cloned copy on child)
            CREATE TABLE "{external}"."part_parent" (
                id bigint NOT NULL,
                parent_target_id bigint NOT NULL
                    CONSTRAINT fk_parent_to_managed
                    REFERENCES "{managed}"."target"(target_id),
                local_target_id bigint
            ) PARTITION BY RANGE (id);

            CREATE TABLE "{external}"."part_child"
                PARTITION OF "{external}"."part_parent"
                FOR VALUES FROM (0) TO (100);

            -- 2. FK declared directly on one partition only (conparentid = 0)
            ALTER TABLE "{external}"."part_child"
                ADD CONSTRAINT fk_part_only_to_managed
                FOREIGN KEY (local_target_id)
                REFERENCES "{managed}"."target"(target_id);

            -- 3. Classic table inheritance: FK declared on child with INHERITS (conparentid = 0)
            CREATE TABLE "{external}"."inh_base" (
                id bigint NOT NULL,
                target_id bigint
            );
            CREATE TABLE "{external}"."inh_child" (
                CONSTRAINT fk_inh_child_to_managed
                    FOREIGN KEY (target_id)
                    REFERENCES "{managed}"."target"(target_id)
            ) INHERITS ("{external}"."inh_base");
            """
        ),
    )

    fks = await pgm_catalog.find_live_cross_boundary_fks(pg_db, (managed,))
    found = {(fk.direction, fk.source_schema, fk.source_table, fk.constraint_name) for fk in fks}

    assert found == {
        ("inward", external, "part_parent", "fk_parent_to_managed"),
        ("inward", external, "part_child", "fk_part_only_to_managed"),
        ("inward", external, "inh_child", "fk_inh_child_to_managed"),
    }
