-- pgdorm Assimilation Plan: <UTC_VER>_04_types_defaults_and_constraints (04_types_defaults_and_constraints)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 3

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
-- [3] (ACCESS EXCLUSIVE) Rename constraint bookings_id_not_null to nn_rogumink on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_id_not_null TO nn_rogumink;
-- [4] (ACCESS EXCLUSIVE) Rename constraint bookings_reference_not_null to nn_idbydvhe on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_reference_not_null TO nn_idbydvhe;
-- [5] (ACCESS EXCLUSIVE) Rename constraint bookings_priority_not_null to nn_uaxftqfm on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_priority_not_null TO nn_uaxftqfm;
-- [6] (ACCESS EXCLUSIVE) Rename constraint bookings_created_at_not_null to nn_gbzqvzbs on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_created_at_not_null TO nn_gbzqvzbs;
-- [7] (ACCESS EXCLUSIVE) Rename constraint bookings_retries_not_null to nn_jcudxmrq on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_retries_not_null TO nn_jcudxmrq;
-- [8] (ACCESS EXCLUSIVE) Rename constraint bookings_pkey to pk_pqoixbdn on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT bookings_pkey TO pk_pqoixbdn;
-- [9] (ACCESS EXCLUSIVE) Rename constraint chk_retries to ck_brccicqr on booking
ALTER TABLE public.booking
  RENAME CONSTRAINT chk_retries TO ck_brccicqr;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Validate constraint ck_brccicqr on booking
ALTER TABLE public.booking
  VALIDATE CONSTRAINT ck_brccicqr;
