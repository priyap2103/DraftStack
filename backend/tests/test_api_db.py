"""Phase 7: the whole API against a REAL database, logged in as the restricted role (so row-level security is active).

Only a fake login (the token names a test user), a fake embedder and a scripted fake model replace the outside world.
Skipped without TEST_DATABASE_URL (see tests/conftest.py).
"""
import json
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.deps import acting_as
from app.api.ratelimit import RateLimiter
from app.auth import AuthError, AuthUser
from app.config import Settings
from app.database import proposals_repo as repo
from app.database import repository
from app.main import create_app
from tests.fakes import HashEmbedder, ScriptedLLM

PRICE_DOC = (b"Northwind Digital price list (fictional sample).\n"
             b"SEO Starter: INR 25,000 per month. Technical SEO Audit: INR 15,000 one-time.\n")
BRIEF = "We are a dental clinic and want a monthly SEO plan. MARKER-BRIEF-TEXT-4711"


def draft(**over) -> str:
    base = {"summary": "A dental clinic wants monthly SEO.",
            "scope": [{"text": "Keyword research", "sources": ["C1"]}],
            "line_items": [{"service": "SEO Starter", "quantity": 1, "unit_price": 25000, "billing": "monthly", "source": "C1"},
                           {"service": "Technical SEO Audit", "quantity": 1, "unit_price": 15000, "billing": "one-time", "source": "C1"}],
            "timeline": {"text": "Report after 4 weeks", "sources": ["C1"]}, "assumptions": [], "exclusions": [], "open_questions": []}
    base.update(over)
    return json.dumps(base)


class Env:
    """Everything a test needs: a client, users, the scripted model, and the owner connection for looking at the tables."""

    def __init__(self, owner, app_conn, monkeypatch):
        self.owner, self.app_conn = owner, app_conn
        self.users = {n: AuthUser(uuid4(), f"{n}@example.com") for n in ("alice", "bob", "carol")}
        self.llm = ScriptedLLM()
        self.settings = Settings(_env_file=None, max_upload_bytes=2000)
        env = self

        class Verifier:
            def verify(self, token):
                name = token.removesuffix("-token")
                if name not in env.users:
                    raise AuthError("Invalid token.")
                return env.users[name]

        app = create_app()
        app.dependency_overrides[deps.verifier_dep] = lambda: Verifier()

        def shared_connection():
            yield app_conn          # the fixture closes it; the app must not

        app.dependency_overrides[deps.get_db] = shared_connection
        app.dependency_overrides[deps.embedder_dep] = lambda: HashEmbedder()
        app.dependency_overrides[deps.llm_dep] = lambda: env.llm
        app.dependency_overrides[deps.settings_dep] = lambda: env.settings
        monkeypatch.setattr(deps, "limiter", RateLimiter())
        self.client = TestClient(app, raise_server_exceptions=False)

    def h(self, who):
        return {"Authorization": f"Bearer {who}-token"}

    def call(self, who, method, path, **kw):
        return getattr(self.client, method)(path, headers=self.h(who), **kw)

    def make_org(self, who, slug):
        self.call(who, "get", "/v1/me")
        r = self.call(who, "post", "/v1/organizations", json={"name": slug.title(), "slug": slug})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def add_member(self, org, who, role):
        self.call(who, "get", "/v1/me")   # creates the profile
        self.owner.execute("insert into organization_memberships (organization_id, user_id, role) values (%s, %s, %s)",
                           (org, self.users[who].id, role))

    def upload(self, who, org, data=PRICE_DOC, name="prices.txt"):
        return self.call(who, "post", f"/v1/organizations/{org}/documents", files={"file": (name, data, "application/octet-stream")})

    def make_client(self, who, org, name="Smile Dental"):
        r = self.call(who, "post", f"/v1/organizations/{org}/clients", json={"name": name})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def generate(self, who, org, client_id, brief=BRIEF):
        return self.call(who, "post", f"/v1/organizations/{org}/proposals", json={"client_id": client_id, "brief": brief})

    def count(self, table, where="true", *args):
        return self.owner.execute(f"select count(*) from {table} where {where}", args).fetchone()[0]


@pytest.fixture
def env(app_db, monkeypatch):
    owner, app_conn = app_db
    return Env(owner, app_conn, monkeypatch)


@pytest.fixture
def ready(env):
    """Alice owns an organization that already holds the price list and one client."""
    org = env.make_org("alice", "alice-agency")
    assert env.upload("alice", org).status_code == 201
    return env, org, env.make_client("alice", org)


# ---- me and organizations -------------------------------------------------------------------------------------------------------
def test_first_sign_in_creates_the_profile_once_and_lists_no_organizations(env):
    for _ in range(2):
        r = env.call("alice", "get", "/v1/me")
        assert r.status_code == 200
        assert r.json() == {"user_id": str(env.users["alice"].id), "email": "alice@example.com", "organizations": []}
    assert env.count("profiles", "id = %s", env.users["alice"].id) == 1


def test_creating_an_organization_makes_the_caller_its_owner(env):
    org = env.make_org("alice", "alice-agency")
    me = env.call("alice", "get", "/v1/me").json()
    assert me["organizations"] == [{"id": org, "name": "Alice-Agency", "slug": "alice-agency", "role": "owner"}]
    assert env.count("audit_logs", "action = 'organization_created' and actor_user_id = %s", env.users["alice"].id) == 1


def test_a_taken_slug_is_409_and_creates_nothing(env):
    env.make_org("alice", "shared-slug")
    env.call("bob", "get", "/v1/me")
    r = env.call("bob", "post", "/v1/organizations", json={"name": "Other", "slug": "shared-slug"})
    assert r.status_code == 409 and env.count("organizations") == 1


# ---- tenant isolation ------------------------------------------------------------------------------------------------------------
def test_another_organizations_data_is_invisible_everywhere(env):
    a, b = env.make_org("alice", "alice-agency"), env.make_org("bob", "bob-agency")
    env.upload("alice", a)
    client_a = env.make_client("alice", a)
    env.llm.answers.append(draft())
    pid = env.generate("alice", a, client_a).json()["proposal_id"]
    doc = env.call("alice", "get", f"/v1/organizations/{a}/documents").json()[0]["id"]

    probes = [("get", f"/v1/organizations/{a}/documents"), ("get", f"/v1/organizations/{a}/clients"),
              ("get", f"/v1/organizations/{a}/proposals"), ("get", f"/v1/organizations/{a}/proposals/{pid}"),
              ("delete", f"/v1/organizations/{a}/documents/{doc}"),
              ("post", f"/v1/organizations/{a}/proposals/{pid}/status", {"json": {"status": "review"}}),
              ("post", f"/v1/organizations/{a}/clients", {"json": {"name": "Sneaky"}}),
              ("post", f"/v1/organizations/{a}/documents", {"files": {"file": ("x.txt", b"hello", "text/plain")}})]
    for method, path, *kw in probes:
        r = env.call("bob", method, path, **(kw[0] if kw else {}))
        assert r.status_code == 404, (method, path, r.status_code)
        assert r.json()["detail"] == "Organization not found."      # the same answer as for an organization that does not exist
    assert env.call("bob", "get", f"/v1/organizations/{uuid4()}/documents").json()["detail"] == "Organization not found."
    assert env.call("alice", "get", f"/v1/organizations/{a}/proposals/{pid}").status_code == 200   # and alice still sees it


def test_ids_from_another_organization_do_not_work_inside_my_own(env):
    a, b = env.make_org("alice", "alice-agency"), env.make_org("bob", "bob-agency")
    env.upload("alice", a)
    client_a, client_b = env.make_client("alice", a), env.make_client("bob", b)
    env.llm.answers.append(draft())
    pid = env.generate("alice", a, client_a).json()["proposal_id"]
    doc = env.call("alice", "get", f"/v1/organizations/{a}/documents").json()[0]["id"]
    assert env.call("bob", "get", f"/v1/organizations/{b}/proposals/{pid}").status_code == 404
    assert env.call("bob", "post", f"/v1/organizations/{b}/proposals/{pid}/status", json={"status": "review"}).status_code == 404
    assert env.call("bob", "delete", f"/v1/organizations/{b}/documents/{doc}").status_code == 404
    assert env.generate("bob", b, client_a).status_code == 404            # alice's client id in bob's organization
    assert env.llm.calls and len(env.llm.calls) == 1                       # the model was never called for the refused ones
    assert env.count("documents", "organization_id = %s", a) == 1          # nothing was deleted


def test_a_forged_user_header_changes_nothing(env):
    a = env.make_org("alice", "alice-agency")
    env.call("bob", "get", "/v1/me")
    r = env.client.get(f"/v1/organizations/{a}/documents", headers={**env.h("bob"), "X-User-Id": str(env.users["alice"].id),
                                                                    "X-Organization-Id": a})
    assert r.status_code == 404                                            # still bob


def test_the_database_itself_refuses_even_if_the_code_forgot_to_check(env):
    """Defence in depth: call the repository directly, as a route that forgot check_access would."""
    a, b = env.make_org("alice", "alice-agency"), env.make_org("bob", "bob-agency")
    env.upload("alice", a)
    env.make_client("alice", a)
    with acting_as(env.app_conn, env.users["bob"]):
        assert repository.list_documents(env.app_conn, UUID(a)) == []
        assert repo.list_clients(env.app_conn, UUID(a)) == []
        assert repo.list_proposals(env.app_conn, UUID(a)) == []
    with pytest.raises(Exception):
        with acting_as(env.app_conn, env.users["bob"]):
            repo.create_client(env.app_conn, UUID(a), env.users["bob"].id, "Sneaky", None, None, None)
    assert env.count("clients", "organization_id = %s", a) == 1


def test_the_user_identity_does_not_leak_from_one_request_to_the_next(env):
    env.make_org("alice", "alice-agency")
    assert env.app_conn.execute("select coalesce(current_setting('app.user_id', true), '')").fetchone()[0] == ""


def test_a_user_with_no_organization_sees_nothing_and_can_do_nothing(env):
    a = env.make_org("alice", "alice-agency")
    env.call("carol", "get", "/v1/me")
    assert env.call("carol", "get", "/v1/me").json()["organizations"] == []
    assert env.call("carol", "get", f"/v1/organizations/{a}/clients").status_code == 404


# ---- documents ---------------------------------------------------------------------------------------------------------------------
def test_upload_list_duplicate_and_delete(env):
    org = env.make_org("alice", "alice-agency")
    r = env.upload("alice", org)
    assert r.status_code == 201 and r.json()["created"] is True and r.json()["chunk_count"] >= 1 and r.json()["name"] == "prices.txt"
    again = env.upload("alice", org)
    assert again.status_code == 200 and again.json()["created"] is False and again.json()["id"] == r.json()["id"]
    listing = env.call("alice", "get", f"/v1/organizations/{org}/documents").json()
    assert [d["name"] for d in listing] == ["prices.txt"] and "file_hash" not in listing[0] and "text" not in listing[0]
    assert env.count("audit_logs", "action = 'document_uploaded'") == 1 and env.count("usage_events", "kind = 'upload'") == 2
    assert env.call("alice", "delete", f"/v1/organizations/{org}/documents/{r.json()['id']}").status_code == 204
    assert env.count("documents") == 0 and env.count("chunks") == 0 and env.count("audit_logs", "action = 'document_deleted'") == 1
    assert env.call("alice", "delete", f"/v1/organizations/{org}/documents/{r.json()['id']}").status_code == 404


def test_a_plain_member_may_upload_but_not_delete(env):
    org = env.make_org("alice", "alice-agency")
    env.add_member(org, "bob", "member")
    doc = env.upload("bob", org).json()["id"]
    r = env.call("bob", "delete", f"/v1/organizations/{org}/documents/{doc}")
    assert r.status_code == 403 and env.count("documents") == 1


def test_bad_uploads_are_refused_and_store_nothing(env):
    org = env.make_org("alice", "alice-agency")
    assert env.upload("alice", org, b"x" * 2001).status_code == 413
    assert env.upload("alice", org, b"MZ program", "doc.pdf").status_code == 422
    assert env.upload("alice", org, b"hello", "run.exe").status_code == 422
    assert env.upload("alice", org, b"", "empty.txt").status_code == 422
    assert env.count("documents") == 0 and env.count("chunks") == 0


def test_an_upload_name_with_a_path_is_stored_as_a_plain_name(env):
    org = env.make_org("alice", "alice-agency")
    r = env.upload("alice", org, name="../../etc/evil notes.txt")
    assert r.status_code == 201 and r.json()["name"] == "evil notes.txt"


# ---- generating a proposal -------------------------------------------------------------------------------------------------------
def test_generation_stores_the_proposal_its_lines_its_sources_and_the_records(ready):
    env, org, client_id = ready
    env.llm.answers.append(draft())
    r = env.generate("alice", org, client_id)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "draft" and body["needs_review"] is False
    assert [(l["service"], l["verified"]) for l in body["proposal"]["line_items"]] == [("SEO Starter", True), ("Technical SEO Audit", True)]
    totals = body["proposal"]["totals"]       # money travels as text (never as a float): compare as exact numbers
    assert (Decimal(totals["one_time"]), Decimal(totals["monthly"]), totals["complete"]) == (15000, 25000, True)
    pid = body["proposal_id"]
    alice = env.users["alice"].id
    assert env.owner.execute("select title, status, current_version_no, created_by, needs_review from proposals where id = %s", (pid,)).fetchone() \
        == ("Proposal for Smile Dental", "draft", 1, alice, False)
    assert env.count("proposal_versions", "proposal_id = %s and origin = 'generated' and llm_model = 'scripted-fake-llm'", pid) == 1
    assert env.owner.execute("select position, description, unit_price, billing_type, source_label, verified from proposal_line_items"
                             " order by position").fetchall() == [(1, "SEO Starter", 25000, "monthly", "C1", True),
                                                                  (2, "Technical SEO Audit", 15000, "one_time", "C1", True)]
    src = env.owner.execute("select label, document_name, length(content_sha256), document_version_id is not null from proposal_sources").fetchall()
    assert src == [("C1", "prices.txt", 64, True)]
    assert env.count("generation_runs", "proposal_id = %s and status = 'ok' and validation_status = 'passed' and user_id = %s", pid, alice) == 1
    assert env.count("usage_events", "kind = 'generate' and status = 'ok' and user_id = %s", alice) == 1
    assert env.count("audit_logs", "action = 'proposal_created' and entity_id = %s", pid) == 1
    assert BRIEF.split("MARKER")[0] in env.llm.calls[0][1]                  # the brief reached the model


def test_the_operations_records_never_contain_the_brief_or_document_text(ready):
    env, org, client_id = ready
    env.llm.answers.append(draft())
    assert env.generate("alice", org, client_id).status_code == 201
    for table in ("generation_runs", "usage_events", "audit_logs", "proposal_sources"):
        dump = json.dumps(env.owner.execute(f"select to_jsonb(t) from {table} t").fetchall(), default=str)
        assert "MARKER-BRIEF-TEXT-4711" not in dump and "SEO Starter: INR" not in dump, table


def test_the_proposal_can_be_listed_and_read_back(ready):
    env, org, client_id = ready
    env.llm.answers.append(draft())
    pid = env.generate("alice", org, client_id).json()["proposal_id"]
    listing = env.call("alice", "get", f"/v1/organizations/{org}/proposals").json()
    assert [(p["id"], p["status"], p["client_name"]) for p in listing] == [(pid, "draft", "Smile Dental")]
    got = env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}").json()
    assert got["current_version_no"] == 1 and got["proposal"]["summary"] == "A dental clinic wants monthly SEO."
    assert got["version"]["origin"] == "generated"


def test_an_unverified_price_is_kept_and_flagged_not_hidden(ready):
    env, org, client_id = ready
    env.llm.answers.append(draft(line_items=[{"service": "Social Media", "quantity": 1, "unit_price": 99999, "billing": "monthly", "source": "C1"}]))
    r = env.generate("alice", org, client_id)
    assert r.status_code == 201 and r.json()["needs_review"] is True
    assert r.json()["proposal"]["line_items"][0]["price_display"] == "To be confirmed"
    assert env.count("proposals", "needs_review") == 1 and env.count("generation_runs", "validation_status = 'flagged'") == 1
    assert env.owner.execute("select unit_price, verified from proposal_line_items").fetchone() == (None, False)


def test_no_documents_means_no_model_call_and_no_proposal(env):
    org = env.make_org("alice", "alice-agency")
    client_id = env.make_client("alice", org)
    r = env.generate("alice", org, client_id)
    assert r.status_code == 409 and "no documents" in r.json()["detail"]
    assert env.llm.calls == [] and env.count("proposals") == 0


def test_a_failing_model_gives_502_records_the_failure_and_saves_no_proposal(ready):
    env, org, client_id = ready
    env.llm.answers += ["this is not json", "still not json"]
    r = env.generate("alice", org, client_id)
    assert r.status_code == 502 and "MARKER" not in r.text
    assert env.count("proposals") == 0 and env.count("client_briefs") == 0
    assert env.owner.execute("select status, error_class, proposal_id from generation_runs").fetchall() == [("invalid_output", "DraftParseError", None)]
    assert env.count("usage_events", "kind = 'generate' and status = 'error'") == 1


def test_a_bad_brief_is_422_before_anything_is_looked_up(ready):
    env, org, client_id = ready
    assert env.generate("alice", org, client_id, brief="   ").status_code == 422
    assert env.llm.calls == []


def test_generation_is_rate_limited_per_user(ready):
    env, org, client_id = ready
    env.settings = Settings(_env_file=None, rate_limit_generate_per_minute=2)
    env.client.app.dependency_overrides[deps.settings_dep] = lambda: env.settings
    env.llm.answers += [draft(), draft()]
    assert [env.generate("alice", org, client_id).status_code for _ in range(2)] == [201, 201]
    r = env.generate("alice", org, client_id)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and len(env.llm.calls) == 2
    env.add_member(org, "bob", "member")
    env.llm.answers.append(draft())
    assert env.generate("bob", org, client_id).status_code == 201          # another person has their own allowance


# ---- status changes ------------------------------------------------------------------------------------------------------------------
def make_proposal(env, org, client_id, **over):
    env.llm.answers.append(draft(**over))
    return env.generate("alice", org, client_id).json()["proposal_id"]


def status(env, who, org, pid, new, comment=None):
    return env.call(who, "post", f"/v1/organizations/{org}/proposals/{pid}/status", json={"status": new, "comment": comment})


def test_the_normal_life_of_a_proposal_and_its_records(ready):
    env, org, client_id = ready
    pid = make_proposal(env, org, client_id)
    for new in ("review", "approved", "sent", "accepted"):
        r = status(env, "alice", org, pid, new, "looks good" if new == "approved" else None)
        assert r.status_code == 200, (new, r.text)
    assert env.owner.execute("select status from proposals where id = %s", (pid,)).fetchone()[0] == "accepted"
    assert env.owner.execute("select decision, comment, approved_by from proposal_approvals").fetchall() == [("approved", "looks good", env.users["alice"].id)]
    assert env.count("audit_logs", "action in ('proposal_approved', 'proposal_sent')") == 2


def test_an_illegal_move_is_409_with_the_rule_and_changes_nothing(ready):
    env, org, client_id = ready
    pid = make_proposal(env, org, client_id)
    r = status(env, "alice", org, pid, "sent")
    assert r.status_code == 409 and "cannot move from draft to sent" in r.json()["detail"]
    assert env.owner.execute("select status from proposals where id = %s", (pid,)).fetchone()[0] == "draft"


def test_a_proposal_with_unconfirmed_prices_cannot_be_approved(ready):
    env, org, client_id = ready
    pid = make_proposal(env, org, client_id, line_items=[{"service": "Social Media", "quantity": 1, "unit_price": 1, "billing": "monthly", "source": "C1"}])
    assert status(env, "alice", org, pid, "review").status_code == 200
    r = status(env, "alice", org, pid, "approved")
    assert r.status_code == 409 and "unconfirmed prices" in r.json()["detail"]
    assert env.count("proposal_approvals") == 0


def test_only_a_manager_may_approve_a_member_may_move_it_to_review(ready):
    env, org, client_id = ready
    env.add_member(org, "bob", "member")
    pid = make_proposal(env, org, client_id)
    assert status(env, "bob", org, pid, "review").status_code == 200
    r = status(env, "bob", org, pid, "approved")
    assert r.status_code == 403 and env.count("proposal_approvals") == 0
    assert status(env, "alice", org, pid, "approved").status_code == 200


def test_sending_needs_a_manager_too_this_one_is_enforced_by_the_api_not_the_database(ready):
    env, org, client_id = ready
    env.add_member(org, "bob", "member")
    pid = make_proposal(env, org, client_id)
    status(env, "alice", org, pid, "review")
    status(env, "alice", org, pid, "approved")
    assert status(env, "bob", org, pid, "sent").status_code == 403
    assert env.owner.execute("select status from proposals where id = %s", (pid,)).fetchone()[0] == "approved"
    assert status(env, "alice", org, pid, "sent").status_code == 200


def test_the_same_person_cannot_approve_the_same_version_twice(ready):
    env, org, client_id = ready
    pid = make_proposal(env, org, client_id)
    status(env, "alice", org, pid, "review")
    assert status(env, "alice", org, pid, "approved").status_code == 200
    assert status(env, "alice", org, pid, "approved").status_code == 409
    assert env.count("proposal_approvals") == 1


# ---- clients ----------------------------------------------------------------------------------------------------------------------------
def test_clients_are_listed_and_a_duplicate_name_is_409(env):
    org = env.make_org("alice", "alice-agency")
    env.make_client("alice", org, "Zed Foods")
    env.make_client("alice", org, "Acme Dental")
    assert [c["name"] for c in env.call("alice", "get", f"/v1/organizations/{org}/clients").json()] == ["Acme Dental", "Zed Foods"]
    r = env.call("alice", "post", f"/v1/organizations/{org}/clients", json={"name": "acme dental"})
    assert r.status_code == 409 and "Acme" not in r.text


# ---- errors never leak internals ----------------------------------------------------------------------------------------------------------
def test_no_error_body_contains_sql_or_table_names(env):
    org = env.make_org("alice", "alice-agency")
    env.add_member(org, "bob", "member")
    bad = [env.call("alice", "post", f"/v1/organizations/{org}/clients", json={"name": "A"}),
           env.call("alice", "post", f"/v1/organizations/{org}/clients", json={"name": "a"}),
           env.call("bob", "delete", f"/v1/organizations/{org}/documents/{uuid4()}"),
           env.call("alice", "get", f"/v1/organizations/{org}/proposals/{uuid4()}"),
           status(env, "alice", org, uuid4(), "review")]
    for r in bad[1:]:
        text = r.text.lower()
        assert not any(w in text for w in ("violates", "constraint", "relation", "select ", "insert ", "psycopg", "traceback")), r.text
