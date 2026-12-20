"""Phase 3: static checks on the SQL file itself (no database needed).

The real proof is test_database.py, which runs the SQL on a real Postgres with pgvector.
"""
import re
from pathlib import Path

import pytest

from app.config import Settings
from app.database.migrate import MIGRATIONS_DIR, migration_files

SQL = (MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8")
CODE = re.sub(r"--.*", "", SQL)  # ignore comments


def test_migrations_are_numbered_in_order():
    names = [p.name for p in migration_files()]
    assert names == sorted(names) and names[0].startswith("001_")


def test_vector_column_matches_embedding_dimensions_setting():
    assert f"vector({Settings(_env_file=None).embedding_dimensions})" in CODE


def test_row_level_security_is_enabled_on_both_tables():
    for table in ("documents", "chunks"):
        assert re.search(rf"alter table {table}\s+enable row level security", CODE)


def test_every_table_has_an_owner_column():
    for table in ("documents", "chunks"):
        body = re.search(rf"create table if not exists {table} \((.*?)\n\);", CODE, re.S).group(1)
        assert "owner_id" in body and "uuid not null" in body


def test_duplicate_files_are_blocked_per_owner():
    assert "unique (owner_id, file_hash)" in CODE


def test_chunks_are_deleted_with_their_document_and_must_share_the_owner():
    assert "foreign key (document_id, owner_id) references documents (id, owner_id) on delete cascade" in CODE


def test_cosine_hnsw_index_exists():
    assert "using hnsw (embedding vector_cosine_ops)" in CODE


# ---- DB-1 and later: rules every migration file must follow (static, no database needed) ----------------
ALL = {p.name: re.sub(r"--.*", "", p.read_text(encoding="utf-8")).lower() for p in migration_files()}
RAW = {p.name: p.read_text(encoding="utf-8") for p in migration_files()}


def test_migration_numbers_have_no_gaps_and_no_duplicates():
    numbers = [int(name[:3]) for name in ALL]
    assert numbers == list(range(1, len(numbers) + 1))


def test_no_migration_destroys_data():
    forbidden = ["drop table", "drop column", "drop schema", "truncate", "delete from", "drop database", "drop constraint"]
    # Migration 008 defines the two privacy-deletion functions, which delete on purpose, but only when a signed-in person calls them.
    # Migration 010 swaps the list of allowed audit action names (it drops and re-adds ONE check constraint, no data touched).
    allowed = {"008_security_rls.sql": {"delete from"}, "010_audit_actions.sql": {"drop constraint"}}
    for name, code in ALL.items():
        for word in forbidden:
            if word in allowed.get(name, set()):
                continue
            assert word not in code, f"{name} contains '{word}': migrations must be additive (ask before any contract step)"


def test_migration_010_only_replaces_the_audit_action_list_and_keeps_every_old_action():
    code = ALL["010_audit_actions.sql"]
    assert code.count("drop constraint") == 1 and "audit_logs_action_check" in code
    for old in ("organization_created", "organization_deleted", "user_data_deleted", "member_invited", "invitation_accepted",
                "membership_changed", "document_uploaded", "document_deleted", "proposal_created", "proposal_approved", "proposal_sent"):
        assert f"'{old}'" in code, old
    assert "update " not in code and "insert " not in code


def test_deleting_statements_in_migration_008_are_only_inside_the_two_privacy_functions():
    code = ALL["008_security_rls.sql"]
    outside = code
    for fn in ("create function delete_organization", "create function delete_user_data"):
        start = outside.index(fn)
        end = outside.index("$$;", outside.index("$$", start + len(fn)) + 2) + 3
        outside = outside[:start] + outside[end:]
    assert "delete from" not in outside


def test_every_new_table_locks_the_public_api_with_row_level_security():
    for name, code in ALL.items():
        created = re.findall(r"create table (?:if not exists )?(\w+)", code)
        for table in created:
            assert re.search(rf"alter table {table}\s+enable row level security", code), f"{name}: {table} has no RLS"


def test_db_migration_files_say_how_to_undo_them():
    for name in ("003_identity_tenancy.sql", "004_legacy_organizations.sql", "005_documents_versions.sql", "006_clients_pricing_proposals.sql", "007_operations.sql", "008_security_rls.sql", "009_fk_indexes.sql", "010_audit_actions.sql"):
        assert "HOW TO UNDO" in RAW[name]


def test_no_migration_contains_a_password_or_secret():
    for name, text in RAW.items():
        assert not re.search(r"(password|secret|token)\s*['\"=]\s*\S{8,}", text, re.I) or "token_hash" in text, name
        assert "postgresql://" not in text and "sk-ant" not in text and "AIza" not in text


def test_every_security_definer_function_has_a_pinned_search_path():
    """A SECURITY DEFINER function runs with extra rights, so a look-alike object on the search path must not be able to replace a real one."""
    code = ALL["008_security_rls.sql"]
    definers = set(re.findall(r"create function (\w+)\([^)]*\)[^$]*?security definer", code, re.S))
    definers |= set(re.findall(r"alter function (\w+)\(\) security definer", code))
    assert {"app_my_orgs", "app_has_role", "create_organization", "accept_invitation", "list_teammates", "delete_organization",
            "delete_user_data", "enforce_last_owner", "bump_knowledge_base_version"} <= definers
    pinned = code[code.index("foreach fn in array"):code.index("loop", code.index("foreach fn in array"))]
    for name in definers:
        assert f"'{name}(" in pinned, f"{name} is SECURITY DEFINER but its search_path is not pinned"
    assert "pg_temp" in code      # pg_temp must be listed last


def test_the_role_scripts_contain_a_placeholder_and_no_real_password():
    sql_dir = Path(__file__).resolve().parents[1] / "sql"
    create = (sql_dir / "create_app_role.sql").read_text(encoding="utf-8")
    assert "REPLACE_WITH_A_LONG_RANDOM_PASSWORD" in create and create.lower().count("password '") == 1
    assert "nobypassrls" in create and "nosuperuser" in create and "bypassrls" not in create.replace("nobypassrls", "")
    grants = re.sub(r"--.*", "", (sql_dir / "grant_app_role.sql").read_text(encoding="utf-8")).lower()
    assert "password" not in grants
    for forbidden in ("truncate", "grant all", "bypassrls", "superuser", "schema_migrations", "create on", "grant create"):
        assert forbidden not in grants, forbidden


def test_policies_never_allow_unrestricted_access_to_a_tenant_table():
    code = ALL["008_security_rls.sql"]
    for stmt in re.findall(r"create policy \w+ on (\w+) for (\w+)\s+(using \(true\)|with check \(true\))", code):
        pytest.fail(f"policy on {stmt[0]} allows everything")
