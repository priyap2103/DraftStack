-- Migration 005 (DB-2): documents belong to an organization, and every document has versions.
-- ADDITIVE ONLY. It adds columns and tables, copies existing values into them, and keeps every old column
-- (owner_id, name, file_hash, ...) and every old constraint, so nothing that works today can break.
-- The old and new columns are held equal by a TEMPORARY check (documents_org_equals_owner_tmp) until a later,
-- separately approved "contract" step. Row-level security is switched on for each new table (no policies yet; DB-4).
--
-- HOW TO UNDO (manual; only if nothing uses the new columns yet):
--   drop table ingestion_jobs, knowledge_base_versions cascade;
--   alter table chunks    drop column document_version_id, drop column organization_id, drop column token_count, drop column service_type;
--   alter table documents drop column current_version_id, drop column organization_id, drop column title,
--                         drop column created_by, drop column status;
--   drop table document_versions cascade;
--   drop function if exists bump_knowledge_base_version();
--   delete from schema_migrations where version = '005_documents_versions.sql';

-- 1. Make sure every existing owner has an organization (migration 004 did this once; a new owner may have appeared since).
insert into organizations (id, slug, name, plan, status, settings)
select o.owner_id, 'legacy-' || replace(o.owner_id::text, '-', ''), 'Legacy workspace', 'free', 'active', '{"legacy": true}'::jsonb
from (select distinct owner_id from documents) o
on conflict (id) do nothing;

-- 2. documents: new columns. organization_id is added nullable, filled from owner_id, then made NOT NULL.
alter table documents
    add column organization_id   uuid,
    add column title             text,
    add column created_by        uuid references profiles (id) on delete set null,
    add column status            text not null default 'active' check (status in ('active', 'archived', 'deleted')),
    add column current_version_id uuid;
update documents set organization_id = owner_id, title = name;
alter table documents alter column organization_id set not null;
alter table documents alter column title set not null;
alter table documents
    add constraint documents_title_length check (length(title) between 1 and 255),
    add constraint documents_organization_fk foreign key (organization_id) references organizations (id) on delete cascade,
    add constraint documents_org_equals_owner_tmp check (organization_id = owner_id),   -- TEMPORARY, removed by the contract step
    add constraint documents_org_file_hash_unique unique (organization_id, file_hash),
    add constraint documents_id_org_unique unique (id, organization_id);
create index documents_organization_idx on documents (organization_id);

-- 3. document_versions: one row per stored file version. The embedding model and recipe live here, because all chunks of a
--    version are embedded together (so mixing models inside one version is impossible by construction).
--    file_size and storage_path are NULL for documents stored before this migration (the original file is not kept).
create table document_versions (
    id                uuid primary key default gen_random_uuid(),
    document_id       uuid not null,
    organization_id   uuid not null,
    version_no        integer not null check (version_no >= 1),
    original_filename text not null check (length(original_filename) between 1 and 255),
    mime_type         text not null,
    file_type         text not null check (file_type in ('pdf', 'docx', 'txt')),
    file_size         bigint check (file_size between 0 and 5242880),
    storage_path      text,
    file_hash         text not null check (length(file_hash) = 64),
    page_count        integer not null check (page_count >= 0),
    chunk_count       integer not null check (chunk_count >= 0),
    embedding_model   text,
    embedding_recipe  text,
    uploaded_by       uuid references profiles (id) on delete set null,
    processing_status text not null default 'completed' check (processing_status in ('pending', 'processing', 'completed', 'failed')),
    created_at        timestamptz not null default now(),
    unique (document_id, version_no),
    unique (organization_id, file_hash),
    unique (id, organization_id),
    foreign key (document_id, organization_id) references documents (id, organization_id) on delete cascade,
    -- a finished version must have pages, chunks and an embedding model; a pending or failed one need not
    check (processing_status <> 'completed' or (page_count > 0 and chunk_count > 0 and embedding_model is not null and embedding_recipe is not null))
);
create index document_versions_organization_idx on document_versions (organization_id);

-- Backfill: one version (number 1) for every existing document. The document id is reused as the version id
-- so the copy is exact and re-running cannot create a second one.
insert into document_versions (id, document_id, organization_id, version_no, original_filename, mime_type, file_type, file_hash,
                               page_count, chunk_count, embedding_model, embedding_recipe, created_at)
select d.id, d.id, d.organization_id, 1, d.name,
       case d.file_type when 'pdf' then 'application/pdf'
                        when 'docx' then 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                        else 'text/plain' end,
       d.file_type, d.file_hash, d.page_count, d.chunk_count, d.embedding_model, d.embedding_recipe, d.created_at
from documents d;
update documents set current_version_id = id;
-- A document's current version must be a version OF THAT document's organization. Deferred, so a document and its first
-- version can be inserted in either order inside one transaction.
alter table documents add constraint documents_current_version_fk
    foreign key (current_version_id, organization_id) references document_versions (id, organization_id)
    deferrable initially deferred;

-- 4. chunks: organization and version. Old columns and the old composite foreign key stay.
alter table chunks
    add column organization_id      uuid,
    add column document_version_id  uuid,
    add column token_count          integer check (token_count >= 0),     -- not filled yet (reserved)
    add column service_type         text check (service_type in ('seo', 'redesign', 'development', 'ppc', 'social', 'content', 'branding', 'bundle', 'custom'));  -- not filled yet (reserved)
update chunks set organization_id = owner_id, document_version_id = document_id;
alter table chunks alter column organization_id set not null;
alter table chunks alter column document_version_id set not null;
alter table chunks
    add constraint chunks_org_equals_owner_tmp check (organization_id = owner_id),                  -- TEMPORARY
    add constraint chunks_document_org_fk foreign key (document_id, organization_id) references documents (id, organization_id) on delete cascade,
    add constraint chunks_version_org_fk  foreign key (document_version_id, organization_id) references document_versions (id, organization_id) on delete cascade;
create index chunks_organization_idx on chunks (organization_id);
create index chunks_version_idx      on chunks (document_version_id);

-- 5. ingestion_jobs: the record of "turning an uploaded file into chunks". Nothing writes to it yet (storing is still one
--    synchronous step); it is created now so the API phase can run ingestion in the background. error_code is a short code from
--    a fixed list and never text taken from a document.
create table ingestion_jobs (
    id                  uuid primary key default gen_random_uuid(),
    document_version_id uuid not null,
    organization_id     uuid not null,
    status              text not null default 'pending' check (status in ('pending', 'processing', 'completed', 'failed')),
    attempt             integer not null default 0 check (attempt >= 0),
    max_attempts        integer not null default 3 check (max_attempts between 1 and 10),
    error_code          text check (error_code in ('unreadable_file', 'empty_file', 'too_large', 'embedding_failed', 'storage_failed', 'unknown')),
    started_at          timestamptz,
    finished_at         timestamptz,
    next_retry_at       timestamptz,
    created_at          timestamptz not null default now(),
    check (attempt <= max_attempts),
    check (status <> 'failed' or error_code is not null),
    foreign key (document_version_id, organization_id) references document_versions (id, organization_id) on delete cascade
);
create index ingestion_jobs_version_idx on ingestion_jobs (document_version_id);
create index ingestion_jobs_waiting_idx on ingestion_jobs (next_retry_at) where status in ('pending', 'failed');

-- 6. knowledge_base_versions: one counter per organization, raised every time a document version is added or removed.
--    Proposals will record it ("this draft was written from knowledge-base version 7"); caches will use it as a key.
--    If the whole organization is being deleted, its counter is deleted with it, so the trigger must not recreate it.
create table knowledge_base_versions (
    organization_id uuid primary key references organizations (id) on delete cascade,
    version         bigint not null default 1 check (version >= 1),
    updated_at      timestamptz not null default now()
);
create function bump_knowledge_base_version() returns trigger language plpgsql as $$
declare org uuid := coalesce(new.organization_id, old.organization_id);
begin
    if exists (select 1 from organizations where id = org) then
        insert into knowledge_base_versions as k (organization_id) values (org)
        on conflict (organization_id) do update set version = k.version + 1, updated_at = now();
    end if;
    return null;
end
$$;
create trigger document_versions_bump_kb after insert or delete on document_versions
    for each row execute function bump_knowledge_base_version();
-- Counters for the versions backfilled above (the trigger was not created yet when they were inserted).
insert into knowledge_base_versions (organization_id, version)
select organization_id, count(*) from document_versions group by organization_id;

-- 7. Lock the new tables for Supabase's public API (no policies yet; real policies arrive in DB-4).
alter table document_versions       enable row level security;
alter table ingestion_jobs          enable row level security;
alter table knowledge_base_versions enable row level security;
