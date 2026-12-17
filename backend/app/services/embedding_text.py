"""What exactly gets embedded for each chunk.

Problem we measured: a chunk in the middle of a proposal (for example its price table) never
says which client it belongs to, so a question that names the client cannot find it.

Fix ("context-v1"): put the document's title in front of the chunk text BEFORE embedding.
Only the vector changes. The text stored in the database, and shown as a citation, is untouched.
The question is embedded as it is (no header).
"""
import re

from app.services.models import IngestedDocument

RECIPE_PLAIN = "plain"
RECIPE_CONTEXT = "context-v1"
RECIPES = (RECIPE_PLAIN, RECIPE_CONTEXT)
DEFAULT_RECIPE = RECIPE_CONTEXT  # chosen from the Phase 4 measurements, see NOTES.md

MAX_FIRST_LINE_CHARS = 120  # a long first line is a paragraph, not a title


class UnknownRecipe(ValueError):
    pass


def document_title(doc: IngestedDocument) -> str:
    """File name without extension (underscores to spaces) plus the first line of the document if it is short.

    Example: "proposal branding maple mortar | Proposal: Branding for Maple and Mortar Bakery (fictional)".
    The first line often holds words the file name lacks (here: "Bakery").
    """
    stem = re.sub(r"[_\-]+", " ", doc.name.rsplit(".", 1)[0]).strip()
    first = ""
    if doc.pages:
        for line in doc.pages[0].text.splitlines():
            if re.search(r"[A-Za-z]", line):  # skip blank lines and lines like "---" or "====="
                first = " ".join(line.split())
                break
    if first and len(first) <= MAX_FIRST_LINE_CHARS and first.lower() != stem.lower():
        return f"{stem} | {first}"
    return stem


def embedding_texts(doc: IngestedDocument, recipe: str = RECIPE_PLAIN) -> list[str]:
    """One string per chunk, in chunk order: the text that will be sent to the embedding model."""
    if recipe == RECIPE_PLAIN:
        return [c.text for c in doc.chunks]
    if recipe == RECIPE_CONTEXT:
        title = document_title(doc)
        return [f"Document: {title}\n{c.text}" for c in doc.chunks]
    raise UnknownRecipe(f"Unknown embedding recipe '{recipe}'. Use one of {RECIPES}.")


def token_lengths(tokenizer, texts: list[str]) -> list[int]:
    """How many tokens each text becomes. The model silently ignores everything past its limit
    (256 tokens for all-MiniLM-L6-v2), so a text longer than that is only partly "seen"."""
    encoded = tokenizer(texts, add_special_tokens=True, truncation=False)["input_ids"]
    return [len(ids) for ids in encoded]
