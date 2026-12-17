"""The 'what text is embedded' recipes. Pure Python, no database, no model."""
from pathlib import Path

import pytest

from app.services.embedding_text import (RECIPE_CONTEXT, RECIPE_PLAIN, UnknownRecipe, document_title,
                                         embedding_texts, token_lengths)
from app.services.ingestion import ingest_file

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"


def test_plain_recipe_embeds_exactly_the_chunk_text():
    doc = ingest_file(SAMPLES / "proposal_branding_maple_mortar.pdf")
    assert embedding_texts(doc, RECIPE_PLAIN) == [c.text for c in doc.chunks]


def test_context_recipe_puts_title_first_and_keeps_chunk_text_whole():
    doc = ingest_file(SAMPLES / "proposal_branding_maple_mortar.pdf")
    texts = embedding_texts(doc, RECIPE_CONTEXT)
    assert len(texts) == len(doc.chunks)
    for t, c in zip(texts, doc.chunks):
        assert t.startswith("Document: ") and t.endswith(c.text)
    # the chunk that holds the exclusions never says "bakery" itself, the header now does
    assert "bakery" not in doc.chunks[1].text.lower()
    assert "bakery" in texts[1].lower()


def test_title_uses_file_name_and_short_first_line():
    doc = ingest_file(SAMPLES / "proposal_branding_maple_mortar.pdf")
    title = document_title(doc)
    assert title.startswith("proposal branding maple mortar | ") and "Bakery" in title


def test_title_skips_a_long_first_line():
    doc = ingest_file(SAMPLES / "service_catalogue.docx")
    long_first = type(doc)(name=doc.name, file_type=doc.file_type, document_hash=doc.document_hash,
                           pages=[type(doc.pages[0])(number=None, text="x " * 100 + "\nsecond")], chunks=doc.chunks)
    assert document_title(long_first) == "service catalogue"


@pytest.mark.parametrize("name", sorted(p.name for p in SAMPLES.iterdir() if p.suffix in {".pdf", ".docx", ".txt"}))
def test_every_sample_document_gets_a_sensible_title(name):
    title = document_title(ingest_file(SAMPLES / name))
    assert 3 < len(title) < 200 and "\n" not in title and "_" not in title


def test_unknown_recipe_is_refused():
    doc = ingest_file(SAMPLES / "service_catalogue.docx")
    with pytest.raises(UnknownRecipe):
        embedding_texts(doc, "made-up")


def test_token_lengths_counts_every_text():
    class FakeTokenizer:
        def __call__(self, texts, add_special_tokens, truncation):
            assert add_special_tokens is True and truncation is False
            return {"input_ids": [t.split() for t in texts]}

    assert token_lengths(FakeTokenizer(), ["a b c", "d"]) == [3, 1]


def test_title_skips_divider_lines_such_as_front_matter_dashes():
    doc = ingest_file(SAMPLES / "service_catalogue.docx")
    page = type(doc.pages[0])(number=None, text="---\n=====\ntitle: GitHub Terms of Service\nredirect_from:")
    d2 = type(doc)(name="terms.txt", file_type="txt", document_hash=doc.document_hash, pages=[page], chunks=doc.chunks)
    assert document_title(d2) == "terms | title: GitHub Terms of Service"
