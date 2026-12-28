# AI Employees Platform

Configurable AI employees (customer service, marketing, sales, SEO, social)
connected to a **movable client database**. Employees are database rows —
edit name, role, instructions, model, channels, tools and data source from
the admin API and changes apply immediately, no redeploy. Point an employee
at a client's existing database by configuring a connector + field mapping,
not by writing code.

Inspired by "AI team for your office" products, but generic: any tenant, any
sector, any client data shape.

```mermaid
flowchart LR
  Admin[Admin API] -->|CRUD employees/connectors| DB[(Platform DB\ntenants, employees,\nconnectors, audit, leads)]
  User[Customer: web chat] --> Chat[Chat endpoint\nper employee]
  WA[Customer: WhatsApp\nbusiness number] --> Hook[WhatsApp webhook\nverify, dedupe, route]
  Hook --> Chat
  Chat --> Runtime[Runtime: grounded search,\ncitations, refusal, tools]
  Runtime --> DB
  Runtime --> Conn{Connector}
  Conn --> CSV[Client CSV]
  Conn --> SQL[Client SQL DB\nread-only]
  Conn --> REST[Client REST API]
  Runtime -.optional.-> LLM[OpenAI-compatible LLM]
```

WhatsApp is the first live channel (official Cloud API); the runtime is
channel-agnostic, so Telegram/Messenger/web widget adapters plug in the
same way. See [docs/WHATSAPP.md](docs/WHATSAPP.md).

The **developer dashboard** at `/admin` (Arabic RTL, `ADMIN_API_KEY`
protected) manages companies, employees and their duties/tasks, contracts,
and monthly subscriptions/invoices with totals by currency. Companies use
**`/dashboard`** with their tenant API key. Use `.venv/bin/python scripts/run_local.py`
to read the local database path and admin key from `.env`. Read the
[launch review](docs/LAUNCH.md) before exposing any port. See
[docs/ADMIN.md](docs/ADMIN.md).

## Key ideas

- **Employees as config**: role, instructions, model, channels, allowed
  tools, write permission, active flag — all editable at runtime.
- **Duties as config**: each employee has a task list (title, description,
  trigger, enabled) edited in the dashboard; enabled duties are injected
  into runtime instructions on every message.
- **Contracts & subscriptions**: per-company/employee contracts and monthly
  plans with invoices and MRR (record-keeping, no payment gateway).
  Suspended companies and inactive subscriptions stop employee replies.
- **Movable data layer**: connectors (`csv`, `sql`, `rest`) + field mapping
  from client columns to canonical concepts (`property: title, price, city,
  rooms`). Remapping a column changes the data path with zero code change —
  proven by test.
- **Multi-tenant isolation**: every employee/connector/lead/audit row is
  tenant-scoped; API keys are per-tenant and stored hashed. Cross-tenant
  access is denied — proven by test.
- **Grounded answers**: replies come only from connector records, cite record
  IDs like `[P-101]`, and refuse + escalate when there is no evidence.
- **Safe writes**: read tools are free; `create_lead` (booking) requires the
  tool to be allowed **and** `allow_writes=true`, and every write/denial and
  config change lands in the audit log. Client databases are read-only.
- **Runs with no API key**: deterministic local fallback. Set `LLM_API_KEY`
  (+ optional `LLM_BASE_URL`) and each employee's `model` field picks the
  model; LLM failures fall back automatically.

## Run the demo

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.seed          # prints tenant api_key + employee_id
.venv/bin/uvicorn app.main:app --port 8000
```

```bash
KEY=<api_key from seed>; EMP=<employee_id from seed>
curl -X POST localhost:8000/employees/$EMP/chat -H "X-API-Key: $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"question":"عندكم شقة في الرياض؟ وعايز احجز معاينة","contact":"0500000000"}'
# -> grounded listings with [P-101] citations + booking lead registered
curl localhost:8000/leads -H "X-API-Key: $KEY"
curl localhost:8000/audit -H "X-API-Key: $KEY"
```

Docker binds to loopback. Set a fresh `ADMIN_API_KEY` before running
`docker compose up --build`. Demo seeding is off by default. Only enable
`SEED_DEMO=1` for disposable development data as it prints the demo key.

## Scaling: distributed DB + load balancing

SQLite is the default; production scale-out is env-only: nginx load
balancer → stateless app replicas → PgBouncer → Postgres primary with
read replicas (writes to primary, reads round-robin with read-your-writes
stickiness and primary fallback), Redis for fleet-wide rate limits, config
cache and webhook dedupe, tenant RLS migration, consistent-hash shard
router (readiness, `SHARD_COUNT=1` default), and a dry-run-first
SQLite→Postgres migration script.

```bash
docker compose -f docker-compose.scale.yml up --build   # LB on :8080
```

Architecture, capacity guidance and honest failure modes (no automatic
primary failover in compose — managed Postgres recommended):
[docs/SCALING.md](docs/SCALING.md).

## Channels

- **Web/API chat** — `POST /employees/{id}/chat`.
- **Official WhatsApp** — the business's own number via WhatsApp Business
  Platform (Cloud API): per-tenant channel config (phone_number_id, WABA,
  verify token, access token by env-var name, assigned employee), signed
  webhook with dedupe, grounded replies, escalation that pauses the bot
  until a human resumes it, and template messages outside the 24h window.
  Full setup: [docs/WHATSAPP.md](docs/WHATSAPP.md).

## API access

Company routes require `X-API-Key`. Developer routes and tenant creation
require `X-Admin-Key`. POST and PATCH on connectors and channels require both keys.

| Endpoint | Purpose |
|---|---|
| `POST /tenants` | Create a company (`X-Admin-Key` required), returns API key once |
| `GET/POST /employees`, `GET/PATCH/DELETE /employees/{id}` | Manage employees; PATCH applies immediately |
| `GET/POST /connectors`, `PATCH/DELETE /connectors/{id}` | Manage data connectors + mappings |
| `GET /connectors/{id}/health` | Test a client data connection |
| `POST /employees/{id}/chat` | Talk to an employee (`question`, optional `contact`) |
| `GET/POST /channels`, `GET/PATCH/DELETE /channels/{id}` | WhatsApp channel config per tenant (token by env-var name) |
| `POST /channels/{id}/send-template` | Approved template message (outside 24h window) |
| `GET /conversations`, `POST /conversations/{id}/resume` | WhatsApp conversations; resume bot after human handoff |
| `GET/POST /webhooks/whatsapp` | Meta webhook (verify-token handshake + signed events; no API key) |
| `GET /leads`, `GET /audit` | Booking leads and audit trail |
| `GET/POST/PATCH/DELETE /employees/{id}/tasks` | Employee duties |
| `GET/POST /contracts`, `GET /subscriptions`, `GET /invoices` | Own commercial records |
| `GET /dashboard` | Company portal (Arabic RTL) |
| `GET /admin` | Developer dashboard UI (Arabic RTL) |
| `/admin/overview`, `/admin/companies`, `/admin/employees`, `/admin/contracts`, `/admin/subscriptions`, `/admin/invoices` | Cross-company developer API (`X-Admin-Key`) |

Example — move an employee to a client's existing Postgres table by config:

```bash
curl -X POST localhost:8000/connectors -H "X-API-Key: $KEY" -H "X-Admin-Key: $ADMIN_API_KEY" \
  -H 'Content-Type: application/json' -d '{
  "name":"Client listings","type":"sql",
  "config":{"dsn_env":"CLIENT_DB_DSN","table":"listings"},
  "mapping":{"entity":"property","fields":{
    "id":"listing_id","title":"name_ar","price":"price_sar",
    "city":"city_name","rooms":"bedrooms","description":"details"}}}'
# then PATCH the employee with the new connector_id — done, no code change
```

Secrets are referenced by environment-variable **name** (`dsn_env`,
`auth_header_env`), never stored in the platform DB or repo.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v   # 62 tests
```

Covers tenant isolation, immediate config change, field remapping changing
results, grounded answer + refusal, price filtering, write allowed/denied +
audit, API-key auth, SQL/REST connectors, the HTTP API end to end, and the
WhatsApp channel: webhook verification, signature check, grounded reply
payload, dedupe, unknown number, escalation stop/resume, template shape;
and the admin layer: tasks CRUD + runtime inclusion, contracts,
subscription/invoice generation + mark-paid, suspended-company and
inactive-subscription reply blocking, admin-vs-tenant auth separation, MRR;
and scaling: replica routing/fallback, read-your-writes, pool bounds,
shard distribution/stability, shared rate-limit/dedupe/cache across
instances, and the SQLite→Postgres migration tool.

## Security, reliability & speed

Hardened MVP — see [docs/SECURITY.md](docs/SECURITY.md),
[docs/RELIABILITY.md](docs/RELIABILITY.md) and
[docs/PERFORMANCE.md](docs/PERFORMANCE.md) for the threat model, failure
modes and measured local numbers. Highlights: admin-gated tenant creation,
hashed keys with constant-time compare, rate limiting + body caps,
security headers, restrictive CORS, SSRF-guarded REST connector,
file-path restrictions, SQL identifier validation, secret masking in API
responses and audit logs, graceful escalation when client data or the LLM
is down, transactions, idempotent leads/webhooks, `/healthz` + `/readyz`,
structured request logs, connector/config caching with immediate
invalidation, tenant-query indexes, pagination, and pinned dependencies.
Local smoke: ~2,700–3,000 grounded chat req/s, single-chat p50 ≈ 0.18 ms
(local fallback, demo data — not a production capacity claim).

## Docs

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — components, tenancy, runtime
- [docs/CONNECTORS.md](docs/CONNECTORS.md) — mapping spec, adding connectors, security
- [docs/WHATSAPP.md](docs/WHATSAPP.md) — Meta setup, webhook, 24h window, templates, handoff
- [docs/ADMIN.md](docs/ADMIN.md) — developer dashboard, tasks, contracts, subscriptions/invoices
- [docs/SECURITY.md](docs/SECURITY.md) — threat model, controls, remaining production work
- [docs/RELIABILITY.md](docs/RELIABILITY.md) — SLOs, failure modes, backup/restore
- [docs/PERFORMANCE.md](docs/PERFORMANCE.md) — measured local latency/throughput, scaling path
- [docs/SCALING.md](docs/SCALING.md) — distributed DB, load balancing, RLS, sharding path, failure modes
- [docs/CI.md](docs/CI.md) — GitHub Actions verification, controlled image publication and promotion
- [docs/DEVOPS.md](docs/DEVOPS.md) — production deployment, availability, autoscaling and recovery
- [docs/CHANNELS.md](docs/CHANNELS.md) — Arabic setup guide for logins, employee links and customer orders

## Roadmap

Telegram/Messenger/web-widget channels (same adapter pattern as WhatsApp),
payment-gateway adapter on subscription records,
scheduled marketing/SEO employees, per-employee eval sets, human handoff
inbox, usage metering per tenant.

## Honest limitations

MVP: keyword search (not embeddings) over connector records, booking intent
detection is keyword-based, and subscriptions are record-keeping without a
payment gateway. Scale-out (Postgres primary/replicas, Redis shared state,
load-balanced replicas) is implemented and unit-tested but not yet
load-tested against a live Postgres/Redis topology; compose has no
automatic primary failover. Production still needs TLS termination, a
secrets manager, managed-Postgres HA, and an external penetration test —
see docs/SCALING.md and docs/SECURITY.md. The architecture (config-driven employees + movable
connectors + isolation + audit) is the point; each limitation has a clear
upgrade path in the docs.
