-- Phase 7b: four more things are worth an audit row: editing, regenerating and exporting a proposal, and deleting a proposal or a client.
-- Additive and data-safe: it only replaces the list of allowed action names on audit_logs. No row is changed or removed,
-- and every action name that was allowed before is still allowed.
alter table audit_logs drop constraint audit_logs_action_check;
alter table audit_logs add constraint audit_logs_action_check check (action in (
    'organization_created', 'organization_deleted', 'user_data_deleted',
    'member_invited', 'invitation_accepted', 'membership_changed',
    'document_uploaded', 'document_deleted',
    'proposal_created', 'proposal_approved', 'proposal_sent',
    'proposal_edited', 'proposal_regenerated', 'proposal_exported', 'proposal_deleted', 'client_deleted'));

-- HOW TO UNDO: put the old constraint back (this fails if rows with the five new action names exist, which is the point: keep them).
--   alter table audit_logs drop constraint audit_logs_action_check;
--   alter table audit_logs add constraint audit_logs_action_check check (action in ('organization_created','organization_deleted',
--     'user_data_deleted','member_invited','invitation_accepted','membership_changed','document_uploaded','document_deleted',
--     'proposal_created','proposal_approved','proposal_sent'));
