"""Phase 3: static checks on the SQL file itself (no database needed).

The real proof is test_database.py, which runs the SQL on a real Postgres with pgvector.
"""
import re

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
    for name, code in ALL.items():
        for word in forbidden:
            assert word not in code, f"{name} contains '{word}': migrations must be additive (ask before any contract step)"


def test_every_new_table_locks_the_public_api_with_row_level_security():
    for name, code in ALL.items():
        created = re.findall(r"create table (?:if not exists )?(\w+)", code)
        for table in created:
            assert re.search(rf"alter table {table}\s+enable row level security", code), f"{name}: {table} has no RLS"


def test_db_migration_files_say_how_to_undo_them():
    for name in ("003_identity_tenancy.sql", "004_legacy_organizations.sql", "005_documents_versions.sql", "006_clients_pricing_proposals.sql"):
        assert "HOW TO UNDO" in RAW[name]


def test_no_migration_contains_a_password_or_secret():
    for name, text in RAW.items():
        assert not re.search(r"(password|secret|token)\s*['\"=]\s*\S{8,}", text, re.I) or "token_hash" in text, name
        assert "postgresql://" not in text and "sk-ant" not in text and "AIza" not in text
