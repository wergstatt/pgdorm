-- pgdorm Assimilation Plan: <UTC_VER>_02_type_tables_and_naming_clash (02_type_tables_and_naming_clash)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 3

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
-- [12] (ACCESS EXCLUSIVE) Rename constraint dormitories_id_not_null to nn_awafyvcn on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_id_not_null TO nn_awafyvcn;
-- [13] (ACCESS EXCLUSIVE) Rename constraint dormitories_email_not_null to nn_mmwvqtul on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_email_not_null TO nn_mmwvqtul;
-- [14] (ACCESS EXCLUSIVE) Rename constraint dormitories_pkey to pk_urpuwojh on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_pkey TO pk_urpuwojh;
-- [15] (ACCESS EXCLUSIVE) Rename constraint dormitories_email_key to uq_vramphnt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_email_key TO uq_vramphnt;
-- [16] (ACCESS EXCLUSIVE) Rename constraint rooms_id_not_null to nn_apdrykpj on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_id_not_null TO nn_apdrykpj;
-- [17] (ACCESS EXCLUSIVE) Rename constraint rooms_dormitory_id_not_null to nn_xyyuotaf on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_dormitory_id_not_null TO nn_xyyuotaf;
-- [18] (ACCESS EXCLUSIVE) Rename constraint rooms_category_id_not_null to nn_fdvlgmpk on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_category_id_not_null TO nn_fdvlgmpk;
-- [19] (ACCESS EXCLUSIVE) Rename constraint rooms_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_pkey TO pk_firfkjph;
-- [20] (ACCESS EXCLUSIVE) Rename constraint rooms_category_id_fkey to fk_bychcyoy on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_category_id_fkey TO fk_bychcyoy;
-- [21] (ACCESS EXCLUSIVE) Rename constraint rooms_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_dormitory_id_fkey TO fk_jwckuaya;
-- [22] (ACCESS EXCLUSIVE) Rename constraint rooms_room_type_id_fkey to fk_uwarmhuk on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_room_type_id_fkey TO fk_uwarmhuk;
-- [23] (ACCESS EXCLUSIVE) Rename constraint room_categories_id_not_null to nn_wadehbrx on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_id_not_null TO nn_wadehbrx;
-- [24] (ACCESS EXCLUSIVE) Alter column type room_category_type.code -> text
ALTER TABLE public.room_category_type
  ALTER COLUMN code TYPE TEXT;
-- [25] (ACCESS EXCLUSIVE) Rename constraint room_categories_slug_not_null to nn_tcluijbm on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_slug_not_null TO nn_tcluijbm;
-- [26] (ACCESS EXCLUSIVE) Rename constraint room_categories_pkey to pk_isqnmxfy on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_pkey TO pk_isqnmxfy;
-- [27] (ACCESS EXCLUSIVE) Rename constraint room_categories_slug_key to uq_wzwrddnw on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_slug_key TO uq_wzwrddnw;
-- [28] (ACCESS EXCLUSIVE) Rename constraint room_type_id_not_null to nn_kkbaiovq on room_kind
ALTER TABLE public.room_kind
  RENAME CONSTRAINT room_type_id_not_null TO nn_kkbaiovq;
-- [29] (ACCESS EXCLUSIVE) Rename constraint room_type_title_not_null to nn_mwwmnmki on room_kind
ALTER TABLE public.room_kind
  RENAME CONSTRAINT room_type_title_not_null TO nn_mwwmnmki;
-- [30] (ACCESS EXCLUSIVE) Rename constraint room_type_pkey to pk_qawcnklx on room_kind
ALTER TABLE public.room_kind
  RENAME CONSTRAINT room_type_pkey TO pk_qawcnklx;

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
