"""Measure vector search speed and accuracy under row-level security, on SYNTHETIC FICTIONAL data in a throw-away schema.

Run from the project root:
    python scripts\\db_benchmark.py                   (uses TEST_DATABASE_URL from the environment)
    python scripts\\db_benchmark.py --big 30000 --small 500 --small-count 8

SAFE BY DESIGN: it creates its own schema (draftstack_bench_xxxx) and role, never touches your real tables, and drops both at the end.
Point TEST_DATABASE_URL at a database you do not mind loading for a minute or two, NOT at your real Supabase project.
Nothing here is a real document: every vector is random noise around random cluster centres, every name says "fictional".

What it measures (each as the restricted application role, through row-level security, with the repository's real query):
  * how long one search takes (median and 95th percentile), for a large tenant and for small tenants in the same table,
  * accuracy: how many of the TRUE nearest 4 chunks (computed exactly with numpy) the index query returns (recall@4), and how often it
    returns fewer than 4 rows,
  * for each setting of pgvector's iterative index scan (off, strict_order, relaxed_order) and of hnsw.ef_search,
  * the query plan, and how long delete_organization takes for the large tenant.
Results are written to eval\\results\\db_benchmark_<time>.json and printed. Numbers depend on the machine: compare runs on the same one.
"""
import argparse
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.database.connection import connect  # noqa: E402
from app.database.context import user_context  # noqa: E402
from app.database.migrate import apply_migrations  # noqa: E402
from app.database.roles import grant_script  # noqa: E402

DIM = 384
K = 4
SEARCH_SQL = ("select c.chunk_id from chunks c join documents d on d.id = c.document_id and d.organization_id = c.organization_id"
              " and d.current_version_id = c.document_version_id where c.organization_id = %s order by c.embedding <=> %s::vector, c.chunk_id limit %s")


def make_vectors(rng, n, centres):
    base = centres[rng.integers(0, len(centres), n)] + rng.normal(0, 0.35, (n, DIM))
    base /= np.linalg.norm(base, axis=1, keepdims=True)
    return base.astype(np.float32)


def literal(v):
    return "[" + ",".join(f"{x:.5f}" for x in v) + "]"


def load_tenant(conn, org, vectors, chunks_per_doc=10):
    """Documents, one version each, and chunks for one fictional tenant, using COPY for speed."""
    n = len(vectors)
    docs = (n + chunks_per_doc - 1) // chunks_per_doc
    conn.execute("insert into organizations (id, slug, name) values (%s, %s, 'Benchmark tenant (fictional)')", (org, "bench-" + org.hex[:24]))
    doc_ids = [uuid.uuid4() for _ in range(docs)]
    with conn.cursor() as cur:
        with cur.copy("copy documents (id, organization_id, owner_id, title, name, file_type, file_hash, page_count, chunk_count, embedding_model, embedding_recipe) from stdin") as cp:
            for i, d in enumerate(doc_ids):
                cnt = min(chunks_per_doc, n - i * chunks_per_doc)
                cp.write_row((d, org, org, f"fictional-{i}.txt", f"fictional-{i}.txt", "txt", uuid.uuid4().hex + uuid.uuid4().hex, 1, cnt, "bench", "plain"))
        with cur.copy("copy document_versions (id, document_id, organization_id, version_no, original_filename, mime_type, file_type, file_hash, page_count, chunk_count, embedding_model, embedding_recipe) from stdin") as cp:
            for i, d in enumerate(doc_ids):
                cnt = min(chunks_per_doc, n - i * chunks_per_doc)
                cp.write_row((d, d, org, 1, f"fictional-{i}.txt", "text/plain", "txt", uuid.uuid4().hex + uuid.uuid4().hex, 1, cnt, "bench", "plain"))
        conn.execute("update documents set current_version_id = id where organization_id = %s", (org,))
        with cur.copy("copy chunks (document_id, document_version_id, organization_id, owner_id, chunk_id, chunk_index, page_number, text, embedding) from stdin") as cp:
            for i in range(n):
                d = doc_ids[i // chunks_per_doc]
                cp.write_row((d, d, org, org, f"{org.hex[:6]}-{i:06d}", i % chunks_per_doc, 1, "synthetic fictional text", literal(vectors[i])))


def timed_search(app, user, org, qvec, setting, ef):
    t = time.perf_counter()
    with user_context(app, user):
        if setting != "off":
            app.execute("select set_config('hnsw.iterative_scan', %s, true)", (setting,))
        app.execute("select set_config('hnsw.ef_search', %s, true)", (str(ef),))
        rows = app.execute(SEARCH_SQL, (org, literal(qvec), K)).fetchall()
    return (time.perf_counter() - t) * 1000, [r[0] for r in rows]


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--big", type=int, default=30000, help="chunks of the one large tenant")
    ap.add_argument("--small", type=int, default=500, help="chunks of each small tenant")
    ap.add_argument("--small-count", type=int, default=8)
    ap.add_argument("--queries", type=int, default=60, help="queries per tenant and setting")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        sys.exit("Set TEST_DATABASE_URL to a throw-away database first (see the top of this file).")
    rng = np.random.default_rng(args.seed)
    centres = rng.normal(0, 1, (60, DIM))
    schema = "draftstack_bench_" + uuid.uuid4().hex[:8]
    role, password = "draftstack_bench_" + uuid.uuid4().hex[:8], uuid.uuid4().hex
    owner = connect(url)
    result = {"when": datetime.now().isoformat(timespec="seconds"), "big": args.big, "small": args.small, "small_count": args.small_count,
              "queries_per_cell": args.queries, "synthetic": True, "settings": {}, "cells": [], "plans": {}}
    try:
        owner.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
        owner.execute(sql.SQL("set search_path to {}, public, extensions").format(sql.Identifier(schema)))
        apply_migrations(owner)
        result["settings"]["pgvector"] = owner.execute("select extversion from pg_extension where extname = 'vector'").fetchone()[0]
        result["settings"]["postgres"] = owner.execute("show server_version").fetchone()[0]
        idx_name, idx_def = owner.execute("select indexname, indexdef from pg_indexes where schemaname = current_schema() and indexname like '%hnsw%'").fetchone()
        owner.execute(sql.SQL("drop index {}").format(sql.Identifier(idx_name)))       # load first, build the index after (much faster)

        tenants = {"big": uuid.uuid4(), **{f"small{i}": uuid.uuid4() for i in range(args.small_count)}}
        vectors, users = {}, {}
        t0 = time.perf_counter()
        for name, org in tenants.items():
            vectors[name] = make_vectors(rng, args.big if name == "big" else args.small, centres)
            load_tenant(owner, org, vectors[name])
            users[name] = uuid.uuid4()
            owner.execute("insert into profiles (id, email, display_name) values (%s,%s,'Bench person (fictional)')", (users[name], f"{name}-{users[name].hex[:8]}@example.test"))
            owner.execute("insert into organization_memberships (organization_id, user_id, role) values (%s,%s,'owner')", (org, users[name]))
        result["load_seconds"] = round(time.perf_counter() - t0, 1)
        t0 = time.perf_counter()
        owner.execute(idx_def)
        result["index_build_seconds"] = round(time.perf_counter() - t0, 1)
        owner.execute("analyze")
        result["total_chunks"] = owner.execute("select count(*) from chunks").fetchone()[0]

        owner.execute(f"create role {role} login password '{password}' nosuperuser nocreatedb nocreaterole nobypassrls")
        owner.execute(grant_script(role))
        info = conninfo_to_dict(url)
        info.update(user=role, password=password)
        app = psycopg.connect(make_conninfo(**info), autocommit=True)
        app.execute(sql.SQL("set search_path to {}, public, extensions").format(sql.Identifier(schema)))

        for name in ["big", "small0", "small1"]:
            qs_idx = rng.integers(0, len(vectors[name]), args.queries)
            queries = vectors[name][qs_idx] + rng.normal(0, 0.02, (args.queries, DIM)).astype(np.float32)
            queries /= np.linalg.norm(queries, axis=1, keepdims=True)
            exact = []
            for q in queries:
                order = np.argsort(-(vectors[name] @ q), kind="stable")[:K]
                exact.append({f"{tenants[name].hex[:6]}-{i:06d}" for i in order})
            for setting in ("off", "strict_order", "relaxed_order"):
                for ef in (40, 100):
                    times, recalls, short = [], [], 0
                    for q, truth in zip(queries, exact):
                        ms, got = timed_search(app, users[name], tenants[name], q, setting, ef)
                        times.append(ms)
                        recalls.append(len(truth & set(got)) / K)
                        short += len(got) < K
                    cell = {"tenant": name, "chunks": len(vectors[name]), "iterative_scan": setting, "ef_search": ef,
                            "median_ms": round(statistics.median(times), 2), "p95_ms": round(pct(times, 95), 2),
                            "recall_at_4": round(statistics.mean(recalls), 3), "short_results_pct": round(100 * short / len(times), 1)}
                    result["cells"].append(cell)
                    print(cell, flush=True)
        for name in ("big", "small0"):
            with user_context(app, users[name]):
                plan = app.execute("explain (analyze, buffers, format text) " + SEARCH_SQL, (tenants[name], literal(vectors[name][0]), K)).fetchall()
            result["plans"][name] = [r[0] for r in plan]
        t0 = time.perf_counter()     # the cost of forgetting a whole large organization
        with user_context(app, users["big"]):
            app.execute("select delete_organization(%s)", (tenants["big"],))
        result["delete_big_organization_seconds"] = round(time.perf_counter() - t0, 2)
        app.close()
    finally:
        owner.execute("reset all")
        owner.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(schema)))
        try:
            owner.execute(f"drop owned by {role}")
            owner.execute(f"drop role if exists {role}")
        except psycopg.Error:
            pass
        owner.close()
    out = ROOT / "eval" / "results"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"db_benchmark_{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("\nSaved", path)


if __name__ == "__main__":
    main()
