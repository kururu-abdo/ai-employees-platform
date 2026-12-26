# Developer admin dashboard, contracts & subscriptions

The owner/developer panel lives at **`/admin`** — an Arabic RTL dashboard
served by FastAPI from `app/static/index.html` (single file, no build step,
no external CDN, works offline).

## Access

Set the developer key in the server environment and log in with it:

```bash
ADMIN_API_KEY=<long-random-secret> .venv/bin/uvicorn app.main:app --port 8000
# open http://localhost:8000/admin
```

- The key is sent as `X-Admin-Key`, compared hashed (`hmac.compare_digest`
  over SHA-256), and kept in the browser's `sessionStorage` only.
- Without `ADMIN_API_KEY` set, `/admin/*` APIs return `503`.
- Tenant (company) API keys (`X-API-Key`) never satisfy developer scope —
  proven by test. Companies see only their own contracts, subscriptions and
  invoices via `GET /contracts`, `GET /subscriptions`, `GET /invoices`.

## What the dashboard manages

| Tab | Purpose |
|---|---|
| نظرة عامة | Companies, active employees, MRR, active contracts, unpaid invoices + amount |
| الشركات | Create company (API key shown once), sector/contact, suspend/activate |
| الموظفون ومهامهم | Define an employee: company, name, job/role, instructions, model, channels, tools, write permission, data connector — and a **tasks editor** (title, description, trigger/schedule note, enabled toggle per duty) |
| العقود | Contract per company + employee (or company-wide): job title, role, start/end, monthly price, currency, status (`draft/active/paused/ended`), terms |
| الاشتراكات والفواتير | Monthly plan per company, invoice generation for the current period, mark paid |

## Employee tasks

Tasks are first-class rows (`employee_tasks`), editable per employee via
the dashboard or API (`GET/POST/PATCH/DELETE /employees/{id}/tasks`,
admin equivalents under `/admin/employees/{id}/tasks`). Creating or
patching an employee accepts a `tasks` list (patch = replace-all, matching
the dashboard editor). **Enabled tasks are injected into the employee's
runtime instructions** on every message (`build_instructions`), so editing
duties changes behavior immediately; disabled tasks are excluded — both
proven by test. The chat response also returns `active_tasks`.

## Contracts

A contract records the commercial agreement for one employee's job at one
company (or the company generally when `employee_id` is empty): job title,
role, dates, monthly price, status and terms. CRUD is developer-scoped
(`/admin/contracts`); companies can read and create their own via
`/contracts`. Every create/update/delete is audit-logged.

## Subscriptions & invoices (record-keeping only)

- A subscription is a company's monthly plan: plan name, monthly price,
  currency, `billing_cycle=monthly`, status
  (`active/past_due/cancelled`), current period and next billing date.
- Creating an **active** subscription generates the current period's
  invoice automatically; `POST /admin/subscriptions/{id}/generate-invoice`
  is idempotent per period. Invoices carry period, amount, issued/due
  dates and `unpaid/paid` status; `POST /admin/invoices/{id}/mark-paid`
  records payment and clears a `past_due` subscription back to `active`.
- **There is no payment gateway.** No card is charged, no money moves;
  this is bookkeeping so the developer can track who owes what. Collect
  payment however you already do (transfer, payment link, …) and mark the
  invoice paid. Wiring a gateway (Moyasar, Stripe, Tap, …) is a future
  adapter on top of these records.
- MRR on the overview = sum of monthly prices of `active` subscriptions.

## Enforcement

- **Suspended company** (`status=suspended`) or **no active subscription**
  (when the company has subscriptions on file but none active) blocks
  employee replies on every channel: the customer gets a polite
  suspension/escalation message, no records are searched, no lead is
  written, and a `reply.blocked` audit entry records the reason.
- Companies with **no subscription on file** (demo/legacy) keep replying,
  so existing tenants don't break when this feature lands.
- Company status, contract, subscription and invoice changes are all
  audit-logged with actor `developer`.
