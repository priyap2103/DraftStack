"""Set A: edit a proposal into a new version, list versions, regenerate with feedback, export to Word, delete. Real database,
restricted role, fake login, scripted model. Skipped without TEST_DATABASE_URL."""
import io
from decimal import Decimal

from docx import Document

from tests.test_api_db import draft, env, ready, Env  # noqa: F401  (fixtures)


def make(env, org, client_id, who="alice"):
    env.llm.answers.append(draft())
    r = env.generate(who, org, client_id)
    assert r.status_code == 201, r.text
    return r.json()["proposal_id"]


def edit_body(base=1, **over):
    body = {"base_version_no": base, "summary": "Edited summary.",
            "scope": [{"text": "Keyword research", "sources": ["C1"]}],
            "line_items": [{"service": "SEO Starter", "quantity": 1, "unit_price": 25000, "billing": "monthly", "source": "C1"}],
            "timeline": None, "assumptions": [], "exclusions": [], "open_questions": []}
    body.update(over)
    return body


def put(env, who, org, pid, body):
    return env.call(who, "put", f"/v1/organizations/{org}/proposals/{pid}", json=body)


# ---- edit ------------------------------------------------------------------------------------------------------------------------
def test_an_edit_becomes_the_next_version_and_the_old_one_is_kept(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    r = put(env, "alice", org, pid, edit_body())
    assert r.status_code == 200, r.text
    assert r.json()["version_no"] == 2 and r.json()["needs_review"] is False
    assert env.owner.execute("select origin, version_no from proposal_versions order by version_no").fetchall() == [("generated", 1), ("edited", 2)]
    assert env.owner.execute("select current_version_no from proposals where id = %s", (pid,)).fetchone()[0] == 2
    old = env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/versions/1").json()
    assert len(old["proposal"]["line_items"]) == 2          # version 1 is untouched
    assert env.count("audit_logs", "action = 'proposal_edited' and entity_id = %s", pid) == 1
    assert env.count("proposal_sources", "label = 'C1'") == 2   # carried over to the new version


def test_totals_come_from_our_code_not_from_the_request(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    body = edit_body(totals={"one_time": "1", "monthly": "1", "complete": True})
    assert put(env, "alice", org, pid, body).status_code == 422       # extra fields are refused
    r = put(env, "alice", org, pid, edit_body())
    t = r.json()["proposal"]["totals"]
    assert (Decimal(t["monthly"]), Decimal(t["one_time"])) == (25000, 0)


def test_an_edited_price_that_no_document_shows_is_not_verified(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    line = {"service": "SEO Starter", "quantity": 1, "unit_price": 1, "billing": "monthly", "source": "C1"}
    r = put(env, "alice", org, pid, edit_body(line_items=[line]))
    got = r.json()["proposal"]["line_items"][0]
    assert got["verified"] is False and got["price_status"] == "unconfirmed" and r.json()["needs_review"] is True
    assert got["line_total"] is None                                    # no guessed total


def test_a_person_can_confirm_a_price_by_hand_and_it_is_labelled_manual(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    line = {"service": "Custom work", "quantity": 2, "unit_price": 700, "billing": "one-time", "confirm": True}
    r = put(env, "alice", org, pid, edit_body(line_items=[line]))
    got = r.json()["proposal"]["line_items"][0]
    assert got["price_status"] == "manual" and got["verified"] is False
    assert Decimal(r.json()["proposal"]["totals"]["one_time"]) == 1400


def test_an_edit_cannot_cite_a_source_the_proposal_does_not_have(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    r = put(env, "alice", org, pid, edit_body(scope=[{"text": "Invented claim", "sources": ["C9"]}]))
    assert r.status_code == 200
    item = r.json()["proposal"]["scope"][0]
    assert item["citations"] == [] and r.json()["needs_review"] is True


def test_a_stale_edit_is_409(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    assert put(env, "alice", org, pid, edit_body()).status_code == 200
    r = put(env, "alice", org, pid, edit_body(base=1))
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert env.count("proposal_versions") == 2


def test_an_approved_proposal_cannot_be_edited(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    for new in ("review", "approved"):
        assert env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/status", json={"status": new}).status_code == 200
    r = put(env, "alice", org, pid, edit_body())
    assert r.status_code == 409 and "approved" in r.json()["detail"]


def test_editing_needs_membership_and_the_other_organization_sees_404(env):
    a = env.make_org("alice", "alice-agency")
    env.upload("alice", a)
    cid = env.make_client("alice", a)
    pid = make(env, a, cid)
    env.make_org("bob", "bob-agency")
    assert put(env, "bob", a, pid, edit_body()).status_code == 404
    assert env.call("bob", "get", f"/v1/organizations/{a}/proposals/{pid}/versions").status_code == 404


def test_a_person_outside_the_organization_cannot_edit(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    env.call("carol", "get", "/v1/me")
    assert put(env, "carol", org, pid, edit_body()).status_code == 404
    assert env.count("proposal_versions") == 1


# ---- versions ----------------------------------------------------------------------------------------------------------------------
def test_versions_are_listed_newest_first(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    put(env, "alice", org, pid, edit_body())
    got = env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/versions").json()
    assert [(v["version_no"], v["origin"]) for v in got] == [(2, "edited"), (1, "generated")]
    assert env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/versions/9").status_code == 404


# ---- regenerate --------------------------------------------------------------------------------------------------------------------
def test_regenerate_uses_the_stored_brief_and_the_feedback_and_makes_a_new_version(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    env.llm.answers.append(draft(summary="Second attempt."))
    r = env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/regenerate",
                 json={"base_version_no": 1, "feedback": "Make the summary shorter. FEEDBACK-MARK"})
    assert r.status_code == 201, r.text
    assert r.json()["version_no"] == 2 and r.json()["proposal"]["summary"] == "Second attempt."
    prompt = env.llm.calls[-1][1]
    assert "FEEDBACK-MARK" in prompt and "MARKER-BRIEF-TEXT-4711" in prompt
    assert env.count("generation_runs", "prompt_version = 'proposal-v1+feedback' and status = 'ok'") == 1
    assert env.count("audit_logs", "action = 'proposal_regenerated'") == 1
    assert env.count("audit_logs", "audit_logs::text like '%%FEEDBACK-MARK%%'") == 0


def test_a_failing_model_on_regenerate_adds_no_version(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    env.llm.answers.append("this is not json")
    r = env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/regenerate",
                 json={"base_version_no": 1, "feedback": "again"})
    assert r.status_code >= 400 and env.count("proposal_versions") == 1


def test_regenerate_is_rate_limited_like_generate(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    codes = []
    for _ in range(7):
        env.llm.answers.append(draft())
        codes.append(env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/regenerate",
                              json={"base_version_no": 1, "feedback": "x"}).status_code)
    assert 429 in codes


# ---- export ------------------------------------------------------------------------------------------------------------------------
def words(resp) -> str:
    doc = Document(io.BytesIO(resp.content))
    cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
    return "\n".join([p.text for p in doc.paragraphs] + cells)


def test_export_makes_a_word_file_marked_draft_with_sources(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    r = env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/export")
    assert r.status_code == 200 and "wordprocessingml" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"] and ".docx" in r.headers["content-disposition"]
    text = words(r)
    assert "DRAFT" in text and "SEO Starter" in text and "prices.txt" in text and "[C1]" in text
    assert env.count("audit_logs", "action = 'proposal_exported'") == 1


def test_export_never_prints_an_unconfirmed_price_as_a_number(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    line = {"service": "Mystery", "quantity": 1, "unit_price": 777, "billing": "one-time", "source": "C1"}
    put(env, "alice", org, pid, edit_body(line_items=[line]))
    text = words(env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/export"))
    assert "To be confirmed" in text and "777" not in text and "partial" in text
    assert "One-time total: INR 0 (partial" in text            # a total missing a price never reads like a real total
    assert "Monthly total: INR 0" in text and "Monthly total: INR 0 (partial" not in text   # nothing monthly was left open


def test_export_can_pick_an_older_version_and_refuses_a_bad_format(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    put(env, "alice", org, pid, edit_body())
    old = words(env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/export?version=1"))
    assert "Technical SEO Audit" in old
    assert env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/export?format=pdf").status_code == 422
    assert env.call("alice", "get", f"/v1/organizations/{org}/proposals/{pid}/export?version=9").status_code == 404


# ---- deletes -----------------------------------------------------------------------------------------------------------------------
def test_a_draft_can_be_deleted_by_its_creator_and_leaves_an_audit_row(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    assert env.call("alice", "delete", f"/v1/organizations/{org}/proposals/{pid}").status_code == 204
    assert env.count("proposals") == 0 and env.count("proposal_versions") == 0
    assert env.count("audit_logs", "action = 'proposal_deleted'") == 1


def test_a_proposal_past_draft_cannot_be_deleted(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/status", json={"status": "review"})
    r = env.call("alice", "delete", f"/v1/organizations/{org}/proposals/{pid}")
    assert r.status_code == 409 and env.count("proposals") == 1


def test_a_member_cannot_delete_someone_elses_draft(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    env.add_member(org, "bob", "member")
    r = env.call("bob", "delete", f"/v1/organizations/{org}/proposals/{pid}")
    assert r.status_code == 403 and env.count("proposals") == 1


def test_only_an_admin_deletes_a_client_and_drafts_go_with_it(ready):
    env, org, cid = ready
    make(env, org, cid)
    env.add_member(org, "bob", "member")
    assert env.call("bob", "delete", f"/v1/organizations/{org}/clients/{cid}").status_code == 403
    assert env.call("alice", "delete", f"/v1/organizations/{org}/clients/{cid}").status_code == 204
    assert env.count("clients") == 0 and env.count("proposals") == 0
    assert env.count("audit_logs", "action = 'client_deleted'") == 1


def test_a_client_with_an_approved_proposal_cannot_be_deleted(ready):
    env, org, cid = ready
    pid = make(env, org, cid)
    for new in ("review", "approved"):
        env.call("alice", "post", f"/v1/organizations/{org}/proposals/{pid}/status", json={"status": new})
    r = env.call("alice", "delete", f"/v1/organizations/{org}/clients/{cid}")
    assert r.status_code in (409, 422) and env.count("clients") == 1
