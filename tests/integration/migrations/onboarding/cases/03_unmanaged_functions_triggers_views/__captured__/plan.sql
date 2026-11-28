-- pgdorm Assimilation Plan: 0001_assimilate (03_unmanaged_functions_triggers_views)
-- Checksum: 6e62d5161751da7aa37e619041663171f2cb52b2df517f6c4e5961997b63c849
-- Ignored tables: (none)
-- Preserved unmanaged objects: 8

-- ===========================================================================
-- PHASE 1 (PRE-DDL): Review impacted unmanaged views, triggers, and routines
-- Drop any blocking views/matviews inside the transaction below before DDL.
-- ===========================================================================
-- [TRIGGER] trg_accounts_touch: Trigger 'trg_accounts_touch' on 'accounts' calls touch_account_fn(); verify trigger body against renamed table/columns.
--   CREATE TRIGGER trg_accounts_touch BEFORE INSERT OR UPDATE ON public.accounts FOR EACH ROW EXECUTE FUNCTION touch_account_fn()
-- [MATERIALIZED_VIEW] mv_account_counts: Materialized View 'mv_account_counts' depends on renamed table(s) accounts; recreate in external TX if column types or definitions change.
--   SELECT count(*) AS total
--      FROM accounts;
-- [VIEW] v_active_accounts: View 'v_active_accounts' depends on renamed table(s) accounts; recreate in external TX if column types or definitions change.
--   SELECT id,
--       email
--      FROM accounts
--     WHERE active;

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table accounts -> account
ALTER TABLE "public"."accounts" RENAME TO "account";
-- [2] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE "public"."account" RENAME COLUMN "id" TO "account_id";

-- ===========================================================================
-- PHASE 3 (POST-DDL): Recreate adjusted views, matviews, and routines here
-- ===========================================================================
-- TODO: Verify/recreate trigger trg_accounts_touch
-- TODO: Verify/recreate materialized_view mv_account_counts
-- TODO: Verify/recreate view v_active_accounts

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- (No post-commit online steps required)
