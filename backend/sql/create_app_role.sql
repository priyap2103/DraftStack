-- STEP 1 of 2: create the restricted database role the running application uses. Run this ONCE, as the database owner
-- (on Supabase: SQL Editor, which runs as the `postgres` user).
--
--   1. Replace REPLACE_WITH_A_LONG_RANDOM_PASSWORD with a long random password. Do NOT commit the edited file and do not paste the
--      password into chat. Keep it in your password manager and in backend\.env (APP_DATABASE_URL).
--   2. Run the statement.
--   3. Then run sql/grant_app_role.sql (STEP 2) in the same place.
--
-- The role is deliberately powerless by itself: it is not a superuser, cannot create databases or roles, does NOT bypass row-level
-- security, and does not own any table. STEP 2 gives it only the table privileges the application needs.
create role draftstack_app login password 'REPLACE_WITH_A_LONG_RANDOM_PASSWORD'
    nosuperuser nocreatedb nocreaterole noreplication nobypassrls inherit;
