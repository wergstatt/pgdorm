-- pgdorm Assimilation Plan: 0001_assimilate (02_type_tables_and_naming_clash)
-- Checksum: 487736230972af223ed6fd5f2002fd3d29742551078cbe84fcc5aada814077a7
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table content_type -> content_kind
ALTER TABLE "public"."content_type" RENAME TO "content_kind";
-- [2] (ACCESS EXCLUSIVE) Rename table invoices -> invoice
ALTER TABLE "public"."invoices" RENAME TO "invoice";
-- [3] (ACCESS EXCLUSIVE) Rename table order_statuses -> order_status_type
ALTER TABLE "public"."order_statuses" RENAME TO "order_status_type";
-- [4] (ACCESS EXCLUSIVE) Rename column content_kind.id -> content_kind_id
ALTER TABLE "public"."content_kind" RENAME COLUMN "id" TO "content_kind_id";
-- [5] (ACCESS EXCLUSIVE) Rename column invoice.content_type_id -> content_kind_id
ALTER TABLE "public"."invoice" RENAME COLUMN "content_type_id" TO "content_kind_id";
-- [6] (ACCESS EXCLUSIVE) Rename column invoice.id -> invoice_id
ALTER TABLE "public"."invoice" RENAME COLUMN "id" TO "invoice_id";
-- [7] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE "public"."order_status_type" RENAME COLUMN "id" TO "order_status_type_id";
-- [8] (ACCESS EXCLUSIVE) Rename column order_status_type.slug -> code
ALTER TABLE "public"."order_status_type" RENAME COLUMN "slug" TO "code";
-- [9] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE "public"."order_status_type" ALTER COLUMN "code" TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index idx_invoice_content_kind_id on invoice
CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_invoice_content_kind_id" ON "public"."invoice" ("content_kind_id") WHERE content_kind_id IS NOT NULL;
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index idx_invoice_status_id on invoice
CREATE INDEX CONCURRENTLY IF NOT EXISTS "idx_invoice_status_id" ON "public"."invoice" ("status_id");
-- [post-3] (NONE) Sync TypeTable seeds for order_status_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO "public"."order_status_type" ("order_status_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT ("order_status_type_id") DO UPDATE SET "code" = EXCLUDED."code";
