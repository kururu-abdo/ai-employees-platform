# Production operations for AI Employees

## Deployment decision

This is a reference deployment for a managed Kubernetes cluster with an existing HTTPS gateway, a managed PostgreSQL primary and a managed Redis endpoint. Replace example names with your own. [CI and release controls](CI.md) covers how to build the exact artifact. [Local channel setup](CHANNELS.md) covers the user journeys to verify.

The bundled Compose stack is a development lab on a single host. Its loopback ports, example database services and passive Nginx checks do not provide independent availability zones or automatic primary failover. Do not expose it directly to customers.

### Release gates

- Assign an on-call owner and approve the data regions, customer retention and deletion rules, access review, incident contacts, and model-provider data policies. Use synthetic records for staging. Review historical Git exposure of secrets and SQLite sidecars. Rotate exposed credentials everywhere.
- Keep developer access behind an identity-aware proxy with MFA. Separate developer, company and customer origins or gateway routes. Protect secrets and logs, restrict connector egress to approved destinations, isolate file parsing from sensitive networks, and complete independent tenant isolation and application security tests.
- Current isolation depends on application checks. The draft RLS migration lacks full transaction-local identity propagation, including authentication, sessions and cross-company operations. Do **not** apply it blindly. Implement and verify the required database isolation before onboarding production tenants that depend on RLS. Do not connect customer-private datasets to public search. Keep queries involving personal records behind explicit authorization checks.
- Provision named accounts and a secure credential delivery and recovery process. The included accounts are local. There is no built-in federated login, MFA, verified email delivery or customer password recovery. Confirm third-party service quotas, model timeouts, alerting and safe fallback behavior. WhatsApp currently processes synchronously. Before promising reliable delivery, add a durable inbox/outbox, retries and a reconciliation process.
- Verify the release in a real staging cluster, including a restore drill and a zone-loss test. Static manifest checks and local PostgreSQL/Redis tests do not meet this gate.

## 1. Provision the platform

Use separate clusters or strongly isolated namespaces and separate databases, Redis, encryption keys and secrets per environment. The rollout script accepts `employees-staging` and `employees-production`. Set explicit contexts. No script creates infrastructure, DNS or certificates automatically.

| Dependency | Required setup | Verify before release |
| --- | --- | --- |
| Cluster | Three failure zones, schedulable AMD64 nodes, autoscaling node pool, network policy enforcement and resource metrics | Nodes have zone labels. Capacity is available for surge and one-zone failure. `kubectl top pods` works. |
| PostgreSQL | Private network, multi-zone failover, TLS certificate verification, backups and point-in-time recovery | Restore into a separate database and check counts and cross-company access. |
| Redis | Private authenticated endpoint with TLS and managed failover, dedicated to one environment | Both replicas see shared limits, dedupe and cache invalidation. Alert before memory exhaustion. |
| Gateway | Managed load balancer, TLS certificates, WAF, body limits, request timeouts and access logs without queries or credentials | Only HTTPS is reachable from clients. The database, Redis, pod ports and cluster API stay private. |
| Secrets | External secret manager synchronized into Kubernetes | Only the migration job receives database owner credentials. Pull access to the image is read-only. |

Create each namespace through your infrastructure change process. In the target database create a non-superuser schema owner and a separate login for the application. An example for a **new dedicated database** follows. Provision role credentials outside SQL history. Replace the role names consistently.

```sql
-- Run as the database administrator for this database.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO employees_migrator;
GRANT USAGE ON SCHEMA public TO employees_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO employees_app;
ALTER DEFAULT PRIVILEGES FOR ROLE employees_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO employees_app;
```

For existing installations, verify table ownership and required ALTER privileges before rollout. The runtime role must not own the schema or tables. Keep it free of DDL privileges, superuser and BYPASSRLS. Point the migrator directly at the primary. The app can use a separately tested transaction pooler. Keep optional read replicas disabled for authorization-sensitive reads. The shard router does not automatically route live data.

### Required namespace secrets

| Secret | Values |
| --- | --- |
| `registry-pull` | Kubernetes registry pull secret for the chosen GHCR image |
| `employees-migration` | Only `DATABASE_URL` with the schema-owner connection |
| `employees-runtime` | `DATABASE_URL` for the app role, `REDIS_URL`, distinct high-entropy `ADMIN_API_KEY` of at least 32 characters, and `TRUSTED_PROXIES` restricted to actual immediate gateway peers |

Optional runtime values include a matched `LLM_API_KEY` and `LLM_BASE_URL`, WhatsApp credentials, and specifically authorized connector secrets. Never put raw values in manifests, CI logs or tickets. For Gemini use the compatible endpoint documented in `.env.example`. Secrets injected into environment variables require a controlled restart on rotation. Existing password sessions need separate revocation. Keep seed data, unauthenticated bootstrap, public API docs and insecure transport flags off.

## 2. Configure access and routing

Publish a managed gateway pointing to the `employees` ClusterIP Service on port 80. Enable HTTPS first. The manifest enables HSTS, including subdomains, so check the entire hostname scope before routing real users. Use explicit host allowlists and deny unmatched paths. Serve each frontend with its API on the same origin.

| Origin example | Routes and access |
| --- | --- |
| `ops.example.com` | Private MFA gateway for `/admin`, `/admin/*`, `/auth/admin/login`, `/auth/logout`, `/assets/*` and approved provisioning APIs |
| `company.example.com` | Company portal `/dashboard`, `/auth/company/login`, `/auth/logout`, `/assets/*`, company-scoped APIs and knowledge preview. Deny developer routes. |
| `chat.example.com` | Public `/chat`, `/assets/*`, `/public/*` and `/auth/logout` only. No dashboard, admin, customer management or API docs. |
| Dedicated webhook host | Exact `/webhooks/whatsapp` GET and POST if configured. Suppress query logs and verify signatures. |

Set `PUBLIC_CHAT_ORIGIN=https://chat.example.com` in the runtime secret before creating links when using separate origins. Without it, the UI uses the company origin. For a single-host deployment explicitly permit the chat routes there as well. Keep health and readiness probes internal. The gateway must replace untrusted forwarding headers with a verified client IP. Test legitimate and forged forwarding headers. Enforce 256 KiB by default and 10 MiB only on authenticated `/knowledge/preview`. Allow at least 55 seconds for file preview. Limit request rates before expensive processing. Do not automatically replay writes.

Route hashed `/assets/*` consistently during rolling updates. Publish both versions' bundles to an origin behind the same gateway before shifting traffic, or use a blue/green routing strategy retaining old assets. The application image packages one build. Requests for new assets may otherwise hit an old pod. Test mixed versions in staging.

## 3. Run the deployment

Install `kubectl` for your cluster and provide the reviewed context, environment and image digest. Validate server-side against admission policy. Keep a deployment lock through the entire release. The commands assume Bash and run from the repository root.

```bash
export IMAGE='ghcr.io/your-org/your-repo@sha256:REPLACE_WITH_VERIFIED_DIGEST'
export CTX='staging-cluster' NS='employees-staging'
kubectl --context "$CTX" -n "$NS" auth can-i create jobs
PREFLIGHT_ONLY=1 bash deploy/rollout.sh "$CTX" "$NS" "$IMAGE"
bash deploy/rollout.sh "$CTX" "$NS" "$IMAGE"
kubectl --context "$CTX" -n "$NS" get deployment,svc,pdb,hpa
kubectl --context "$CTX" -n "$NS" get endpointslices
kubectl --context "$CTX" -n "$NS" port-forward service/employees 18000:80
```

In a second terminal perform the internal checks.

```bash
curl -fsS http://127.0.0.1:18000/healthz
curl -fsS http://127.0.0.1:18000/readyz
curl -fsS http://127.0.0.1:18000/dashboard | grep '/assets/'
curl -fsS http://127.0.0.1:18000/chat | grep '/assets/'
test "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18000/admin/overview)" = 401
```

Confirm readiness reports `postgres`, shared backend `redis` and a successful Redis check. Exercise sign-in, customer ordering, account deletion, role isolation, OTP or MFA at the gateway, out-of-scope refusal and link revocation through actual HTTPS hosts. Check a second company and another customer see none of the first customer's requests. Verify an existing conversation after an application pod is drained.

The rollout runs `python -m scripts.init_schema` in a single Job before applying the application resources. It uses the existing additive schema initializer. It does not perform arbitrary upgrades or backfills. For schema changes, review upgrade SQL and run additive changes first. Backfill separately and remove obsolete columns only after the rollback window. A unique invoice index may fail if legacy periods have duplicates. Resolve duplicates with billing owners. Stop on any failed job. Inspect its events and restricted logs before retrying. Runtime replicas use `DB_AUTO_MIGRATE=0` and check required tables before serving.

After staging approval and a verified restore point, release the approved digest in production.

```bash
export CTX='production-cluster' NS='employees-production'
PREFLIGHT_ONLY=1 bash deploy/rollout.sh "$CTX" "$NS" "$IMAGE"
# Obtain APPROVED_DIGEST independently from the approved release record.
APPROVED_DIGEST="$RELEASE_RECORD_IMAGE" bash deploy/rollout.sh "$CTX" "$NS" "$IMAGE"
kubectl --context "$CTX" -n "$NS" rollout history deployment/employees
```

Only direct customer traffic to the new service after it has at least three available pods on separate nodes, the HPA has metrics, the gateway has healthy endpoints, and synthetic requests pass. Shift a small share through the gateway first where supported. Check error rates and p95 against the previous release at each increase. Keep DNS and traffic changes reversible.

## 4. Keep it available and scale it

The supplied [Kubernetes workload](../deploy/k8s/platform.yaml) uses a rolling update with no planned unavailable pods and one surge replica. The disruption budget targets two available replicas during voluntary disruptions. Topology preferences are soft. Confirm the actual distribution across nodes and zones. The initial Deployment may start one pod before the HPA reconciles.

Use [readiness and liveness probes](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/) separately. A Redis or PostgreSQL outage can mark **every replica unready**. Diagnose dependencies before restarting pods. Process liveness alone does not prove customer service is working.

The [horizontal pod autoscaler](https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/) targets 65% CPU relative to a 500m CPU request, ranges from 3 to 12 pods and waits five minutes before scaling down. These are initial settings. Test these decisions under representative load.

- At one process per pod and eight primary connections per process, 12 replicas plus one surge can require 104 database connections. Reserve additional headroom for terminating pods, jobs, failover and operators. For example, a limit of 100 connections cannot support this plan without reducing pool sizes or using a pooler. Recalculate after changing workers, replicas or endpoints.
- Test staged concurrency with typical chat, login, uploads, order writes, webhook retries and slow provider responses. Record p50, p95, p99, 429s, 5xx, queueing, database wait time and cost per successful response. Load-test only authorized staging endpoints. Test one-zone failure under sustained load.
- For I/O-bound requests, add request concurrency or latency metrics through a metrics adapter. For CPU-heavy OCR, isolate the worker pool and queue jobs before increasing upload capacity. Monitor model quota separately. Scaling application pods cannot increase a provider quota.
- Collect structured logs with request IDs. Exclude credentials, raw prompts, contacts, transcripts, document text and webhook verification parameters. Add gateway, Kubernetes, PostgreSQL and Redis dashboards. App-level model fallback and connection-wait metrics need instrumentation.
- Start with the availability and latency goals in [RELIABILITY.md](RELIABILITY.md). Example paging conditions include fewer than two ready pods for two minutes, 5xx above 2% for five minutes under meaningful traffic, all backends unhealthy, or sustained pool exhaustion. Alert on Redis evictions, disk growth, backup age, failed jobs and certificate expiry. Tune thresholds after baseline traffic.

## 5. Roll back and recover

1. Stop traffic increases, disable the affected feature or route to the previous healthy backend. Capture the digest, request IDs, database version, rollout events and dependency health without raw customer data.
2. Confirm that the last working release can use the current schema and secrets. Restore the previous image and matching manifests if configuration changed. A Kubernetes Deployment rollback only restores the pod template.
3. For a compatible previous revision, run the following with the exact revision from the release record. Check the resulting digest, probes and customer journeys again.

```bash
kubectl --context "$CTX" -n "$NS" rollout history deployment/employees
kubectl --context "$CTX" -n "$NS" rollout undo deployment/employees --to-revision="$PREVIOUS_REVISION"
kubectl --context "$CTX" -n "$NS" rollout status deployment/employees --timeout=420s
```

4. For corruption, stop writes. Restore PostgreSQL to a separate isolated instance at a verified recovery point. Reconcile tenants, permissions, orders, invoices and webhook dedupe IDs before redirecting traffic. Revoke restored sessions and old public links as needed. Isolate restored Redis state to avoid serving stale permissions. Do not automatically resend messages or repeat payments.
5. Define and approve RPO and RTO before launch. A proposed starting point is five minutes of data loss and one hour to restore service. Use encrypted automated backups, continuous WAL archiving and periodic independent snapshots. Exercise a timed restore in a separate environment at least quarterly and before high-risk migrations. Record measured recovery times and gaps.

For an initial migration from SQLite, freeze writes, take a consistent SQLite backup, run the dry run in [SCALING.md](SCALING.md), then copy into an empty initialized target. Verify exact counts and business totals independently. The migration utility buffers tables in memory, skips conflicts and checks only lower bounds. It excludes sessions and cannot resolve divergent datasets. Retain the read-only source until reconciliation is signed off.
