"""Phase 2: chunking rules, tested on small hand-made text (no files needed)."""
import pytest

from app.services.chunking import chunk_pages, chunk_text
from app.services.models import Page


def make_lines(n: int, width: int = 60) -> str:
    return "\n".join(f"line{i:03d} " + "x" * (width - 8) for i in range(n))


def test_short_text_is_one_chunk():
    assert chunk_text("hello\nworld", size=100, overlap=20) == ["hello\nworld"]


def test_empty_text_gives_no_chunks():
    assert chunk_text("  \n\n  ") == []


def test_no_chunk_exceeds_size():
    for chunk in chunk_text(make_lines(50), size=200, overlap=60):
        assert len(chunk) <= 200


def test_consecutive_chunks_overlap():
    chunks = chunk_text(make_lines(20), size=200, overlap=70)
    assert len(chunks) > 2
    for a, b in zip(chunks, chunks[1:]):
        shared = set(a.splitlines()) & set(b.splitlines())
        assert shared, "next chunk should repeat the last line(s) of the previous one"


def test_zero_overlap_means_no_repeated_lines():
    chunks = chunk_text(make_lines(20), size=200, overlap=0)
    all_lines = [line for c in chunks for line in c.splitlines()]
    assert len(all_lines) == len(set(all_lines))


def test_no_text_is_lost():
    text = make_lines(40)
    covered = {line for c in chunk_text(text, size=200, overlap=60) for line in c.splitlines()}
    assert covered == set(text.splitlines())


def test_every_chunk_makes_progress():
    """The last line of the text must end up in the last chunk (no endless overlap loop)."""
    chunks = chunk_text(make_lines(30), size=150, overlap=100)
    assert chunks[-1].splitlines()[-1].startswith("line029")


def test_lines_are_never_split_when_they_fit():
    row = "SEO Growth (monthly) | INR 45,000 | Monthly"
    text = "\n".join(["filler " * 10] * 10 + [row] + ["filler " * 10] * 10)
    assert any(row in c for c in chunk_text(text, size=200, overlap=50))


def test_very_long_line_is_split_by_words():
    chunks = chunk_text("word " * 200, size=100, overlap=0)
    assert len(chunks) > 5 and all(len(c) <= 100 for c in chunks)


def test_single_unbroken_string_is_hard_cut():
    chunks = chunk_text("a" * 1000, size=300, overlap=0)
    assert [len(c) for c in chunks] == [300, 300, 300, 100]


def test_bad_settings_are_rejected():
    with pytest.raises(ValueError):
        chunk_text("x", size=0)
    with pytest.raises(ValueError):
        chunk_text("x", size=100, overlap=100)


def test_chunks_never_cross_pages_and_keep_page_numbers():
    pages = [Page(1, make_lines(10)), Page(2, make_lines(10))]
    chunks = chunk_pages(pages, "doc.pdf", "ab" * 32, size=200, overlap=50)
    assert {c.page_number for c in chunks} == {1, 2}
    for c in chunks:
        # every line in a chunk comes from the page the chunk claims
        source = pages[c.page_number - 1].text.splitlines()
        assert set(c.text.splitlines()) <= set(source)


def test_chunk_ids_are_unique_and_deterministic():
    pages = [Page(None, make_lines(30))]
    first = chunk_pages(pages, "doc.txt", "cd" * 32, size=200, overlap=50)
    again = chunk_pages(pages, "doc.txt", "cd" * 32, size=200, overlap=50)
    assert [c.chunk_id for c in first] == [c.chunk_id for c in again]
    assert len({c.chunk_id for c in first}) == len(first)
    assert [c.chunk_index for c in first] == list(range(len(first)))
    assert first[0].chunk_id == "cdcdcdcdcdcd-0000"