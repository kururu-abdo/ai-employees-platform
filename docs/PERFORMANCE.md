# Performance

Honest **local** numbers only: one developer machine, SQLite platform DB,
5-row demo CSV, deterministic local fallback (no LLM, no network). They
prove the runtime is not the bottleneck at MVP scale; they are not a
production capacity claim. Client-data size, LLM latency and network will
dominate real deployments.

## Measured (2026-12-26, local)

Single chat request, 200 iterations, grounded Arabic question:

| | p50 | p95 | mean |
|---|---|---|---|
| Before hardening pass | 0.360 ms | 0.475 ms | 0.383 ms |
| After (connector + employee caching) | 0.182 ms | 0.259 ms | 0.212 ms |

Refusal path after: p50 0.152 ms, p95 0.250 ms.

Concurrent load smoke (`scripts/load_smoke.py`, runtime-level, threads):

| Load | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| 200 requests / 20 workers | ~2,705 req/s | 5.27 ms | 14.84 ms | 16.95 ms | 0 |
| 1,000 requests / 50 workers | ~2,956 req/s | 13.64 ms | 33.25 ms | 43.23 ms | 0 |

Concurrent latency includes deliberate serialization of store operations
on the shared SQLite connection (correctness first); throughput stays flat
rather than collapsing, which is the behaviour we want at this scale.

Reproduce:

```bash
.venv/bin/python scripts/load_smoke.py --requests 200 --workers 20
.venv/bin/python scripts/load_smoke.py --requests 1000 --workers 50
```

## Optimizations in place

- **Connector result cache** (`CONNECTOR_CACHE_TTL`, default 30s): repeated
  chats do not re-read/re-fetch client data; connector config/mapping
  updates invalidate immediately, so data-path changes still apply at once.
- **Employee/connector config cache** (5s TTL) with invalidation on every
  update/delete/task change — config edits remain effective immediately.
- **Indexes** on all tenant-scoped query paths (employees, connectors,
  audit, leads, messages, channels, conversations, tasks, contracts,
  subscriptions, invoices, API-key hash).
- **No N+1**: employee lists batch-load tasks; admin overview uses SQL
  aggregates instead of loading tables into Python.
- **Pagination** (`limit`/`offset`, max 500) on every list endpoint.
- SQLite WAL + `busy_timeout` + `synchronous=NORMAL`.
- Bounded everything downstream: connector row cap (5,000), response-size
  caps, timeouts — a slow client source cannot pin workers indefinitely.

## Scaling path

1. Postgres platform DB + connection pool (removes single-writer ceiling).
2. Shared cache/rate-limit (Redis) for multi-instance API replicas.
3. Embeddings/vector search instead of keyword scan over ≤5,000 records;
   push filters into SQL/REST queries instead of fetching then filtering.
4. Async outbound queue for WhatsApp/LLM calls under burst load.
5. Load-test over HTTP with realistic client-data sizes before quoting
   any capacity number to a customer.
