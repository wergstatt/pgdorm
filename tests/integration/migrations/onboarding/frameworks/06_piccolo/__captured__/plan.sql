-- pgdorm Assimilation Plan: 0001_assimilate (06_piccolo)
-- Checksum: 251ddb5babd2c29ee34af0c0266f832dc5326cda537dc95450bf549f08d2d322
-- Ignored tables: migration
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table order_status -> order_status_type
ALTER TABLE "public"."order_status" RENAME TO "order_status_type";
-- [2] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE "public"."account" RENAME COLUMN "id" TO "account_id";
-- [3] (ACCESS EXCLUSIVE) Rename column order.id -> order_id
ALTER TABLE "public"."order" RENAME COLUMN "id" TO "order_id";
-- [4] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE "public"."order_status_type" RENAME COLUMN "id" TO "order_status_type_id";
-- [5] (ACCESS EXCLUSIVE) Rename column order_tag.id -> order_tag_id
ALTER TABLE "public"."order_tag" RENAME COLUMN "id" TO "order_tag_id";
-- [6] (ACCESS EXCLUSIVE) Rename column tag.id -> tag_id
ALTER TABLE "public"."tag" RENAME COLUMN "id" TO "tag_id";
-- [7] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE "public"."order_status_type" ALTER COLUMN "code" TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index idx_order_account_id on order
CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_order_account_id" ON "public"."order" ("account_id");
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index idx_order_status_id on order
CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_order_status_id" ON "public"."order" ("status_id");
-- [post-3] (NONE) Sync TypeTable seeds for order_status_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO "public"."order_status_type" ("order_status_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("order_status_type_id") DO UPDATE SET "code" = EXCLUDED."code";
-- [post-4] (SHARE UPDATE EXCLUSIVE) Create index idx_order_tag_tag_id on order_tag
CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_order_tag_tag_id" ON "public"."order_tag" ("tag_id");
