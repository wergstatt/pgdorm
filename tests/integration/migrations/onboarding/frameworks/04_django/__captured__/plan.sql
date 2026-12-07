-- pgdorm Assimilation Plan: <UTC_VER>_04_django (04_django)
-- Checksum: <CHECKSUM>
-- Ignored tables: django_content_type, django_migrations
-- Preserved unmanaged objects: 3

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
-- [12] (ACCESS EXCLUSIVE) Rename constraint dorm_amenity_id_not_null to nn_gjlfnktw on dorm_amenity
ALTER TABLE public.dorm_amenity
  RENAME CONSTRAINT dorm_amenity_id_not_null TO nn_gjlfnktw;
-- [13] (ACCESS EXCLUSIVE) Rename constraint dorm_amenity_pkey to pk_gzynboyw on dorm_amenity
ALTER TABLE public.dorm_amenity
  RENAME CONSTRAINT dorm_amenity_pkey TO pk_gzynboyw;
-- [14] (ACCESS EXCLUSIVE) Rename constraint dorm_amenity_name_key to uq_mcukolnj on dorm_amenity
ALTER TABLE public.dorm_amenity
  RENAME CONSTRAINT dorm_amenity_name_key TO uq_mcukolnj;
-- [15] (ACCESS EXCLUSIVE) Rename constraint dorm_dormitory_id_not_null to nn_vbppfoec on dorm_dormitory
ALTER TABLE public.dorm_dormitory
  RENAME CONSTRAINT dorm_dormitory_id_not_null TO nn_vbppfoec;
-- [16] (ACCESS EXCLUSIVE) Rename constraint dorm_dormitory_pkey to pk_ljlthkyp on dorm_dormitory
ALTER TABLE public.dorm_dormitory
  RENAME CONSTRAINT dorm_dormitory_pkey TO pk_ljlthkyp;
-- [17] (ACCESS EXCLUSIVE) Rename constraint dorm_dormitory_email_key to uq_tqeaxypx on dorm_dormitory
ALTER TABLE public.dorm_dormitory
  RENAME CONSTRAINT dorm_dormitory_email_key TO uq_tqeaxypx;
-- [18] (ACCESS EXCLUSIVE) Rename constraint dorm_room_id_not_null to nn_kjzpnqys on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_id_not_null TO nn_kjzpnqys;
-- [19] (ACCESS EXCLUSIVE) Rename constraint dorm_room_dormitory_id_not_null to nn_hzehuijy on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_dormitory_id_not_null TO nn_hzehuijy;
-- [20] (ACCESS EXCLUSIVE) Rename constraint dorm_room_category_id_not_null to nn_ofkbjafk on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_category_id_not_null TO nn_ofkbjafk;
-- [21] (ACCESS EXCLUSIVE) Rename constraint dorm_room_pkey to pk_ehbtddrl on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_pkey TO pk_ehbtddrl;
-- [22] (ACCESS EXCLUSIVE) Rename constraint dorm_room_category_id_fkey to fk_aocuxpyh on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_category_id_fkey TO fk_aocuxpyh;
-- [23] (ACCESS EXCLUSIVE) Rename constraint dorm_room_dormitory_id_fkey to fk_skaqaxvp on dorm_room
ALTER TABLE public.dorm_room
  RENAME CONSTRAINT dorm_room_dormitory_id_fkey TO fk_skaqaxvp;
-- [24] (ACCESS EXCLUSIVE) Rename index dorm_room_category_id_idx to ix_tybfsnep on dorm_room
ALTER INDEX public.dorm_room_category_id_idx
  RENAME TO ix_tybfsnep;
-- [25] (ACCESS EXCLUSIVE) Rename index dorm_room_dormitory_id_idx to ix_wujjqwip on dorm_room
ALTER INDEX public.dorm_room_dormitory_id_idx
  RENAME TO ix_wujjqwip;
-- [26] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_id_not_null to nn_qhtncwhr on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_id_not_null TO nn_qhtncwhr;
-- [27] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_room_id_not_null to nn_niildsvx on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_room_id_not_null TO nn_niildsvx;
-- [28] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_amenity_id_not_null to nn_uakgcenr on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_amenity_id_not_null TO nn_uakgcenr;
-- [29] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_pkey to pk_wuswyqmv on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_pkey TO pk_wuswyqmv;
-- [30] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_amenity_id_fkey to fk_mhwfquvm on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_amenity_id_fkey TO fk_mhwfquvm;
-- [31] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_room_id_fkey to fk_taraalhy on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_room_id_fkey TO fk_taraalhy;
-- [32] (ACCESS EXCLUSIVE) Rename constraint dorm_room_amenitys_room_id_amenity_id_key to uq_svznoxkp on dorm_room_amenity
ALTER TABLE public.dorm_room_amenity
  RENAME CONSTRAINT dorm_room_amenitys_room_id_amenity_id_key TO uq_svznoxkp;
-- [33] (ACCESS EXCLUSIVE) Rename index dorm_room_amenitys_amenity_id_idx to ix_yyvuqtym on dorm_room_amenity
ALTER INDEX public.dorm_room_amenitys_amenity_id_idx
  RENAME TO ix_yyvuqtym;
-- [34] (ACCESS EXCLUSIVE) Rename index dorm_room_amenitys_room_id_idx to ix_npyxhnok on dorm_room_amenity
ALTER INDEX public.dorm_room_amenitys_room_id_idx
  RENAME TO ix_npyxhnok;
-- [35] (ACCESS EXCLUSIVE) Drop identity on dorm_roomcategory_type.dorm_roomcategory_type_id
ALTER TABLE public.dorm_roomcategory_type
  ALTER COLUMN dorm_roomcategory_type_id DROP IDENTITY IF EXISTS;
-- [36] (ACCESS EXCLUSIVE) Rename constraint dorm_roomcategory_id_not_null to nn_ufgoirym on dorm_roomcategory_type
ALTER TABLE public.dorm_roomcategory_type
  RENAME CONSTRAINT dorm_roomcategory_id_not_null TO nn_ufgoirym;
-- [37] (ACCESS EXCLUSIVE) Alter column type dorm_roomcategory_type.code -> text
ALTER TABLE public.dorm_roomcategory_type
  ALTER COLUMN code TYPE TEXT;
-- [38] (ACCESS EXCLUSIVE) Rename constraint dorm_roomcategory_code_not_null to nn_wdiokxsr on dorm_roomcategory_type
ALTER TABLE public.dorm_roomcategory_type
  RENAME CONSTRAINT dorm_roomcategory_code_not_null TO nn_wdiokxsr;
-- [39] (ACCESS EXCLUSIVE) Rename constraint dorm_roomcategory_pkey to pk_kshtsblc on dorm_roomcategory_type
ALTER TABLE public.dorm_roomcategory_type
  RENAME CONSTRAINT dorm_roomcategory_pkey TO pk_kshtsblc;
-- [40] (ACCESS EXCLUSIVE) Rename constraint dorm_roomcategory_code_key to uq_ojaiwwhx on dorm_roomcategory_type
ALTER TABLE public.dorm_roomcategory_type
  RENAME CONSTRAINT dorm_roomcategory_code_key TO uq_ojaiwwhx;
-- [41] (NONE) Seed new TypeTable rows for dorm_roomcategory_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.dorm_roomcategory_type (dorm_roomcategory_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (dorm_roomcategory_type_id) DO NOTHING;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- (No post-commit online steps required)
