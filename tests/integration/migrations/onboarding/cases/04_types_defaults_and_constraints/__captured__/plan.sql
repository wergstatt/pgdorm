-- pgdorm Assimilation Plan: 0001_assimilate (04_types_defaults_and_constraints)
-- Checksum: 0c20c79354492d27ae9fac80e03ba3d22a47678a8d2184b7751e4fffac0b0e79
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
-- (No post-commit online steps required)
