-- pgdorm Assimilation Plan: <UTC_VER>_04_django (04_django)
-- Checksum: <CHECKSUM>
-- Ignored tables: django_content_type, django_migrations
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table dorm_room_amenitys -> dorm_room_amenity
ALTER TABLE public.dorm_room_amenitys
  RENAME TO dorm_room_amenity;
-- [2] (ACCESS EXCLUSIVE) Rename table dorm_roomcategory -> dorm_roomcategory_type
ALTER TABLE public.dorm_roomcategory
  RENAME TO dorm_roomcategory_type;
-- [3] (ACCESS EXCLUSIVE) Rename column dorm_amenity.id -> dorm_amenity_id
ALTER TABLE public.dorm_amenity
  RENAME COLUMN id TO dorm_amenity_id;
-- [4] (ACCESS EXCLUSIVE) Rename column dorm_dormitory.id -> dorm_dormitory_id
ALTER TABLE public.dorm_dormitory
  RENAME COLUMN id TO dorm_dormitory_id;
-- [5] (ACCESS EXCLUSIVE) Rename column dorm_room.category_id -> dorm_roomcategory_type_id
ALTER TABLE public.dorm_room
  RENAME COLUMN category_id TO dorm_roomcategory_type_id;
-- [6] (ACCESS EXCLUSIVE) Rename column dorm_room.dormitory_id -> dormitory_dorm_dormitory_id
ALTER TABLE public.dorm_room
  RENAME COLUMN dormitory_id TO dormitory_dorm_dormitory_id;
-- [7] (ACCESS EXCLUSIVE) Rename column dorm_room.id -> dorm_room_id
ALTER TABLE public.dorm_room
  RENAME COLUMN id TO dorm_room_id;
-- [8] (ACCESS EXCLUSIVE) Rename column dorm_room_amenity.amenity_id -> amenity_dorm_amenity_id
ALTER TABLE public.dorm_room_amenity
  RENAME COLUMN amenity_id TO amenity_dorm_amenity_id;
-- [9] (ACCESS EXCLUSIVE) Rename column dorm_room_amenity.id -> dorm_room_amenity_id
ALTER TABLE public.dorm_room_amenity
  RENAME COLUMN id TO dorm_room_amenity_id;
-- [10] (ACCESS EXCLUSIVE) Rename column dorm_room_amenity.room_id -> room_dorm_room_id
ALTER TABLE public.dorm_room_amenity
  RENAME COLUMN room_id TO room_dorm_room_id;
-- [11] (ACCESS EXCLUSIVE) Rename column dorm_roomcategory_type.id -> dorm_roomcategory_type_id
ALTER TABLE public.dorm_roomcategory_type
  RENAME COLUMN id TO dorm_roomcategory_type_id;
-- [12] (ACCESS EXCLUSIVE) Drop identity on dorm_roomcategory_type.dorm_roomcategory_type_id
ALTER TABLE public.dorm_roomcategory_type
  ALTER COLUMN dorm_roomcategory_type_id DROP IDENTITY IF EXISTS;
-- [13] (ACCESS EXCLUSIVE) Alter column type dorm_roomcategory_type.code -> text
ALTER TABLE public.dorm_roomcategory_type
  ALTER COLUMN code TYPE TEXT;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (NONE) Seed new TypeTable rows for dorm_roomcategory_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.dorm_roomcategory_type (dorm_roomcategory_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (dorm_roomcategory_type_id) DO NOTHING;
