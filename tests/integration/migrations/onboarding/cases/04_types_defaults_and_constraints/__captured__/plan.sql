-- pgdorm Assimilation Plan: <UTC_VER>_04_types_defaults_and_constraints (04_types_defaults_and_constraints)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table orders -> order_record
ALTER TABLE public.orders
  RENAME TO order_record;
-- [2] (ACCESS EXCLUSIVE) Rename column order_record.id -> order_record_id
ALTER TABLE public.order_record
  RENAME COLUMN id TO order_record_id;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Validate constraint chk_retries on order_record
ALTER TABLE public.order_record
  VALIDATE CONSTRAINT chk_retries;
