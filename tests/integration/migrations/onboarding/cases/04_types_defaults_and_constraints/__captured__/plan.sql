-- pgdorm Assimilation Plan: 0001_assimilate (04_types_defaults_and_constraints)
-- Checksum: 0f204a390dc4e0c50fcc182e713f0291f9e98f9f05e9a197edcf0f0bfcb2129c
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table tickets -> ticket
ALTER TABLE "public"."tickets" RENAME TO "ticket";
-- [2] (ACCESS EXCLUSIVE) Rename column ticket.id -> ticket_id
ALTER TABLE "public"."ticket" RENAME COLUMN "id" TO "ticket_id";

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Validate constraint chk_retries on ticket
ALTER TABLE "public"."ticket" VALIDATE CONSTRAINT "chk_retries";
