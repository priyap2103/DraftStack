-- Migration 004 (DB-1): give every existing document owner a home organization.
-- Before tenancy, rows belonged to an "owner_id" (a fake dev user). From now on rows will belong to an organization.
-- For existing data we create one organization per distinct owner_id and REUSE that uuid as the organization id.
-- That keeps every existing row valid and lets later migrations fill organization_id with a simple copy of owner_id.
-- The legacy organizations have NO members (those owners were never real users); settings.legacy marks them.
-- ADDITIVE ONLY. Safe to run on an empty database (inserts nothing) and on one that holds data.
--
-- HOW TO UNDO: delete from organizations where settings @> '{"legacy": true}';
--              delete from schema_migrations where version = '004_legacy_organizations.sql';
insert into organizations (id, slug, name, plan, status, settings)
select o.owner_id,
       'legacy-' || replace(o.owner_id::text, '-', ''),    -- 7 + 32 = 39 characters, unique because the id is
       'Legacy workspace', 'free', 'active', '{"legacy": true}'::jsonb
from (select distinct owner_id from documents) o
on conflict (id) do nothing;
