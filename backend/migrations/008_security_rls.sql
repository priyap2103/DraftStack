-- Migration 008 (DB-4): row-level security. This is what makes one organization's data invisible to another at the DATABASE level.
-- ADDITIVE ONLY: functions, policies and one trigger; no table changes shape.
--
-- HOW IT WORKS
--   * The backend connects as a restricted role (draftstack_app, created by backend/sql/create_app_role.sql). That role is not the table
--     owner and has no BYPASSRLS, so every policy below applies to it.
--   * For each request the backend runs user_context(), which sets the VERIFIED user id for one transaction (app.user_id).
--   * The helper functions turn that id into "which organizations am I an active member of" and "do I have at least role X there".
--   * No user id, an invalid one, or a user with no active membership gives ZERO rows, never an error and never everything.
--   * The table owner (the role that runs migrations) still bypasses these policies. That is on purpose: migrations and maintenance
--     scripts need it. It also means the running application must NEVER connect as the owner.
--
-- HOW TO UNDO (manual): drop the policies and functions created here, e.g.
--   drop policy <name> on <table>;  (see select * from pg_policies)
--   drop function app_user_id(), app_my_orgs(), app_has_role(uuid, text), create_organization(text, text), accept_invitation(text),
--                 list_teammates(uuid), delete_organization(uuid), delete_user_data() cascade;
--   drop trigger clients_delete_rules on clients; drop function guard_client_delete();
--   alter function bump_knowledge_base_version() security invoker; alter function prepare_proposal_version() security invoker;
--   alter function guard_pricing_overlap() security invoker; alter function enforce_last_owner() security invoker;
--   delete from schema_migrations where version = '008_security_rls.sql';

-- ---------------------------------------------------------------------------------------------------------------------
-- 1. Helper functions
-- ---------------------------------------------------------------------------------------------------------------------
-- The verified user id of this transaction, or NULL (setting missing, empty or not a uuid). NULL makes every policy false.
create function app_user_id() returns uuid language plpgsql stable as $$
declare v text := nullif(current_setting('app.user_id', true), '');
begin
    return v::uuid;
exception when invalid_text_representation then
    return null;
end
$$;

-- The organizations where the user is an ACTIVE member and the organization itself is active. SECURITY DEFINER so the lookup in
-- organization_memberships is not itself filtered by that table's policies (which would loop forever).
create function app_my_orgs() returns setof uuid language sql stable security definer as $$
    select m.organization_id
    from organization_memberships m join organizations o on o.id = m.organization_id
    where m.user_id = app_user_id() and m.status = 'active' and o.status = 'active'
$$;

-- Does the user have AT LEAST this role in this organization? member < manager < admin < owner. An unknown role name gives false.
create function app_has_role(org uuid, min_role text) returns boolean language sql stable security definer as $$
    select coalesce((
        select (case m.role when 'member' then 1 when 'manager' then 2 when 'admin' then 3 when 'owner' then 4 end)
            >= (case min_role when 'member' then 1 when 'manager' then 2 when 'admin' then 3 when 'owner' then 4 end)
        from organization_memberships m join organizations o on o.id = m.organization_id
        where m.organization_id = org and m.user_id = app_user_id() and m.status = 'active' and o.status = 'active'
    ), false)
$$;

-- ---------------------------------------------------------------------------------------------------------------------
-- 2. Things a normal policy cannot express, as SECURITY DEFINER functions (they run with the owner's rights but check the caller)
-- ---------------------------------------------------------------------------------------------------------------------
-- A new organization needs its first owner membership, but a policy would not let a non-member create one. This function does both
-- steps in one transaction and refuses unless there is a verified user with a profile.
create function create_organization(p_name text, p_slug text) returns uuid language plpgsql security definer as $$
declare uid uuid := app_user_id(); org uuid;
begin
    if uid is null or not exists (select 1 from profiles where id = uid and status = 'active') then
        raise exception 'A verified, active user is required.' using errcode = 'insufficient_privilege';
    end if;
    if (select count(*) from organization_memberships where user_id = uid and role = 'owner' and status = 'active') >= 5 then
        raise exception 'You already own the maximum of 5 organizations.' using errcode = 'check_violation';
    end if;
    insert into organizations (name, slug) values (p_name, p_slug) returning id into org;
    insert into organization_memberships (organization_id, user_id, role) values (org, uid, 'owner');
    insert into audit_logs (organization_id, actor_user_id, action, entity_type, entity_id)
        values (org, uid, 'organization_created', 'organization', org);
    return org;
end
$$;

-- Accept an invitation with the secret token from the e-mailed link. Only a hash of the token is stored. Every failure gives the SAME
-- message, so a guesser learns nothing about which invitations exist. The invitation must be pending, unexpired and addressed to the
-- caller's own e-mail address.
create function accept_invitation(p_token text) returns uuid language plpgsql security definer as $$
declare uid uuid := app_user_id(); inv invitations%rowtype; my_email text;
begin
    select email into my_email from profiles where id = uid and status = 'active';
    if uid is null or my_email is null then
        raise exception 'A verified, active user is required.' using errcode = 'insufficient_privilege';
    end if;
    select * into inv from invitations
        where token_hash = encode(sha256(convert_to(coalesce(p_token, ''), 'UTF8')), 'hex') for update;
    if not found or inv.status <> 'pending' or inv.expires_at <= now() or inv.email <> my_email then
        raise exception 'This invitation is not valid.' using errcode = 'insufficient_privilege';
    end if;
    if exists (select 1 from organization_memberships where organization_id = inv.organization_id and user_id = uid and status = 'active') then
        raise exception 'You are already a member of this organization.' using errcode = 'check_violation';
    end if;
    insert into organization_memberships (organization_id, user_id, role, status)
        values (inv.organization_id, uid, inv.role, 'active')
        on conflict (organization_id, user_id) do update set role = excluded.role, status = 'active', joined_at = now();
    update invitations set status = 'accepted' where id = inv.id;
    insert into audit_logs (organization_id, actor_user_id, action, entity_type, entity_id)
        values (inv.organization_id, uid, 'invitation_accepted', 'invitation', inv.id);
    return inv.organization_id;
end
$$;

-- The people in an organization the caller belongs to: id, display name and role, but NOT e-mail addresses.
create function list_teammates(p_org uuid) returns table (user_id uuid, display_name text, role text)
    language sql stable security definer as $$
    select m.user_id, p.display_name, m.role
    from organization_memberships m join profiles p on p.id = m.user_id
    where m.organization_id = p_org and m.status = 'active' and p.status = 'active'
      and p_org in (select app_my_orgs())
    order by p.display_name, m.user_id
$$;

-- Keeping a client with real proposals safe: deleting a client would cascade to its proposals, and the cascade runs with the
-- owner's rights. This check runs first, in the caller's own context, and refuses unless every proposal of the client is a draft.
create function guard_client_delete() returns trigger language plpgsql as $$
begin
    if exists (select 1 from organizations where id = old.organization_id)
       and exists (select 1 from proposals where client_id = old.id and organization_id = old.organization_id and status <> 'draft') then
        raise exception 'Only a draft proposal can be deleted. Archive the client''s proposals instead.' using errcode = 'check_violation';
    end if;
    return old;
end
$$;
create trigger clients_delete_rules before delete on clients for each row execute function guard_client_delete();

-- Triggers that write to OTHER tables must keep working for a restricted role, so they run with the owner's rights. They only touch
-- the row their own statement concerns (the same organization), so this gives no extra reach.
alter function bump_knowledge_base_version() security definer;
alter function prepare_proposal_version() security definer;
alter function guard_pricing_overlap() security definer;
-- The last-owner check must see the TRUE state of the organization, not what the caller's own policies let them see: once an owner's
-- membership row is gone they can no longer see the organization, and the check would wrongly think it was being deleted.
alter function enforce_last_owner() security definer;

-- ---------------------------------------------------------------------------------------------------------------------
-- 3. Privacy deletion (see docs/DATABASE.md, section 9). Both run in ONE transaction. They need no argument that names a person:
--    delete_user_data() deletes the CALLER; delete_organization() requires the caller to be an owner.
-- ---------------------------------------------------------------------------------------------------------------------
create function delete_organization(p_org uuid) returns jsonb language plpgsql security definer as $$
declare uid uuid := app_user_id(); counts jsonb;
begin
    if not app_has_role(p_org, 'owner') then
        raise exception 'Only an owner can delete an organization.' using errcode = 'insufficient_privilege';
    end if;
    select jsonb_build_object(
        'documents',   (select count(*) from documents where organization_id = p_org),
        'chunks',      (select count(*) from chunks where organization_id = p_org),
        'clients',     (select count(*) from clients where organization_id = p_org),
        'proposals',   (select count(*) from proposals where organization_id = p_org),
        'members',     (select count(*) from organization_memberships where organization_id = p_org)) into counts;
    insert into audit_logs (organization_id, actor_user_id, action, entity_type, entity_id)
        values (p_org, uid, 'organization_deleted', 'organization', p_org);
    delete from organizations where id = p_org;     -- every tenant table cascades from here
    return counts;
end
$$;

create function delete_user_data() returns jsonb language plpgsql security definer as $$
declare uid uuid := app_user_id(); my_email text; org record; to_delete uuid[] := '{}'; counts jsonb; n_inv integer;
begin
    select email into my_email from profiles where id = uid;
    if uid is null or my_email is null then
        raise exception 'A verified user with a profile is required.' using errcode = 'insufficient_privilege';
    end if;
    -- An organization the person alone owns: if others still depend on it, ownership must be handed over first; if they are its only
    -- member, it goes with them.
    for org in select m.organization_id from organization_memberships m
               where m.user_id = uid and m.role = 'owner' and m.status = 'active'
                 and not exists (select 1 from organization_memberships o2 where o2.organization_id = m.organization_id
                                 and o2.role = 'owner' and o2.status = 'active' and o2.user_id <> uid) loop
        if exists (select 1 from organization_memberships o3 where o3.organization_id = org.organization_id
                   and o3.status = 'active' and o3.user_id <> uid) then
            raise exception 'You are the only owner of an organization that has other members. Transfer ownership first.'
                using errcode = 'check_violation';
        end if;
        to_delete := to_delete || org.organization_id;
    end loop;
    delete from invitations where email = my_email;
    get diagnostics n_inv = row_count;
    update audit_logs set actor_user_id = null where actor_user_id = uid;
    select jsonb_build_object(
        'organizations_deleted', coalesce(array_length(to_delete, 1), 0),
        'memberships',           (select count(*) from organization_memberships where user_id = uid),
        'invitations',           n_inv) into counts;
    delete from organizations where id = any(to_delete);
    delete from profiles where id = uid;      -- memberships go; created_by / approved_by / user_id links on kept rows become NULL
    insert into audit_logs (actor_user_id, action, entity_type, entity_id) values (null, 'user_data_deleted', 'user', uid);
    return counts;
end
$$;

-- Pin the search path of every function here (and of the four that became SECURITY DEFINER) to the schema they were created in, with
-- pg_temp LAST, so a temporary table or a look-alike object can never replace a real one inside a function with extra rights.
do $$
declare fn text; path text := current_setting('search_path');
begin
    foreach fn in array array['app_user_id()', 'app_my_orgs()', 'app_has_role(uuid, text)', 'create_organization(text, text)',
                              'accept_invitation(text)', 'list_teammates(uuid)', 'delete_organization(uuid)', 'delete_user_data()',
                              'bump_knowledge_base_version()', 'prepare_proposal_version()', 'guard_pricing_overlap()',
                              'enforce_last_owner()'] loop
        execute format('alter function %s set search_path = %s, pg_catalog, pg_temp', fn, path);
    end loop;
end
$$;
-- Only the restricted role (granted in backend/sql/grant_app_role.sql) may call the functions that act for a person.
revoke all on function create_organization(text, text), accept_invitation(text), list_teammates(uuid),
                       delete_organization(uuid), delete_user_data() from public;

-- ---------------------------------------------------------------------------------------------------------------------
-- 4. Policies. A table with row-level security on and NO policy for a command allows nobody that command.
-- ---------------------------------------------------------------------------------------------------------------------

-- Everyday business tables: any active member reads and writes; only an admin or owner deletes
create policy documents_select on documents for select
    using (organization_id in (select app_my_orgs()));
create policy documents_insert on documents for insert
    with check (organization_id in (select app_my_orgs()));
create policy documents_update on documents for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy documents_delete on documents for delete
    using (app_has_role(organization_id, 'admin'));
create policy document_versions_select on document_versions for select
    using (organization_id in (select app_my_orgs()));
create policy document_versions_insert on document_versions for insert
    with check (organization_id in (select app_my_orgs()));
create policy document_versions_update on document_versions for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy document_versions_delete on document_versions for delete
    using (app_has_role(organization_id, 'admin'));
create policy chunks_select on chunks for select
    using (organization_id in (select app_my_orgs()));
create policy chunks_insert on chunks for insert
    with check (organization_id in (select app_my_orgs()));
create policy chunks_update on chunks for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy chunks_delete on chunks for delete
    using (app_has_role(organization_id, 'admin'));
create policy ingestion_jobs_select on ingestion_jobs for select
    using (organization_id in (select app_my_orgs()));
create policy ingestion_jobs_insert on ingestion_jobs for insert
    with check (organization_id in (select app_my_orgs()));
create policy ingestion_jobs_update on ingestion_jobs for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy ingestion_jobs_delete on ingestion_jobs for delete
    using (app_has_role(organization_id, 'admin'));
create policy clients_select on clients for select
    using (organization_id in (select app_my_orgs()));
create policy clients_insert on clients for insert
    with check (organization_id in (select app_my_orgs()));
create policy clients_update on clients for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy clients_delete on clients for delete
    using (app_has_role(organization_id, 'admin'));
create policy client_briefs_select on client_briefs for select
    using (organization_id in (select app_my_orgs()));
create policy client_briefs_insert on client_briefs for insert
    with check (organization_id in (select app_my_orgs()));
create policy client_briefs_update on client_briefs for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy client_briefs_delete on client_briefs for delete
    using (app_has_role(organization_id, 'admin'));

-- Services and prices: any member reads; a manager or above writes; an admin or above deletes
create policy services_select on services for select
    using (organization_id in (select app_my_orgs()));
create policy services_insert on services for insert
    with check (app_has_role(organization_id, 'manager'));
create policy services_update on services for update
    using (app_has_role(organization_id, 'manager'))
    with check (app_has_role(organization_id, 'manager'));
create policy services_delete on services for delete
    using (app_has_role(organization_id, 'admin'));
create policy pricing_items_select on pricing_items for select
    using (organization_id in (select app_my_orgs()));
create policy pricing_items_insert on pricing_items for insert
    with check (app_has_role(organization_id, 'manager'));
create policy pricing_items_update on pricing_items for update
    using (app_has_role(organization_id, 'manager'))
    with check (app_has_role(organization_id, 'manager'));
create policy pricing_items_delete on pricing_items for delete
    using (app_has_role(organization_id, 'admin'));

-- Proposals: any member reads and writes; the creator or a manager or above deletes (and the database lets only drafts go)
create policy proposals_select on proposals for select
    using (organization_id in (select app_my_orgs()));
create policy proposals_insert on proposals for insert
    with check (organization_id in (select app_my_orgs()));
create policy proposals_update on proposals for update
    using (organization_id in (select app_my_orgs()))
    with check (organization_id in (select app_my_orgs()));
create policy proposals_delete on proposals for delete
    using (app_has_role(organization_id, 'manager') or created_by = app_user_id());

-- Proposal history: members read and add; there is no update or delete policy (and no such privilege)
create policy proposal_versions_select on proposal_versions for select
    using (organization_id in (select app_my_orgs()));
create policy proposal_versions_insert on proposal_versions for insert
    with check (organization_id in (select app_my_orgs()));
create policy proposal_line_items_select on proposal_line_items for select
    using (organization_id in (select app_my_orgs()));
create policy proposal_line_items_insert on proposal_line_items for insert
    with check (organization_id in (select app_my_orgs()));
create policy proposal_sources_select on proposal_sources for select
    using (organization_id in (select app_my_orgs()));
create policy proposal_sources_insert on proposal_sources for insert
    with check (organization_id in (select app_my_orgs()));

-- Approvals: a manager or above may add one, and only in their own name
create policy proposal_approvals_select on proposal_approvals for select
    using (organization_id in (select app_my_orgs()));
create policy proposal_approvals_insert on proposal_approvals for insert
    with check (app_has_role(organization_id, 'manager') and approved_by = app_user_id());

-- Knowledge-base counter: members read; only triggers write
create policy knowledge_base_versions_select on knowledge_base_versions for select
    using (organization_id in (select app_my_orgs()));

-- Cost and run records: an admin or above reads all, a member reads their own; anyone may add a row about themselves only
create policy generation_runs_select on generation_runs for select
    using (app_has_role(organization_id, 'admin') or user_id = app_user_id());
create policy generation_runs_insert on generation_runs for insert
    with check (organization_id in (select app_my_orgs()) and user_id = app_user_id());
create policy usage_events_select on usage_events for select
    using (app_has_role(organization_id, 'admin') or user_id = app_user_id());
create policy usage_events_insert on usage_events for insert
    with check (organization_id in (select app_my_orgs()) and user_id = app_user_id());

-- Audit log: an admin or above reads; a member may add a row that names themselves as the actor; never changed
create policy audit_logs_select on audit_logs for select
    using (app_has_role(organization_id, 'admin'));
create policy audit_logs_insert on audit_logs for insert
    with check (organization_id in (select app_my_orgs()) and actor_user_id = app_user_id());

-- Organizations: members read their own; an admin or above renames (only the name and settings columns are granted); created and deleted only by functions
create policy organizations_select on organizations for select
    using (id in (select app_my_orgs()));
create policy organizations_update on organizations for update
    using (app_has_role(id, 'admin'))
    with check (app_has_role(id, 'admin'));

-- Profiles: a person sees and edits only their own row (e-mail and status are not editable; teammates come from list_teammates)
create policy profiles_select on profiles for select
    using (id = app_user_id());
create policy profiles_insert on profiles for insert
    with check (id = app_user_id());
create policy profiles_update on profiles for update
    using (id = app_user_id())
    with check (id = app_user_id());

-- Memberships: a person sees their own row, an admin sees the organization's; an admin manages them but only an owner may grant or remove 'owner'; anyone may leave
create policy organization_memberships_select on organization_memberships for select
    using (user_id = app_user_id() or app_has_role(organization_id, 'admin'));
create policy organization_memberships_insert on organization_memberships for insert
    with check (app_has_role(organization_id, 'admin') and (role <> 'owner' or app_has_role(organization_id, 'owner')));
create policy organization_memberships_update on organization_memberships for update
    using (app_has_role(organization_id, 'admin') and (role <> 'owner' or app_has_role(organization_id, 'owner')))
    with check (app_has_role(organization_id, 'admin') and (role <> 'owner' or app_has_role(organization_id, 'owner')));
create policy organization_memberships_delete on organization_memberships for delete
    using (user_id = app_user_id() or (app_has_role(organization_id, 'admin') and (role <> 'owner' or app_has_role(organization_id, 'owner'))));

-- Invitations: an admin or above does everything; an invited person accepts through accept_invitation(), never by reading the table
create policy invitations_select on invitations for select
    using (app_has_role(organization_id, 'admin'));
create policy invitations_insert on invitations for insert
    with check (app_has_role(organization_id, 'admin') and invited_by = app_user_id());
create policy invitations_update on invitations for update
    using (app_has_role(organization_id, 'admin'))
    with check (app_has_role(organization_id, 'admin'));
create policy invitations_delete on invitations for delete
    using (app_has_role(organization_id, 'admin'));
