-- Migration 009 (DB-5): indexes for foreign keys that are checked whenever a document, a version, a proposal or a brief is deleted.
-- Without an index on the REFERENCING column, PostgreSQL reads the whole child table for every deleted parent row.
-- ADDITIVE ONLY: indexes only; no data or table shape changes. (CREATE INDEX briefly blocks writes to the table; the tables are small.)
-- The columns that point at `profiles` (created_by, approved_by, ...) are deliberately NOT indexed: they are looked at only when a
-- person is deleted, which is rare; tests/test_db_indexes.py lists them with this reason.
--
-- HOW TO UNDO (manual): drop index documents_current_version_idx, generation_runs_proposal_idx, pricing_items_source_version_idx,
--   proposal_sources_document_idx, proposal_sources_document_version_idx, proposals_brief_idx;
--   delete from schema_migrations where version = '009_fk_indexes.sql';
create index documents_current_version_idx          on documents (current_version_id);
create index generation_runs_proposal_idx           on generation_runs (proposal_id);
create index pricing_items_source_version_idx       on pricing_items (source_document_version_id);
create index proposal_sources_document_idx          on proposal_sources (document_id);
create index proposal_sources_document_version_idx  on proposal_sources (document_version_id);
create index proposals_brief_idx                    on proposals (client_brief_id);
