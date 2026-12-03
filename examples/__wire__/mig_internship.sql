-- pgdorm wire transcript · example `mig_internship`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples

-- flush 1 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 2 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 4 · 1 RTT
-- [1]
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 5 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 6 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 7 · 1 RTT
-- [1]
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 8 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 9 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 10 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 11 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 12 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 13 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 14 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 15 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 16 · 1 RTT
-- [1]
COMMIT

-- flush 17 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 18 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 19 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 20 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 21 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "region" ("region_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "parent_region_id" BIGINT, CONSTRAINT "pk_rjsydubt" PRIMARY KEY ("region_id"), CONSTRAINT "uq_mkyshoqo" UNIQUE ("code"), CONSTRAINT "fk_czwvplpn" FOREIGN KEY ("parent_region_id") REFERENCES "region" ("region_id") ON DELETE SET NULL)

-- flush 22 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_knrqdjrl" ON "region" ("parent_region_id") WHERE parent_region_id IS NOT NULL

-- flush 23 · 1 RTT
-- [1]
COMMIT

-- flush 24 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 25 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 26 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 27 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 28 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 29 · 1 RTT
-- [1] → 4 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 6 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

-- flush 30 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 31 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 32 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 33 · 1 RTT
-- [1] → 4 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 6 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

-- flush 34 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 35 · 1 RTT
-- [1] → 4 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 6 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

-- flush 36 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 37 · 1 RTT
-- [1] → 4 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 6 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

-- flush 38 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 39 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 40 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 41 · 1 RTT
-- [1] → 4 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 6 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

-- flush 42 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 43 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 44 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 45 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 46 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 47 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 48 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 49 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 50 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 51 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 52 · 1 RTT
-- [1]
COMMIT

-- flush 53 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 54 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 55 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 56 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 57 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "loyalty_tier_type" ("loyalty_tier_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_moawehkq" PRIMARY KEY ("loyalty_tier_type_id"), CONSTRAINT "uq_jharczyy" UNIQUE ("code"))

-- flush 58 · 1 RTT
-- [1] → 4 affected
INSERT INTO "loyalty_tier_type" ("loyalty_tier_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("loyalty_tier_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 59 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "room_category_type" ("room_category_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_isqnmxfy" PRIMARY KEY ("room_category_type_id"), CONSTRAINT "uq_wzwrddnw" UNIQUE ("code"))

-- flush 60 · 1 RTT
-- [1] → 4 affected
INSERT INTO "room_category_type" ("room_category_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("room_category_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 61 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "species_type" ("species_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_vjlybvfa" PRIMARY KEY ("species_type_id"), CONSTRAINT "uq_gctslywg" UNIQUE ("code"))

-- flush 62 · 1 RTT
-- [1] → 4 affected
INSERT INTO "species_type" ("species_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("species_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 63 · 1 RTT
-- [1]
COMMIT

-- flush 64 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 65 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 66 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 67 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 68 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 69 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 70 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 71 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 72 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 73 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 74 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 75 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 76 · 1 RTT
-- [1] → 4 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 77 · 1 RTT
-- [1] → 10 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 18 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 5 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 78 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 79 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 80 · 1 RTT
-- [1] → 4 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 81 · 1 RTT
-- [1] → 10 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 18 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 5 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 82 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 83 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 84 · 1 RTT
-- [1] → 2 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 85 · 1 RTT
-- [1] → 20 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 86 · 1 RTT
-- [1] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 87 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 88 · 1 RTT
-- [1] → 4 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 89 · 1 RTT
-- [1] → 10 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 18 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 5 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 90 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 91 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 92 · 1 RTT
-- [1] → 4 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 93 · 1 RTT
-- [1] → 10 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 18 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 5 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 94 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 95 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 96 · 1 RTT
-- [1] → 2 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 97 · 1 RTT
-- [1] → 20 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 98 · 1 RTT
-- [1] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 99 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 100 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 101 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 102 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 103 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 104 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 105 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 106 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 107 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 108 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 109 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 110 · 1 RTT
-- [1]
COMMIT

-- flush 111 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 112 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 113 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 114 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 115 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "dormitory" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL, CONSTRAINT "pk_urpuwojh" PRIMARY KEY ("dormitory_id"), CONSTRAINT "uq_ivjxbpoj" UNIQUE ("code"), CONSTRAINT "fk_hemmicsd" FOREIGN KEY ("region_id") REFERENCES "region" ("region_id"))

-- flush 116 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_dbeayyyr" ON "dormitory" ("region_id") WHERE region_id IS NOT NULL

-- flush 117 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "room" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "pk_firfkjph" PRIMARY KEY ("room_id"), CONSTRAINT "uq_shlxfdur" UNIQUE ("dormitory_id", "number"), CONSTRAINT "fk_hbcuyqyi" FOREIGN KEY ("category") REFERENCES "room_category_type" ("room_category_type_id"), CONSTRAINT "fk_jwckuaya" FOREIGN KEY ("dormitory_id") REFERENCES "dormitory" ("dormitory_id") ON DELETE CASCADE, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8))

-- flush 118 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_frvhncfc" ON "room" ("dormitory_id", "category") WHERE out_of_service IS FALSE

-- flush 119 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_hlyyvxse" ON "room" ("category")

-- flush 120 · 1 RTT
-- [1]
COMMIT

-- flush 121 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 122 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 123 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 124 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 125 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 126 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 127 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 128 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 129 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 130 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 131 · 1 RTT
-- [1] → 6 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 132 · 1 RTT
-- [1] → 30 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 46 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 10 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 133 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 134 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 135 · 1 RTT
-- [1] → 6 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 136 · 1 RTT
-- [1] → 30 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 46 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 10 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 137 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 138 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 139 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 140 · 1 RTT
-- [1] → 3 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 141 · 1 RTT
-- [1] → 35 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 142 · 1 RTT
-- [1] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 143 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 144 · 1 RTT
-- [1] → 6 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 145 · 1 RTT
-- [1] → 30 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 46 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 10 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 146 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 147 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 148 · 1 RTT
-- [1] → 6 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 149 · 1 RTT
-- [1] → 30 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 46 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 10 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 150 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 151 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 152 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 153 · 1 RTT
-- [1] → 3 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 154 · 1 RTT
-- [1] → 35 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 155 · 1 RTT
-- [1] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 156 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 157 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 158 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 159 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 160 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 161 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 162 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 163 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 164 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 165 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 166 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 167 · 1 RTT
-- [1]
COMMIT

-- flush 168 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 169 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 170 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 171 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 172 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "guest" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), CONSTRAINT "pk_wseermiz" PRIMARY KEY ("guest_id"), CONSTRAINT "uq_euqhjqyj" UNIQUE ("email"), CONSTRAINT "uq_nrhxillz" UNIQUE ("public_id"), CONSTRAINT "fk_iqbichry" FOREIGN KEY ("loyalty_tier") REFERENCES "loyalty_tier_type" ("loyalty_tier_type_id"), CONSTRAINT "fk_wiuooxcj" FOREIGN KEY ("species") REFERENCES "species_type" ("species_type_id"))

-- flush 173 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_bvkniaeg" ON "guest" ("loyalty_tier")

-- flush 174 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_epntmusr" ON "guest" ("species")

-- flush 175 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_hlopfaiy" ON "guest" ("last_name", "guest_id")

-- flush 176 · 1 RTT
-- [1]
COMMIT

-- flush 177 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 178 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 179 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 180 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 181 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 182 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 183 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 184 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 185 · 1 RTT
-- [1] → 7 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 186 · 1 RTT
-- [1] → 45 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 63 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 15 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 187 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 188 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 189 · 1 RTT
-- [1] → 7 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 190 · 1 RTT
-- [1] → 45 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 63 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 15 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 191 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 192 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 193 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 194 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 195 · 1 RTT
-- [1] → 4 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 196 · 1 RTT
-- [1] → 43 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 197 · 1 RTT
-- [1] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 198 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 199 · 1 RTT
-- [1] → 7 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 200 · 1 RTT
-- [1] → 45 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 63 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 15 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 201 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 202 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 203 · 1 RTT
-- [1] → 7 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 204 · 1 RTT
-- [1] → 45 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 10 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 63 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 15 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC

-- flush 205 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 206 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 207 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 208 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 209 · 1 RTT
-- [1] → 4 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 210 · 1 RTT
-- [1] → 43 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 211 · 1 RTT
-- [1] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 212 · 1 RTT
-- [1] → 2 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 213 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 214 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 215 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 216 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 217 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 218 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 219 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 220 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 221 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 222 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 223 · 1 RTT
-- [1]
COMMIT

-- flush 224 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 225 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 226 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 227 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 228 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "booking_channel_type" ("booking_channel_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_syomxykx" PRIMARY KEY ("booking_channel_type_id"), CONSTRAINT "uq_ejhlwkrw" UNIQUE ("code"))

-- flush 229 · 1 RTT
-- [1] → 3 affected
INSERT INTO "booking_channel_type" ("booking_channel_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("booking_channel_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 230 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "booking_status_type" ("booking_status_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_tvoondlt" PRIMARY KEY ("booking_status_type_id"), CONSTRAINT "uq_dqtlqyuy" UNIQUE ("code"))

-- flush 231 · 1 RTT
-- [1] → 5 affected
INSERT INTO "booking_status_type" ("booking_status_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT ("booking_status_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 232 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "rate" ("rate_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "category" INTEGER NOT NULL, "valid_during" DATERANGE NOT NULL, "nightly_price" NUMERIC(10,2) NOT NULL, CONSTRAINT "pk_kxdoprrl" PRIMARY KEY ("rate_id"), CONSTRAINT "tu_ghhqzwwf" UNIQUE ("dormitory_id", "category", "valid_during" WITHOUT OVERLAPS), CONSTRAINT "fk_btvqvwgh" FOREIGN KEY ("dormitory_id") REFERENCES "dormitory" ("dormitory_id") ON DELETE CASCADE, CONSTRAINT "fk_cswrthpi" FOREIGN KEY ("category") REFERENCES "room_category_type" ("room_category_type_id"))

-- flush 233 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_cpiwppyg" ON "rate" ("category")

-- flush 234 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_peqsrvxp" ON "rate" ("dormitory_id")

-- flush 235 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "booking" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), CONSTRAINT "pk_pqoixbdn" PRIMARY KEY ("booking_id"), CONSTRAINT "uq_jdwdrdoy" UNIQUE ("reference_code"), CONSTRAINT "fk_kmdrxfhm" FOREIGN KEY ("dormitory_id") REFERENCES "dormitory" ("dormitory_id") ON DELETE CASCADE, CONSTRAINT "fk_txdzmfwe" FOREIGN KEY ("primary_guest_id") REFERENCES "guest" ("guest_id"), CONSTRAINT "fk_wfztdguz" FOREIGN KEY ("channel") REFERENCES "booking_channel_type" ("booking_channel_type_id"), CONSTRAINT "fk_ymozpifi" FOREIGN KEY ("status") REFERENCES "booking_status_type" ("booking_status_type_id"))

-- flush 236 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_anoydxhl" ON "booking" ("primary_guest_id")

-- flush 237 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_gbqaplxd" ON "booking" ("status")

-- flush 238 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_skhakfej" ON "booking" ("channel")

-- flush 239 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_ypybwupj" ON "booking" ("dormitory_id")

-- flush 240 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "booking_guest" ("booking_guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "guest_id" BIGINT NOT NULL, CONSTRAINT "pk_hpkocowq" PRIMARY KEY ("booking_guest_id"), CONSTRAINT "uq_shpxujmv" UNIQUE ("booking_id", "guest_id"), CONSTRAINT "fk_kmscejts" FOREIGN KEY ("guest_id") REFERENCES "guest" ("guest_id"), CONSTRAINT "fk_owzaamxo" FOREIGN KEY ("booking_id") REFERENCES "booking" ("booking_id") ON DELETE CASCADE)

-- flush 241 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_tkafqkqu" ON "booking_guest" ("guest_id")

-- flush 242 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "room_assignment" ("room_id" BIGINT NOT NULL, "stay" DATERANGE NOT NULL, "booking_id" BIGINT NOT NULL, CONSTRAINT "tp_wzmntgpa" PRIMARY KEY ("room_id", "stay" WITHOUT OVERLAPS), CONSTRAINT "fk_dqbvthyd" FOREIGN KEY ("room_id") REFERENCES "room" ("room_id") ON DELETE CASCADE, CONSTRAINT "fk_ihznyawr" FOREIGN KEY ("booking_id") REFERENCES "booking" ("booking_id") ON DELETE CASCADE)

-- flush 243 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_jlmokwcq" ON "room_assignment" ("booking_id")

-- flush 244 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_xenndxug" ON "room_assignment" ("room_id")

-- flush 245 · 1 RTT
-- [1]
COMMIT

-- flush 246 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 247 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 248 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 249 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 250 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 251 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 252 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 253 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 254 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 255 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 256 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 257 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 258 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 259 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 260 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 261 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 262 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 263 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 264 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 265 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 266 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 267 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 268 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 269 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 270 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 271 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 272 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 273 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 274 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 275 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 276 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 277 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 278 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 279 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 280 · 1 RTT
-- [1] → 13 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 281 · 1 RTT
-- [1] → 68 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 107 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 29 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC

-- flush 282 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 283 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 284 · 1 RTT
-- [1] → 13 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 285 · 1 RTT
-- [1] → 68 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 107 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 29 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC

-- flush 286 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 287 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 288 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 289 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 290 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_4" ("charge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "kind" INTEGER NOT NULL, "description" TEXT NOT NULL, "quantity" SMALLINT NOT NULL DEFAULT 1, "unit_price" NUMERIC(10,2) NOT NULL, "amount" NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL) ON COMMIT DROP

-- flush 291 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_5" ("payment_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "payment_method_id" INTEGER NOT NULL, "booking_id" BIGINT NOT NULL, "amount" NUMERIC(10,2) NOT NULL, "paid_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "card_last4" TEXT, "iban" TEXT, "voucher_code" TEXT, CONSTRAINT "ck_bqcbzdql" CHECK (payment_method_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)), CONSTRAINT "ck_udljmmhb" CHECK (payment_method_id IN (1, 2, 3)), CONSTRAINT "ck_wfcikejg" CHECK (payment_method_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)), CONSTRAINT "ck_yelqweqc" CHECK (payment_method_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))) ON COMMIT DROP

-- flush 292 · 1 RTT
-- [1] → 6 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 293 · 1 RTT
-- [1] → 58 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 294 · 1 RTT
-- [1] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 295 · 1 RTT
-- [1] → 6 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 296 · 1 RTT
-- [1] → 13 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 297 · 1 RTT
-- [1] → 68 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 107 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 29 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC

-- flush 298 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 299 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 300 · 1 RTT
-- [1] → 13 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 301 · 1 RTT
-- [1] → 68 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 13 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 107 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 29 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC

-- flush 302 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 303 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 304 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 305 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 306 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_4" ("charge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "kind" INTEGER NOT NULL, "description" TEXT NOT NULL, "quantity" SMALLINT NOT NULL DEFAULT 1, "unit_price" NUMERIC(10,2) NOT NULL, "amount" NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL) ON COMMIT DROP

-- flush 307 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_5" ("payment_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "payment_method_id" INTEGER NOT NULL, "booking_id" BIGINT NOT NULL, "amount" NUMERIC(10,2) NOT NULL, "paid_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "card_last4" TEXT, "iban" TEXT, "voucher_code" TEXT, CONSTRAINT "ck_bqcbzdql" CHECK (payment_method_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)), CONSTRAINT "ck_udljmmhb" CHECK (payment_method_id IN (1, 2, 3)), CONSTRAINT "ck_wfcikejg" CHECK (payment_method_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)), CONSTRAINT "ck_yelqweqc" CHECK (payment_method_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))) ON COMMIT DROP

-- flush 308 · 1 RTT
-- [1] → 6 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 309 · 1 RTT
-- [1] → 58 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 310 · 1 RTT
-- [1] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 311 · 1 RTT
-- [1] → 6 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 312 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 313 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 314 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 315 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 316 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 317 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 318 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 319 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 320 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 321 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 322 · 1 RTT
-- [1]
COMMIT

-- flush 323 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 324 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 325 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 326 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 327 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "charge_kind_type" ("charge_kind_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_wumoiojt" PRIMARY KEY ("charge_kind_type_id"), CONSTRAINT "uq_goztnivt" UNIQUE ("code"))

-- flush 328 · 1 RTT
-- [1] → 4 affected
INSERT INTO "charge_kind_type" ("charge_kind_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("charge_kind_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 329 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "payment_method_type" ("payment_method_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_glwwving" PRIMARY KEY ("payment_method_type_id"), CONSTRAINT "uq_wvevhspk" UNIQUE ("code"))

-- flush 330 · 1 RTT
-- [1] → 3 affected
INSERT INTO "payment_method_type" ("payment_method_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("payment_method_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 331 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "charge" ("charge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "kind" INTEGER NOT NULL, "description" TEXT NOT NULL, "quantity" SMALLINT NOT NULL DEFAULT 1, "unit_price" NUMERIC(10,2) NOT NULL, "amount" NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL, CONSTRAINT "pk_supbyifk" PRIMARY KEY ("charge_id"), CONSTRAINT "fk_bwizstws" FOREIGN KEY ("kind") REFERENCES "charge_kind_type" ("charge_kind_type_id"), CONSTRAINT "fk_jlslsoah" FOREIGN KEY ("booking_id") REFERENCES "booking" ("booking_id") ON DELETE CASCADE)

-- flush 332 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_ncwhvopn" ON "charge" ("booking_id")

-- flush 333 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_pyjausuv" ON "charge" ("kind")

-- flush 334 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "payment" ("payment_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "payment_method_id" INTEGER NOT NULL, "booking_id" BIGINT NOT NULL, "amount" NUMERIC(10,2) NOT NULL, "paid_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "card_last4" TEXT, "iban" TEXT, "voucher_code" TEXT, CONSTRAINT "pk_xhzdjgew" PRIMARY KEY ("payment_id"), CONSTRAINT "fk_glkhjuul" FOREIGN KEY ("booking_id") REFERENCES "booking" ("booking_id") ON DELETE CASCADE, CONSTRAINT "fk_nalijbfs" FOREIGN KEY ("payment_method_id") REFERENCES "payment_method_type" ("payment_method_type_id") ON DELETE RESTRICT, CONSTRAINT "ck_bqcbzdql" CHECK (payment_method_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)), CONSTRAINT "ck_udljmmhb" CHECK (payment_method_id IN (1, 2, 3)), CONSTRAINT "ck_wfcikejg" CHECK (payment_method_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)), CONSTRAINT "ck_yelqweqc" CHECK (payment_method_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL)))

-- flush 335 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_jxncxkqt" ON "payment" ("booking_id")

-- flush 336 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_uflgxhid" ON "payment" ("payment_method_id")

-- flush 337 · 1 RTT
-- [1]
COMMIT

-- flush 338 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 339 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 340 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 341 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 342 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 343 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 344 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 345 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 346 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 347 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 348 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 349 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 350 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 351 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 352 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 353 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 354 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 355 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 356 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 357 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 358 · 1 RTT
-- [1] → 17 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 359 · 1 RTT
-- [1] → 87 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 137 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 35 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC

-- flush 360 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 361 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 362 · 1 RTT
-- [1] → 17 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 363 · 1 RTT
-- [1] → 87 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 137 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 35 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC

-- flush 364 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 365 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 366 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 367 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 368 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_4" ("charge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "kind" INTEGER NOT NULL, "description" TEXT NOT NULL, "quantity" SMALLINT NOT NULL DEFAULT 1, "unit_price" NUMERIC(10,2) NOT NULL, "amount" NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL) ON COMMIT DROP

-- flush 369 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_5" ("payment_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "payment_method_id" INTEGER NOT NULL, "booking_id" BIGINT NOT NULL, "amount" NUMERIC(10,2) NOT NULL, "paid_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "card_last4" TEXT, "iban" TEXT, "voucher_code" TEXT, CONSTRAINT "ck_bqcbzdql" CHECK (payment_method_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)), CONSTRAINT "ck_udljmmhb" CHECK (payment_method_id IN (1, 2, 3)), CONSTRAINT "ck_wfcikejg" CHECK (payment_method_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)), CONSTRAINT "ck_yelqweqc" CHECK (payment_method_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))) ON COMMIT DROP

-- flush 370 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_6" ("task_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "task_kind_id" INTEGER NOT NULL, "room_id" BIGINT NOT NULL, "summary" TEXT NOT NULL, "claimed_by" TEXT, "done" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_fpqesnyg" CHECK (task_kind_id IN (1, 2))) ON COMMIT DROP

-- flush 371 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_7" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 1, "extra_towels" SMALLINT NOT NULL DEFAULT 2, "peanut_refill_kg" SMALLINT NOT NULL DEFAULT 5, CONSTRAINT "ck_bwaheipw" CHECK (task_kind_id = 1)) ON COMMIT DROP

-- flush 372 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_8" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 2, "requires_welder" BOOLEAN NOT NULL DEFAULT false, "parts_cost" NUMERIC(10,2) NOT NULL DEFAULT 0.00, CONSTRAINT "ck_vpjoiltz" CHECK (task_kind_id = 2)) ON COMMIT DROP

-- flush 373 · 1 RTT
-- [1] → 9 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 374 · 1 RTT
-- [1] → 72 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 375 · 1 RTT
-- [1] → 23 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 376 · 1 RTT
-- [1] → 9 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 377 · 1 RTT
-- [1] → 17 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 378 · 1 RTT
-- [1] → 87 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 137 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 35 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC

-- flush 379 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 380 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 381 · 1 RTT
-- [1] → 17 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 382 · 1 RTT
-- [1] → 87 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 16 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 137 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 35 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC

-- flush 383 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP

-- flush 384 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP

-- flush 385 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_2" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 386 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_3" ("booking_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "primary_guest_id" BIGINT NOT NULL, "status" INTEGER NOT NULL DEFAULT 2, "channel" INTEGER NOT NULL DEFAULT 1, "stay" DATERANGE NOT NULL, "reference_code" TEXT NOT NULL, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP

-- flush 387 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_4" ("charge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "booking_id" BIGINT NOT NULL, "kind" INTEGER NOT NULL, "description" TEXT NOT NULL, "quantity" SMALLINT NOT NULL DEFAULT 1, "unit_price" NUMERIC(10,2) NOT NULL, "amount" NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL) ON COMMIT DROP

-- flush 388 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_5" ("payment_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "payment_method_id" INTEGER NOT NULL, "booking_id" BIGINT NOT NULL, "amount" NUMERIC(10,2) NOT NULL, "paid_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "card_last4" TEXT, "iban" TEXT, "voucher_code" TEXT, CONSTRAINT "ck_bqcbzdql" CHECK (payment_method_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)), CONSTRAINT "ck_udljmmhb" CHECK (payment_method_id IN (1, 2, 3)), CONSTRAINT "ck_wfcikejg" CHECK (payment_method_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)), CONSTRAINT "ck_yelqweqc" CHECK (payment_method_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))) ON COMMIT DROP

-- flush 389 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_6" ("task_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "task_kind_id" INTEGER NOT NULL, "room_id" BIGINT NOT NULL, "summary" TEXT NOT NULL, "claimed_by" TEXT, "done" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_fpqesnyg" CHECK (task_kind_id IN (1, 2))) ON COMMIT DROP

-- flush 390 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_7" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 1, "extra_towels" SMALLINT NOT NULL DEFAULT 2, "peanut_refill_kg" SMALLINT NOT NULL DEFAULT 5, CONSTRAINT "ck_bwaheipw" CHECK (task_kind_id = 1)) ON COMMIT DROP

-- flush 391 · 1 RTT
-- [1]
CREATE TEMP TABLE "_pgdorm_canon_8" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 2, "requires_welder" BOOLEAN NOT NULL DEFAULT false, "parts_cost" NUMERIC(10,2) NOT NULL DEFAULT 0.00, CONSTRAINT "ck_vpjoiltz" CHECK (task_kind_id = 2)) ON COMMIT DROP

-- flush 392 · 1 RTT
-- [1] → 9 rows
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 393 · 1 RTT
-- [1] → 72 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 394 · 1 RTT
-- [1] → 23 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 395 · 1 RTT
-- [1] → 9 rows
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 396 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 397 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3

-- flush 398 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 399 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 400 · 1 RTT
-- [1] → 8 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 401 · 1 RTT
-- [1] → 46 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 54 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 17 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC
-- [9] → 4 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC
-- [10] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [11] → 4 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC
-- [12] → 5 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC

-- flush 402 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc"

-- flush 403 · 1 RTT
-- [1]
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort"

-- flush 404 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2

-- flush 405 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2

-- flush 406 · 1 RTT
-- [1]
COMMIT

-- flush 407 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 408 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 409 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 410 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 411 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "door_event" ("door_event_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "scanned_at" TIMESTAMP WITH TIME ZONE NOT NULL, "dormitory_id" BIGINT NOT NULL, "room_number" CHARACTER VARYING(8) NOT NULL, "badge_code" TEXT NOT NULL, "species_code" TEXT NOT NULL, "granted" BOOLEAN NOT NULL, "weight_kg" DOUBLE PRECISION NOT NULL, "tariff_eur" NUMERIC(10,2) NOT NULL, "tags" TEXT[] NOT NULL, CONSTRAINT "pk_ptfkqscu" PRIMARY KEY ("door_event_id", "scanned_at"), CONSTRAINT "fk_hiuktnzy" FOREIGN KEY ("dormitory_id") REFERENCES "dormitory" ("dormitory_id")) PARTITION BY RANGE ("scanned_at")

-- flush 412 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_vvlsihzt" ON "door_event" ("dormitory_id")

-- flush 413 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "task_kind_type" ("task_kind_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_umkvyitr" PRIMARY KEY ("task_kind_type_id"), CONSTRAINT "uq_saqyhgcl" UNIQUE ("code"))

-- flush 414 · 1 RTT
-- [1] → 2 affected
INSERT INTO "task_kind_type" ("task_kind_type_id", "code")
VALUES ($1, $2), ($3, $4)
ON CONFLICT ("task_kind_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 415 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "task" ("task_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "task_kind_id" INTEGER NOT NULL, "room_id" BIGINT NOT NULL, "summary" TEXT NOT NULL, "claimed_by" TEXT, "done" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "pk_gjebsfgw" PRIMARY KEY ("task_id"), CONSTRAINT "uq_hibosteu" UNIQUE ("task_id", "task_kind_id"), CONSTRAINT "fk_fhiwczny" FOREIGN KEY ("room_id") REFERENCES "room" ("room_id") ON DELETE CASCADE, CONSTRAINT "fk_lojqtqsr" FOREIGN KEY ("task_kind_id") REFERENCES "task_kind_type" ("task_kind_type_id") ON DELETE RESTRICT, CONSTRAINT "ck_fpqesnyg" CHECK (task_kind_id IN (1, 2)))

-- flush 416 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_aedcgeqy" ON "task" ("room_id")

-- flush 417 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_lbiguwut" ON "task" ("task_kind_id")

-- flush 418 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "cleaning_task" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 1, "extra_towels" SMALLINT NOT NULL DEFAULT 2, "peanut_refill_kg" SMALLINT NOT NULL DEFAULT 5, CONSTRAINT "pk_hbyqsjbo" PRIMARY KEY ("task_id"), CONSTRAINT "fk_qsuxckcb" FOREIGN KEY ("task_id", "task_kind_id") REFERENCES "task" ("task_id", "task_kind_id") ON DELETE CASCADE, CONSTRAINT "ck_bwaheipw" CHECK (task_kind_id = 1))

-- flush 419 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "maintenance_task" ("task_id" BIGINT NOT NULL, "task_kind_id" INTEGER NOT NULL DEFAULT 2, "requires_welder" BOOLEAN NOT NULL DEFAULT false, "parts_cost" NUMERIC(10,2) NOT NULL DEFAULT 0.00, CONSTRAINT "pk_slfxspyd" PRIMARY KEY ("task_id"), CONSTRAINT "fk_jlwksedp" FOREIGN KEY ("task_id", "task_kind_id") REFERENCES "task" ("task_id", "task_kind_id") ON DELETE CASCADE, CONSTRAINT "ck_vpjoiltz" CHECK (task_kind_id = 2))

-- flush 420 · 1 RTT
-- [1]
COMMIT

-- flush 421 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 422 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 423 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 424 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 425 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 426 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 427 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 428 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 429 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 430 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 431 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 432 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 433 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 434 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 435 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 436 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 437 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 438 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 439 · 1 RTT
-- [1] → 22 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 440 · 1 RTT
-- [1] → 113 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 23 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 177 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 40 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5] → 1 row
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC
-- [15] → 2 rows
SELECT "task_kind_type_id", "code"
FROM "task_kind_type"
ORDER BY "task_kind_type_id" ASC

-- flush 441 · 1 RTT
-- [1] → 1 row
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "schema_snapshot" = $2,
  "locked_by" = $3,
  "lease_expires_at" = $4,
  "finished_at" = $5,
  "duration_ms" = $6
WHERE "migration_id" = $7
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 442 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 443 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 444 · 1 RTT
-- [1] → 7 rows
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1
ORDER BY "migration_id" ASC

-- flush 445 · 1 RTT
-- [1] → 22 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 446 · 1 RTT
-- [1] → 113 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC
-- [2] → 23 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 177 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC
-- [4] → 40 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5] → 1 row
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6]
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4))
-- [7] → 3 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 4 rows
SELECT "species_type_id", "code"
FROM "species_type"
ORDER BY "species_type_id" ASC
-- [9] → 4 rows
SELECT "room_category_type_id", "code"
FROM "room_category_type"
ORDER BY "room_category_type_id" ASC
-- [10] → 4 rows
SELECT "loyalty_tier_type_id", "code"
FROM "loyalty_tier_type"
ORDER BY "loyalty_tier_type_id" ASC
-- [11] → 5 rows
SELECT "booking_status_type_id", "code"
FROM "booking_status_type"
ORDER BY "booking_status_type_id" ASC
-- [12] → 3 rows
SELECT "booking_channel_type_id", "code"
FROM "booking_channel_type"
ORDER BY "booking_channel_type_id" ASC
-- [13] → 4 rows
SELECT "charge_kind_type_id", "code"
FROM "charge_kind_type"
ORDER BY "charge_kind_type_id" ASC
-- [14] → 3 rows
SELECT "payment_method_type_id", "code"
FROM "payment_method_type"
ORDER BY "payment_method_type_id" ASC
-- [15] → 2 rows
SELECT "task_kind_type_id", "code"
FROM "task_kind_type"
ORDER BY "task_kind_type_id" ASC

-- flush 447 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 448 · 1 RTT
-- [1] → 1 row
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3
