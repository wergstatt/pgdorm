-- pgdorm Assimilation Plan: <UTC_VER>_04_types_defaults_and_constraints (04_types_defaults_and_constraints)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table bookings -> booking
ALTER TABLE public.bookings
  RENAME TO booking;
-- [2] (ACCESS EXCLUSIVE) Rename column booking.id -> booking_id
ALTER TABLE public.booking
  RENAME COLUMN id TO booking_id;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Validate constraint chk_retries on booking
ALTER TABLE public.booking
  VALIDATE CONSTRAINT chk_retries;
