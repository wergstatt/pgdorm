-- pgdorm wire transcript · example `mig_advanced_pg_evolution`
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
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 3 · 1 RTT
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

-- flush 4 · 1 RTT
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

-- flush 5 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 6 · 1 RTT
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

-- flush 7 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 8 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 9 · 1 RTT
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

-- flush 10 · 1 RTT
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

-- flush 11 · 1 RTT
-- [1]
COMMIT

-- flush 12 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 13 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 14 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 15 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 16 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "door_scan" ("door_scan_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "scanned_at" TIMESTAMP WITH TIME ZONE NOT NULL, "badge_code" TEXT NOT NULL, CONSTRAINT "pk_oxvftfcf" PRIMARY KEY ("door_scan_id", "scanned_at")) PARTITION BY RANGE ("scanned_at")

-- flush 17 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "hub_region_type" ("hub_region_type_id" UUID NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_rpfzodco" PRIMARY KEY ("hub_region_type_id"), CONSTRAINT "uq_wzphjutr" UNIQUE ("code"))

-- flush 18 · 1 RTT
-- [1] → 2 affected
INSERT INTO "hub_region_type" ("hub_region_type_id", "code")
VALUES ($1, $2), ($3, $4)
ON CONFLICT ("hub_region_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 19 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "suite_tier_type" ("suite_tier_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_bbbdhxye" PRIMARY KEY ("suite_tier_type_id"), CONSTRAINT "uq_oksgvles" UNIQUE ("code"))

-- flush 20 · 1 RTT
-- [1] → 2 affected
INSERT INTO "suite_tier_type" ("suite_tier_type_id", "code")
VALUES ($1, $2), ($3, $4)
ON CONFLICT ("suite_tier_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 21 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "estate_wing" ("estate_wing_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "parent_wing_id" BIGINT, "hub_region_type_id" UUID NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_yvrwyywm" PRIMARY KEY ("estate_wing_id"), CONSTRAINT "uq_yspsjpse" UNIQUE ("code"), CONSTRAINT "fk_fhwxwxvb" FOREIGN KEY ("hub_region_type_id") REFERENCES "hub_region_type" ("hub_region_type_id"), CONSTRAINT "fk_qhzkpolu" FOREIGN KEY ("parent_wing_id") REFERENCES "estate_wing" ("estate_wing_id") ON DELETE SET NULL)

-- flush 22 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_dxtbfaan" ON "estate_wing" ("hub_region_type_id")

-- flush 23 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_wnlvhmtk" ON "estate_wing" ("parent_wing_id") WHERE parent_wing_id IS NOT NULL

-- flush 24 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "wing_badge" ("wing_badge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "estate_wing_id" BIGINT NOT NULL, "tenant_code" TEXT NOT NULL, "label" TEXT NOT NULL, CONSTRAINT "pk_rxdtzztp" PRIMARY KEY ("wing_badge_id"), CONSTRAINT "fk_xpglrcak" FOREIGN KEY ("estate_wing_id") REFERENCES "estate_wing" ("estate_wing_id") ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED)

-- flush 25 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_clsbxctb" ON "wing_badge" ("estate_wing_id")

-- flush 26 · 1 RTT
-- [1]
COMMIT

-- flush 27 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 28 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 29 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 30 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 31 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 32 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 33 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 34 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 35 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 36 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 37 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 38 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 39 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 40 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 41 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 42 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 43 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 44 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 45 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 46 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 47 · 1 RTT
-- [1] → 5 rows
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

-- flush 48 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 2 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 49 · 1 RTT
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

-- flush 50 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 51 · 1 RTT
-- [1] → 5 rows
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

-- flush 52 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 2 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 53 · 1 RTT
-- [1] → 5 rows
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

-- flush 54 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 2 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 55 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 56 · 1 RTT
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

-- flush 57 · 1 RTT
-- [1] → 5 rows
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

-- flush 58 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 2 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 59 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 60 · 1 RTT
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

-- flush 61 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 62 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 63 · 1 RTT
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

-- flush 64 · 1 RTT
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

-- flush 65 · 1 RTT
-- [1]
COMMIT

-- flush 66 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 67 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 68 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 69 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 70 · 1 RTT
-- [1] → 3 affected
INSERT INTO "suite_tier_type" ("suite_tier_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("suite_tier_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 71 · 1 RTT
-- [1]
COMMIT

-- flush 72 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 73 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 74 · 1 RTT
-- [1] → 5 rows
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

-- flush 75 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 3 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 76 · 1 RTT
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

-- flush 77 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 78 · 1 RTT
-- [1] → 3 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC

-- flush 79 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO "wing_badge" ("wing_badge_id", "estate_wing_id", "tenant_code", "label")
VALUES ($1, $2, $3, $4)
RETURNING "wing_badge_id", "estate_wing_id", "tenant_code", "label"

-- flush 80 · 1 RTT
-- [1] → 1 row
INSERT INTO "estate_wing" ("estate_wing_id", "parent_wing_id", "hub_region_type_id", "code")
VALUES ($1, $2, $3, $4)
RETURNING "estate_wing_id", "parent_wing_id", "hub_region_type_id", "code"

-- flush 81 · 1 RTT
-- [1]
COMMIT

-- flush 82 · 1 RTT
-- [1] → 1 row
SELECT COUNT(*)
FROM "wing_badge"

-- flush 83 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 84 · 1 RTT
-- [1] → 2 rows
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
ORDER BY "migration_id" ASC

-- flush 85 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 86 · 1 RTT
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

-- flush 87 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 88 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 89 · 1 RTT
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

-- flush 90 · 1 RTT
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

-- flush 91 · 1 RTT
-- [1]
COMMIT

-- flush 92 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 93 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 94 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 95 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 96 · 1 RTT
-- [1]
ALTER TABLE "wing_badge" ENABLE ROW LEVEL SECURITY

-- flush 97 · 1 RTT
-- [1]
ALTER TABLE "wing_badge" FORCE ROW LEVEL SECURITY

-- flush 98 · 1 RTT
-- [1]
CREATE POLICY "wing_badge_tenant_iso" ON "wing_badge" USING ("tenant_code" = current_setting('app.tenant', TRUE))

-- flush 99 · 1 RTT
-- [1]
COMMIT

-- flush 100 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 101 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 102 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 103 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 104 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 105 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 106 · 1 RTT
-- [1] → 5 rows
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

-- flush 107 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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

-- flush 108 · 1 RTT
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

-- flush 109 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 110 · 1 RTT
-- [1] → 1 row
SELECT current_schema()

-- flush 111 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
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
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2
-- [3]
COMMIT

-- flush 112 · 1 RTT
-- [1] → 5 rows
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

-- flush 113 · 1 RTT
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [8] → 3 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 114 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 115 · 1 RTT
-- [1] → 3 rows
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
ORDER BY "migration_id" ASC

-- flush 116 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 117 · 1 RTT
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

-- flush 118 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 119 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 120 · 1 RTT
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

-- flush 121 · 1 RTT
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

-- flush 122 · 1 RTT
-- [1]
COMMIT

-- flush 123 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 124 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 125 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 126 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 127 · 1 RTT
-- [1]
CREATE EXTENSION IF NOT EXISTS "pg_trgm" WITH SCHEMA "public"

-- flush 128 · 1 RTT
-- [1]
COMMIT

-- flush 129 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 130 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 131 · 1 RTT
-- [1] → 5 rows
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
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [7] → 4 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC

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
-- [1] → 5 rows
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
-- [1] → 15 rows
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
-- [3] → 25 rows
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
-- [4] → 6 rows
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
-- [7] → 4 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 137 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 138 · 1 RTT
-- [1] → 4 rows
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
ORDER BY "migration_id" ASC

-- flush 139 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 140 · 1 RTT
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

-- flush 141 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 142 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 143 · 1 RTT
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

-- flush 144 · 1 RTT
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
-- [7] → 4 rows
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

-- flush 145 · 1 RTT
-- [1]
COMMIT

-- flush 146 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 147 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 148 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 149 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 150 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "wing_stay" ("estate_wing_id" BIGINT NOT NULL, "stay" DATERANGE NOT NULL, CONSTRAINT "tp_mmevphbj" PRIMARY KEY ("estate_wing_id", "stay" WITHOUT OVERLAPS), CONSTRAINT "fk_nklqovuu" FOREIGN KEY ("estate_wing_id") REFERENCES "estate_wing" ("estate_wing_id"))

-- flush 151 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "ix_rynaqtca" ON "wing_stay" ("estate_wing_id")

-- flush 152 · 1 RTT
-- [1]
COMMIT

-- flush 153 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 154 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 155 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 156 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 157 · 1 RTT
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

-- flush 158 · 1 RTT
-- [1] → 17 rows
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
-- [3] → 29 rows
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
-- [4] → 7 rows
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
-- [7] → 4 rows
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC
-- [8] → 3 rows
SELECT "suite_tier_type_id", "code"
FROM "suite_tier_type"
ORDER BY "suite_tier_type_id" ASC
-- [9] → 2 rows
SELECT "hub_region_type_id", "code"
FROM "hub_region_type"
ORDER BY "hub_region_type_id" ASC

-- flush 159 · 1 RTT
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

-- flush 160 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)
