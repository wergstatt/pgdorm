-- pgdorm Assimilation Plan: 0001_assimilate (04_django)
-- Checksum: 55321e0114364110c7e82fe0886aa76f0d254990dce93b1b019364bdf6e0847e
-- Ignored tables: django_content_type, django_migrations
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table billing_order_tags -> billing_order_tag
ALTER TABLE "public"."billing_order_tags" RENAME TO "billing_order_tag";
-- [2] (ACCESS EXCLUSIVE) Rename table billing_orderstatus -> billing_orderstatus_type
ALTER TABLE "public"."billing_orderstatus" RENAME TO "billing_orderstatus_type";
-- [3] (ACCESS EXCLUSIVE) Rename column billing_account.id -> billing_account_id
ALTER TABLE "public"."billing_account" RENAME COLUMN "id" TO "billing_account_id";
-- [4] (ACCESS EXCLUSIVE) Rename column billing_order.id -> billing_order_id
ALTER TABLE "public"."billing_order" RENAME COLUMN "id" TO "billing_order_id";
-- [5] (ACCESS EXCLUSIVE) Rename column billing_order_tag.id -> billing_order_tag_id
ALTER TABLE "public"."billing_order_tag" RENAME COLUMN "id" TO "billing_order_tag_id";
-- [6] (ACCESS EXCLUSIVE) Rename column billing_orderstatus_type.id -> billing_orderstatus_type_id
ALTER TABLE "public"."billing_orderstatus_type" RENAME COLUMN "id" TO "billing_orderstatus_type_id";
-- [7] (ACCESS EXCLUSIVE) Rename column billing_tag.id -> billing_tag_id
ALTER TABLE "public"."billing_tag" RENAME COLUMN "id" TO "billing_tag_id";
-- [8] (ACCESS EXCLUSIVE) Drop identity on billing_orderstatus_type.billing_orderstatus_type_id
ALTER TABLE "public"."billing_orderstatus_type" ALTER COLUMN "billing_orderstatus_type_id" DROP IDENTITY IF EXISTS;
-- [9] (ACCESS EXCLUSIVE) Alter column type billing_orderstatus_type.code -> text
ALTER TABLE "public"."billing_orderstatus_type" ALTER COLUMN "code" TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Drop index billing_order_tags_order_id_idx
DROP INDEX CONCURRENTLY IF EXISTS "public"."billing_order_tags_order_id_idx";
-- [post-2] (NONE) Sync TypeTable seeds for billing_orderstatus_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO "public"."billing_orderstatus_type" ("billing_orderstatus_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("billing_orderstatus_type_id") DO UPDATE SET "code" = EXCLUDED."code";
