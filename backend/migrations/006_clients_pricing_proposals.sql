-- Migration 006 (DB-3): clients, briefs, services, pricing, proposals and their history.
-- ADDITIVE ONLY: it creates new tables and functions and touches no existing table. Every table has organization_id, and every
-- child points at its parent with a COMPOSITE foreign key (parent_id, organization_id), so a row can never reference another
-- organization's parent. Row-level security is switched on for each table (no policies yet; they arrive in DB-4).
--
-- HOW TO UNDO (manual; only if nothing uses these tables yet):
--   drop table proposal_approvals, proposal_sources, proposal_line_items, proposal_versions, proposals,
--              pricing_items, services, client_briefs, clients cascade;
--   drop function if exists protect_history(), guard_proposal_delete(), guard_proposal_status(), prepare_proposal_version(),
--                           guard_pricing_overlap();
--   delete from schema_migrations where version = '006_clients_pricing_proposals.sql';

-- ---------------------------------------------------------------------------------------------------------------------
-- Clients and their briefs
-- ---------------------------------------------------------------------------------------------------------------------
create table clients (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations (id) on delete cascade,
    name            text not null check (length(name) between 1 and 200),
    industry        text check (length(industry) <= 100),
    website         text check (length(website) <= 300 and website ~* '^https?://'),
    notes           text check (length(notes) <= 2000),
    created_by      uuid references profiles (id) on delete set null,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    unique (id, organization_id)
);
create unique index clients_name_unique on clients (organization_id, lower(name));
create trigger clients_touch before update on clients for each row execute function touch_updated_at();

-- A brief is what a client asked for. It is business content: protected by RLS, never logged, deleted with the organization.
-- 4000 characters matches BRIEF_MAX_CHARS in the application.
create table client_briefs (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid not null,
    client_id       uuid not null,
    brief_text      text not null check (length(brief_text) between 1 and 4000),
    created_by      uuid references profiles (id) on delete set null,
    created_at      timestamptz not null default now(),
    unique (id, organization_id),
    unique (id, organization_id, client_id),
    foreign key (client_id, organization_id) references clients (id, organization_id) on delete cascade
);
create index client_briefs_client_idx on client_briefs (client_id);

-- ---------------------------------------------------------------------------------------------------------------------
-- Services and prices
-- ---------------------------------------------------------------------------------------------------------------------
create table services (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations (id) on delete cascade,
    name            text not null check (length(name) between 1 and 200),
    category        text not null check (category in ('seo', 'redesign', 'development', 'ppc', 'social', 'content', 'branding', 'bundle', 'custom')),
    description     text check (length(description) <= 2000),
    active          boolean not null default true,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    unique (id, organization_id)
);
create unique index services_name_unique on services (organization_id, lower(name));
create trigger services_touch before update on services for each row execute function touch_updated_at();

-- A price an agency has set for a service. HONEST LIMIT: nothing fills this table yet. Today a price is verified against the text of a
-- retrieved chunk (guardrails.py). A later feature may extract a catalogue from the rate card with human confirmation. A model's
-- output is NEVER written here. If the source document is deleted, the price stays and only the link is cleared.
create table pricing_items (
    id                         uuid primary key default gen_random_uuid(),
    organization_id            uuid not null,
    service_id                 uuid not null,
    billing_type               text not null check (billing_type in ('one_time', 'monthly', 'annual', 'hourly', 'custom')),
    amount_min                 numeric(14, 2) check (amount_min >= 0),
    amount_max                 numeric(14, 2) check (amount_max >= 0),
    currency                   text not null default 'INR' check (currency ~ '^[A-Z]{3}$'),
    effective_from             date not null default current_date,
    effective_to               date,
    source_document_version_id uuid,
    verification_status        text not null default 'unverified' check (verification_status in ('unverified', 'verified', 'conflicting')),
    verified_by                uuid references profiles (id) on delete set null,
    verified_at                timestamptz,
    created_at                 timestamptz not null default now(),
    -- a fixed price has min = max; a range has min < max; a "custom" price has no amount at all
    check (amount_min <= amount_max),
    check ((billing_type = 'custom') = (amount_min is null and amount_max is null)),
    check ((amount_min is null) = (amount_max is null)),
    check (effective_to is null or effective_to > effective_from),
    check (verification_status <> 'verified' or verified_at is not null),
    foreign key (service_id, organization_id) references services (id, organization_id) on delete cascade,
    foreign key (source_document_version_id, organization_id) references document_versions (id, organization_id)
        on delete set null (source_document_version_id)
);
create index pricing_items_service_idx on pricing_items (service_id);

-- No two price periods of the same service and billing type may overlap. (The textbook tool is an exclusion constraint, which needs
-- the btree_gist extension; a trigger does the same job with nothing extra to install.) The service row is locked first, so two
-- requests adding prices for the same service at the same moment take turns instead of both passing the check.
create function guard_pricing_overlap() returns trigger language plpgsql as $$
begin
    perform 1 from services where id = new.service_id for update;
    if exists (select 1 from pricing_items p
               where p.service_id = new.service_id and p.billing_type = new.billing_type and p.id <> new.id
                 and daterange(p.effective_from, p.effective_to, '[)') && daterange(new.effective_from, new.effective_to, '[)')) then
        raise exception 'This service already has a % price for an overlapping period.', new.billing_type
            using errcode = 'exclusion_violation';
    end if;
    return new;
end
$$;
create trigger pricing_items_no_overlap before insert or update on pricing_items
    for each row execute function guard_pricing_overlap();

-- ---------------------------------------------------------------------------------------------------------------------
-- Proposals (the proposal row changes; its versions, lines, sources and approvals are history and never change)
-- ---------------------------------------------------------------------------------------------------------------------
create table proposals (
    id                 uuid primary key default gen_random_uuid(),
    organization_id    uuid not null,
    client_id          uuid not null,
    client_brief_id    uuid,
    title              text not null check (length(title) between 1 and 200),
    status             text not null default 'draft' check (status in ('draft', 'review', 'approved', 'rejected', 'sent', 'accepted', 'archived')),
    current_version_no integer not null default 0 check (current_version_no >= 0),
    needs_review       boolean not null default false,   -- true while some price is "To be confirmed" or unverified
    created_by         uuid references profiles (id) on delete set null,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now(),
    unique (id, organization_id),
    -- Deleting a client deletes its proposals, but guard_proposal_delete() lets only DRAFTS go, so a client with a proposal that
    -- reached review or beyond cannot be deleted (archive the client's proposals instead). Deleting the whole organization is allowed.
    foreign key (client_id, organization_id) references clients (id, organization_id) on delete cascade,
    -- the brief must belong to the SAME client; if the brief is deleted the proposal stays
    foreign key (client_brief_id, organization_id, client_id) references client_briefs (id, organization_id, client_id)
        on delete set null (client_brief_id)
);
create index proposals_client_idx on proposals (client_id);
create index proposals_org_status_idx on proposals (organization_id, status);
create trigger proposals_touch before update on proposals for each row execute function touch_updated_at();

-- Legal status changes. Same status is always fine (other columns may change).
--   draft -> review;  review -> approved | rejected | draft (sent back);  rejected -> draft (rework);
--   approved -> sent;  sent -> accepted;  anything except archived -> archived;  archived and accepted are final.
-- Extra rules: a proposal needs at least one version before review, and cannot be approved or sent while needs_review is true.
create function guard_proposal_status() returns trigger language plpgsql as $$
begin
    if new.status = old.status then
        return new;
    end if;
    if not ((old.status = 'draft'    and new.status in ('review', 'archived'))
         or (old.status = 'review'   and new.status in ('approved', 'rejected', 'draft', 'archived'))
         or (old.status = 'rejected' and new.status in ('draft', 'archived'))
         or (old.status = 'approved' and new.status in ('sent', 'archived'))
         or (old.status = 'sent'     and new.status in ('accepted', 'archived'))
         or (old.status = 'accepted' and new.status = 'archived')) then
        raise exception 'A proposal cannot move from % to %.', old.status, new.status using errcode = 'check_violation';
    end if;
    if new.status = 'review' and new.current_version_no < 1 then
        raise exception 'A proposal needs at least one version before review.' using errcode = 'check_violation';
    end if;
    if new.status in ('approved', 'sent') and new.needs_review then
        raise exception 'A proposal with unconfirmed prices cannot be approved or sent until a person clears needs_review.' using errcode = 'check_violation';
    end if;
    return new;
end
$$;
create trigger proposals_status_rules before update on proposals for each row execute function guard_proposal_status();

-- Who may delete a proposal: only a DRAFT, or the organization when it is itself being deleted, or code running with another
-- identity than the login (a SECURITY DEFINER privacy-deletion function, added in DB-4). Everything else is archived, not deleted.
create function guard_proposal_delete() returns trigger language plpgsql as $$
begin
    if old.status = 'draft'
       or not exists (select 1 from organizations where id = old.organization_id)
       or current_user <> session_user then
        return old;
    end if;
    raise exception 'Only a draft proposal can be deleted. Archive it instead.' using errcode = 'check_violation';
end
$$;
create trigger proposals_delete_rules before delete on proposals for each row execute function guard_proposal_delete();

-- Immutable history. A row protected by protect_history() can never be changed, with ONE exception: a link column listed in
-- TG_ARGV[2] may be cleared to NULL (that is what "ON DELETE SET NULL" does when a person or a document is deleted, and the
-- privacy rules need it). Nothing else can be edited. A row can be deleted only when
--   (a) its parent row is already gone (it is being removed together with its parent), or
--   (b) the code runs with another identity than the login (a SECURITY DEFINER privacy-deletion function, added in DB-4).
-- TG_ARGV[0] is the parent table, TG_ARGV[1] the column that holds the parent id, TG_ARGV[2] the clearable columns.
-- All three are written in this file, never taken from users.
create function protect_history() returns trigger language plpgsql as $$
declare parent_exists boolean;
        clearable text[] := coalesce(string_to_array(tg_argv[2], ','), '{}');
        col text;
begin
    if tg_op = 'UPDATE' then
        if (to_jsonb(new) - clearable) = (to_jsonb(old) - clearable) then
            foreach col in array clearable loop
                if (to_jsonb(new) -> col) is distinct from (to_jsonb(old) -> col) and to_jsonb(new) -> col <> 'null'::jsonb then
                    raise exception '% is history and cannot be changed.', tg_table_name using errcode = 'check_violation';
                end if;
            end loop;
            return new;   -- only link columns were cleared
        end if;
        raise exception '% is history and cannot be changed.', tg_table_name using errcode = 'check_violation';
    end if;
    execute format('select exists (select 1 from %I where id = ($1::uuid))', tg_argv[0])
        into parent_exists using (to_jsonb(old) ->> tg_argv[1]);
    if not parent_exists or current_user <> session_user then
        return old;
    end if;
    raise exception '% is history and cannot be deleted.', tg_table_name using errcode = 'check_violation';
end
$$;

create table proposal_versions (
    id                     uuid primary key default gen_random_uuid(),
    proposal_id            uuid not null,
    organization_id        uuid not null,
    version_no             integer not null check (version_no >= 1),
    proposal_json          jsonb not null check (jsonb_typeof(proposal_json) = 'object' and length(proposal_json::text) <= 500000),
    origin                 text not null check (origin in ('generated', 'edited', 'approved')),
    llm_provider           text,
    llm_model              text,
    prompt_version         text,
    knowledge_base_version bigint check (knowledge_base_version >= 1),
    created_by             uuid references profiles (id) on delete set null,
    created_at             timestamptz not null default now(),
    unique (proposal_id, version_no),
    unique (id, organization_id),
    check (origin <> 'generated' or (llm_provider is not null and llm_model is not null)),
    foreign key (proposal_id, organization_id) references proposals (id, organization_id) on delete cascade
);
create trigger proposal_versions_history before update or delete on proposal_versions
    for each row execute function protect_history('proposals', 'proposal_id', 'created_by');

-- A new version can be added only while the proposal is a draft or in review, and it must be the next number.
-- The proposal's current_version_no follows automatically, so no code path can forget to update it.
create function prepare_proposal_version() returns trigger language plpgsql as $$
declare p proposals%rowtype;
begin
    select * into p from proposals where id = new.proposal_id and organization_id = new.organization_id for update;
    if not found then
        return new;   -- the foreign key reports the missing or foreign proposal
    end if;
    if p.status not in ('draft', 'review') then
        raise exception 'A % proposal cannot get a new version. Send it back to draft first.', p.status using errcode = 'check_violation';
    end if;
    if new.version_no <> p.current_version_no + 1 then
        raise exception 'The next version must be number %.', p.current_version_no + 1 using errcode = 'check_violation';
    end if;
    update proposals set current_version_no = new.version_no where id = p.id;
    return new;
end
$$;
create trigger proposal_versions_prepare before insert on proposal_versions
    for each row execute function prepare_proposal_version();

-- Totals are NOT stored: Python computes them (exact Decimal), and the database only guards integrity. A NULL unit_price means
-- "To be confirmed". A line marked verified must have a price and a source label, mirroring the guardrails in Python.
create table proposal_line_items (
    id                   uuid primary key default gen_random_uuid(),
    proposal_version_id  uuid not null,
    organization_id      uuid not null,
    position             integer not null check (position >= 1),
    description          text not null check (length(description) between 1 and 500),
    quantity             integer not null default 1 check (quantity > 0),
    unit_price           numeric(14, 2) check (unit_price >= 0),
    currency             text not null default 'INR' check (currency ~ '^[A-Z]{3}$'),
    billing_type         text not null check (billing_type in ('one_time', 'monthly', 'annual', 'hourly')),
    tax_rate             numeric(5, 2) not null default 0 check (tax_rate between 0 and 100),
    source_label         text check (source_label ~ '^C[0-9]{1,3}$'),
    verified             boolean not null default false,
    review_reason        text check (length(review_reason) <= 300),
    unique (proposal_version_id, position),
    check (not verified or (unit_price is not null and source_label is not null)),
    foreign key (proposal_version_id, organization_id) references proposal_versions (id, organization_id) on delete cascade
);
create trigger proposal_line_items_history before update or delete on proposal_line_items
    for each row execute function protect_history('proposal_versions', 'proposal_version_id');

-- One row per citation of a version: where a fact came from. No chunk text is copied (only a hash of it), so the row holds no document
-- content. If the source document is deleted the row stays with its name, page and hash; only the two links are cleared.
create table proposal_sources (
    id                   uuid primary key default gen_random_uuid(),
    proposal_version_id  uuid not null,
    organization_id      uuid not null,
    label                text not null check (label ~ '^C[0-9]{1,3}$'),
    document_id          uuid,
    document_version_id  uuid,
    document_name        text not null check (length(document_name) between 1 and 255),
    page_number          integer check (page_number >= 1),
    chunk_id             text not null check (length(chunk_id) between 1 and 200),
    content_sha256       text not null check (length(content_sha256) = 64),
    unique (proposal_version_id, label),
    foreign key (proposal_version_id, organization_id) references proposal_versions (id, organization_id) on delete cascade,
    foreign key (document_id, organization_id) references documents (id, organization_id) on delete set null (document_id),
    foreign key (document_version_id, organization_id) references document_versions (id, organization_id)
        on delete set null (document_version_id)
);
create trigger proposal_sources_history before update or delete on proposal_sources
    for each row execute function protect_history('proposal_versions', 'proposal_version_id', 'document_id,document_version_id');

-- The decision of a person on one version. One decision per person per version. Also history.
create table proposal_approvals (
    id                   uuid primary key default gen_random_uuid(),
    proposal_version_id  uuid not null,
    organization_id      uuid not null,
    approved_by          uuid references profiles (id) on delete set null,
    decision             text not null check (decision in ('approved', 'rejected')),
    comment              text check (length(comment) <= 1000),
    decided_at           timestamptz not null default now(),
    unique (proposal_version_id, approved_by),
    foreign key (proposal_version_id, organization_id) references proposal_versions (id, organization_id) on delete cascade
);
create trigger proposal_approvals_history before update or delete on proposal_approvals
    for each row execute function protect_history('proposal_versions', 'proposal_version_id', 'approved_by');

-- Lock every new table for Supabase's public API (no policies yet; real policies arrive in DB-4).
alter table clients              enable row level security;
alter table client_briefs        enable row level security;
alter table services             enable row level security;
alter table pricing_items        enable row level security;
alter table proposals            enable row level security;
alter table proposal_versions    enable row level security;
alter table proposal_line_items  enable row level security;
alter table proposal_sources     enable row level security;
alter table proposal_approvals   enable row level security;
