"""Phase 3: configuration safety. These tests never read your real .env file."""
from app.config import DEV_OWNER_ID, ENV_FILE, Settings


def test_env_file_is_found_from_the_backend_folder_not_the_current_folder():
    assert ENV_FILE.is_absolute() and ENV_FILE.name == ".env" and ENV_FILE.parent.name == "backend"


def test_database_url_is_none_by_default():
    assert Settings(_env_file=None).database_url is None


def test_database_url_never_appears_in_repr_or_str():
    s = Settings(_env_file=None, database_url="postgresql://user:SuperSecretPw@host:5432/db")
    for text in (repr(s), str(s), repr(s.database_url), str(s.database_url)):
        assert "SuperSecretPw" not in text
    assert "SuperSecretPw" in s.database_url.get_secret_value()  # only the explicit call reveals it


def test_embedding_defaults_match_the_database_column():
    s = Settings(_env_file=None)
    assert s.embedding_dimensions == 384


def test_dev_owner_is_a_fixed_uuid():
    assert str(DEV_OWNER_ID) == "00000000-0000-0000-0000-000000000001"
