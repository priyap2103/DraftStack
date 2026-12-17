-- Migration 001: documents and chunks (with embeddings).
-- Safe to read top to bottom. Applied once by app/database/migrate.py and then recorded.

-- Supabase keeps extensions in a schema called "extensions". On plain Postgres we create it.
-- If you already switched pgvector on in the Supabase dashboard, "if not exists" skips this.
create schema if not exists extensions;
create extension if not exists vector with schema extensions;

-- One row per uploaded file.
create table if not exists documents (
    id              uuid primary key default gen_random_uuid(),
    owner_id        uuid not null,
    name            text not null,
    file_type       text not null check (file_type in ('pdf', 'docx', 'txt')),
    file_hash       text not null check (length(file_hash) = 64),   -- sha256 of the file bytes
    page_count      integer not null check (page_count > 0),
    chunk_count     integer not null check (chunk_count > 0),
    embedding_model text not null,                                  -- which model made the vectors
    created_at      timestamptz not null default now(),
    unique (owner_id, file_hash),   -- the same owner cannot store the same file twice
    unique (id, owner_id)           -- lets chunks prove they belong to the same owner (see below)
);

-- One row per chunk of text, with its 384-number embedding.
create table if not exists chunks (
    id           uuid primary key default gen_random_uuid(),
    document_id  uuid not null,
    owner_id     uuid not null,
    chunk_id     text not null,        -- readable id such as 3fa9c1d2e8b4-0007
    chunk_index  integer not null check (chunk_index >= 0),
    page_number  integer,              -- null for DOCX and TXT (they have no real pages)
    text         text not null,
    embedding    vector(384) not null,
    created_at   timestamptz not null default now(),
    unique (document_id, chunk_index),
    -- A chunk's owner must equal its document's owner. The database enforces this, not just our code.
    foreign key (document_id, owner_id) references documents (id, owner_id) on delete cascade
);

create index if not exists chunks_owner_idx    on chunks (owner_id);
create index if not exists chunks_document_idx on chunks (document_id);

-- Approximate nearest-neighbour index for cosine distance (used for search in Phase 4).
create index if not exists chunks_embedding_hnsw on chunks using hnsw (embedding vector_cosine_ops);

-- Lock both tables for Supabase's public API. With row level security ON and no policies,
-- the public "anon" and "authenticated" roles can read and write nothing. Our backend connects
-- as the table owner, which skips RLS, so it still works and checks owner_id itself in every query.
alter table documents enable row level security;
alter table chunks    enable row level security;
