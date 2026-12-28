# Scaling — distributed database + load balancing

For deployment steps, capacity budgeting, DNS, rollout checks and rollback, use the [production runbook](DEVOPS.md).

SQLite remains the default (local dev, tests, single-node demo). Production
scale-out is Postgres + Redis behind a load balancer, switched on purely by
environment variables — no code change, same Store API.

```mermaid
flowchart LR
  Clients[Web chat / WhatsApp webhooks / Admin] --> LB[nginx LB<br/>least_conn, passive ejection]
  LB --> A1[app replica 1]
  LB --> A2[app replica 2]
  LB --> A3[app replica 3]
  A1 & A2 & A3 --> Redis[(Redis<br/>rate limits, config cache,<br/>dedupe, invalidation)]
  A1 & A2 & A3 --> PGB[PgBouncer<br/>transaction pooling]
  PGB --> Primary[(Postgres primary<br/>all writes)]
  Primary -. streaming replication .-> R1[(Read replica 1)]
  Primary -. streaming replication .-> R2[(Read replica 2)]
  A1 & A2 & A3 -. reads round-robin .-> R1
  A1 & A2 & A3 -. reads round-robin .-> R2
```

Run it: `docker compose -f docker-compose.scale.yml up --build`
(nginx on :8080, 3 app replicas, PgBouncer, Postgres primary + streaming
replica, Redis). Set `POSTGRES_PASSWORD`, `REPLICATION_PASSWORD`,
`ADMIN_API_KEY` in `.env` first.

## Database layer (`app/database.py`)

- **One portable dialect**: Store SQL uses `?` placeholders; the router
  translates to `%s` for Postgres, `INSERT OR IGNORE` → `ON CONFLICT DO
  NOTHING`, `BEGIN IMMEDIATE` → `BEGIN`. Schema DDL is shared
  (`REAL` → `DOUBLE PRECISION`). `psycopg` is optional/lazy
  (`requirements-scale.txt`).
- **Read/write splitting**: writes and transactions always go to the
  primary. Read replicas are opt-in through `DATABASE_REPLICA_URLS`. A replica
  error falls back to the primary for that query. **Read-your-writes**: the
  writing thread sticks to the primary for `READ_YOUR_WRITES_SECONDS`
  (default 5) so replica lag never hides a just-created row from its own
  request. Other replicas may see config edits after replication lag or
  cache TTL (`CONFIG_CACHE_TTL`, default 5s) — eventual, bounded, and
  documented rather than hidden.
- **Connection pooling**: bounded pool per endpoint (`DB_POOL_MIN/MAX`,
  `DB_POOL_TIMEOUT`); acquiring past the cap times out loudly instead of
  queueing unboundedly. In compose, PgBouncer (transaction mode) sits in
  front of the primary so 3 app replicas × pool 10 cannot exhaust Postgres.
  Note: transaction-mode pooling forbids session state — the app uses none
  outside explicit transactions.
- **Tenant isolation**: every tenant table carries `tenant_id` with
  tenant-leading indexes; Store queries are tenant-scoped.
  `migrations/001_postgres_rls.sql` adds Postgres Row-Level Security
  policies keyed on `app.tenant_id`. This is a draft. The current Store
  does not set transaction-local tenant context. Do not apply it to a
  running installation until role separation and context propagation
  are implemented and tested.
- **Sharding readiness**: `ShardRouter` maps `tenant_id` → shard by
  consistent hashing (128 virtual nodes/shard; adding a shard remaps a
  minority of tenants — unit-tested). `SHARD_COUNT` (default 1),
  `SHARD_<n>_DATABASE_URL`, `SHARD_DSN_PATTERN=...shard-{shard}...`.
  Sharding is **not** active routing yet: cross-tenant admin and API-key
  lookup assume one logical DB. Actually shard only when a single primary's
  write throughput/storage is the proven bottleneck (typically far beyond
  early SaaS scale); the migration path then is: shard directory table →
  per-shard Store instances → admin fan-out. Replicas + pooling come first.

## Stateless app replicas (`app/shared.py`)

Everything that used to be per-process now goes through a shared-store
interface: HTTP rate limiting, employee/connector config cache (+ drop on
edit), connector result-cache invalidation (shared version counter), and
WhatsApp webhook dedupe claims. `REDIS_URL` unset → in-memory (single
replica). Redis set → fleet-wide; a Redis outage degrades rate limiting to
a local limiter and dedupe/cache to DB/local — never to wrong answers.
Dedupe keeps the DB row as the durable record.

`X-Forwarded-For` is honoured only from `TRUSTED_PROXIES` (IPs/CIDRs), so
clients cannot spoof their rate-limit identity. `/readyz` checks DB and
Redis; nginx ejects replicas that stop answering (`max_fails`), and
shutdown closes DB pools after in-flight requests drain.

## Migrating SQLite → Postgres

```bash
# 1. Start the app once against DATABASE_URL so the schema exists.
# 2. Dry run (default): counts only, writes nothing.
python scripts/migrate_sqlite_to_postgres.py --source platform.db --target "$DATABASE_URL"
# 3. Copy in FK order (idempotent, ON CONFLICT DO NOTHING) + verify counts.
python scripts/migrate_sqlite_to_postgres.py --source platform.db --target "$DATABASE_URL" --apply
# 4. Reconcile tenant counts and verify authorization on staging before cutover.
```

## Capacity guidance

- App replicas are stateless and CPU-light (grounded chat p50 ≈ 0.2 ms
  locally without LLM); scale them horizontally behind the LB. The real
  ceilings are Postgres writes, WhatsApp/LLM latency, and connector fetches.
- Reads (employee/connector config, lists, history) scale with replicas;
  writes (messages, leads, audit) all land on the primary — watch primary
  CPU/IO and audit/message table growth; archive/partition `messages` and
  `audit_log` by month when they dominate.
- Pool math: total app connections ≈ replicas × `DB_POOL_MAX` per endpoint;
  keep PgBouncer `DEFAULT_POOL_SIZE` near Postgres `max_connections` budget,
  not near client count.

## Failure modes (honest)

| Failure | Behaviour |
|---|---|
| App replica dies | nginx ejects it; others serve; dedupe/rate limits are in Redis, so no double replies |
| Read replica dies/lags | reads fall back to primary; read-your-writes stickiness covers the writer |
| Redis dies | local rate-limit fallback; dedupe/cache fall back to DB/local; `/readyz` reports 503 so LB drains until Redis returns |
| Postgres primary dies | **writes stop; no automatic failover in this compose file.** Promote the replica manually (`pg_ctl promote` / bitnami docs), repoint `DATABASE_URL`, restart app replicas. For production, prefer managed Postgres (RDS Multi-AZ, Cloud SQL HA, Neon) where failover is automatic — then this repo only needs the two URLs |
| PgBouncer dies | primary path down; run ≥2 PgBouncer instances or managed pooling in production |

Still required around this: TLS termination at the LB, secrets manager
instead of `.env`, backups + restore drills (PITR on managed Postgres),
external penetration test, and load testing against the real topology
before claiming capacity numbers.
