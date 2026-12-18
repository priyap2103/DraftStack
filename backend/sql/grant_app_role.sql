-- STEP 2 of 2: give the restricted role (draftstack_app) exactly the privileges the application needs, and no more.
-- Safe to run again after every new migration (it only grants). Run it as the database owner, in the schema the tables live in
-- (on Supabase: SQL Editor, schema public).
--
-- Row-level security (migration 008) then decides WHICH ROWS each privilege applies to. A privilege listed here without a matching
-- policy gives nothing: for example the role holds no UPDATE or DELETE privilege at all on the history tables and on audit_logs.
-- Not granted on purpose: schema_migrations, any CREATE privilege, TRUNCATE, REFERENCES, TRIGGER.
do $$
declare
    s text := current_schema();
    r text := 'draftstack_app';
    t text;
begin
    execute format('grant usage on schema %I to %I', s, r);
    if exists (select 1 from pg_namespace where nspname = 'extensions') then
        execute format('grant usage on schema extensions to %I', r);      -- pgvector lives here on Supabase
    end if;

    -- full read and write (the policies narrow it)
    foreach t in array array['documents', 'document_versions', 'chunks', 'ingestion_jobs', 'clients', 'client_briefs', 'services',
                             'pricing_items', 'proposals', 'organization_memberships', 'invitations'] loop
        execute format('grant select, insert, update, delete on %I.%I to %I', s, t, r);
    end loop;
    -- append-only history and records: read and add, never change or remove
    foreach t in array array['proposal_versions', 'proposal_line_items', 'proposal_sources', 'proposal_approvals',
                             'generation_runs', 'usage_events', 'audit_logs'] loop
        execute format('grant select, insert on %I.%I to %I', s, t, r);
    end loop;
    execute format('grant select on %I.knowledge_base_versions to %I', s, r);     -- written only by a trigger
    -- people and organizations: only the columns a user may edit
    execute format('grant select, insert on %I.profiles to %I', s, r);
    execute format('grant update (display_name) on %I.profiles to %I', s, r);
    execute format('grant select on %I.organizations to %I', s, r);
    execute format('grant update (name, settings) on %I.organizations to %I', s, r);

    execute format('grant execute on function %I.app_user_id(), %I.app_my_orgs(), %I.app_has_role(uuid, text), '
                   '%I.create_organization(text, text), %I.accept_invitation(text), %I.list_teammates(uuid), '
                   '%I.delete_organization(uuid), %I.delete_user_data() to %I', s, s, s, s, s, s, s, s, r);
end
$$;
