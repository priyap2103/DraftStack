# DraftStack database: security review (phase DB-5)

This is the checklist from the database prompt, answered with evidence. "Evidence" names the automated test or file that proves it. A
claim without evidence is marked **not verified**. Everything was tested on PostgreSQL 16 in the Claude workspace; the items marked
*Supabase* need you to run something and report back.

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | Every tenant table has `organization_id` | done | `test_db_security_audit`, `test_db_upgrade` (22 tables) |
| 2 | Row-level security on every table except the migration log | done | `test_every_table_except_the_migration_log_has_row_level_security_and_policies` |
| 3 | No policy open to everybody | done | `test_no_policy_is_open_to_everybody`, static `test_policies_never_allow_unrestricted_access` |
| 4 | Every policy depends on the verified user | done | `test_every_policy_depends_on_the_verified_user` |
| 5 | No user context means no rows (fail closed) | done | `test_with_no_user_context_every_table_shows_zero_rows` (21 tables), garbage ids, unknown ids |
| 6 | Organization A cannot read, write, update, delete or move organization B's rows | done | `test_db_rls.py` (isolation on 14 tables, writes, updates, moves, vector search) |
| 7 | Application role is not owner, not superuser, no BYPASSRLS, owns nothing | done | `test_the_role_is_not_the_owner...`, `test_the_role_owns_nothing_and_is_a_member_of_nothing` |
| 8 | Role cannot create or drop objects, read the migration log, or truncate | done | `test_the_role_cannot_create_objects...`, `test_the_role_privileges_match_the_documented_matrix` |
| 9 | Privileges match the documented matrix, and only named columns are updatable | done | `test_the_role_privileges_match...`, `test_updatable_columns_for_people_are_exactly_the_documented_ones` |
| 10 | Roles inside an organization (member / manager / admin / owner) enforced | done | `test_db_rls.py` (deletes, services, approvals, memberships, invitations) |
| 11 | Only an owner can grant or remove `owner`; the last owner cannot leave | done | `test_an_admin_cannot_make_an_owner...`, `test_the_last_owner_cannot_leave_even_through_the_app_role` (this test found a real bug) |
| 12 | `SECURITY DEFINER` functions pin their search path (pg_temp last) | done | `test_every_security_definer_function_has_a_pinned_search_path...` (catalog) and the static twin |
| 13 | Functions that act for a person are not callable by PUBLIC | done | `test_functions_that_act_for_a_person_cannot_be_called_by_everybody` |
| 14 | Invitations: hash only, never `owner`, same message for every failure, bound to the invited e-mail | done | `test_accepting_an_invitation`, `test_an_invalid_invitation_is_refused...` |
| 15 | Proposal history and audit log cannot be changed or deleted by the application | done | `test_history_cannot_be_changed_or_deleted_even_by_an_owner`, `test_audit_log_is_append_only...` |
| 16 | Business rules in the database (status machine, no approval with unconfirmed prices, version numbers) | done | `test_db_proposals.py` |
| 17 | Privacy deletion of a person and of an organization, in one transaction, not touching other organizations | done | `test_db_privacy.py` |
| 18 | Audit and operations tables hold no content (briefs, prompts, answers, document text) | done | `test_the_audit_trail_survives...holds_no_content` (columns listed); `generation_runs.retrieval` is ids and distances only |
| 19 | No secret in any migration or SQL file | done | `test_no_migration_contains_a_password_or_secret`, `test_the_role_scripts_contain_a_placeholder...` |
| 20 | Migrations are additive and say how to undo them | done | `test_no_migration_destroys_data`, `test_db_migration_files_say_how_to_undo_them` |
| 21 | Upgrade from an old database keeps all data | done | `test_db_upgrade.py`, `test_005_...`, `test_006_...` |
| 22 | Indexed foreign keys | done | `test_db_indexes.py` |
| 23 | Role creation, grants and pooler behaviour on **Supabase** | verified on 2026-12-19 (your project) | `python scripts\setup_app_role.py` printed PASS: role exists, no superuser, no BYPASSRLS, can read `documents`, cannot delete `audit_logs`, login through the session pooler (port 5432, user `draftstack_app.PROJECTREF`) works, and it sees 0 rows with no user named. Then the real API created a profile, an organization and a proposal through that role, so the transaction-local user id does reach row-level security through the pooler |
| 24 | Supabase public API (PostgREST) cannot reach these tables | **not verified** | the tables have row-level security and the public roles hold no privilege and no policy, so access should be empty; confirm in the Supabase dashboard (Table Editor / API settings) |
| 25 | Backups and restore | **not verified** | rely on Supabase's own backups; a restore has never been tried |

## Real bugs the tests found during this work
1. **Last-owner rule bypass (DB-4):** the check ran under the caller's own policies; after deleting their owner row the caller could no longer
   see the organization and the check wrongly thought it was being deleted. Fixed (the check runs with the owner's rights).
2. **Client deletion would have destroyed approved proposals (DB-4):** the cascade runs with the owner's rights. A guard now runs first in the
   caller's context.
3. **`ON DELETE SET NULL` is an UPDATE (DB-3):** it was blocked by the history protection. The protected tables now allow clearing exactly the link columns.
4. **A first DB-3 design broke deleting a whole organization** (a plain foreign key from proposals to clients). Changed to cascade, guarded by the draft-only rule.

## Known limits and accepted risks
- **Compromised backend:** anyone who can run arbitrary SQL as `draftstack_app` can claim any user id. Row-level security defends against
  application bugs and compromised requests, not a compromised server. Mitigations that remain: the role's small privilege set, no deletes of
  history, the audit log.
- **The owner connection bypasses everything** (migrations need it). The running application must use `APP_DATABASE_URL`, never `DATABASE_URL`.
- The privileged-deletion exception relies on `current_user <> session_user`; it is proven with a real role, and must be re-checked if the
  deletion functions are ever moved or the pooler changes session handling.
- A document that itself states a fake price can still be shown as "verified" (a limit of the guardrails in phase 5, not of the database).
- No retention job for old audit rows, no storage files, no response cache exist yet, so nothing to delete there.
- Nothing in the application calls `connect_app()` yet; the tenant protection will be exercised end to end in the API phase.

## What to do on Supabase (in order)
1. Make sure the project has a recent backup (Dashboard, Database, Backups).
2. `python scripts\check_db.py` to apply migrations 005 to 009 (additive).
3. Run `backend\sql\create_app_role.sql` (edited copy, strong password) then `backend\sql\grant_app_role.sql` in the SQL Editor.
4. Add `APP_DATABASE_URL` to `backend\.env`, then ask me for a short read-only check script to confirm the role works end to end.
