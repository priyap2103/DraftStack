"""DB-5: the whole migration chain on a database that already holds data from the earliest phases (an upgrade), and on an empty one."""
import hashlib
import uuid
from pathlib import Path

from app.database import repository
from app.database.migrate import apply_migrations, migration_files
from app.services.knowledge_base import add_document
from tests.fakes import HashEmbedder

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "sample_docs"


def test_upgrading_a_phase_3_database_to_the_latest_keeps_every_document_and_search_result(emptyconn):
    c = emptyconn
    apply_migrations(c, up_to="002")                                           # the database as it was after phase 4
    owner = uuid.UUID(int=4242)
    emb = HashEmbedder()
    vec = repository.to_vector_literal(emb.embed_query("seo"))
    for n in range(3):
        d = c.execute("insert into documents (owner_id, name, file_type, file_hash, page_count, chunk_count, embedding_model)"
                      " values (%s,%s,'txt',%s,1,2,'m') returning id", (owner, f"old{n}.txt", hashlib.sha256(f"old{n}".encode()).hexdigest())).fetchone()[0]
        for i in range(2):
            c.execute("insert into chunks (document_id, owner_id, chunk_id, chunk_index, text, embedding) values (%s,%s,%s,%s,'t',%s::vector)",
                      (d, owner, f"old{n}-{i}", i, vec))
    applied = apply_migrations(c)
    assert [p.name for p in migration_files() if p.name[:3] > "002"] == applied
    assert c.execute("select count(*) from documents").fetchone()[0] == 3
    assert c.execute("select count(*) from chunks").fetchone()[0] == 6
    hits = repository.search_chunks(c, owner, emb.embed_query("seo"), 10)               # the repository works on the upgraded data
    assert sorted(h.chunk_id for h in hits) == sorted(f"old{n}-{i}" for n in range(3) for i in range(2))
    assert len(repository.list_documents(c, owner)) == 3
    assert c.execute("select count(*) from organizations where id = %s and settings @> '{\"legacy\": true}'", (owner,)).fetchone()[0] == 1
    assert apply_migrations(c) == []                                                     # and nothing happens the second time
    # a new document can still be added to the legacy workspace afterwards
    assert add_document(c, owner, SAMPLES / "service_catalogue.docx", emb).created is True


def test_an_empty_database_gets_every_table_and_no_rows(dbconn):
    tables = [r[0] for r in dbconn.execute("select relname from pg_class where relnamespace = current_schema()::regnamespace and relkind = 'r' order by 1").fetchall()]
    assert len(tables) == 22                       # the 21 tables of the design plus schema_migrations
    for t in tables:
        if t != "schema_migrations":
            assert dbconn.execute(f"select count(*) from {t}").fetchone()[0] == 0, t
