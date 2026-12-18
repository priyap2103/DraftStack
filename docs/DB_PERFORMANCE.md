# DraftStack database: performance and scale

Everything below was measured with `scripts\db_benchmark.py` on **synthetic fictional data** in a throw-away schema, as the restricted
application role (so row-level security was active), with the repository's real search query. The two result files are
`eval\results\db_benchmark_20261218-100803.json` (30,000-chunk tenant) and `eval\results\db_benchmark_20261218-101030.json` (100,000-chunk tenant).

**Where it was measured:** the Claude workspace (2 CPU cores, PostgreSQL 16.15, pgvector 0.8.7, 128 MB shared buffers, data fully in
memory). **Not measured:** your Supabase project (PostgreSQL 17, pgvector 0.8.2, network latency, pooler). Treat the numbers as the
*shape* of the cost, not as promises. You can repeat the measurement on your own machine with the command in section 6.

## 1. The finding that matters: the vector index is not used by the search query

The search is `where organization_id = X order by embedding <=> query limit 4`, joined to `documents` for the current-version rule, under
row-level security. For every size tested, the query planner chose to read the organization's own chunks through the ordinary
`chunks_organization_idx` (or a sequential scan for the 100,000-chunk tenant) and sort them exactly. It never chose the HNSW index.

Consequences:
- **Accuracy is perfect:** recall@4 = 1.0 and 0 % short results in every cell (the result is an exact nearest-neighbour search).
  The usual worry "an approximate index plus a tenant filter returns too few rows" does not apply here, so the pgvector setting
  `hnsw.iterative_scan` was measured (off, strict_order, relaxed_order) and made **no difference**; it was left off. `search_chunks` is unchanged.
- **Cost grows in a straight line with the size of the organization being searched**, not with the size of the whole table.

| Tenant searched | Chunks in that tenant | Median search | 95th percentile | recall@4 |
|---|---|---|---|---|
| small (8 of them in the 30k run) | 500 | 1.3 to 1.7 ms | 1.5 to 2.9 ms | 1.0 |
| medium | 30,000 | 29.5 ms | 32 to 35 ms | 1.0 |
| large | 100,000 | 108 to 118 ms | 126 to 128 ms | 1.0 |

(Medians over 60 queries per cell in the 30k run and 20 in the 100k run; `ef_search` 40 and 100 gave the same times because the index is not used.)
Rule of thumb from these runs: **about 1 ms per 1,000 chunks of the organization being searched.** Another organization's size does not matter.

What a chunk count means in practice: the 12 sample documents make 36 chunks; a very large agency with 1,000 documents of 10 chunks each is
10,000 chunks, about 10 ms. This leaves a large safety margin for the intended use.

## 2. When to revisit (and what to do)
Revisit when **one organization** passes roughly 200,000 chunks (about 200 ms per search), or when a table holds many millions of chunks.
Then, in this order: measure again with `db_benchmark.py --big <n>`; try a smaller `chunks` working set by archiving old versions;
consider `hnsw.iterative_scan = strict_order` together with a query shape the planner will send to the HNSW index; consider partitioning
`chunks` by organization. None of these is needed now, and none is built, so there is nothing extra to maintain.

## 3. Other costs measured
| Operation | Size | Time |
|---|---|---|
| Load 34,000 synthetic chunks with COPY | 34,000 | 5.5 s |
| Build the HNSW index after loading | 34,000 / 101,000 | 7.8 s / 87.2 s |
| `delete_organization()` for one organization | 30,000 chunks (34,000 in the table) / 100,000 chunks | 0.56 s / 5.9 s |

The HNSW index still exists (migration 001) because it is the right tool if the tables grow, and it costs little at present. It is the
one place where write cost (each insert updates it) buys nothing today; removing it is a possible later simplification, not a fix.

## 4. Indexes (migration 009 and the audit)
Every foreign key that a routine delete touches has an index (a test lists all foreign keys without one and fails if a new one appears).
Migration 009 added six: `documents(current_version_id)`, `generation_runs(proposal_id)`, `pricing_items(source_document_version_id)`,
`proposal_sources(document_id)`, `proposal_sources(document_version_id)`, `proposals(client_brief_id)`. Nine foreign keys that point at
`profiles` (`created_by`, `approved_by`, ...) stay unindexed on purpose: they are read only when a person is deleted.

## 5. What was not measured
- Concurrent users (one connection measured at a time), connection-pool behaviour, and any network or Supabase-specific latency.
- Real embeddings: the vectors are random noise around random cluster centres. The speed result does not depend on the content; the
  retrieval **quality** of real documents is measured separately by `eval\run_eval.py` (phase 4).
- The full request path (embedding the query and calling the model take far longer than the database: the embedding model and the
  language model are the real latency).

## 6. Run it yourself (Windows PowerShell, from the project root, venv active)
Use a throw-away database, never your real Supabase project:
```powershell
$env:TEST_DATABASE_URL = "<a local or test database URL>"
python scripts\db_benchmark.py --big 30000 --small 500 --small-count 8
```
It creates its own schema and role and removes both at the end.
