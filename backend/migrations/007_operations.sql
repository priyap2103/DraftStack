-- Migration 007 (DB-4): operations records. generation_runs (one row per model call), usage_events (cost and rate-limit counting)
-- and audit_logs (who did what). ADDITIVE ONLY: three new tables, one function. None of them ever stores a brief, a prompt, a model
-- answer or any document text: only ids, counts, status codes and timings. Row-level security is switched on (policies are in 008).
--
-- HOW TO UNDO (manual; only if nothing uses these tables yet):
--   drop table generation_runs, usage_events, audit_logs cascade;
--   drop function if exists protect_audit_log();
--   delete from schema_migrations where version = '007_operations.sql';

create table generation_runs (
    id                     uuid primary key default gen_random_uuid(),
    organization_id        uuid not null references organizations (id) on delete cascade,
    user_id                uuid references profiles (id) on delete set null,
    proposal_id            uuid,
    llm_provider           text not null check (length(llm_provider) between 1 and 50),
    llm_model              text not null check (length(llm_model) between 1 and 100),
    prompt_version         text check (length(prompt_version) <= 50),
    knowledge_base_version bigint check (knowledge_base_version >= 1),
    status                 text not null check (status in ('ok', 'error', 'invalid_output')),
    validation_status      text check (validation_status in ('passed', 'flagged', 'failed')),
    duration_ms            integer check (duration_ms >= 0),
    input_tokens           integer check (input_tokens >= 0),
    output_tokens          integer check (output_tokens >= 0),
    retrieval              jsonb not null default '[]'::jsonb
                           check (jsonb_typeof(retrieval) = 'array' and length(retrieval::text) <= 20000),   -- chunk ids and distances only
    error_class            text check (length(error_class) <= 100),                                         -- a class name, never a message
    created_at             timestamptz not null default now(),
    -- if the proposal is deleted the run stays (cost record); only the link is cleared
    foreign key (proposal_id, organization_id) references proposals (id, organization_id) on delete set null (proposal_id)
);
create index generation_runs_org_idx  on generation_runs (organization_id, created_at desc);
create index generation_runs_user_idx on generation_runs (user_id, created_at desc);

create table usage_events (
    id                 uuid primary key default gen_random_uuid(),
    organization_id    uuid not null references organizations (id) on delete cascade,
    user_id            uuid references profiles (id) on delete set null,   -- kept without identity when the person is deleted
    kind               text not null check (kind in ('generate', 'upload', 'export')),
    llm_provider       text check (length(llm_provider) <= 50),
    llm_model          text check (length(llm_model) <= 100),
    input_tokens       integer check (input_tokens >= 0),
    output_tokens      integer check (output_tokens >= 0),
    estimated_cost_usd numeric(12, 6) check (estimated_cost_usd >= 0),
    latency_ms         integer check (latency_ms >= 0),
    status             text not null check (status in ('ok', 'error', 'rejected')),
    request_id         uuid,
    created_at         timestamptz not null default now()
);
create index usage_events_org_idx  on usage_events (organization_id, created_at desc);
create index usage_events_user_idx on usage_events (user_id, created_at desc);

-- audit_logs: an append-only record. organization_id and actor_user_id are plain uuids with NO foreign key on purpose, so a record can
-- outlive the organization or person it is about. It holds an action name and ids, never content.
create table audit_logs (
    id              uuid primary key default gen_random_uuid(),
    organization_id uuid,
    actor_user_id   uuid,
    action          text not null check (action in (
                        'organization_created', 'organization_deleted', 'user_data_deleted',
                        'member_invited', 'invitation_accepted', 'membership_changed',
                        'document_uploaded', 'document_deleted',
                        'proposal_created', 'proposal_approved', 'proposal_sent')),
    entity_type     text check (length(entity_type) <= 50),
    entity_id       uuid,
    created_at      timestamptz not null default now()
);
create index audit_logs_org_idx on audit_logs (organization_id, created_at desc);

-- Nobody changes or removes an audit row, with one exception for code running as another identity than the login (a SECURITY DEFINER
-- privacy or retention function): it may clear actor_user_id (forgetting a person) or delete a row (retention). A normal login cannot,
-- and the application role is given no UPDATE or DELETE privilege on this table at all.
create function protect_audit_log() returns trigger language plpgsql as $$
begin
    if current_user <> session_user then
        if tg_op = 'DELETE' then
            return old;
        end if;
        if new.actor_user_id is null and (to_jsonb(new) - 'actor_user_id') = (to_jsonb(old) - 'actor_user_id') then
            return new;
        end if;
    end if;
    raise exception 'audit_logs is append-only.' using errcode = 'check_violation';
end
$$;
create trigger audit_logs_append_only before update or delete on audit_logs
    for each row execute function protect_audit_log();

alter table generation_runs enable row level security;
alter table usage_events    enable row level security;
alter table audit_logs      enable row level security;
