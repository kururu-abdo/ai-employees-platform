# Architecture

## Components

| Component | File | Responsibility |
|---|---|---|
| Platform store | `app/store.py` | Tenants, employees, connectors, leads, messages, audit log (SQLite; schema is Postgres-portable) |
| Connectors | `app/connectors.py` | Movable data layer: CSV / SQL / REST, field mapping to canonical concepts, read-only |
| Runtime | `app/runtime.py` | Grounded search, citations, refusal/escalation, tool permissions, optional LLM rewrite |
| API | `app/main.py` | FastAPI admin CRUD + per-employee chat, per-tenant API-key auth |
| Seed | `app/seed.py` | Demo real-estate tenant + Arabic customer-service employee |

## Data model

- `tenants(id, name, api_key_hash)` — key shown once, stored as SHA-256.
- `employees(id, tenant_id, name, role, instructions, model, channels,
  allowed_tools, allow_writes, active, connector_id)` — the configurable
  "AI employee". Roles: customer_service, marketing, sales, seo, social.
- `connectors(id, tenant_id, name, type, config JSON, mapping JSON)` — how to
  reach client data and how client fields map to canonical concepts.
- `leads`, `messages`, `audit_log` — outcomes and accountability, tenant-scoped.

## Tenancy & isolation

Every query in the store layer requires `tenant_id`; there is no code path
that fetches an employee/connector by ID alone. The API resolves the tenant
from `X-API-Key` and passes only that tenant's ID down. Tests prove a second
tenant cannot read, update, or list the first tenant's employees/connectors.

## Runtime flow

1. Chat request hits `/employees/{id}/chat` with tenant auth.
2. Inactive employee → immediate inactive/escalation response.
3. Runtime loads the employee's connector **fresh from DB** (config edits
   apply to the very next message), searches canonical records with terms +
   parsed filters (price ceiling, minimum rooms).
4. Records found → grounded answer with `[record-id]` citations. None →
   refusal + human escalation flag. No record, no answer — the employee
   cannot invent inventory.
5. Booking intent → `create_lead` tool, gated by `allowed_tools` **and**
   `allow_writes`; both success and denial are audit-logged.
6. Optional LLM rewrite (`LLM_API_KEY` set + employee model ≠
   `local-fallback`) with strict "answer only from records, keep citations"
   instruction; any failure falls back to the deterministic answer.

## Scaling path

SQLite → Postgres for the platform DB (same schema), stateless API replicas
behind a load balancer, connector result caching per tenant, queue-based
channel workers (WhatsApp webhook → queue → runtime), embeddings index per
connector for semantic search. None of these change the config model.
