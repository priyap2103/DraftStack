-- Migration 002: remember HOW each document's chunks were turned into vectors.
--   'plain'      = the chunk text alone was embedded.
--   'context-v1' = "document title + chunk text" was embedded (the stored chunk text is unchanged).
-- Vectors made with different recipes should not be mixed, so we record it next to the model name.
alter table documents add column if not exists embedding_recipe text not null default 'plain';
