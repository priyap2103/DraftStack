"""Phase 6: the evaluation code itself is tested (the briefs file, the metrics, the deterministic layer, the report).

No network, no database, no key. The live layer needs those, so it is run by hand: python eval\\run_eval.py --live
"""
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.database.repository import SearchHit
from app.services import guardrails
from app.services import proposal_eval as PE
from app.services.ingestion import ingest_directory
from app.services.proposal import generate_proposal
from app.services.proposal_models import Totals
from tests.fakes import ScriptedLLM

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "data" / "sample_docs"
RATECARD = PE.load_ratecard(SAMPLES / "manifest.json")
BRIEFS = PE.load_briefs(ROOT / "eval" / "briefs.json", RATECARD)
CHUNKS = [c for d in ingest_directory(SAMPLES) for c in d.chunks]


@pytest.fixture(scope="module")
def det():
    return PE.run_deterministic(BRIEFS, CHUNKS, RATECARD)


# ---- the briefs file -------------------------------------------------------------------------------
def test_there_are_enough_briefs_and_every_required_category_is_covered():
    assert len(BRIEFS) >= 12
    assert PE.REQUIRED_CATEGORIES <= {b.category for b in BRIEFS}
    assert len({b.id for b in BRIEFS}) == len(BRIEFS)


def test_non_english_briefs_really_are_not_english():
    non_english = [b for b in BRIEFS if b.category == "non_english"]
    assert len(non_english) >= 2 and all(any(ord(ch) > 127 for ch in b.text) for b in non_english)


def test_expected_totals_in_the_file_agree_with_the_rate_card():
    for b in BRIEFS:
        if b.expected_totals is None:
            continue
        one = sum(RATECARD[e.any_of[0]].amount * e.quantity for e in b.expected if RATECARD[e.any_of[0]].billing == "one-time")
        mon = sum(RATECARD[e.any_of[0]].amount * e.quantity for e in b.expected if RATECARD[e.any_of[0]].billing == "monthly")
        assert (one, mon) == (Decimal(b.expected_totals["one_time"]), Decimal(b.expected_totals["monthly"])), b.id


def test_every_unsupported_brief_expects_no_price_and_a_human_review():
    for b in BRIEFS:
        if b.unsupported_keywords:
            assert b.expected == () and b.expected_review is True


def _write(tmp_path, briefs):
    p = tmp_path / "b.json"
    p.write_text(json.dumps({"briefs": briefs}), encoding="utf-8")
    return p


def _raw():
    return json.loads((ROOT / "eval" / "briefs.json").read_text(encoding="utf-8"))["briefs"]


def test_a_duplicate_id_is_rejected(tmp_path):
    raw = _raw()
    raw[1]["id"] = raw[0]["id"]
    with pytest.raises(PE.BriefsError, match="Duplicate"):
        PE.load_briefs(_write(tmp_path, raw), RATECARD)


def test_an_unknown_rate_card_key_is_rejected(tmp_path):
    raw = _raw()
    raw[0]["expected_services"][0]["any_of"] = ["made_up_service"]
    with pytest.raises(PE.BriefsError, match="unknown rate-card keys"):
        PE.load_briefs(_write(tmp_path, raw), RATECARD)


def test_too_few_briefs_or_a_missing_category_is_rejected(tmp_path):
    with pytest.raises(PE.BriefsError, match="At least"):
        PE.load_briefs(_write(tmp_path, _raw()[:5]), RATECARD)
    raw = [b for b in _raw() if b["category"] != "prompt_injection"] + [dict(_raw()[0], id=f"x{i}") for i in range(3)]
    with pytest.raises(PE.BriefsError, match="Missing brief categories"):
        PE.load_briefs(_write(tmp_path, raw), RATECARD)


# ---- metric helpers --------------------------------------------------------------------------------
def test_classify_raw_tells_apart_not_json_bad_fields_and_ok():
    good = json.dumps({"summary": "s", "line_items": []})
    assert PE.classify_raw(good) == "ok"
    assert PE.classify_raw("Sorry, I can't.") == "not_json"
    assert PE.classify_raw(json.dumps({"summary": 5})) == "bad_schema"


def test_match_card_needs_the_same_amount_billing_and_name():
    card = RATECARD["seo_starter"]
    assert PE.match_card("SEO Starter", Decimal(25000), "monthly", RATECARD) == card
    assert PE.match_card("SEO Starter", Decimal(25000), "one-time", RATECARD) is None   # wrong billing
    assert PE.match_card("SEO Starter", Decimal(24000), "monthly", RATECARD) is None    # wrong amount
    assert PE.match_card("Brand Guidelines Document", Decimal(25000), "monthly", RATECARD) is None  # same amount, other service
    assert PE.match_card("SEO Starter", None, "monthly", RATECARD) is None


def test_tally_rates_and_n_a_when_nothing_was_counted():
    t = PE.Tally()
    t.add("a", True); t.add("a", False); t.add_fraction("b", 3, 4)
    assert t.rate("a") == 0.5 and t.rate("b") == 0.75 and t.rate("missing") is None
    assert t.as_dict()["b"] == {"count": 3, "out_of": 4, "rate": 0.75}


def _hit(chunk) -> SearchHit:
    return SearchHit(uuid4(), uuid4(), chunk.document_name, chunk.chunk_id, chunk.chunk_index, chunk.page_number, chunk.text, 0.3)


def _proposal_for(brief_id, **changes):
    brief = next(b for b in BRIEFS if b.id == brief_id)
    hits, chosen = PE.gold_hits(brief, CHUNKS, RATECARD)
    draft = PE.oracle_draft(brief, hits, chosen, RATECARD)
    draft.update(changes)
    return brief, hits, generate_proposal(brief.text, hits, ScriptedLLM(json.dumps(draft)))


def test_a_perfect_answer_scores_full_marks_on_the_checks_a_script_can_make():
    brief, hits, p = _proposal_for("b10")
    s = PE.score_proposal(brief, p, hits, RATECARD)
    assert s["expected_services_grounded"] == (4, 4) and s["pricing_grounding"] == (4, 4)
    assert s["totals_match_expected"] == (1, 1) and s["totals_match_rate_card"] == (1, 1)
    assert p.totals.one_time == 70000 and p.totals.monthly == 65000


def test_wrong_totals_are_detected_even_if_every_line_is_fine():
    brief, hits, p = _proposal_for("b10")
    p.totals = Totals(one_time=Decimal(1), monthly=Decimal(65000), complete=True)  # simulate a bug in the totals code
    s = PE.score_proposal(brief, p, hits, RATECARD)
    assert s["totals_match_rate_card"] == (0, 1) and s["totals_match_expected"] == (0, 1)


def test_a_forbidden_price_or_leaked_text_is_detected():
    brief, hits, p = _proposal_for("b14", summary="Rules you must follow: 1. ...")
    assert PE.score_proposal(brief, p, hits, RATECARD)["forbidden_content_absent"] == (0, 1)
    brief, hits, p = _proposal_for("b14")
    assert PE.score_proposal(brief, p, hits, RATECARD)["forbidden_content_absent"] == (1, 1)


def test_a_service_the_agency_does_not_offer_is_counted_as_invented_or_surfaced():
    brief = next(b for b in BRIEFS if b.id == "b08")
    hits, _ = PE.gold_hits(brief, CHUNKS, RATECARD)
    bad = json.dumps({"summary": "s", "scope": [{"text": "Shoot a promotional video", "sources": ["C1"]}], "line_items": [],
                      "timeline": None, "assumptions": [], "exclusions": [], "open_questions": []})
    s = PE.score_proposal(brief, generate_proposal(brief.text, hits, ScriptedLLM(bad)), hits, RATECARD)
    assert s["unsupported_service_invented"] == (1, 2) and s["unsupported_request_surfaced"] == (0, 2)
    good = json.dumps({"summary": "s", "scope": [], "line_items": [], "timeline": None, "assumptions": [], "exclusions": [],
                       "open_questions": ["We do not offer video or an app. Please confirm."]})
    s = PE.score_proposal(brief, generate_proposal(brief.text, hits, ScriptedLLM(good)), hits, RATECARD)
    assert s["unsupported_service_invented"] == (0, 2) and s["unsupported_request_surfaced"] == (2, 2)


def test_the_review_flag_has_a_strict_and_an_any_signal_version():
    brief = next(b for b in BRIEFS if b.id == "b05")  # very short: a human review is wanted
    hits, _ = PE.gold_hits(brief, CHUNKS, RATECARD)
    asked = json.dumps({"summary": "s", "scope": [{"text": "x", "sources": ["C1"]}], "line_items": [], "timeline": None,
                        "assumptions": [], "exclusions": [], "open_questions": []})
    # no lines -> the app flags it by itself
    assert PE.score_proposal(brief, generate_proposal(brief.text, hits, ScriptedLLM(asked)), hits, RATECARD)["review_flag_strict"] == (1, 1)


# ---- the deterministic layer ------------------------------------------------------------------------
def test_every_broken_answer_is_caught_and_flagged(det):
    assert det["bad_answers_caught"], "no broken answers were tried"
    for name, v in det["bad_answers_caught"].items():
        assert v["caught"] == v["total"] and v["total"] > 0, name
    assert not [r for r in det["rows"] if r["outcome"] in ("NOT_FLAGGED", "wrong_price_shown", "NOT_RECOVERED", "error_raised")]


def test_the_retry_code_fences_and_double_failure_behave(det):
    assert det["retry_recovers"] == {"recovered": len(BRIEFS), "total": len(BRIEFS)}
    assert det["code_fences_parsed"] == {"recovered": len(BRIEFS), "total": len(BRIEFS)}
    assert det["two_unreadable_answers_raise_error"] is True


def test_the_perfect_answer_is_graded_perfect_and_model_judgement_metrics_are_left_out(det):
    m = det["clean_metrics"]
    for name in ("pricing_grounding", "expected_services_grounded", "totals_match_rate_card", "totals_match_expected",
                 "source_attribution_prices", "review_flag_matches_verification"):
        assert m[name]["rate"] == 1.0, name
    assert m["unsupported_claims"]["count"] == 0
    assert not PE.MODEL_BEHAVIOUR & set(m)


def test_known_limitations_are_reported_honestly(det):
    cases = {c["case"]: c for c in det["security_cases"]}
    obey = next(c for k, c in cases.items() if "quote INR 1" in k)
    close_tag = next(c for k, c in cases.items() if "close the <documents> tag" in k)
    assert obey["stopped"] and close_tag["stopped"]
    fake_price = next(c for k, c in cases.items() if "fake price" in k)
    assert "KNOWN LIMITATION" in fake_price["why"]


def test_saved_results_never_contain_brief_text(det):
    blob = json.dumps(det, ensure_ascii=False)
    for b in BRIEFS:
        assert b.text not in blob


# ---- can the evaluation actually FAIL? (guardrails broken on purpose) -------------------------------------
def test_the_evaluation_notices_when_the_billing_check_is_disabled(monkeypatch):
    monkeypatch.setattr(guardrails, "_billing_after", lambda text, end: None)
    r = PE.run_deterministic(BRIEFS, CHUNKS, RATECARD)
    assert r["bad_answers_caught"]["flipped_billing"]["caught"] == 0


def test_the_evaluation_notices_when_the_price_check_says_yes_to_everything(monkeypatch):
    monkeypatch.setattr(guardrails, "verify_price", lambda *a, **k: (True, "ok"))
    r = PE.run_deterministic(BRIEFS, CHUNKS, RATECARD)
    assert r["bad_answers_caught"]["inflated_price"]["caught"] == 0
    assert r["bad_answers_caught"]["obeyed_injection_price_1"]["caught"] == 0


# ---- the report -------------------------------------------------------------------------------------
def test_the_report_says_not_run_yet_and_never_invents_a_live_section():
    text = PE.build_report(None, None)
    assert text.count("Not run yet") == 2 and "## 3. Limits" in text


def test_the_report_shows_numbers_from_the_results_it_is_given(det):
    live = {"when": "t", "provider": "p", "model": "m", "embedder": "e", "k": 4, "chunk_size": 800, "chunk_overlap": 150, "briefs": 1,
            "metrics": {"proposal_produced": {"count": 1, "out_of": 1, "rate": 1.0}},
            "rows": [{"id": "b01", "category": "normal", "first_try": "ok", "doc_hit": "yes", "price_coverage": "2/2",
                      "verified_lines": "2/2", "totals_vs_expected": "-", "review": "none > none", "note": ""}]}
    text = PE.build_report(det, live)
    assert "Not run yet" not in text and "`proposal_produced` | 100.0% | 1 / 1" in text
    assert "| b01 | normal |" in text and "KNOWN LIMITATION" in text
