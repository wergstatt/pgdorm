-- pgdorm Assimilation Plan: <UTC_VER>_02_type_tables_and_naming_clash (02_type_tables_and_naming_clash)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table accounts -> account
ALTER TABLE "public"."accounts" RENAME TO "account";
-- [2] (ACCESS EXCLUSIVE) Rename table order_statuses -> order_status_type
ALTER TABLE "public"."order_statuses" RENAME TO "order_status_type";
-- [3] (ACCESS EXCLUSIVE) Rename table order_type -> order_kind
ALTER TABLE "public"."order_type" RENAME TO "order_kind";
-- [4] (ACCESS EXCLUSIVE) Rename table orders -> order
ALTER TABLE "public"."orders" RENAME TO "order";
-- [5] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE "public"."account" RENAME COLUMN "id" TO "account_id";
-- [6] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE "public"."order_status_type" RENAME COLUMN "id" TO "order_status_type_id";
-- [7] (ACCESS EXCLUSIVE) Rename column order_status_type.slug -> code
ALTER TABLE "public"."order_status_type" RENAME COLUMN "slug" TO "code";
-- [8] (ACCESS EXCLUSIVE) Rename column order_kind.id -> order_kind_id
ALTER TABLE "public"."order_kind" RENAME COLUMN "id" TO "order_kind_id";
-- [9] (ACCESS EXCLUSIVE) Rename column order.id -> order_id
ALTER TABLE "public"."order" RENAME COLUMN "id" TO "order_id";
-- [10] (ACCESS EXCLUSIVE) Rename column order.order_type_id -> order_kind_id
ALTER TABLE "public"."order" RENAME COLUMN "order_type_id" TO "order_kind_id";
-- [11] (ACCESS EXCLUSIVE) Rename column order.status_id -> order_status_type_id
ALTER TABLE "public"."order" RENAME COLUMN "status_id" TO "order_status_type_id";
-- [12] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE "public"."order_status_type" ALTER COLUMN "code" TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index ix_grriefbz on order
CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_grriefbz" ON "public"."order" ("order_status_type_id");
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index ix_hltnpbgg on order
CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_hltnpbgg" ON "public"."order" ("account_id");
-- [post-3] (SHARE UPDATE EXCLUSIVE) Create index ix_wvmmmatt on order
CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_wvmmmatt" ON "public"."order" ("order_kind_id") WHERE order_kind_id IS NOT NULL;
-- [post-4] (NONE) Sync TypeTable seeds for order_status_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO "public"."order_status_type" ("order_status_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("order_status_type_id") DO UPDATE SET "code" = EXCLUDED."code";
