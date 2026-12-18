"""DB-3: clients, briefs, services, prices, proposals and their immutable history, on a REAL PostgreSQL
(skipped without TEST_DATABASE_URL). Every test tries to break a rule and checks that the DATABASE refuses."""
import hashlib
import json
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from psycopg import errors

from app.database import repository
from app.database.migrate import apply_migrations
from app.services.knowledge_base import add_document
from tests.fakes import HashEmbedder

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
ORG_A, ORG_B = uuid.UUID(int=0xA1), uuid.UUID(int=0xB1)
BODY = json.dumps({"summary": "fictional"})


@pytest.fixture
def db(dbconn):
    for o in (ORG_A, ORG_B):
        repository.ensure_dev_workspace(dbconn, o)
    return dbconn


def h(t):
    return hashlib.sha256(t.encode()).hexdigest()


def client(c, org=ORG_A, name="Sunrise Dental (fictional)"):
    return c.execute("insert into clients (organization_id, name) values (%s,%s) returning id", (org, name)).fetchone()[0]


def brief(c, cl, org=ORG_A, text="We need a new website."):
    return c.execute("insert into client_briefs (organization_id, client_id, brief_text) values (%s,%s,%s) returning id", (org, cl, text)).fetchone()[0]


def service(c, org=ORG_A, name="Technical SEO Audit"):
    return c.execute("insert into services (organization_id, name, category) values (%s,%s,'seo') returning id", (org, name)).fetchone()[0]


def proposal(c, cl, org=ORG_A, title="SEO proposal", **cols):
    names = "".join(f", {k}" for k in cols)
    return c.execute(f"insert into proposals (organization_id, client_id, title{names}) values (%s,%s,%s{', %s' * len(cols)}) returning id",
                     (org, cl, title, *cols.values())).fetchone()[0]


def pversion(c, p, no=1, org=ORG_A, origin="edited", **cols):
    cols = {"proposal_json": BODY, "origin": origin, **cols}
    names = ", ".join(cols)
    return c.execute(f"insert into proposal_versions (proposal_id, organization_id, version_no, {names}) values (%s,%s,%s,{', '.join(['%s'] * len(cols))}) returning id",
                     (p, org, no, *cols.values())).fetchone()[0]


def line(c, v, pos=1, org=ORG_A, **over):
    cols = dict(description="Technical SEO Audit", billing_type="one_time", unit_price=15000, source_label="C1", verified=True)
    cols.update(over)
    names = ", ".join(cols)
    return c.execute(f"insert into proposal_line_items (proposal_version_id, organization_id, position, {names}) values (%s,%s,%s,{', '.join(['%s'] * len(cols))}) returning id",
                     (v, org, pos, *cols.values())).fetchone()[0]


def status(c, p, new):
    c.execute("update proposals set status = %s where id = %s", (new, p))


@pytest.fixture
def draft(db):
    cl = client(db)
    p = proposal(db, cl)
    return db, cl, p


def test_all_new_tables_have_row_level_security_on(db):
    names = ("clients", "client_briefs", "services", "pricing_items", "proposals", "proposal_versions",
             "proposal_line_items", "proposal_sources", "proposal_approvals")
    rows = db.execute("select relname, relrowsecurity from pg_class where relnamespace = current_schema()::regnamespace and relname = any(%s) order by relname",
                      (list(names),)).fetchall()
    assert rows == [(n, True) for n in sorted(names)]


def test_006_on_a_populated_database_changes_nothing_that_exists(emptyconn):
    c = emptyconn
    apply_migrations(c, up_to="005")
    org = uuid.UUID(int=999)
    repository.ensure_dev_workspace(c, org)
    add_document(c, org, SAMPLES / "service_catalogue.docx", HashEmbedder())
    before = [c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("documents", "document_versions", "chunks", "organizations")]
    assert apply_migrations(c, up_to="006") == ["006_clients_pricing_proposals.sql"]
    assert [c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("documents", "document_versions", "chunks", "organizations")] == before
    assert apply_migrations(c, up_to="006") == []


# ---- clients and briefs -----------------------------------------------------------------------------
def test_client_rules(db):
    client(db, name="Acme (fictional)")
    with pytest.raises(errors.UniqueViolation):
        client(db, name="ACME (fictional)")                       # same name, different letter case
    client(db, ORG_B, "Acme (fictional)")                         # another organization may use it
    for bad in ({"name": ""}, {"name": "x" * 201}):
        with pytest.raises(errors.CheckViolation):
            db.execute("insert into clients (organization_id, name) values (%s,%s)", (ORG_A, bad["name"]))
    with pytest.raises(errors.CheckViolation):
        db.execute("insert into clients (organization_id, name, website) values (%s,'W','javascript:alert(1)')", (ORG_A,))
    with pytest.raises(errors.ForeignKeyViolation):
        client(db, uuid.uuid4())


def test_a_brief_belongs_to_a_client_of_the_same_organization_and_is_length_limited(db):
    ca, cb = client(db), client(db, ORG_B, "Other")
    brief(db, ca)
    with pytest.raises(errors.ForeignKeyViolation):
        brief(db, cb, ORG_A)                                       # B's client, A's organization
    for bad in ("", "x" * 4001):
        with pytest.raises(errors.CheckViolation):
            brief(db, ca, text=bad)
    brief(db, ca, text="x" * 4000)


def test_deleting_a_client_removes_its_briefs_and_draft_proposals_but_not_real_ones(db):
    cl = client(db)
    brief(db, cl)
    proposal(db, cl)                                          # a draft
    db.execute("delete from clients where id = %s", (cl,))
    assert [db.execute(f"select count(*) from {t}").fetchone()[0] for t in ("client_briefs", "proposals")] == [0, 0]
    cl2 = client(db, name="Has a real proposal")
    p = proposal(db, cl2)
    pversion(db, p, 1)
    status(db, p, "review")
    with pytest.raises(errors.CheckViolation, match="Only a draft"):
        db.execute("delete from clients where id = %s", (cl2,))
    assert db.execute("select count(*) from clients where id = %s", (cl2,)).fetchone()[0] == 1


# ---- services and prices ----------------------------------------------------------------------------
def price(c, svc, org=ORG_A, billing="one_time", lo=15000, hi=15000, start=None, end=None, **cols):
    base = dict(billing_type=billing, amount_min=lo, amount_max=hi, effective_from=start or date(2026, 1, 1), effective_to=end, **cols)
    names = ", ".join(base)
    return c.execute(f"insert into pricing_items (organization_id, service_id, {names}) values (%s,%s,{', '.join(['%s'] * len(base))}) returning id",
                     (org, svc, *base.values())).fetchone()[0]


def test_service_rules(db):
    service(db)
    with pytest.raises(errors.UniqueViolation):
        service(db, name="technical seo audit")
    with pytest.raises(errors.CheckViolation):
        db.execute("insert into services (organization_id, name, category) values (%s,'x','astrology')", (ORG_A,))


def test_price_value_rules(db):
    s = service(db)
    price(db, s)
    for kw in (dict(lo=20, hi=10), dict(lo=-1, hi=5), dict(lo=None, hi=5), dict(lo=5, hi=None),
               dict(billing="custom", lo=5, hi=5),            # a custom price carries no amount
               dict(billing="weekly"), dict(start=date(2026, 5, 1), end=date(2026, 5, 1)),
               dict(verification_status="verified")):         # verified needs verified_at
        with pytest.raises(errors.CheckViolation):
            price(db, s, billing=kw.pop("billing", "monthly"), **kw)
    price(db, s, billing="custom", lo=None, hi=None)           # a quote-on-request price is fine
    price(db, s, billing="monthly", lo=40000, hi=60000)        # a range is fine


def test_a_price_cannot_belong_to_another_organizations_service(db):
    s = service(db)
    with pytest.raises(errors.ForeignKeyViolation):
        price(db, s, ORG_B)


def test_price_periods_of_one_service_and_billing_type_cannot_overlap(db):
    s = service(db)
    price(db, s, start=date(2026, 1, 1), end=date(2026, 7, 1))
    with pytest.raises(errors.ExclusionViolation, match="overlapping"):
        price(db, s, start=date(2026, 6, 30), end=None)
    price(db, s, start=date(2026, 7, 1), end=None)             # starts exactly when the first one ends: allowed
    price(db, s, billing="monthly", start=date(2026, 6, 30))   # another billing type: allowed
    s2 = service(db, name="Other service")
    price(db, s2, start=date(2026, 6, 30))                     # another service: allowed
    with pytest.raises(errors.ExclusionViolation):
        price(db, s2, start=date(2027, 1, 1))                  # open-ended earlier price covers it


def test_changing_a_price_into_an_overlap_is_refused_too(db):
    s = service(db)
    price(db, s, start=date(2026, 1, 1), end=date(2026, 3, 1))
    b = price(db, s, start=date(2026, 3, 1), end=date(2026, 6, 1))
    with pytest.raises(errors.ExclusionViolation):
        db.execute("update pricing_items set effective_from = %s where id = %s", (date(2026, 2, 1), b))


def test_deleting_the_source_document_keeps_the_price_and_clears_only_the_link(db):
    r = add_document(db, ORG_A, SAMPLES / "pricing_and_terms.pdf", HashEmbedder())
    ver = db.execute("select current_version_id from documents where id = %s", (r.document_id,)).fetchone()[0]
    s = service(db)
    p = price(db, s, source_document_version_id=ver)
    repository.delete_document(db, ORG_A, r.document_id)
    assert db.execute("select source_document_version_id, organization_id from pricing_items where id = %s", (p,)).fetchone() == (None, ORG_A)


# ---- proposals: statuses ----------------------------------------------------------------------------
def test_a_proposal_cannot_use_another_organizations_client(db):
    cb = client(db, ORG_B, "B client")
    with pytest.raises(errors.ForeignKeyViolation):
        proposal(db, cb, ORG_A)


def test_the_brief_of_a_proposal_must_belong_to_the_same_client(db):
    c1, c2 = client(db), client(db, name="Second client")
    b2 = brief(db, c2)
    with pytest.raises(errors.ForeignKeyViolation):
        proposal(db, c1, client_brief_id=b2)
    ok = proposal(db, c2, client_brief_id=b2)
    db.execute("delete from client_briefs where id = %s", (b2,))          # deleting the brief keeps the proposal
    assert db.execute("select client_brief_id, organization_id from proposals where id = %s", (ok,)).fetchone() == (None, ORG_A)


def test_the_happy_path_of_statuses(draft):
    c, cl, p = draft
    pversion(c, p, 1)
    for nxt in ("review", "approved", "sent", "accepted", "archived"):
        status(c, p, nxt)
    assert c.execute("select status from proposals").fetchone() == ("archived",)


@pytest.mark.parametrize("path,bad", [([], "approved"), ([], "sent"), ([], "accepted"), (["review"], "sent"), (["review", "approved", "sent"], "draft"),
                                      (["review", "approved", "sent", "accepted"], "sent"), (["archived"], "draft"), (["archived"], "review")])
def test_illegal_status_jumps_are_refused(draft, path, bad):
    c, cl, p = draft
    pversion(c, p, 1)
    for s in path:
        status(c, p, s)
    with pytest.raises(errors.CheckViolation, match="cannot move"):
        status(c, p, bad)


def test_review_can_send_back_and_a_rejected_proposal_can_be_reworked(draft):
    c, cl, p = draft
    pversion(c, p, 1)
    for s in ("review", "draft", "review", "rejected", "draft", "review"):
        status(c, p, s)


def test_a_proposal_needs_a_version_before_review(draft):
    c, cl, p = draft
    with pytest.raises(errors.CheckViolation, match="at least one version"):
        status(c, p, "review")


def test_a_proposal_with_unconfirmed_prices_cannot_be_approved_or_sent(draft):
    c, cl, p = draft
    pversion(c, p, 1)
    c.execute("update proposals set needs_review = true where id = %s", (p,))
    status(c, p, "review")
    with pytest.raises(errors.CheckViolation, match="unconfirmed prices"):
        status(c, p, "approved")
    c.execute("update proposals set needs_review = false where id = %s", (p,))     # a person has checked the prices
    status(c, p, "approved")


def test_bad_proposal_values_are_rejected(draft):
    c, cl, p = draft
    for col, val in (("status", "frozen"), ("title", ""), ("current_version_no", -1)):
        with pytest.raises(errors.CheckViolation):
            c.execute(f"update proposals set {col} = %s where id = %s", (val, p))


def test_updated_at_moves_when_a_proposal_changes(draft):
    c, cl, p = draft
    first = c.execute("select updated_at from proposals").fetchone()[0]
    c.execute("select pg_sleep(0.01)")
    c.execute("update proposals set title = 'New title' where id = %s", (p,))
    assert c.execute("select updated_at from proposals").fetchone()[0] > first


# ---- proposals: deleting ----------------------------------------------------------------------------
def test_only_a_draft_proposal_can_be_deleted_directly(draft):
    c, cl, p = draft
    pversion(c, p, 1)
    status(c, p, "review")
    with pytest.raises(errors.CheckViolation, match="Only a draft"):
        c.execute("delete from proposals where id = %s", (p,))
    status(c, p, "draft")
    c.execute("delete from proposals where id = %s", (p,))                     # a draft may go, with its versions
    assert c.execute("select count(*) from proposal_versions").fetchone()[0] == 0


def test_deleting_an_organization_removes_every_proposal_even_approved_ones(db):
    cl = client(db)
    p = proposal(db, cl)
    v = pversion(db, p, 1)
    line(db, v)
    for s in ("review", "approved"):
        status(db, p, s)
    db.execute("delete from organizations where id = %s", (ORG_A,))
    for t in ("clients", "proposals", "proposal_versions", "proposal_line_items"):
        assert db.execute(f"select count(*) from {t}").fetchone()[0] == 0


# ---- versions and history ---------------------------------------------------------------------------
def test_versions_must_be_consecutive_and_move_the_proposal_counter(draft):
    c, cl, p = draft
    assert c.execute("select current_version_no from proposals").fetchone() == (0,)
    with pytest.raises(errors.CheckViolation, match="must be number 1"):
        pversion(c, p, 2)
    pversion(c, p, 1)
    pversion(c, p, 2)
    assert c.execute("select current_version_no from proposals").fetchone() == (2,)
    with pytest.raises(errors.CheckViolation):
        pversion(c, p, 2)
    with pytest.raises(errors.CheckViolation):
        pversion(c, p, 4)


@pytest.mark.parametrize("state", ["approved", "sent", "accepted", "archived"])
def test_a_finished_proposal_cannot_get_a_new_version(draft, state):
    c, cl, p = draft
    pversion(c, p, 1)
    for s in {"approved": ["review", "approved"], "sent": ["review", "approved", "sent"],
              "accepted": ["review", "approved", "sent", "accepted"], "archived": ["archived"]}[state]:
        status(c, p, s)
    with pytest.raises(errors.CheckViolation, match="cannot get a new version"):
        pversion(c, p, 2)


def test_a_version_cannot_be_added_under_another_organization(draft):
    c, cl, p = draft
    with pytest.raises(errors.ForeignKeyViolation):
        pversion(c, p, 1, org=ORG_B)


def test_a_failed_version_insert_does_not_move_the_counter(draft):
    c, cl, p = draft
    with pytest.raises(errors.CheckViolation):
        pversion(c, p, 1, proposal_json="[1, 2]")                              # must be a JSON object
    assert c.execute("select current_version_no from proposals").fetchone() == (0,)


def test_generated_versions_must_name_the_model_that_wrote_them(draft):
    c, cl, p = draft
    with pytest.raises(errors.CheckViolation):
        pversion(c, p, 1, origin="generated")
    pversion(c, p, 1, origin="generated", llm_provider="gemini", llm_model="gemini-3.5-flash-lite", prompt_version="v1", knowledge_base_version=3)


def test_history_rows_can_never_be_changed(draft):
    c, cl, p = draft
    v = pversion(c, p, 1)
    li = line(c, v)
    src = c.execute("insert into proposal_sources (proposal_version_id, organization_id, label, document_name, chunk_id, content_sha256)"
                    " values (%s,%s,'C1','pricing.pdf','abc-0000',%s) returning id", (v, ORG_A, h("x"))).fetchone()[0]
    ap = c.execute("insert into proposal_approvals (proposal_version_id, organization_id, decision) values (%s,%s,'approved') returning id", (v, ORG_A)).fetchone()[0]
    for table, row in (("proposal_versions", v), ("proposal_line_items", li), ("proposal_sources", src), ("proposal_approvals", ap)):
        col = {"proposal_versions": "origin = 'approved'", "proposal_line_items": "quantity = 2", "proposal_sources": "label = 'C2'",
               "proposal_approvals": "comment = 'changed my mind'"}[table]
        with pytest.raises(errors.CheckViolation, match="cannot be changed"):
            c.execute(f"update {table} set {col} where id = %s", (row,))
        with pytest.raises(errors.CheckViolation, match="cannot be deleted"):
            c.execute(f"delete from {table} where id = %s", (row,))


def test_history_can_be_deleted_only_by_code_running_as_another_identity(draft):
    """A privacy-deletion function (DB-4) is SECURITY DEFINER, so inside it current_user differs from session_user. SET ROLE makes the
    same difference here: the trigger lets that identity delete history, and refuses the plain login (proved in the test above)."""
    c, cl, p = draft
    v = pversion(c, p, 1)
    line(c, v)
    role = "draftstack_t_" + uuid.uuid4().hex[:8]
    schema = c.execute("select current_schema()").fetchone()[0]
    try:
        c.execute(f"create role {role} nologin bypassrls")   # bypassrls only so that row-level security does not hide the rows here
    except errors.InsufficientPrivilege:
        pytest.skip("this test needs a database user that may create roles")
    try:
        c.execute(f"grant usage on schema {schema} to {role}")
        c.execute(f"grant select, delete on proposal_versions, proposal_line_items, proposals to {role}")
        c.execute(f"set role {role}")
        c.execute("delete from proposal_versions where id = %s", (v,))
        c.execute("reset role")
    finally:
        c.execute("reset role")
        c.execute(f"drop owned by {role}")
        c.execute(f"drop role {role}")
    assert [c.execute(f"select count(*) from {t}").fetchone()[0] for t in ("proposal_versions", "proposal_line_items")] == [0, 0]


def test_a_line_marked_verified_needs_a_price_and_a_source_and_other_line_rules(draft):
    c, cl, p = draft
    v = pversion(c, p, 1)
    line(c, v, 1)
    line(c, v, 2, unit_price=None, source_label=None, verified=False, description="SEO retainer: To be confirmed")
    for pos, over in ((3, dict(unit_price=None)), (4, dict(source_label=None)), (5, dict(quantity=0)), (6, dict(unit_price=-1)),
                      (7, dict(tax_rate=101)), (8, dict(billing_type="weekly")), (9, dict(source_label="X1")), (10, dict(description=""))):
        with pytest.raises(errors.CheckViolation):
            line(c, v, pos, **over)
    with pytest.raises(errors.UniqueViolation):
        line(c, v, 1)                                                           # position already used
    with pytest.raises(errors.CheckViolation):
        line(c, v, 0)


def test_a_line_cannot_hang_under_another_organizations_version(draft):
    c, cl, p = draft
    v = pversion(c, p, 1)
    with pytest.raises(errors.ForeignKeyViolation):
        line(c, v, 1, org=ORG_B)


def test_sources_keep_their_name_page_and_hash_when_the_document_is_deleted(draft):
    c, cl, p = draft
    r = add_document(c, ORG_A, SAMPLES / "pricing_and_terms.pdf", HashEmbedder())
    dv = c.execute("select current_version_id from documents where id = %s", (r.document_id,)).fetchone()[0]
    v = pversion(c, p, 1)
    c.execute("insert into proposal_sources (proposal_version_id, organization_id, label, document_id, document_version_id, document_name, page_number, chunk_id, content_sha256)"
              " values (%s,%s,'C1',%s,%s,'pricing_and_terms.pdf',1,'abc-0000',%s)", (v, ORG_A, r.document_id, dv, h("chunk")))
    repository.delete_document(c, ORG_A, r.document_id)
    row = c.execute("select document_id, document_version_id, document_name, page_number, content_sha256, organization_id from proposal_sources").fetchone()
    assert row == (None, None, "pricing_and_terms.pdf", 1, h("chunk"), ORG_A)


def test_source_rules(draft):
    c, cl, p = draft
    v = pversion(c, p, 1)
    ins = ("insert into proposal_sources (proposal_version_id, organization_id, label, document_name, page_number, chunk_id, content_sha256)"
           " values (%s,%s,%s,'d.pdf',%s,'c-0',%s)")
    c.execute(ins, (v, ORG_A, "C1", 1, h("a")))
    with pytest.raises(errors.UniqueViolation):
        c.execute(ins, (v, ORG_A, "C1", 1, h("b")))
    for label, page, digest in (("C2", 0, h("a")), ("Source 2", 1, h("a")), ("C3", 1, "short")):
        with pytest.raises(errors.CheckViolation):
            c.execute(ins, (v, ORG_A, label, page, digest))


def test_one_decision_per_person_per_version_and_the_person_may_be_forgotten(draft):
    c, cl, p = draft
    v = pversion(c, p, 1)
    u1, u2 = uuid.UUID(int=1), uuid.UUID(int=2)
    for u in (u1, u2):
        c.execute("insert into profiles (id, email, display_name) values (%s,%s,'n')", (u, f"{u.int}@example.test"))
    ins = "insert into proposal_approvals (proposal_version_id, organization_id, approved_by, decision, comment) values (%s,%s,%s,%s,%s)"
    c.execute(ins, (v, ORG_A, u1, "approved", "looks right"))
    c.execute(ins, (v, ORG_A, u2, "rejected", None))
    with pytest.raises(errors.UniqueViolation):
        c.execute(ins, (v, ORG_A, u1, "rejected", None))
    with pytest.raises(errors.CheckViolation):
        c.execute(ins, (v, ORG_A, None, "maybe", None))
    with pytest.raises(errors.CheckViolation):
        c.execute(ins, (v, ORG_A, None, "approved", "x" * 1001))
    c.execute("delete from profiles where id = %s", (u1,))      # deleting the person keeps the decision, without their id
    assert c.execute("select count(*), count(approved_by) from proposal_approvals").fetchone() == (2, 1)
