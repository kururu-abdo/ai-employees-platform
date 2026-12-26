# Official WhatsApp channel (WhatsApp Business Platform / Cloud API)

The employee answers on the business's own WhatsApp number. One channel row
binds a Meta `phone_number_id` to one employee of one tenant; inbound
messages run the same grounded runtime as the web chat, and replies go back
to the customer's `wa_id` through the Graph API.

```
Customer ──WhatsApp──> Meta Cloud API ──webhook──> POST /webhooks/whatsapp
                                                        │ verify signature
                                                        │ dedupe message id
                                                        │ route by phone_number_id
                                                        ▼
                                              employee runtime (grounded)
                                                        │
Customer <──WhatsApp── Meta Cloud API <──Graph API─────┘  reply text
```

## 1. Meta-side setup (once per business number)

1. Create a Meta app at developers.facebook.com with the **WhatsApp**
   product, and a WhatsApp Business Account (WABA).
2. Add/verify the business phone number. Note its **Phone number ID** and
   the **WABA ID** (WhatsApp → API Setup in the app dashboard).
3. Create a permanent access token (System User in Business Settings with
   `whatsapp_business_messaging` + `whatsapp_business_management`
   permissions). Temporary 24h tokens from API Setup work for testing only.
4. Note the **App Secret** (App settings → Basic).
5. Configure the webhook: callback URL
   `https://<your-domain>/webhooks/whatsapp`, a verify token you invent,
   and subscribe to the **messages** field. Meta calls the URL with
   `hub.mode/hub.verify_token/hub.challenge`; the platform answers the
   challenge only if the token matches an active channel (step 3 below, so
   create the channel first or use the same token in both places).

## 2. Server environment (secrets live here, never in DB/repo)

```bash
WHATSAPP_APP_SECRET=<meta app secret>          # enables signature checks
WHATSAPP_ACCESS_TOKEN=<permanent token>        # name is your choice;
                                               # channel config references it
# optional overrides:
# WHATSAPP_GRAPH_VERSION=v21.0
# WHATSAPP_GRAPH_BASE=https://graph.facebook.com
```

If `WHATSAPP_APP_SECRET` is unset, signature verification is skipped —
acceptable for local dev only. In production always set it: every POST is
checked against `X-Hub-Signature-256` (HMAC-SHA256 of the raw body) and
rejected with 403 on mismatch.

## 3. Create the channel (admin API, tenant API key)

```bash
curl -X POST localhost:8000/channels -H "X-API-Key: $KEY" \
  -H 'Content-Type: application/json' -d '{
  "name": "رقم المكتب الرئيسي",
  "phone_number_id": "1234567890",
  "waba_id": "9876543210",
  "verify_token": "invent-a-long-random-string",
  "access_token_env": "WHATSAPP_ACCESS_TOKEN",
  "employee_id": "<employee id>",
  "template_name": "welcome_back",
  "template_language": "ar"}'
```

`access_token_env` is the **name** of the env var holding the token — the
token itself is never stored. `phone_number_id` is globally unique across
tenants, and `employee_id` must belong to your tenant. Manage channels with
`GET/PATCH/DELETE /channels[/{id}]`; set `"active": false` to pause a number
instantly. All changes are audit-logged.

Then set the same `verify_token` in the Meta webhook config (step 1.5).

## 4. How a message flows

- Meta POSTs the event; signature verified, message id claimed once
  (redeliveries return `duplicate` and never double-reply).
- Tenant/employee resolved by `phone_number_id`; unknown or inactive
  numbers are ignored with 200 so Meta does not retry-storm.
- Conversation is keyed by `(channel, wa_id)` — customer identity is the
  WhatsApp id, and inbound/outbound history is stored per conversation.
- The employee runtime answers from connector data with citations, refuses
  without evidence, and the booking tool (`create_lead`) still requires
  `allowed_tools` + `allow_writes`; the lead contact is the `wa_id`.
- Status updates (sent/delivered/read) and non-text messages are ignored
  gracefully.
- Send failures (missing token, Graph error) are audit-logged as
  `whatsapp.send_failed` and the webhook still returns 200.

## 5. Escalation / human handoff

When the runtime escalates (no evidence, inactive employee), the customer
gets the escalation reply, the conversation is marked `needs_human`, and
further messages are stored but **not** auto-answered. A human takes over
(in WhatsApp Business app / your inbox) and resumes the bot with:

```bash
curl localhost:8000/conversations -H "X-API-Key: $KEY"          # find needs_human
curl -X POST localhost:8000/conversations/<id>/resume -H "X-API-Key: $KEY"
```

## 6. 24-hour window and templates

Free-form text replies are only allowed within 24 hours of the customer's
last message (the customer-service window) — which always holds for replies
to inbound messages. To message a customer **outside** that window (e.g.
follow-ups, reminders) Meta requires a pre-approved template message:

```bash
curl -X POST localhost:8000/channels/<channel_id>/send-template \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{
  "to": "9665xxxxxxxx", "parameters": ["سارة"]}'
# template_name/language default to the channel config
```

Templates must be created and approved in Meta Business Manager first;
`template_name` in the channel config is the default for that number.

## Security notes

- Verify token + app-secret HMAC protect the webhook; API keys protect the
  admin endpoints; channels/conversations are tenant-scoped.
- Access tokens exist only in server env vars, referenced by name.
- Rotate tokens by updating the env var (and `access_token_env` if renamed)
  — no DB or code change.

## Limitations (MVP)

- Text messages only; media/voice/location are ignored (escalate manually).
- Webhook processing is synchronous; at high volume put a queue in front
  (the dedupe table already makes redelivery safe).
- No read-receipt/typing indicators, no interactive buttons/lists yet.
- One employee per number; routing rules (by keyword/department) are a
  future layer on top of the channel config.
