"""Phase 7: the API's guard rails that need NO database: login required, size limits, uploads, rate limit, safe errors."""
import io
import logging
import zipfile
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import deps
from app.api.ratelimit import RateLimiter
from app.auth import AuthError, AuthUnavailable, AuthUser
from app.config import Settings
from app.main import create_app
from app.services.extraction import IngestionError
from app.services.uploads import UploadTooLarge, received_file, safe_name

def _no_database():
    yield object()


ALICE = AuthUser(id=uuid4(), email="alice@example.com")


class FakeVerifier:
    def verify(self, token: str) -> AuthUser:
        if token == "alice-token":
            return ALICE
        if token == "down":
            raise AuthUnavailable("The login service could not be reached.")
        raise AuthError("Invalid token.")


@pytest.fixture
def client():
    app = create_app()
    app.dependency_overrides[deps.verifier_dep] = lambda: FakeVerifier()
    app.dependency_overrides[deps.get_db] = _no_database   # any use of the database would crash a test that should not use it
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


AUTH = {"Authorization": "Bearer alice-token"}
ORG = uuid4()


# ---- login is required everywhere ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("method,path", [
    ("get", "/v1/me"), ("post", "/v1/organizations"), ("get", f"/v1/organizations/{ORG}/documents"),
    ("post", f"/v1/organizations/{ORG}/documents"), ("delete", f"/v1/organizations/{ORG}/documents/{uuid4()}"),
    ("get", f"/v1/organizations/{ORG}/clients"), ("post", f"/v1/organizations/{ORG}/clients"),
    ("get", f"/v1/organizations/{ORG}/proposals"), ("post", f"/v1/organizations/{ORG}/proposals"),
    ("get", f"/v1/organizations/{ORG}/proposals/{uuid4()}"), ("post", f"/v1/organizations/{ORG}/proposals/{uuid4()}/status"),
])
def test_every_v1_route_refuses_a_request_without_a_token(client, method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_every_route_in_the_app_is_either_health_or_protected():
    """A new route added later without a login check would be a hole. This test fails until it is protected or listed here."""
    app = create_app()
    open_paths = {"/health", "/docs", "/openapi.json", "/docs/oauth2-redirect", "/redoc"}
    for route in app.routes:
        path = getattr(route, "path", "")
        if path in open_paths or not hasattr(route, "dependant"):
            continue
        names = {d.call.__name__ for d in _walk(route.dependant)}
        assert "current_user" in names, f"{path} has no login check"


def _walk(dependant):
    for d in dependant.dependencies:
        yield d
        yield from _walk(d)


@pytest.mark.parametrize("header", ["Bearer wrong", "Basic abc", "Bearer ", "alice-token"])
def test_a_bad_token_is_401(client, header):
    assert client.get("/v1/me", headers={"Authorization": header}).status_code == 401


def test_when_the_login_service_is_down_the_answer_is_503_not_401(client):
    assert client.get("/v1/me", headers={"Authorization": "Bearer down"}).status_code == 503


def test_login_not_configured_is_503(monkeypatch):
    monkeypatch.setattr(deps, "_verifier", lambda: (_ for _ in ()).throw(AuthUnavailable("Login is not configured.")))
    app = create_app()
    assert TestClient(app).get("/v1/me", headers=AUTH).status_code == 503


def test_the_token_is_never_written_to_the_log(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.get("/v1/me", headers={"Authorization": "Bearer super-secret-token-value"})
    assert "super-secret-token-value" not in caplog.text


# ---- bodies are strict --------------------------------------------------------------------------------------------------------
def test_a_user_id_or_organization_id_in_the_body_is_refused(client):
    body = {"name": "Acme", "slug": "acme-agency", "user_id": str(uuid4())}
    assert client.post("/v1/organizations", json=body, headers=AUTH).status_code == 422
    gen = {"client_id": str(uuid4()), "brief": "hello", "organization_id": str(uuid4())}
    assert client.post(f"/v1/organizations/{ORG}/proposals", json=gen, headers=AUTH).status_code == 422


@pytest.mark.parametrize("body", [
    {"name": "", "slug": "acme-agency"}, {"name": "Acme", "slug": "A"}, {"name": "Acme", "slug": "has space"},
    {"name": "x" * 101, "slug": "acme-agency"}])
def test_bad_organization_bodies_are_422(client, body):
    assert client.post("/v1/organizations", json=body, headers=AUTH).status_code == 422


def test_brief_limits_and_status_values(client):
    gen = lambda brief: client.post(f"/v1/organizations/{ORG}/proposals", json={"client_id": str(uuid4()), "brief": brief}, headers=AUTH)
    assert gen("").status_code == 422 and gen("x" * 4001).status_code == 422
    assert client.post(f"/v1/organizations/{ORG}/proposals/{uuid4()}/status", json={"status": "deleted"}, headers=AUTH).status_code == 422
    assert client.post(f"/v1/organizations/{ORG}/clients", json={"name": "A", "website": "javascript:alert(1)"}, headers=AUTH).status_code == 422


def test_a_malformed_id_in_the_url_is_422_not_a_crash(client):
    assert client.get("/v1/organizations/not-a-uuid/documents", headers=AUTH).status_code == 422


def test_a_huge_json_body_is_refused_before_it_is_read(client):
    response = client.post("/v1/organizations", content=b"{" + b" " * 70_000 + b"}", headers={**AUTH, "content-type": "application/json"})
    assert response.status_code == 413


# ---- safe, uniform errors ---------------------------------------------------------------------------------------------------
def test_an_unexpected_error_gives_a_generic_500_with_a_request_id_and_no_details(caplog):
    app = create_app()

    @app.get("/boom")
    def boom():
        raise RuntimeError("password=hunter2 in /srv/secret/path")

    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Something went wrong on our side." and body["request_id"]
    assert "hunter2" not in response.text and "hunter2" not in caplog.text


def test_every_answer_carries_a_request_id_header(client):
    assert client.get("/health").headers["x-request-id"]


def test_the_interactive_docs_are_off_outside_development(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        c = TestClient(create_app())
        assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
    finally:
        get_settings.cache_clear()


# ---- rate limiter ---------------------------------------------------------------------------------------------------------------
def test_rate_limiter_blocks_after_the_limit_and_recovers_with_time():
    now = [0.0]
    rl = RateLimiter(clock=lambda: now[0])
    assert [rl.check("x", "u1", 3) for _ in range(3)] == [None, None, None]
    wait = rl.check("x", "u1", 3)
    assert wait is not None and 0 < wait <= 60
    assert rl.check("x", "u2", 3) is None          # another person is not affected
    assert rl.check("y", "u1", 3) is None          # another kind of action is counted separately
    now[0] = 61.0
    assert rl.check("x", "u1", 3) is None          # the window has passed


def test_rate_limit_answers_429_with_retry_after(monkeypatch):
    app = create_app()
    app.dependency_overrides[deps.verifier_dep] = lambda: FakeVerifier()
    app.dependency_overrides[deps.settings_dep] = lambda: Settings(_env_file=None, rate_limit_default_per_minute=2)
    app.dependency_overrides[deps.get_db] = _no_database
    monkeypatch.setattr(deps, "limiter", RateLimiter())
    c = TestClient(app, raise_server_exceptions=False)
    codes = [c.get("/v1/me", headers=AUTH).status_code for _ in range(3)]
    assert codes[2] == 429                                  # first two got past the limiter (and then failed on the fake database)
    assert c.get("/v1/me", headers=AUTH).headers["retry-after"].isdigit()


# ---- uploads ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("raw,expected", [
    ("report.pdf", "report.pdf"), ("../../etc/passwd.txt", "passwd.txt"), ("C:\\Users\\x\\evil.docx", "evil.docx"),
    ("Q3 plan (final).docx", "Q3 plan _final_.docx"), ("", "upload"), (None, "upload"), ("..", "upload"), ("a" * 300 + ".txt", "a" * 90 + ".txt"),
    ("naïve ☃.pdf", "na_ve _.pdf")])
def test_safe_name(raw, expected):
    assert safe_name(raw) == expected


def receive(data: bytes, name: str, limit: int = 1000):
    with received_file(io.BytesIO(data), name, limit) as path:
        return path.name, path.read_bytes()


def test_a_good_text_file_is_received_under_its_safe_name():
    assert receive(b"hello", "../notes.txt") == ("notes.txt", b"hello")


def test_the_temporary_file_is_removed_afterwards():
    with received_file(io.BytesIO(b"hello"), "a.txt", 100) as path:
        assert path.exists()
    assert not path.exists()


@pytest.mark.parametrize("name", ["virus.exe", "page.html", "noext", "script.py", "archive.zip"])
def test_only_pdf_docx_txt_are_allowed(name):
    with pytest.raises(IngestionError):
        receive(b"hello", name)


def test_a_file_over_the_limit_is_stopped_while_it_streams():
    with pytest.raises(UploadTooLarge):
        receive(b"x" * 2000, "big.txt", limit=1000)


def test_an_empty_file_is_refused():
    with pytest.raises(IngestionError):
        receive(b"", "empty.txt")


def test_the_content_must_match_the_claimed_type():
    with pytest.raises(IngestionError):
        receive(b"MZ\x90\x00 this is a program", "doc.pdf")
    with pytest.raises(IngestionError):
        receive(b"%PDF-1.4 but really a pdf", "doc.docx")
    with pytest.raises(IngestionError):
        receive(b"text\x00with\x00nulls", "doc.txt")
    assert receive(b"%PDF-1.4 x", "doc.pdf")[0] == "doc.pdf"


def test_a_docx_that_unpacks_to_too_much_is_refused(monkeypatch):
    import app.services.uploads as U
    monkeypatch.setattr(U, "MAX_UNPACKED_DOCX_BYTES", 1000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "A" * 100_000)     # tiny when zipped, big when unpacked
    with pytest.raises(IngestionError, match="unpacks"):
        receive(buf.getvalue(), "bomb.docx", limit=1_000_000)
    with pytest.raises(IngestionError):
        receive(b"PK\x03\x04 not really a zip", "fake.docx")


# ---- the API must run as the restricted database role --------------------------------------------------------------------------
def test_the_request_connection_is_the_restricted_role_not_the_owner(monkeypatch):
    opened = []

    class Conn:
        def close(self):
            opened.append("closed")

    monkeypatch.setattr(deps, "connect_app", lambda: Conn())
    gen = deps.get_db()
    assert isinstance(next(gen), Conn)
    gen.close()
    assert opened == ["closed"]                      # and it is closed when the request ends


def test_no_api_or_route_code_can_open_the_owner_connection():
    """connect() is the OWNER connection and skips row-level security. Only scripts and migrations may use it."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    for folder in ("api", "routes"):
        for path in (root / folder).glob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "import connect\n" not in text and "import connect," not in text and "connect(" not in text.replace("connect_app(", ""), path.name
