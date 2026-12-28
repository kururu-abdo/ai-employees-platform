# Security

Threat model, controls in place, and what remains before a public,
multi-customer production deployment. Honest status: this is a hardened
MVP, not a certified product — no external penetration test has been run.

## Assets & threats

- Tenant data (employees, connectors, leads, conversations) — cross-tenant
  access, credential theft.
- Client databases/APIs reached through connectors — SSRF, SQL injection,
  arbitrary file read, credential leakage.
- Platform availability — request flooding, oversized payloads, slow
  downstream connectors/LLM.
- WhatsApp channel — forged webhooks, replayed messages, token leakage.

## Controls in place

### Authentication & tenancy
- Dashboard APIs accept the matching key or one-hour account session via
  `X-Admin-Key` or `X-API-Key`. Passwords use per-account salts and scrypt
  (N=32768, r=8, p=3). Only session digests are stored. Account creation
  for dashboard operators requires the original key. Logout revokes the
  session and deleting the account invalidates its sessions.
- `/auth/admin/login` and `/auth/company/login` have separate account realms.
  Customer authentication uses `/public/login` with a valid employee link.
  Customer sessions in `X-Session` are scoped to the company and link.
  Customer order reads also filter by employee and authenticated account ID.
  Password login and account revocation are local to this installation.
- Public paths include static pages, health probes, login endpoints and
  Meta webhooks. A valid employee link allows access to public profile
  information and, unless login is required, read-only chat. Treat the link
  as a capability and rotate it if exposed. Filter rules are heuristic.
  Only allow customer-safe material in connectors and documents.
- `POST /tenants` requires `X-Admin-Key`. Unauthenticated bootstrap exists
  only behind the explicit dev-only `ALLOW_UNAUTHENTICATED_BOOTSTRAP=1`.
- API keys are high-entropy (`secrets.token_urlsafe`), stored as SHA-256
  hashes, compared with `hmac.compare_digest`, shown exactly once.
- Tenant keys never satisfy admin scope and vice versa. Cross-company operations have dedicated developer routes.
  Tenant isolation is checked by application code and tests.
- API docs/OpenAPI are disabled unless `ENABLE_API_DOCS=1`.

### Input handling
- Pydantic models: unknown fields rejected (`extra="forbid"`), string
  lengths, numeric ranges, enum checks (roles, channels, tools, statuses),
  env-var-name pattern for secret references.
- Request body cap (`MAX_BODY_BYTES`, default 256 KiB) → 413. The authenticated file preview limit is 10 MiB.
- 422 responses strip echoed input values; 500 responses are generic with a
  request ID; connector/health errors never echo paths, DSNs or driver text.
- Security headers on every response (nosniff, frame deny, referrer policy,
  CSP); HSTS behind `ENABLE_HSTS=1` (enable behind TLS).
- CORS is off by default; `CORS_ALLOWED_ORIGINS` allowlists exact origins.
- Per-IP + per-credential token-bucket rate limiting
  (`RATE_LIMIT_PER_MINUTE`, default 300) → 429 with `Retry-After`.

### Connectors (client data)
- POST and PATCH on connectors and channels require both the tenant key
  and the developer key. Run provisioning from a trusted operator environment.
  Review any pre-existing secret references and destinations before deployment.
- Secrets are referenced by environment-variable **name** only. Config
  validation rejects secret-looking keys that are not `*_env` references,
  and audit-log details are sanitized for secret-looking fields.
- Channel serialization masks `verify_token`; access tokens are never
  stored. Company serialization never includes the API-key hash.
- REST connector SSRF guard: https-only (http only with
  `REST_ALLOW_HTTP=1`), embedded credentials rejected, private / loopback /
  link-local (incl. cloud metadata 169.254.169.254) / reserved targets
  blocked by literal IP and DNS resolution, redirects re-validated,
  bounded timeout (≤15s), bounded retries, response-size cap (default
  2 MiB). `REST_ALLOW_PRIVATE=1` is a dev-only escape hatch.
- CSV/SQL file connectors are restricted to `CONNECTOR_ALLOWED_DIRS`
  (default `./data` + working directory), allowed extensions only, and the
  platform database itself is always denied.
- SQL connector: table/column identifiers strictly validated (injection
  attempts rejected, not silently dropped), read-only connection,
  statement timeout on Postgres, row cap. No values are interpolated.

### WhatsApp webhook
- GET handshake requires a per-channel verify token; POST verifies
  `X-Hub-Signature-256` HMAC. Missing `WHATSAPP_APP_SECRET` disables POST (503).
- Message-id dedupe suppresses repeated processing. Failure after claim can lose a reply,
  lead creation is idempotent per message.
- Unknown/inactive numbers and non-text events are ignored with 200.

### Audit
Config changes, contract/subscription/invoice changes, lead creation and
denial, escalation, blocked replies, connector outages and template sends
are audit-logged with actor + tenant, secret-sanitized.

### Dependencies & container
- `requirements.txt` is pinned; upgrade deliberately and re-run tests.
- Docker image runs as a non-root user with a healthcheck.

## Remaining before public production

1. **TLS termination** at a reverse proxy/load balancer + `ENABLE_HSTS=1`;
   never expose uvicorn directly to the internet.
2. **Secrets manager** (cloud KMS/Secret Manager) instead of plain env vars;
   rotate `ADMIN_API_KEY` (≥32 random chars), tenant keys, WhatsApp tokens.
3. **Postgres platform DB with row-level security** as defense-in-depth
   behind tenant scoping; SQLite is single-host.
4. **SSRF residual risk**: DNS is validated then the request re-resolves
   (rebinding TOCTOU). For hostile-tenant scenarios, egress through a
   proxy that pins validated IPs / allowlists client hosts.
5. **Rate limiting** uses Redis when configured and falls back to process
   memory. Test failure and recovery before scaling out.
6. **Admin dashboard auth** supports named operator sessions and a privileged bootstrap key; production
   should use SSO/OIDC with per-operator accounts and MFA.
7. **Penetration test** + dependency vulnerability scanning in CI, log
   shipping/alerting, and a data-retention/deletion policy per tenant.
8. Webhook payloads and chat content are stored (messages/conversations);
   apply retention limits and encryption at rest per customer contract.
