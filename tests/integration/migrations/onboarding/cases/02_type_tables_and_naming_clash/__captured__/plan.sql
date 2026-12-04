-- pgdorm Assimilation Plan: <UTC_VER>_02_type_tables_and_naming_clash (02_type_tables_and_naming_clash)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table dormitories -> dormitory
ALTER TABLE public.dormitories
  RENAME TO dormitory;
-- [2] (ACCESS EXCLUSIVE) Rename table room_categories -> room_category_type
ALTER TABLE public.room_categories
  RENAME TO room_category_type;
-- [3] (ACCESS EXCLUSIVE) Rename table room_type -> room_kind
ALTER TABLE public.room_type
  RENAME TO room_kind;
-- [4] (ACCESS EXCLUSIVE) Rename table rooms -> room
ALTER TABLE public.rooms
  RENAME TO room;
-- [5] (ACCESS EXCLUSIVE) Rename column dormitory.id -> dormitory_id
ALTER TABLE public.dormitory
  RENAME COLUMN id TO dormitory_id;
-- [6] (ACCESS EXCLUSIVE) Rename column room_category_type.id -> room_category_type_id
ALTER TABLE public.room_category_type
  RENAME COLUMN id TO room_category_type_id;
-- [7] (ACCESS EXCLUSIVE) Rename column room_category_type.slug -> code
ALTER TABLE public.room_category_type
  RENAME COLUMN slug TO code;
-- [8] (ACCESS EXCLUSIVE) Rename column room_kind.id -> room_kind_id
ALTER TABLE public.room_kind
  RENAME COLUMN id TO room_kind_id;
-- [9] (ACCESS EXCLUSIVE) Rename column room.category_id -> room_category_type_id
ALTER TABLE public.room
  RENAME COLUMN category_id TO room_category_type_id;
-- [10] (ACCESS EXCLUSIVE) Rename column room.id -> room_id
ALTER TABLE public.room
  RENAME COLUMN id TO room_id;
-- [11] (ACCESS EXCLUSIVE) Rename column room.room_type_id -> room_kind_id
ALTER TABLE public.room
  RENAME COLUMN room_type_id TO room_kind_id;
-- [12] (ACCESS EXCLUSIVE) Alter column type room_category_type.code -> text
ALTER TABLE public.room_category_type
  ALTER COLUMN code TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index ix_ahydnlmb on room
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ahydnlmb
  ON public.room (dormitory_id);
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index ix_gxlaxxty on room
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_gxlaxxty
  ON public.room (room_kind_id)
  WHERE room_kind_id IS NOT NULL;
-- [post-3] (SHARE UPDATE EXCLUSIVE) Create index ix_hmmggazq on room
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_hmmggazq
  ON public.room (room_category_type_id);
-- [post-4] (NONE) Seed new TypeTable rows for room_category_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (room_category_type_id) DO NOTHING;
