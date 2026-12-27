"""Official WhatsApp channel (WhatsApp Business Platform / Cloud API).

One adapter between Meta webhooks and the employee runtime:

  Meta webhook -> verify signature -> dedupe by message id
  -> resolve tenant/employee by phone_number_id
  -> conversation per (channel, wa_id) -> runtime.chat (grounded)
  -> Graph API send back to the same wa_id

Access tokens are read from the env var named in channel.access_token_env;
they are never stored in the platform DB or repo. The sender transport is
injectable so tests capture payloads with no network.
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

from .runtime import chat as run_chat

GRAPH_BASE = os.environ.get("WHATSAPP_GRAPH_BASE", "https://graph.facebook.com")
GRAPH_VERSION = os.environ.get("WHATSAPP_GRAPH_VERSION", "v21.0")


# -- signature -----------------------------------------------------------
def verify_signature(app_secret, body: bytes, header: str) -> bool:
    """X-Hub-Signature-256: sha256=<hmac hex of raw body>."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


# -- outbound payloads ---------------------------------------------------
def build_text_payload(to, body):
    return {"messaging_product": "whatsapp", "recipient_type": "individual",
            "to": to, "type": "text", "text": {"body": body}}


def build_template_payload(to, template_name, language="ar", parameters=None):
    """Template message — required outside the 24h customer-service window."""
    template = {"name": template_name, "language": {"code": language}}
    if parameters:
        template["components"] = [{
            "type": "body",
            "parameters": [{"type": "text", "text": str(p)} for p in parameters],
        }]
    return {"messaging_product": "whatsapp", "recipient_type": "individual",
            "to": to, "type": "template", "template": template}


class WhatsAppSender:
    """Sends via Graph API. transport(url, headers, payload)->dict is
    injectable; default uses urllib. Token comes from the env var named
    in the channel config."""

    def __init__(self, transport=None):
        self.transport = transport or self._urllib_transport

    @staticmethod
    def _urllib_transport(url, headers, payload):
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={**headers, "Content-Type": "application/json"},
            method="POST")
        last = None
        for attempt in range(3):  # bounded retries, 5xx/network only
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return json.loads(resp.read(1024 * 1024).decode() or "{}")
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    raise
                last = exc
            except Exception as exc:
                last = exc
            if attempt < 2:
                time.sleep(min(0.3 * (2 ** attempt), 2.0))
        raise last

    def send(self, channel, payload):
        token = os.environ.get(channel["access_token_env"])
        if not token:
            raise RuntimeError(
                f"access token env var {channel['access_token_env']} is not set")
        url = (f"{GRAPH_BASE}/{GRAPH_VERSION}/"
               f"{channel['phone_number_id']}/messages")
        return self.transport(url, {"Authorization": f"Bearer {token}"}, payload)


# -- inbound parsing -----------------------------------------------------
def parse_webhook(payload):
    """Yield {phone_number_id, waba_id, message} for inbound messages.

    Status updates (delivered/read), echoes and other change fields are
    ignored gracefully — only value.messages entries are yielded.
    """
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            if change.get("field") not in (None, "messages"):
                continue
            value = change.get("value", {}) or {}
            metadata = value.get("metadata", {}) or {}
            for message in value.get("messages", []) or []:
                yield {"phone_number_id": metadata.get("phone_number_id"),
                       "waba_id": entry.get("id"),
                       "message": message}


def process_webhook(store, payload, sender):
    """Process one webhook payload; returns a result dict per message.

    Always safe to call twice with the same payload: message ids are
    claimed once, redeliveries return status=duplicate with no reply.
    """
    results = []
    for event in parse_webhook(payload):
        message = event["message"]
        wa_id = message.get("from")
        msg_id = message.get("id")
        channel = store.channel_by_phone_number_id(event["phone_number_id"])
        if not channel or not channel["active"]:
            results.append({"message_id": msg_id, "status": "unknown_channel"})
            continue
        tenant_id = channel["tenant_id"]
        if msg_id and not store.claim_message(msg_id, tenant_id, channel["id"]):
            results.append({"message_id": msg_id, "status": "duplicate"})
            continue
        if message.get("type") != "text" or not wa_id:
            results.append({"message_id": msg_id, "status": "ignored_type"})
            continue
        employee = store.get_employee(tenant_id, channel["employee_id"])
        if not employee:
            results.append({"message_id": msg_id, "status": "no_employee"})
            continue
        text = (message.get("text") or {}).get("body", "")
        conv = store.get_or_create_conversation(
            tenant_id, employee["id"], channel["id"], wa_id)
        store.log_conversation_message(conv["id"], "in", text, msg_id,
                                       tenant_id=tenant_id)

        if conv["needs_human"]:
            store.audit(tenant_id, "whatsapp", "message.held_for_human",
                        {"conversation_id": conv["id"], "customer_id": wa_id})
            results.append({"message_id": msg_id, "status": "held_for_human",
                            "conversation_id": conv["id"]})
            continue

        try:
            result = run_chat(store, tenant_id, employee, text, contact=wa_id,
                              idempotency_key=f"wa:{msg_id}" if msg_id else None)
        except Exception:
            store.audit(tenant_id, "whatsapp", "runtime.failed",
                        {"conversation_id": conv["id"]})
            result = {"answer": "عذراً، حدث عطل مؤقت. حأصعّد طلبك لفريقنا.",
                      "citations": [], "escalated": True}
        if result["escalated"]:
            store.set_conversation_needs_human(conv["id"], True)
            store.audit(tenant_id, "whatsapp", "conversation.escalated",
                        {"conversation_id": conv["id"], "customer_id": wa_id})
        reply = build_text_payload(wa_id, result["answer"])
        try:
            sender.send(channel, reply)
            status = "replied"
        except Exception as e:  # webhook must still 200; failure is audited
            status = "send_failed"
            store.audit(tenant_id, "whatsapp", "message.send_failed",
                        {"conversation_id": conv["id"],
                         "error": type(e).__name__})
        store.log_conversation_message(conv["id"], "out", result["answer"],
                                       tenant_id=tenant_id)
        results.append({"message_id": msg_id, "status": status,
                        "conversation_id": conv["id"],
                        "escalated": result["escalated"],
                        "citations": result["citations"]})
    return results
