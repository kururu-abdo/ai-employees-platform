# Reliability

## SLO targets (design goals, not yet measured in production)

| Signal | Target |
|---|---|
| Chat reply availability (excluding downstream client data) | 99.9% monthly |
| Grounded reply latency, local fallback (no LLM) | p95 < 500 ms server-side |
| Webhook acknowledgement | 200 within Meta's timeout; dedupe makes retries safe |
| Data durability | No committed config/contract/invoice loss on process crash |

## What is in place

- **Health/readiness**: `GET /healthz` (process up), `GET /readyz`
  (database ping, 503 when unavailable). Docker `HEALTHCHECK` uses
  `/healthz`.
- **Graceful degradation**: connector failure → employee escalates to a
  human with an honest message (`connector_unavailable: true`), never a
  500 and never invented data. LLM failure/timeout/non-https base URL →
  deterministic grounded answer. WhatsApp send failure is audited and the
  webhook still returns 200 so Meta does not retry-storm.
- **Bounded downstream calls**: REST connector timeout ≤15s with ≤3
  retries + backoff (5xx/network only), SQL connect/statement timeouts,
  LLM timeout (`LLM_TIMEOUT`, default 15s), WhatsApp Graph send 15s with
  bounded retries.
- **Transactions**: multi-write operations (tenant/employee creation,
  subscription + first invoice, invoice payment, company/contract updates)
  commit once or roll back together — covered by a rollback test.
- **Concurrency**: one shared SQLite connection serialized by a re-entrant
  lock around whole store operations; WAL journal, `busy_timeout`,
  foreign keys on. 20-thread concurrent chat test passes.
- **Idempotency**: lead creation accepts `Idempotency-Key` (chat API) and
  uses the WhatsApp message id on that channel; webhook redelivery is
  deduped by message id; invoice generation is idempotent per period.
- **Structured logging**: one JSON line per request with request ID,
  method, path, status, duration; `X-Request-ID` echoed to clients.
  Unhandled errors log a traceback server-side and return a generic 500.
- **Startup validation**: invalid numeric env config fails fast with a
  clear message; weak/missing secrets log explicit warnings.
- **Rate limiting & body caps** protect the process from flooding and
  oversized payloads (see docs/SECURITY.md).

## Failure modes

| Failure | Behaviour |
|---|---|
| Client CSV/SQL/REST source down or slow | Escalation reply, audit entry, no fabricated answer |
| LLM provider down/slow | Deterministic grounded fallback answer |
| WhatsApp Graph API 5xx | Bounded retry, then audited `send_failed`, webhook 200 |
| Duplicate webhook / chat retry | Dedupe / idempotency key → one reply, one lead |
| Company suspended / subscription inactive | Polite blocked reply + audit, no data access |
| Platform DB unavailable | `/readyz` 503; requests fail generic 500 with request ID |
| Process crash mid multi-write | Transaction rollback; WAL recovery on restart |

## Backup & restore

SQLite (current): the platform DB is one file (`PLATFORM_DB`, Docker
volume `/data`). Back up with the online backup API or stop-the-world copy:

```bash
sqlite3 /data/platform.db ".backup /backups/platform-$(date +%F).db"
```

Restore = stop the service, replace the file, start, check `/readyz`.
Test restores on a schedule; an untested backup is a hope, not a backup.

Postgres path (production): move the platform store to Postgres (same
schema shape), enable PITR/WAL archiving, row-level security per tenant,
and connection pooling. Client-data connectors already support Postgres
read-only via `dsn_env` + psycopg.

## Remaining

- Multi-instance deployment needs shared rate limiting/cache and Postgres;
  today the process is single-host by design.
- No queue for outbound WhatsApp retries beyond in-request bounded retry;
  add a job queue if send volume grows.
- Alerting on `/readyz`, 5xx rate, connector-unavailable audit events and
  escalation rate should be wired to the operator's monitoring.
