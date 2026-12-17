-- Migration 003 (DB-1): identity and tenancy.
-- Adds profiles, organizations, organization_memberships and invitations. ADDITIVE ONLY: it creates new tables and
-- two functions, and does not touch documents or chunks. Applied once by app/database/migrate.py inside one transaction.
--
-- HOW TO UNDO (manual, only if nothing uses these tables yet):
--   drop table invitations, organization_memberships, organizations, profiles cascade;
--   drop function if exists touch_updated_at(), enforce_last_owner();
--   delete from schema_migrations where version in ('003_identity_tenancy.sql', '004_legacy_organizations.sql');

-- One shared trigger function keeps updated_at honest, so application code cannot forget it.
create or replace function touch_updated_at() returns trigger language plpgsql as $$
begin
    new.updated_at = now();
    return new;
end
$$;

-- A person. id is the Supabase Auth user id (the "sub" claim of the verified login token).
-- There is deliberately NO foreign key to auth.users: that schema does not exist on plain PostgreSQL.
-- No passwords here, ever: Supabase Auth owns credentials.
create table profiles (
    id           uuid primary key,
    email        text not null unique
                 check (length(email) between 3 and 254 and email = lower(email) and position('@' in email) > 1),
    display_name text not null check (length(display_name) between 1 and 100),
    status       text not null default 'active' check (status in ('active', 'suspended', 'deleted')),
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);
create trigger profiles_touch before update on profiles for each row execute function touch_updated_at();

-- A tenant: one agency workspace. All business data will belong to an organization, never directly to a user.
create table organizations (
    id         uuid primary key default gen_random_uuid(),
    slug       text not null unique check (slug ~ '^[a-z0-9][a-z0-9-]{2,39}$'),
    name       text not null check (length(name) between 1 and 120),
    plan       text not null default 'free' check (plan in ('free', 'pro', 'team')),
    status     text not null default 'active' check (status in ('active', 'suspended', 'deleted')),
    settings   jsonb not null default '{}'::jsonb check (jsonb_typeof(settings) = 'object'),  -- flexible, non-critical settings only
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create trigger organizations_touch before update on organizations for each row execute function touch_updated_at();

-- Who belongs to which organization, with what role. A user may belong to many organizations.
create table organization_memberships (
    organization_id uuid not null references organizations (id) on delete cascade,
    user_id         uuid not null references profiles (id) on delete cascade,
    role            text not null check (role in ('owner', 'admin', 'manager', 'member')),
    status          text not null default 'active' check (status in ('active', 'invited', 'removed')),
    joined_at       timestamptz not null default now(),
    primary key (organization_id, user_id)
);
-- "Which organizations am I in?" is asked on every request (row-level security will use it), so it needs an index.
create index organization_memberships_user_idx on organization_memberships (user_id);

-- RULE: an organization that has an active owner must never lose its last one.
-- A DEFERRED constraint trigger is checked at COMMIT, so handing ownership over inside ONE transaction
-- (promote the new owner, then demote the old one) is allowed, while leaving the organization ownerless is not.
-- If the organization itself is being deleted, its memberships go with it and the rule does not apply.
create function enforce_last_owner() returns trigger language plpgsql as $$
begin
    if old.role = 'owner' and old.status = 'active'
       and exists (select 1 from organizations o where o.id = old.organization_id)
       and not exists (select 1 from organization_memberships m
                       where m.organization_id = old.organization_id and m.role = 'owner' and m.status = 'active') then
        raise exception 'An organization must keep at least one active owner. Transfer ownership first.'
            using errcode = 'check_violation';
    end if;
    return null;
end
$$;
create constraint trigger memberships_keep_an_owner
    after update or delete on organization_memberships
    deferrable initially deferred for each row execute function enforce_last_owner();

-- An invitation to join. We store only a hash of the secret token (the token itself goes into the e-mailed link and
-- is never kept). An invitation can never grant 'owner'.
create table invitations (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations (id) on delete cascade,
    email           text not null check (length(email) between 3 and 254 and email = lower(email) and position('@' in email) > 1),
    role            text not null check (role in ('admin', 'manager', 'member')),
    token_hash      text not null unique check (length(token_hash) = 64),   -- sha256, hex
    status          text not null default 'pending' check (status in ('pending', 'accepted', 'revoked', 'expired')),
    invited_by      uuid references profiles (id) on delete set null,
    created_at      timestamptz not null default now(),
    expires_at      timestamptz not null,
    check (expires_at > created_at)
);
create index invitations_organization_idx on invitations (organization_id);
-- At most one open invitation per e-mail per organization (a revoked or accepted one does not block a new one).
create unique index invitations_one_pending_idx on invitations (organization_id, email) where status = 'pending';

-- Lock all four tables for Supabase's public API. With row level security ON and no policies, the public "anon" and
-- "authenticated" roles can read and write nothing. The real policies arrive in phase DB-4; until then the only way
-- in is the table owner, which is what the backend still uses.
alter table profiles                 enable row level security;
alter table organizations            enable row level security;
alter table organization_memberships enable row level security;
alter table invitations              enable row level security;
