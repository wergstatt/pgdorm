-- pgdorm wire transcript · example `online_migrations`
-- Captured live from PostgreSQL 18 by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples

-- flush 1 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 2 · 1 RTT
-- [1]
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 3 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 4 · 1 RTT
-- [1]
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 5 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 6 · 1 RTT
-- [1]
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 7 · 1 RTT
-- [1]
CREATE SCHEMA IF NOT EXISTS "_pgdorm"

-- flush 8 · 1 RTT
-- [1]
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 9 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."cli_command" ("cli_command_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("cli_command_id"), CONSTRAINT "cli_command_code_key" UNIQUE ("code"))

-- flush 10 · 1 RTT
-- [1] → 9 affected
INSERT INTO "_pgdorm"."cli_command" ("cli_command_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10), ($11, $12), ($13, $14), ($15, $16), ($17, $18)
ON CONFLICT ("cli_command_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 11 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."cli_outcome" ("cli_outcome_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("cli_outcome_id"), CONSTRAINT "cli_outcome_code_key" UNIQUE ("code"))

-- flush 12 · 1 RTT
-- [1] → 5 affected
INSERT INTO "_pgdorm"."cli_outcome" ("cli_outcome_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT ("cli_outcome_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 13 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."hazard_level" ("hazard_level_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("hazard_level_id"), CONSTRAINT "hazard_level_code_key" UNIQUE ("code"))

-- flush 14 · 1 RTT
-- [1] → 4 affected
INSERT INTO "_pgdorm"."hazard_level" ("hazard_level_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("hazard_level_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 15 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."lock_mode" ("lock_mode_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("lock_mode_id"), CONSTRAINT "lock_mode_code_key" UNIQUE ("code"))

-- flush 16 · 1 RTT
-- [1] → 5 affected
INSERT INTO "_pgdorm"."lock_mode" ("lock_mode_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT ("lock_mode_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 17 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration_event_type" ("migration_event_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("migration_event_type_id"), CONSTRAINT "migration_event_type_code_key" UNIQUE ("code"))

-- flush 18 · 1 RTT
-- [1] → 7 affected
INSERT INTO "_pgdorm"."migration_event_type" ("migration_event_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10), ($11, $12), ($13, $14)
ON CONFLICT ("migration_event_type_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 19 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration_mode" ("migration_mode_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("migration_mode_id"), CONSTRAINT "migration_mode_code_key" UNIQUE ("code"))

-- flush 20 · 1 RTT
-- [1] → 3 affected
INSERT INTO "_pgdorm"."migration_mode" ("migration_mode_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("migration_mode_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 21 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration_status" ("migration_status_id" INTEGER NOT NULL, "code" TEXT NOT NULL, PRIMARY KEY ("migration_status_id"), CONSTRAINT "migration_status_code_key" UNIQUE ("code"))

-- flush 22 · 1 RTT
-- [1] → 4 affected
INSERT INTO "_pgdorm"."migration_status" ("migration_status_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("migration_status_id") DO UPDATE SET "code" = EXCLUDED."code"

-- flush 23 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."cli_invocation" ("cli_invocation_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "cli_command_id" INTEGER NOT NULL, "cli_outcome_id" INTEGER NOT NULL, "target_schema" TEXT NOT NULL, "app_target" TEXT NOT NULL, "argv_json" JSONB NOT NULL, "flags_json" JSONB NOT NULL, "actor_host" TEXT NOT NULL, "exit_code" BIGINT, "summary_json" JSONB NOT NULL, "error_detail" TEXT, "started_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "finished_at" TIMESTAMP WITH TIME ZONE, "duration_ms" BIGINT, PRIMARY KEY ("cli_invocation_id"), CONSTRAINT "cli_invocation_cli_command_id_fkey" FOREIGN KEY ("cli_command_id") REFERENCES "_pgdorm"."cli_command" ("cli_command_id"), CONSTRAINT "cli_invocation_cli_outcome_id_fkey" FOREIGN KEY ("cli_outcome_id") REFERENCES "_pgdorm"."cli_outcome" ("cli_outcome_id"))

-- flush 24 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_cli_invocation_cli_command_id" ON "_pgdorm"."cli_invocation" ("cli_command_id")

-- flush 25 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_cli_invocation_cli_outcome_id" ON "_pgdorm"."cli_invocation" ("cli_outcome_id")

-- flush 26 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration" ("migration_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "target_schema" TEXT NOT NULL, "version" TEXT NOT NULL, "parent_version" TEXT, "name" TEXT NOT NULL, "migration_mode_id" INTEGER NOT NULL, "migration_status_id" INTEGER NOT NULL, "checksum" TEXT NOT NULL, "ops_json" JSONB NOT NULL, "schema_snapshot" JSONB NOT NULL, "locked_by" TEXT, "lease_expires_at" TIMESTAMP WITH TIME ZONE, "started_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "finished_at" TIMESTAMP WITH TIME ZONE, "duration_ms" BIGINT, "error_detail" TEXT, PRIMARY KEY ("migration_id"), CONSTRAINT "migration_migration_mode_id_fkey" FOREIGN KEY ("migration_mode_id") REFERENCES "_pgdorm"."migration_mode" ("migration_mode_id"), CONSTRAINT "migration_migration_status_id_fkey" FOREIGN KEY ("migration_status_id") REFERENCES "_pgdorm"."migration_status" ("migration_status_id"))

-- flush 27 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "_pgdorm_mig_linear_parent" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE (parent_version IS NOT NULL) AND (migration_status_id = 2)

-- flush 28 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "_pgdorm_mig_one_root" ON "_pgdorm"."migration" ("target_schema") WHERE (parent_version IS NULL) AND (migration_status_id = 2)

-- flush 29 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "_pgdorm_mig_one_running" ON "_pgdorm"."migration" ("target_schema") WHERE migration_status_id = 1

-- flush 30 · 1 RTT
-- [1]
CREATE UNIQUE INDEX IF NOT EXISTS "_pgdorm_mig_unique_applied" ON "_pgdorm"."migration" ("target_schema", "version") WHERE migration_status_id = 2

-- flush 31 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_migration_mode_id" ON "_pgdorm"."migration" ("migration_mode_id")

-- flush 32 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_migration_status_id" ON "_pgdorm"."migration" ("migration_status_id")

-- flush 33 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."cli_invocation_migration" ("cli_invocation_migration_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "cli_invocation_id" BIGINT NOT NULL, "migration_id" BIGINT NOT NULL, PRIMARY KEY ("cli_invocation_migration_id"), CONSTRAINT "cli_invocation_migration_cli_invocation_id_migration_id_key" UNIQUE ("cli_invocation_id", "migration_id"), CONSTRAINT "cli_invocation_migration_cli_invocation_id_fkey" FOREIGN KEY ("cli_invocation_id") REFERENCES "_pgdorm"."cli_invocation" ("cli_invocation_id") ON DELETE CASCADE, CONSTRAINT "cli_invocation_migration_migration_id_fkey" FOREIGN KEY ("migration_id") REFERENCES "_pgdorm"."migration" ("migration_id") ON DELETE CASCADE)

-- flush 34 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_cli_invocation_migration_migration_id" ON "_pgdorm"."cli_invocation_migration" ("migration_id")

-- flush 35 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration_event" ("migration_event_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "migration_id" BIGINT NOT NULL, "migration_event_type_id" INTEGER NOT NULL, "step_index" BIGINT, "duration_ms" BIGINT, "detail" TEXT, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), PRIMARY KEY ("migration_event_id"), CONSTRAINT "migration_event_migration_event_type_id_fkey" FOREIGN KEY ("migration_event_type_id") REFERENCES "_pgdorm"."migration_event_type" ("migration_event_type_id"), CONSTRAINT "migration_event_migration_id_fkey" FOREIGN KEY ("migration_id") REFERENCES "_pgdorm"."migration" ("migration_id") ON DELETE CASCADE)

-- flush 36 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_event_migration_event_type_id" ON "_pgdorm"."migration_event" ("migration_event_type_id")

-- flush 37 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_event_migration_id" ON "_pgdorm"."migration_event" ("migration_id")

-- flush 38 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "_pgdorm"."migration_step" ("migration_step_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "migration_id" BIGINT NOT NULL, "step_index" BIGINT NOT NULL, "op_kind" TEXT NOT NULL, "target_table" TEXT, "sql_text" TEXT, "lock_mode_id" INTEGER NOT NULL, "hazard_level_id" INTEGER NOT NULL, "transactional" BOOLEAN NOT NULL, "migration_status_id" INTEGER NOT NULL, "duration_ms" BIGINT, "executed_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "error_detail" TEXT, PRIMARY KEY ("migration_step_id"), CONSTRAINT "migration_step_hazard_level_id_fkey" FOREIGN KEY ("hazard_level_id") REFERENCES "_pgdorm"."hazard_level" ("hazard_level_id"), CONSTRAINT "migration_step_lock_mode_id_fkey" FOREIGN KEY ("lock_mode_id") REFERENCES "_pgdorm"."lock_mode" ("lock_mode_id"), CONSTRAINT "migration_step_migration_id_fkey" FOREIGN KEY ("migration_id") REFERENCES "_pgdorm"."migration" ("migration_id") ON DELETE CASCADE, CONSTRAINT "migration_step_migration_status_id_fkey" FOREIGN KEY ("migration_status_id") REFERENCES "_pgdorm"."migration_status" ("migration_status_id"))

-- flush 39 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_step_hazard_level_id" ON "_pgdorm"."migration_step" ("hazard_level_id")

-- flush 40 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_step_lock_mode_id" ON "_pgdorm"."migration_step" ("lock_mode_id")

-- flush 41 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_step_migration_id" ON "_pgdorm"."migration_step" ("migration_id")

-- flush 42 · 1 RTT
-- [1]
CREATE INDEX IF NOT EXISTS "idx_migration_step_migration_status_id" ON "_pgdorm"."migration_step" ("migration_status_id")

-- flush 43 · 1 RTT
-- [1]
COMMIT

-- flush 44 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 45 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 46 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 47 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 48 · 1 RTT
-- [1]
CREATE TABLE IF NOT EXISTS "dorm_badge" ("dorm_badge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "code" TEXT NOT NULL, "holder_name" TEXT NOT NULL, PRIMARY KEY ("dorm_badge_id"), CONSTRAINT "dorm_badge_code_key" UNIQUE ("code"))

-- flush 49 · 1 RTT
-- [1]
COMMIT

-- flush 50 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 51 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 52 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 53 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 54 · 1 RTT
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

-- flush 55 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 56 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 57 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 58 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 59 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 60 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 61 · 1 RTT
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

-- flush 62 · 1 RTT
-- [1] → 1 affected
INSERT INTO "dorm_badge" ("code", "holder_name")
VALUES ($1, $2)

-- flush 63 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 64 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 65 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dorm_badge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "code" TEXT NOT NULL, "holder_name" TEXT NOT NULL, "rfid_tag" TEXT, "tusk_span_cm" BIGINT, CONSTRAINT "badge_tusk_positive" CHECK (tusk_span_cm IS NULL OR tusk_span_cm > 0)) ON COMMIT DROP

-- flush 66 · 1 RTT
-- [1] → 1 row
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 67 · 1 RTT
-- [1] → 5 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 68 · 1 RTT
-- [1]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 69 · 1 RTT
-- [1] → 1 row
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 70 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 71 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 72 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 73 · 1 RTT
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

-- flush 74 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 75 · 1 RTT
-- [1] → 3 rows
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
-- [3] → 5 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 1 row
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 76 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE "_pgdorm_canon_0" ("dorm_badge_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "code" TEXT NOT NULL, "holder_name" TEXT NOT NULL, "rfid_tag" TEXT, "tusk_span_cm" BIGINT, CONSTRAINT "badge_tusk_positive" CHECK (tusk_span_cm IS NULL OR tusk_span_cm > 0)) ON COMMIT DROP

-- flush 77 · 1 RTT
-- [1] → 1 row
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1)

-- flush 78 · 1 RTT
-- [1] → 5 rows
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3

-- flush 79 · 1 RTT
-- [1]
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)

-- flush 80 · 1 RTT
-- [1] → 1 row
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2

-- flush 81 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 82 · 1 RTT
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

-- flush 83 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 84 · 1 RTT
-- [1] → 1 row
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1

-- flush 85 · 1 RTT
-- [1] → 12 rows
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 86 · 1 RTT
-- [1] → 67 rows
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
-- [2] → 4 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1)
-- [3] → 82 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 23 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)
-- [6] → 3 rows
SELECT "migration_mode_id", "code"
FROM "_pgdorm"."migration_mode"
ORDER BY "migration_mode_id" ASC
-- [7] → 4 rows
SELECT "migration_status_id", "code"
FROM "_pgdorm"."migration_status"
ORDER BY "migration_status_id" ASC
-- [8] → 7 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC
-- [9] → 4 rows
SELECT "hazard_level_id", "code"
FROM "_pgdorm"."hazard_level"
ORDER BY "hazard_level_id" ASC
-- [10] → 5 rows
SELECT "lock_mode_id", "code"
FROM "_pgdorm"."lock_mode"
ORDER BY "lock_mode_id" ASC
-- [11] → 9 rows
SELECT "cli_command_id", "code"
FROM "_pgdorm"."cli_command"
ORDER BY "cli_command_id" ASC
-- [12] → 5 rows
SELECT "cli_outcome_id", "code"
FROM "_pgdorm"."cli_outcome"
ORDER BY "cli_outcome_id" ASC

-- flush 87 · 1 RTT
-- [1]
COMMIT

-- flush 88 · 1 RTT
-- [1]
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6

-- flush 89 · 1 RTT
-- [1] → 1 row
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail"

-- flush 90 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 91 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 92 · 1 RTT
-- [1]
ALTER TABLE "dorm_badge" ADD COLUMN "rfid_tag" TEXT

-- flush 93 · 1 RTT
-- [1]
ALTER TABLE "dorm_badge" ADD COLUMN "tusk_span_cm" BIGINT

-- flush 94 · 1 RTT
-- [1]
COMMIT

-- flush 95 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 96 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 97 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 98 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 99 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 100 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 101 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 102 · 1 RTT
-- [1]
ALTER TABLE "dorm_badge" ADD CONSTRAINT "dorm_badge_rfid_tag_key" UNIQUE USING INDEX "dorm_badge_rfid_tag_key"

-- flush 103 · 1 RTT
-- [1]
ALTER TABLE "dorm_badge" ADD CONSTRAINT "badge_tusk_positive" CHECK (tusk_span_cm IS NULL OR tusk_span_cm > 0) NOT VALID

-- flush 104 · 1 RTT
-- [1]
COMMIT

-- flush 105 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 106 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 107 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 108 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 109 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 110 · 1 RTT
-- [1]
ALTER TABLE "dorm_badge" VALIDATE CONSTRAINT "badge_tusk_positive"

-- flush 111 · 1 RTT
-- [1]
COMMIT

-- flush 112 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)

-- flush 113 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 114 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 115 · 1 RTT
-- [1] → 5 rows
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
-- [3] → 7 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 116 · 1 RTT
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

-- flush 117 · 1 RTT
-- [1] → 1 affected
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5)

-- flush 118 · 1 RTT
-- [1] → 1 row
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC

-- flush 119 · 1 RTT
-- [1] → 5 rows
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
-- [3] → 7 rows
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
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = ANY($2)
ORDER BY "conname" ASC
-- [4] → 2 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid")
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC
-- [5]
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1)

-- flush 120 · 1 RTT
-- [1] → 1 row
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2

-- flush 121 · 1 RTT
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

-- flush 122 · 1 RTT
-- [1] → 1 row
UPDATE "dorm_badge"
SET
  "rfid_tag" = $1,
  "tusk_span_cm" = $2
WHERE "code" = $3
RETURNING "dorm_badge_id", "code", "holder_name", "rfid_tag", "tusk_span_cm"
